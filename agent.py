"""RepoLens agent harness.

    question -> plan (LLM) -> tool loop (LLM requests tools, Python validates and
    executes them sequentially) -> finalisation (LLM, structured JSON)
    -> deterministic guards + comparisons (Python) -> AgentResult

Every step is logged to logs/<phase>/<run_id>.jsonl. Exactly one terminal event
(`run_completed` or `run_failed`) is written for every run, including failures
and interruptions.
"""

from __future__ import annotations

import json
import time
from dataclasses import dataclass
from datetime import date, datetime, timezone
from typing import Any, Callable

import httpx
from google.genai import types
from pydantic import ValidationError

import prompts
from config import Settings, agent_version, load_settings
from github_client import GitHubClient, GitHubError
from logger import BudgetExceeded, RunContext, RunLogger, new_id
from model import GeminiModel, ModelError, tool_declarations
from schemas import AgentResult, Comparison, ModelFinalAnswer, Plan, validate_repository
from tools import TOOL_REGISTRY

MAX_REPOSITORIES = 2
NUMERIC_METRICS = {"merged_pr_count", "issue_count", "stars", "forks"}


@dataclass
class ToolOutcome:
    """What one tool call produced; used for finalisation and guards."""

    tool_call_id: str
    name: str
    arguments: dict[str, Any]
    ok: bool
    payload: dict[str, Any]   # exactly what was returned to the model


def new_run_id() -> str:
    return f"run_{datetime.now(timezone.utc).strftime('%Y%m%dT%H%M%S')}_{new_id()[:6]}"


# ------------------------------------------------------------ tool dispatch

def execute_tool_call(call: types.FunctionCall, client: GitHubClient, ctx: RunContext) -> ToolOutcome:
    """Validate and run one model-requested tool call. Never raises for tool errors."""
    ctx.tool_calls += 1
    call_id = call.id or new_id("call_")
    name = call.name or ""
    raw_args = dict(call.args or {})
    span_id = new_id("s_")

    spec = TOOL_REGISTRY.get(name)
    if spec is None:
        payload = {"error": {"kind": "unknown_tool",
                             "message": f"Unknown tool '{name}'. Allowed: {sorted(TOOL_REGISTRY)}"}}
        ctx.log("tool_validation_failed", {"tool_name": name, "tool_call_id": call_id,
                                           "arguments": raw_args, "result": payload}, span_id=span_id)
        return ToolOutcome(call_id, name, raw_args, False, payload)
    try:
        args = spec.input_model.model_validate(raw_args)
    except ValidationError as exc:
        details = [{"field": ".".join(str(p) for p in e["loc"]), "message": e["msg"]} for e in exc.errors()]
        payload = {"error": {"kind": "invalid_arguments", "message": "Tool arguments failed validation",
                             "details": details}}
        ctx.log("tool_validation_failed", {"tool_name": name, "tool_call_id": call_id,
                                           "arguments": raw_args, "result": payload}, span_id=span_id)
        return ToolOutcome(call_id, name, raw_args, False, payload)

    arguments = args.model_dump(mode="json")
    ctx.log("tool_call_started", {"tool_name": name, "tool_call_id": call_id, "arguments": arguments},
            span_id=span_id)
    started = time.monotonic()
    parent = ctx.current_span_id
    ctx.current_span_id = span_id          # nest HTTP events under this tool call
    try:
        output = spec.function(args, client)
    except GitHubError as exc:
        payload = {"error": exc.to_dict()}
        ctx.log("tool_call_failed", {"tool_name": name, "tool_call_id": call_id, "arguments": arguments,
                                     "error": exc.to_dict(), "result": payload},
                span_id=span_id, parent_span_id=parent, duration_ms=(time.monotonic() - started) * 1000)
        return ToolOutcome(call_id, name, arguments, False, payload)
    except Exception as exc:  # a bug in our own code: log it with its type, return it to the model
        payload = {"error": {"kind": "internal_error", "message": f"{type(exc).__name__}: {exc}"[:300]}}
        ctx.log("tool_call_failed", {"tool_name": name, "tool_call_id": call_id, "arguments": arguments,
                                     "error": payload["error"], "result": payload},
                span_id=span_id, parent_span_id=parent, duration_ms=(time.monotonic() - started) * 1000)
        return ToolOutcome(call_id, name, arguments, False, payload)
    finally:
        ctx.current_span_id = parent

    payload = {"result": output.model_dump(mode="json")}
    serialized = json.dumps(payload, ensure_ascii=False)
    if len(serialized) > ctx.settings.max_tool_result_chars:
        payload = {"result_truncated_by_harness": True,
                   "partial_json": serialized[: ctx.settings.max_tool_result_chars]}
    result = payload.get("result", {})
    ctx.log("tool_call_completed", {
        "tool_name": name, "tool_call_id": call_id, "arguments": arguments, "result": payload,
        "result_count": len(result.get("records", result.get("authors", []))) if isinstance(result, dict) else None,
        "api_total_count": result.get("api_total_count") if isinstance(result, dict) else None,
        "complete": result.get("complete") if isinstance(result, dict) else None,
        "result_chars": len(serialized),
    }, span_id=span_id, duration_ms=(time.monotonic() - started) * 1000)
    return ToolOutcome(call_id, name, arguments, True, payload)


