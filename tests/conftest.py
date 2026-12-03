"""Shared pytest fixtures. All tests are offline: GitHub is faked with
httpx.MockTransport and Gemini with a fake client returning real google-genai
response objects. No test makes a real network or paid API call."""

from __future__ import annotations

import sys
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))
sys.path.insert(0, str(Path(__file__).resolve().parent))

from config import Settings  # noqa: E402
from logger import RunContext, RunLogger, new_id  # noqa: E402


@pytest.fixture
def settings(tmp_path: Path) -> Settings:
    return Settings(
        gemini_api_key="AIzaSyTESTKEY000000000000000000000000000",
        gemini_model="test-model",
        github_token="ghp_TESTTOKEN0000000000000000000000000000",
        log_root=tmp_path / "logs",
        max_run_seconds=60,
    )


@pytest.fixture
def ctx(settings: Settings) -> RunContext:
    run_id = new_id("test_")
    logger = RunLogger(run_id, settings.log_dir, secrets=(settings.gemini_api_key, settings.github_token))
    return RunContext(run_id=run_id, settings=settings, logger=logger)
