from __future__ import annotations

import json
from dataclasses import replace

import httpx

from agent import new_run_id, run_agent
from fakes import (FakeGenaiClient, FakeGitHub, call_response, final_response, plan_response, pr_item,
                   search_response, simple_github, text_response)
from logger import REDACTED, RunLogger, read_run, redact
from model import extract_usage
from fakes import usage

ARGS = {"repository": "octo/repo", "start_date": "2025-10-01", "end_date": "2025-10-31", "mode": "count"}
FACT = {"repository": "octo/repo", "metric": "merged_pr_count", "value": 40,
        "start_date": "2025-10-01", "end_date": "2025-10-31"}


def scripted_run(settings, question="How many PRs merged in octo/repo in Oct 2025?", responses=None, fake=None):
    responses = responses or [
        plan_response(), call_response(("search_merged_prs", ARGS, "c1"), prompt=300, output=30),
        text_response("40", prompt=500, output=10), final_response(facts=[FACT]),
    ]
    fake = fake or simple_github([search_response([pr_item(1)], total=40)])
    result = run_agent(question, [], settings, model_client=FakeGenaiClient(responses),
                       transport=fake.transport(), sleep=lambda s: None)
    return result, settings.log_dir / f"{result.run_id}.jsonl"


def test_every_line_is_valid_json_with_required_fields(settings):
    _, path = scripted_run(settings)
    lines = path.read_text().splitlines()
    for line in lines:
        record = json.loads(line)
        assert set(record) == {"timestamp", "sequence", "run_id", "event", "span_id",
                               "parent_span_id", "duration_ms", "data"}


def test_run_ids_are_unique():
    assert len({new_run_id() for _ in range(500)}) == 500


def test_sequence_numbers_strictly_increase(settings):
    _, path = scripted_run(settings)
    records = read_run(path)
    assert [r["sequence"] for r in records] == list(range(1, len(records) + 1))
    assert [r["timestamp"] for r in records] == sorted(r["timestamp"] for r in records)


def test_http_events_nested_under_tool_span(settings):
    _, path = scripted_run(settings)
    records = read_run(path)
    tool_span = next(r["span_id"] for r in records if r["event"] == "tool_call_started")
    http = [r for r in records if r["event"].startswith("http_request")]
    assert http and all(r["parent_span_id"] == tool_span for r in http)


def test_tool_input_and_output_recorded(settings):
    _, path = scripted_run(settings)
    done = next(r for r in read_run(path) if r["event"] == "tool_call_completed")
    assert done["data"]["arguments"] == {**ARGS, "limit": 10, "all_requested": False, "order": "merged_asc"}
    assert done["data"]["result"]["result"]["api_total_count"] == 40
    assert done["duration_ms"] is not None


def test_token_usage_aggregated_across_all_model_calls(settings):
    result, path = scripted_run(settings)
    records = read_run(path)
    per_call = [r["data"]["usage"] for r in records if r["event"] == "llm_call_completed"]
    assert len(per_call) == 4
    assert result.metrics["input_tokens"] == sum(u["input_tokens"] for u in per_call) == 100 + 300 + 500 + 100
    assert result.metrics["output_tokens"] == 20 + 30 + 10 + 20
    assert result.metrics["total_tokens"] == sum(u["total_tokens"] for u in per_call)
    final = records[-1]
    assert final["event"] == "run_completed" and final["data"]["metrics"]["total_tokens"] == result.metrics["total_tokens"]


def test_usage_mapping_does_not_double_count_thinking():
    u = extract_usage(usage(prompt=100, output=20, thoughts=50))
    assert u["input_tokens"] == 100 and u["output_tokens"] == 70 and u["thoughts_tokens"] == 50
    assert u["total_tokens"] == 170


def test_cost_unknown_without_prices_and_computed_with_prices(settings):
    result, _ = scripted_run(settings)
    assert result.metrics["estimated_cost_usd"] is None
    priced = replace(settings, input_price_per_million=1.0, output_price_per_million=10.0)
    result, _ = scripted_run(priced)
    assert result.metrics["estimated_cost_usd"] == round(1000 / 1e6 * 1.0 + 80 / 1e6 * 10.0, 6)


def test_terminal_event_written_on_failure(settings):
    fake = FakeGitHub(lambda req: httpx.Response(500))
    from google.genai import errors
    result, path = scripted_run(settings, responses=[errors.APIError(400, {"error": {"message": "bad"}})], fake=fake)
    records = read_run(path)
    assert records[-1]["event"] == "run_failed"
    assert [r["event"] for r in records].count("run_failed") == 1
    assert "run_completed" not in [r["event"] for r in records]


def test_secrets_redacted_from_logs(settings):
    question = (f"My token is {settings.github_token} and key {settings.gemini_api_key}; "
                "also github_pat_ABCDEFGHIJKLMNOPQRSTUVWXYZ012345. How many PRs in octo/repo?")
    _, path = scripted_run(settings, question=question)
    raw = path.read_text()
    assert settings.github_token not in raw and settings.gemini_api_key not in raw
    assert "github_pat_ABCDEFGHIJ" not in raw and REDACTED in raw
    assert '"gemini_api_key": true' in raw            # config logs presence only


def test_redact_handles_nested_keys_and_patterns():
    data = {"headers": {"Authorization": "Bearer abcdefghijklmnop"}, "note": "ghp_" + "a" * 36,
            "total_token_count": 5}
    out = redact(data)
    assert out["headers"]["Authorization"] == REDACTED and out["note"] == REDACTED
    assert out["total_token_count"] == 5


def test_logger_refuses_to_overwrite_existing_run(tmp_path):
    RunLogger("r1", tmp_path).log("run_started")
    try:
        RunLogger("r1", tmp_path)
        raise AssertionError("expected FileExistsError")
    except FileExistsError:
        pass


def test_concurrent_writes_produce_whole_ordered_lines(tmp_path):
    import threading
    logger = RunLogger("concurrent", tmp_path)
    threads = [threading.Thread(target=lambda: [logger.log("x", {"pad": "y" * 500}) for _ in range(50)])
               for _ in range(8)]
    for t in threads:
        t.start()
    for t in threads:
        t.join()
    records = read_run(logger.path)
    assert sorted(r["sequence"] for r in records) == list(range(1, 401))
    assert [r["sequence"] for r in records] == list(range(1, 401))


def test_runs_are_filed_under_the_phase_of_the_running_code(monkeypatch):
    """Regression: a Streamlit process started while REPOLENS_PHASE=phase1 kept writing Phase 2
    runs into logs/phase1/ (7 runs, 2026-12-03). The phase now follows AGENT_VERSION."""
    import pytest
    from config import AGENT_VERSION, load_settings
    monkeypatch.setenv("REPOLENS_PHASE", AGENT_VERSION)
    assert load_settings().phase == AGENT_VERSION
    other = "phase1" if AGENT_VERSION == "phase2" else "phase2"
    with pytest.raises(ValueError, match="Runs are filed by the code that produced them"):
        load_settings(other)
