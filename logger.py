"""Structured JSONL event logging, secret redaction and per-run state.

Design notes
------------
* One file per run (`logs/<phase>/<run_id>.jsonl`). Runs never share a file,
  so two runs executing at the same time cannot interleave records.
* Each `RunLogger` owns a lock and writes each record with a single
  `write()` + `flush()`, so concurrent tool calls *within* a run (not used in
  Phase 1) would still produce whole, correctly sequenced lines.
* Every record passes through `redact()` before it is written.
* `RunContext` is the single mutable object shared by the harness, the model
  wrapper, the tools and the GitHub client. It carries budgets, counters and
  the current parent span so nested events (HTTP inside a tool call) can be
  linked into a tree.
"""

from __future__ import annotations

import json
import re
import threading
import time
import uuid
from dataclasses import dataclass, field
from datetime import datetime, timezone
from pathlib import Path
from typing import Any

from config import Settings

REDACTED = "[REDACTED]"

_SECRET_KEYS = {
    "authorization", "proxy-authorization", "api_key", "apikey", "x-goog-api-key",
    "token", "access_token", "github_token", "gemini_api_key", "password",
    "secret", "cookie", "set-cookie",
}
_SECRET_PATTERNS = [
    re.compile(r"\bgh[pousr]_[A-Za-z0-9]{20,}\b"),          # classic GitHub tokens
    re.compile(r"\bgithub_pat_[A-Za-z0-9_]{20,}\b"),         # fine-grained GitHub PATs
    re.compile(r"\bAIza[0-9A-Za-z_\-]{30,}\b"),              # Google API keys
    re.compile(r"(?i)\bbearer\s+[A-Za-z0-9._\-]{10,}"),      # bearer headers
]


def utc_now_iso() -> str:
    return datetime.now(timezone.utc).isoformat(timespec="milliseconds")


def new_id(prefix: str = "") -> str:
    return f"{prefix}{uuid.uuid4().hex[:12]}"


def redact(value: Any, secrets: tuple[str, ...] = ()) -> Any:
    """Recursively remove credentials from a JSON-like value.

    Keys that name a credential are replaced wholesale; string values are
    scrubbed of known token formats and of any literal configured secrets.
    """
    if isinstance(value, dict):
        return {
            k: (REDACTED if str(k).lower() in _SECRET_KEYS and isinstance(v, str) and v
                else redact(v, secrets))
            for k, v in value.items()
        }
    if isinstance(value, (list, tuple)):
        return [redact(v, secrets) for v in value]
    if isinstance(value, str):
        for secret in secrets:
            if secret and len(secret) >= 8:
                value = value.replace(secret, REDACTED)
        for pattern in _SECRET_PATTERNS:
            value = pattern.sub(REDACTED, value)
        return value
    return value


class RunLogger:
    """Append-only JSONL writer for a single run."""

    def __init__(self, run_id: str, log_dir: Path, secrets: tuple[str, ...] = ()):
        self.run_id = run_id
        log_dir.mkdir(parents=True, exist_ok=True)
        self.path = log_dir / f"{run_id}.jsonl"
        if self.path.exists():
            raise FileExistsError(f"log file already exists for run {run_id}")
        self._secrets = secrets
        self._sequence = 0
        self._lock = threading.Lock()

    def log(
        self,
        event: str,
        data: dict[str, Any] | None = None,
        *,
        span_id: str | None = None,
        parent_span_id: str | None = None,
        duration_ms: float | None = None,
    ) -> dict[str, Any]:
        with self._lock:
            self._sequence += 1
            record = {
                "timestamp": utc_now_iso(),
                "sequence": self._sequence,
                "run_id": self.run_id,
                "event": event,
                "span_id": span_id or new_id("s_"),
                "parent_span_id": parent_span_id,
                "duration_ms": None if duration_ms is None else round(duration_ms, 1),
                "data": redact(data or {}, self._secrets),
            }
            line = json.dumps(record, ensure_ascii=False, default=str)
            with self.path.open("a", encoding="utf-8") as handle:
                handle.write(line + "\n")
                handle.flush()
        return record


class BudgetExceeded(Exception):
    """Raised when a run-level execution budget is exhausted."""

    def __init__(self, budget: str, message: str):
        super().__init__(message)
        self.budget = budget


@dataclass
class RunContext:
    """Mutable state for one agent run: budgets, counters and span nesting."""

    run_id: str
    settings: Settings
    logger: RunLogger
    started_monotonic: float = field(default_factory=time.monotonic)
    run_span_id: str = field(default_factory=lambda: new_id("s_"))
    current_span_id: str | None = None   # parent for nested events

    model_calls: int = 0
    tool_calls: int = 0
    http_requests: int = 0
    retries: int = 0
    input_tokens: int = 0
    output_tokens: int = 0
    thoughts_tokens: int = 0
    total_tokens: int = 0
    cached_tokens: int = 0

    def __post_init__(self) -> None:
        if self.current_span_id is None:
            self.current_span_id = self.run_span_id

    def elapsed_seconds(self) -> float:
        return time.monotonic() - self.started_monotonic

    def remaining_seconds(self) -> float:
        return self.settings.max_run_seconds - self.elapsed_seconds()

    def check_deadline(self) -> None:
        if self.remaining_seconds() <= 0:
            raise BudgetExceeded("max_run_seconds", f"run exceeded {self.settings.max_run_seconds:.0f}s")

    def log(self, event: str, data: dict[str, Any] | None = None, **kwargs: Any) -> dict[str, Any]:
        kwargs.setdefault("parent_span_id", self.current_span_id)
        return self.logger.log(event, data, **kwargs)

    def add_usage(self, usage: dict[str, int]) -> None:
        """Aggregate provider-reported token usage (see model.extract_usage)."""
        self.input_tokens += usage.get("input_tokens", 0)
        self.output_tokens += usage.get("output_tokens", 0)
        self.thoughts_tokens += usage.get("thoughts_tokens", 0)
        self.total_tokens += usage.get("total_tokens", 0)
        self.cached_tokens += usage.get("cached_tokens", 0)

    def estimated_cost_usd(self) -> float | None:
        s = self.settings
        if s.input_price_per_million is None or s.output_price_per_million is None:
            return None
        return round(
            self.input_tokens / 1e6 * s.input_price_per_million
            + self.output_tokens / 1e6 * s.output_price_per_million,
            6,
        )

    def metrics(self) -> dict[str, Any]:
        return {
            "duration_ms": round(self.elapsed_seconds() * 1000, 1),
            "model_calls": self.model_calls,
            "tool_calls": self.tool_calls,
            "http_requests": self.http_requests,
            "retries": self.retries,
            "input_tokens": self.input_tokens,
            "output_tokens": self.output_tokens,
            "thoughts_tokens": self.thoughts_tokens,
            "total_tokens": self.total_tokens,
            "cached_tokens": self.cached_tokens,
            "estimated_cost_usd": self.estimated_cost_usd(),
        }


def read_run(path: Path) -> list[dict[str, Any]]:
    """Read a run's JSONL file (used by the UI and the evaluator)."""
    with path.open(encoding="utf-8") as handle:
        return [json.loads(line) for line in handle if line.strip()]
