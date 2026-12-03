"""Gemini API interaction and token accounting (google-genai SDK).

Verified against google-genai 3.7.0 and the generateContent function-calling
docs (aistudio.google.com/docs/function-calling.md?generate-content=true):

* Tools are declared with `types.FunctionDeclaration(parameters_json_schema=...)`.
* SDK-managed execution is disabled with
  `AutomaticFunctionCallingConfig(disable=True)`: the harness runs the tools.
* The model's `Content` is appended to history unchanged, which preserves
  function-call ids and opaque thought signatures (required by Gemini 3).
* SDK-level HTTP retries are disabled (`HttpRetryOptions(attempts=1)`); retries
  happen here so each one is visible in the logs.
"""

from __future__ import annotations

import time
from dataclasses import dataclass, field
from typing import Any, Callable

import httpx
from google import genai
from google.genai import errors, types

from config import Settings
from logger import BudgetExceeded, RunContext, new_id

TRANSIENT_STATUS = {408, 429, 500, 502, 503, 504}
MAX_CALL_SECONDS = 60.0


class ModelError(Exception):
    def __init__(self, kind: str, message: str, status: int | None = None):
        super().__init__(message)
        self.kind = kind
        self.status = status


@dataclass
class ModelTurn:
    call_id: str
    content: types.Content
    text: str
    function_calls: list[types.FunctionCall] = field(default_factory=list)
    finish_reason: str | None = None
    usage: dict[str, int] = field(default_factory=dict)


def extract_usage(usage_metadata: Any) -> dict[str, int]:
    """Provider-reported token counts, mapped without double counting.

    Gemini reports: prompt (input, includes cached), candidates (visible output),
    thoughts (thinking, billed as output) and total. input/output below are
    disjoint, and total is taken from the provider rather than re-summed.
    """
    if usage_metadata is None:
        return {}
    prompt = usage_metadata.prompt_token_count or 0
    tool_prompt = usage_metadata.tool_use_prompt_token_count or 0
    candidates = usage_metadata.candidates_token_count or 0
    thoughts = usage_metadata.thoughts_token_count or 0
    return {
        "input_tokens": prompt + tool_prompt,
        "output_tokens": candidates + thoughts,
        "thoughts_tokens": thoughts,
        "total_tokens": usage_metadata.total_token_count or (prompt + tool_prompt + candidates + thoughts),
        "cached_tokens": usage_metadata.cached_content_token_count or 0,
        "provider_prompt_token_count": prompt,
        "provider_candidates_token_count": candidates,
        "provider_tool_use_prompt_token_count": tool_prompt,
    }


def tool_declarations(registry: dict) -> types.Tool:
    return types.Tool(function_declarations=[
        types.FunctionDeclaration(
            name=spec.name,
            description=spec.description,
            parameters_json_schema=spec.input_model.model_json_schema(),
        )
        for spec in registry.values()
    ])


def _describe_call(call: types.FunctionCall) -> dict[str, Any]:
    return {"id": call.id, "name": call.name, "args": dict(call.args or {})}