# ---------------------------------------------------------- run phases

def create_plan(model: GeminiModel, ctx: RunContext, user_message: str) -> list[str]:
    turn = model.generate(
        purpose="plan",
        contents=[types.Content(role="user", parts=[types.Part(text=prompts.build_plan_prompt(user_message))])],
        system_instruction=prompts.SYSTEM_INSTRUCTIONS,
        response_json_schema=Plan.model_json_schema(),
    )
    try:
        steps = Plan.model_validate_json(turn.text).steps
        valid = True
    except ValidationError:
        steps = [line.strip() for line in turn.text.splitlines() if line.strip()][:8]
        valid = False
    ctx.log("plan_created", {"steps": steps, "valid_json": valid, "model_call_id": turn.call_id,
                             "usage": turn.usage})
    return steps


def run_tool_loop(model: GeminiModel, client: GitHubClient, ctx: RunContext,
                  loop_message: str) -> tuple[str, list[ToolOutcome], list[str]]:
    """Let the model request tools until it answers or a budget is reached."""
    settings = ctx.settings
    contents = [types.Content(role="user", parts=[types.Part(text=loop_message)])]
    declarations = tool_declarations(TOOL_REGISTRY)
    outcomes: list[ToolOutcome] = []
    notes: list[str] = []
    draft = ""
    for step in range(1, settings.max_agent_steps + 1):
        turn = model.generate(purpose=f"tool_loop_step_{step}", contents=contents,
                              system_instruction=prompts.SYSTEM_INSTRUCTIONS, tools=declarations)
        # Append the model's Content unchanged: keeps call ids and thought signatures intact.
        contents.append(turn.content)
        if not turn.function_calls:
            draft = turn.text
            return draft, outcomes, notes
        response_parts = []
        for call in turn.function_calls:   # sequential execution, in the model's order
            if ctx.tool_calls >= settings.max_tool_calls:
                outcome = ToolOutcome(call.id or new_id("call_"), call.name or "", dict(call.args or {}), False,
                                      {"error": {"kind": "budget_exhausted",
                                                 "message": f"Tool-call budget of {settings.max_tool_calls} reached"}})
                ctx.log("tool_call_failed", {"tool_name": outcome.name, "tool_call_id": outcome.tool_call_id,
                                             "arguments": outcome.arguments, "error": outcome.payload["error"],
                                             "result": outcome.payload})
            else:
                outcome = execute_tool_call(call, client, ctx)
            outcomes.append(outcome)
            # Gemini requires one function response per function call, matched by id.
            response_parts.append(types.Part.from_function_response(
                name=call.name or outcome.name, response=outcome.payload, id=call.id))
        contents.append(types.Content(role="user", parts=response_parts))
        if ctx.tool_calls >= settings.max_tool_calls:
            notes.append(f"Tool-call budget ({settings.max_tool_calls}) exhausted; answer with available evidence.")
            ctx.log("retrieval_incomplete", {"reason": "max_tool_calls", "tool_calls": ctx.tool_calls})
            return draft, outcomes, notes
    notes.append(f"Model-iteration budget ({settings.max_agent_steps}) exhausted before a final answer.")
    ctx.log("retrieval_incomplete", {"reason": "max_agent_steps", "steps": settings.max_agent_steps})
    return draft, outcomes, notes


