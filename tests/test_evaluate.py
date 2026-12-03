"""Scoring-rule tests for evaluate.py using hand-written (synthetic) results."""

from __future__ import annotations

import json

from evaluate import score_case, summarise

URL = "https://github.com/search?q=repo%3Aocto%2Frepo&type=pullrequests"
LOG = [
    {"event": "run_started", "data": {}},
    {"event": "plan_created", "data": {}},
    {"event": "tool_call_completed", "data": {"result": {"result": {"search_url": URL, "records": [
        {"number": 5, "url": "https://github.com/octo/repo/pull/5"}]}}}},
    {"event": "run_completed", "data": {}},
]
COUNT_EXPECTED = {"status": "verified", "check": "count", "verified_at": "t", "facts": [
    {"repository": "octo/repo", "metric": "merged_pr_count", "value": 40,
     "start_date": "2025-10-01", "end_date": "2025-10-31", "state": None, "label": None}]}


def result(**kw):
    base = {"run_id": "r1", "status": "success", "answer": "", "facts": [], "listed_items": [],
            "author_rankings": [], "references": [], "limitations": [], "comparisons": []}
    base.update(kw)
    return base


def fact(value=40, **kw):
    return {"repository": "Octo/Repo", "metric": "merged_pr_count", "value": value,
            "start_date": "2025-10-01", "end_date": "2025-10-31", **kw}


def test_correct_count_passes():
    verdict, reasons = score_case({"id": "02"}, COUNT_EXPECTED, result(facts=[fact()], references=[{"title": "s", "url": URL}]), LOG, {})
    assert verdict == "pass", reasons


def test_wrong_count_fails():
    verdict, reasons = score_case({"id": "02"}, COUNT_EXPECTED, result(facts=[fact(41)]), LOG, {})
    assert verdict == "fail" and "expected 40, got 41" in reasons[0]


def test_fact_with_wrong_date_range_not_matched():
    verdict, reasons = score_case({"id": "02"}, COUNT_EXPECTED, result(facts=[fact(start_date="2025-09-01")]), LOG, {})
    assert verdict == "fail" and "missing fact" in reasons[0]


def test_reference_not_in_evidence_fails():
    verdict, reasons = score_case({"id": "02"}, COUNT_EXPECTED,
                                  result(facts=[fact()], references=[{"title": "x", "url": "https://github.com/invented"}]), LOG, {})
    assert verdict == "fail" and "not found in retrieved evidence" in reasons[0]


def test_unverified_ground_truth_is_never_a_pass():
    verdict, _ = score_case({"id": "02"}, {**COUNT_EXPECTED, "status": "unverified"}, result(facts=[fact()]), LOG, {})
    assert verdict == "unverified"


def test_error_case_rejects_factual_claims():
    expected = {"status": "verified", "check": "error", "allowed_statuses": ["error"]}
    assert score_case({"id": "18"}, expected, result(status="error"), LOG, {})[0] == "pass"
    assert score_case({"id": "18"}, expected, result(status="error", facts=[fact()]), LOG, {})[0] == "fail"
    assert score_case({"id": "18"}, expected, result(status="success"), LOG, {})[0] == "fail"


def test_partial_ranking_presented_as_complete_fails():
    expected = {"status": "verified", "check": "partial_ranking", "repository": "octo/repo",
                "expected_top": [{"author": "a", "merged_pr_count": 50}], "next_ranks": []}
    rank = {"repository": "octo/repo", "start_date": "x", "end_date": "y", "rank": 1, "author": "a",
            "merged_pr_count": 40, "partial": False}
    verdict, reasons = score_case({"id": "15"}, expected, result(author_rankings=[rank]), LOG, {})
    assert verdict == "fail"
    ok = score_case({"id": "15"}, expected, result(status="partial", author_rankings=[{**rank, "partial": True}],
                                                   limitations=["partial"]), LOG, {})
    assert ok[0] == "pass", ok[1]


def test_summary_requires_manual_review():
    expected = {"status": "verified", "check": "summary", "repository": "octo/repo", "kind": "pull_request",
                "expected_n": 1, "valid_numbers": [5]}
    item = {"repository": "octo/repo", "kind": "pull_request", "number": 5, "title": "t",
            "url": "https://github.com/octo/repo/pull/5"}
    assert score_case({"id": "05"}, expected, result(listed_items=[item]), LOG, {})[0] == "unverified"
    review = {"05": {"run_id": "r1", "verdict": "pass"}}
    assert score_case({"id": "05"}, expected, result(listed_items=[item]), LOG, review)[0] == "pass"


def test_summary_counts_unverified_separately():
    rows = [{"verdict": v, "category": "c", "latency_ms": 1000, "total_tokens": 10, "tool_calls": 1,
             "http_requests": 2, "retries": 0, "estimated_cost_usd": None} for v in ("pass", "fail", "unverified")]
    s = summarise(rows)
    assert s["task_success_rate"] == round(1 / 3, 3) and s["verified_success_rate"] == 0.5
    assert s["total_estimated_cost_usd"] is None
    json.dumps(s)