class GeminiModel:
    """Thin wrapper: one method, `generate`, with logging, retries and usage."""

    def __init__(self, settings: Settings, ctx: RunContext, client: Any | None = None,
                 sleep: Callable[[float], None] = time.sleep):
        if client is None:
            if not settings.gemini_api_key:
                raise ModelError("configuration", "GEMINI_API_KEY is not set")
            client = genai.Client(
                api_key=settings.gemini_api_key,
                http_options=types.HttpOptions(retry_options=types.HttpRetryOptions(attempts=1)),
            )
        self.client = client
        self.settings = settings
        self.ctx = ctx
        self._sleep = sleep

    def generate(
        self,
        *,
        purpose: str,
        contents: list[types.Content],
        system_instruction: str,
        tools: types.Tool | None = None,
        response_json_schema: dict | None = None,
    ) -> ModelTurn:
        attempt = 0
        while True:
            self.ctx.check_deadline()
            timeout_s = max(5.0, min(MAX_CALL_SECONDS, self.ctx.remaining_seconds()))
            config = types.GenerateContentConfig(
                system_instruction=system_instruction,
                max_output_tokens=self.settings.max_output_tokens,
                http_options=types.HttpOptions(timeout=int(timeout_s * 1000)),
            )
            if tools is not None:
                config.tools = [tools]
                config.automatic_function_calling = types.AutomaticFunctionCallingConfig(disable=True)
                config.tool_config = types.ToolConfig(
                    function_calling_config=types.FunctionCallingConfig(mode="AUTO"))
            if response_json_schema is not None:
                config.response_mime_type = "application/json"
                config.response_json_schema = response_json_schema

            call_id = new_id("m_")
            self.ctx.model_calls += 1
            self.ctx.log("llm_call_started", {
                "model": self.settings.gemini_model, "model_call_id": call_id, "purpose": purpose,
                "attempt": attempt, "message_count": len(contents),
                "tools": [d.name for d in tools.function_declarations] if tools else [],
                "structured_output": response_json_schema is not None,
            }, span_id=call_id)
            started = time.monotonic()
            try:
                response = self.client.models.generate_content(
                    model=self.settings.gemini_model, contents=contents, config=config)
            except errors.APIError as exc:
                error = ModelError("api_error", f"Gemini API error {exc.code}: {str(exc.message)[:300]}", exc.code)
                retryable = exc.code in TRANSIENT_STATUS
            except httpx.TimeoutException:
                error, retryable = ModelError("timeout", f"Gemini call timed out after {timeout_s:.0f}s"), True
            except httpx.TransportError as exc:
                error, retryable = ModelError("network", f"Network error calling Gemini ({type(exc).__name__})"), True
            else:
                return self._completed(call_id, purpose, response, started)

            self.ctx.log("llm_call_failed", {
                "model": self.settings.gemini_model, "model_call_id": call_id, "purpose": purpose,
                "attempt": attempt, "error": {"kind": error.kind, "message": str(error), "status": error.status},
                "retryable": retryable,
                "note": "No usage metadata is returned for failed calls; tokens are not counted.",
            }, span_id=call_id, duration_ms=(time.monotonic() - started) * 1000)
            if not retryable or attempt >= self.settings.max_retries:
                raise error
            wait = min(20.0, 2.0 * (2 ** attempt))
            if wait > self.ctx.remaining_seconds() - 5:
                raise BudgetExceeded("max_run_seconds", f"{error} (no time left to retry)")
            attempt += 1
            self.ctx.retries += 1
            self.ctx.log("retry_scheduled", {"target": "gemini", "purpose": purpose, "attempt": attempt,
                                             "wait_seconds": wait, "reason": error.kind})
            self._sleep(wait)

    def _completed(self, call_id: str, purpose: str, response: Any, started: float) -> ModelTurn:
        duration = (time.monotonic() - started) * 1000
        usage = extract_usage(getattr(response, "usage_metadata", None))
        self.ctx.add_usage(usage)
        candidate = response.candidates[0] if response.candidates else None
        finish_reason = None
        if candidate is not None and candidate.finish_reason is not None:
            finish_reason = getattr(candidate.finish_reason, "value", str(candidate.finish_reason))
        parts = list(candidate.content.parts or []) if candidate and candidate.content else []
        # Visible text only: parts flagged `thought` are model thought summaries, not logged.
        text = "".join(p.text for p in parts if p.text and not p.thought)
        calls = [p.function_call for p in parts if p.function_call]
        self.ctx.log("llm_call_completed", {
            "model": self.settings.gemini_model, "model_call_id": call_id, "purpose": purpose,
            "finish_reason": finish_reason, "text": text,
            "function_calls": [_describe_call(c) for c in calls],
            "has_thought_signature": any(p.thought_signature for p in parts),
            "usage": usage,
        }, span_id=call_id, duration_ms=duration)
        if candidate is None or candidate.content is None or not parts:
            raise ModelError("empty_response", f"Gemini returned no content (finish_reason={finish_reason})")
        if not candidate.content.role:
            candidate.content.role = "model"
        return ModelTurn(call_id=call_id, content=candidate.content, text=text,
                         function_calls=calls, finish_reason=finish_reason, usage=usage)