def finalize(model: GeminiModel, ctx: RunContext, user_message: str, plan: list[str], draft: str,
             outcomes: list[ToolOutcome], notes: list[str]) -> ModelFinalAnswer:
    """Structured final answer, with one bounded format-repair attempt."""
    evidence = [{"tool": o.name, "tool_call_id": o.tool_call_id, "arguments": o.arguments, **o.payload}
                for o in outcomes]
    prompt = prompts.build_finalize_prompt(user_message, plan, draft, evidence, notes)
    contents = [types.Content(role="user", parts=[types.Part(text=prompt)])]
    schema = ModelFinalAnswer.model_json_schema()
    turn = model.generate(purpose="finalize", contents=contents,
                          system_instruction=prompts.SYSTEM_INSTRUCTIONS, response_json_schema=schema)
    try:
        return ModelFinalAnswer.model_validate_json(turn.text)
    except ValidationError as exc:
        first_error = str(exc)[:1500]
    ctx.log("final_output_invalid", {"attempt": 1, "error": first_error, "text": turn.text[:4000]})
    contents += [turn.content, types.Content(role="user", parts=[types.Part(
        text=f"That output failed validation:\n{first_error}\nReturn only corrected JSON matching the schema.")])]
    turn = model.generate(purpose="format_repair", contents=contents,
                          system_instruction=prompts.SYSTEM_INSTRUCTIONS, response_json_schema=schema)
    try:
        return ModelFinalAnswer.model_validate_json(turn.text)
    except ValidationError as exc:
        ctx.log("final_output_invalid", {"attempt": 2, "error": str(exc)[:1500], "text": turn.text[:4000]})
        raise ModelError("malformed_final_output", "Model failed to produce a valid final answer after repair") from None


# -------------------------------------------------------------- guards

def compute_comparisons(facts: list) -> list[Comparison]:
    """Deterministically compare the same numeric metric across repositories."""
    groups: dict[tuple, dict[str, float]] = {}
    for fact in facts:
        if fact.metric not in NUMERIC_METRICS or isinstance(fact.value, bool) \
                or not isinstance(fact.value, (int, float)):
            continue
        key = (fact.metric, fact.start_date, fact.end_date, fact.state, fact.label)
        groups.setdefault(key, {})[fact.repository.lower()] = fact.value
    comparisons = []
    for (metric, start, end, state, label), values in groups.items():
        if len(values) < 2:
            continue
        ordered = sorted(values.items(), key=lambda kv: (-kv[1], kv[0]))
        leader = None if ordered[0][1] == ordered[1][1] else ordered[0][0]
        comparisons.append(Comparison(
            metric=metric,
            qualifiers={"start_date": start, "end_date": end, "state": state, "label": label},
            values=values, leader=leader, difference=ordered[0][1] - ordered[-1][1]))
    return comparisons


def apply_guards(final: ModelFinalAnswer, outcomes: list[ToolOutcome], notes: list[str]) -> tuple[ModelFinalAnswer, list[str]]:
    """Harness-level rules the model cannot override."""
    applied: list[str] = []
    final = final.model_copy(deep=True)
    any_success = any(o.ok for o in outcomes)
    if final.status in ("success", "partial") and not any_success:
        applied.append("rejected_unsupported_success: no tool call returned data")
        final.status = "error"
        final.answer = ("RepoLens could not answer from GitHub data because no retrieval succeeded. "
                        "No factual claims are reported.")
        final.facts, final.listed_items, final.author_rankings = [], [], []
        final.limitations.append("The model produced a factual answer without successful retrieval; it was discarded.")
    if notes and final.status == "success":
        applied.append("downgraded_to_partial: execution budget exhausted")
        final.status = "partial"
    for note in notes:
        if note not in final.limitations:
            final.limitations.append(note)
    return final, applied


# ----------------------------------------------------------------- entry

