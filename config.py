"""Environment configuration and execution limits.

Every tunable limit lives here so that a run's full configuration can be
logged in one place (see `Settings.loggable()`), and so tests can build a
`Settings` object directly without touching the environment.
"""

from __future__ import annotations

import os
import subprocess
from dataclasses import asdict, dataclass
from pathlib import Path

from dotenv import load_dotenv

PROJECT_ROOT = Path(__file__).resolve().parent
AGENT_VERSION = "phase2"
DEFAULT_MODEL = "gemini-3.1-flash-lite"


@dataclass(frozen=True)
class Settings:
    gemini_api_key: str | None = None
    gemini_model: str = DEFAULT_MODEL
    github_token: str | None = None

    max_agent_steps: int = 8          # tool-loop model iterations
    max_tool_calls: int = 12
    max_http_requests: int = 30
    max_pages_per_search: int = 10    # 10 x 100 = GitHub's 1,000-result search cap
    max_split_depth: int = 8          # adaptive retrieval: halvings of a merge-date range (31 days -> 1 day needs 5)
    max_run_seconds: float = 120.0

    request_timeout_seconds: float = 15.0
    max_retries: int = 2              # retries after the first attempt

    input_price_per_million: float | None = None
    output_price_per_million: float | None = None

    max_output_tokens: int = 8192     # per model call (includes thinking tokens)
    max_tool_result_chars: int = 20_000
    max_question_chars: int = 2_000

    phase: str = "phase1"
    log_root: Path = PROJECT_ROOT / "logs"

    @property
    def log_dir(self) -> Path:
        return self.log_root / self.phase

    def loggable(self) -> dict:
        """Configuration safe to write to logs (credentials replaced by flags)."""
        data = asdict(self)
        data["gemini_api_key"] = bool(self.gemini_api_key)
        data["github_token"] = bool(self.github_token)
        data["log_root"] = str(self.log_root)
        return data


def _int(name: str, default: int) -> int:
    value = os.getenv(name, "").strip()
    return int(value) if value else default


def _float(name: str, default: float | None) -> float | None:
    value = os.getenv(name, "").strip()
    return float(value) if value else default


def _str(name: str, default: str | None) -> str | None:
    value = os.getenv(name, "").strip()
    return value or default


def load_settings(phase: str | None = None) -> Settings:
    """Load settings from the environment (and a local .env file, if present).

    The log/results phase is the phase of the code that is running (AGENT_VERSION).
    Earlier, the phase came only from REPOLENS_PHASE. A long-running Streamlit process
    kept the value it read at start-up, because load_dotenv does not override variables
    already set, so Phase 2 code wrote runs into logs/phase1/. Now:
      * .env is re-read with override=True, so edits apply without a restart;
      * asking for a phase that differs from the running code is refused. To produce
        Phase 1 runs, check out the `phase1-baseline` tag instead.
    """
    load_dotenv(PROJECT_ROOT / ".env", override=True)
    chosen_phase = phase or _str("REPOLENS_PHASE", AGENT_VERSION)
    if chosen_phase not in ("phase1", "phase2"):
        raise ValueError("REPOLENS_PHASE must be 'phase1' or 'phase2'")
    if chosen_phase != AGENT_VERSION:
        raise ValueError(f"This code is {AGENT_VERSION}, but phase '{chosen_phase}' was requested. Runs are "
                         f"filed by the code that produced them: use phase '{AGENT_VERSION}', or check out "
                         f"the '{chosen_phase}-baseline' tag to run the {chosen_phase} code.")
    return Settings(
        gemini_api_key=_str("GEMINI_API_KEY", None),
        gemini_model=_str("GEMINI_MODEL", DEFAULT_MODEL),
        github_token=_str("GITHUB_TOKEN", None),
        max_agent_steps=_int("MAX_AGENT_STEPS", 8),
        max_tool_calls=_int("MAX_TOOL_CALLS", 12),
        max_http_requests=_int("MAX_HTTP_REQUESTS", 30),
        max_pages_per_search=min(_int("MAX_PAGES_PER_SEARCH", 10), 10),
        max_split_depth=_int("MAX_SPLIT_DEPTH", 8),
        max_run_seconds=float(_int("MAX_RUN_SECONDS", 120)),
        request_timeout_seconds=float(_int("REQUEST_TIMEOUT_SECONDS", 15)),
        max_retries=_int("MAX_RETRIES", 2),
        input_price_per_million=_float("INPUT_PRICE_PER_MILLION", None),
        output_price_per_million=_float("OUTPUT_PRICE_PER_MILLION", None),
        phase=chosen_phase,
    )


def agent_version() -> str:
    """Agent version plus the Git commit (with a dirty marker) when available."""
    try:
        commit = subprocess.run(
            ["git", "rev-parse", "--short", "HEAD"], cwd=PROJECT_ROOT,
            capture_output=True, text=True, timeout=5,
        ).stdout.strip()
        dirty = subprocess.run(
            ["git", "status", "--porcelain", "--untracked-files=no"], cwd=PROJECT_ROOT,
            capture_output=True, text=True, timeout=5,
        ).stdout.strip()
    except (OSError, subprocess.SubprocessError):
        return f"{AGENT_VERSION}+unknown"
    if not commit:
        return f"{AGENT_VERSION}+uncommitted"
    return f"{AGENT_VERSION}+{commit}{'-dirty' if dirty else ''}"