def run_agent(
    question: str,
    repositories: list[str] | None = None,
    settings: Settings | None = None,
    *,
    model_client: Any | None = None,
    transport: httpx.BaseTransport | None = None,
    today: date | None = None,
    sleep: Callable[[float], None] = time.sleep,
    run_id: str | None = None,
) -> AgentResult:
    """Run the agent once. Always returns an AgentResult and always logs a terminal event."""
    settings = settings or load_settings()
    run_id = run_id or new_run_id()
    logger = RunLogger(run_id, settings.log_dir,
                       secrets=tuple(s for s in (settings.gemini_api_key, settings.github_token) if s))
    ctx = RunContext(run_id=run_id, settings=settings, logger=logger)
    today = today or datetime.now(timezone.utc).date()
    repositories = [r.strip() for r in (repositories or []) if r and r.strip()]
    ctx.logger.log("run_started", {
        "input": {"question": question, "repositories": repositories},
        "current_date_utc": today.isoformat(), "model": settings.gemini_model,
        "agent_version": agent_version(), "config": settings.loggable(),
    }, span_id=ctx.run_span_id)

    client: GitHubClient | None = None
    plan: list[str] = []
    try:
        problem = _validate_input(question, repositories, settings)
        if problem:
            final = ModelFinalAnswer(status="error", answer=problem, limitations=["Input rejected before any model or GitHub call."])
            return _complete(ctx, question, repositories, plan, final, [], [])
        repositories = [validate_repository(r) for r in repositories]
        model = GeminiModel(settings, ctx, client=model_client, sleep=sleep)
        client = GitHubClient(settings, ctx, transport=transport, sleep=sleep)

        user_message = prompts.build_user_message(question.strip(), repositories, today)
        plan = create_plan(model, ctx, user_message)
        draft, outcomes, notes = run_tool_loop(model, client, ctx, prompts.build_loop_message(user_message, plan))
        final = finalize(model, ctx, user_message, plan, draft, outcomes, notes)
        final, guards = apply_guards(final, outcomes, notes)
        return _complete(ctx, question, repositories, plan, final, outcomes, guards)
    except (ModelError, BudgetExceeded, GitHubError) as exc:
        kind = getattr(exc, "kind", None) or getattr(exc, "budget", "error")
        return _fail(ctx, question, repositories, plan, kind, str(exc))
    except Exception as exc:
        return _fail(ctx, question, repositories, plan, "internal_error", f"{type(exc).__name__}: {exc}")
    except BaseException as exc:   # KeyboardInterrupt / Streamlit stop: log, then re-raise
        _fail(ctx, question, repositories, plan, "interrupted", type(exc).__name__)
        raise
    finally:
        if client is not None:
            client.close()


def _validate_input(question: str, repositories: list[str], settings: Settings) -> str | None:
    if not question or not question.strip():
        return "Please enter a question."
    if len(question) > settings.max_question_chars:
        return f"The question is longer than {settings.max_question_chars} characters."
    if len(repositories) > MAX_REPOSITORIES:
        return "RepoLens supports at most two repositories per question."
    for repo in repositories:
        try:
            validate_repository(repo)
        except ValueError:
            return f"'{repo}' is not a valid repository identifier; use the 'owner/repository' format."
    return None


def _complete(ctx: RunContext, question: str, repositories: list[str], plan: list[str],
              final: ModelFinalAnswer, outcomes: list[ToolOutcome], guards: list[str]) -> AgentResult:
    result = AgentResult(**final.model_dump(), run_id=ctx.run_id,
                         comparisons=compute_comparisons(final.facts), metrics=ctx.metrics())
    ctx.logger.log("run_completed", {
        "input": {"question": question, "repositories": repositories},
        "plan": plan, "status": result.status, "final": result.model_dump(mode="json"),
        "guards_applied": guards, "successful_tool_calls": sum(o.ok for o in outcomes),
        "metrics": result.metrics, "model": ctx.settings.gemini_model, "agent_version": agent_version(),
        "config": ctx.settings.loggable(),
    }, span_id=new_id("s_"), parent_span_id=ctx.run_span_id, duration_ms=result.metrics["duration_ms"])
    return result


def _fail(ctx: RunContext, question: str, repositories: list[str], plan: list[str],
          kind: str, message: str) -> AgentResult:
    result = AgentResult(status="error", answer=f"The run failed: {message}",
                         limitations=[f"{kind}: {message}"], run_id=ctx.run_id, metrics=ctx.metrics())
    ctx.logger.log("run_failed", {
        "input": {"question": question, "repositories": repositories}, "plan": plan,
        "status": "error", "error": {"kind": kind, "message": message},
        "final": result.model_dump(mode="json"), "metrics": result.metrics,
        "model": ctx.settings.gemini_model, "agent_version": agent_version(),
        "config": ctx.settings.loggable(),
    }, span_id=new_id("s_"), parent_span_id=ctx.run_span_id, duration_ms=result.metrics["duration_ms"])
    return result
