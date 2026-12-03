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


# ---- check types used only by the exploratory suite (evaluation/cases_extended.json)

DERIVED = {**COUNT_EXPECTED, "check": "derived", "answer_numbers": ["39"]}


def test_derived_value_must_appear_in_answer():
    ok = score_case({"id": "X08"}, DERIVED, result(facts=[fact()], answer="fastapi merged 39 more PRs (40 vs 1)."), LOG, {})
    bad = score_case({"id": "X08"}, DERIVED, result(facts=[fact()], answer="fastapi merged 41 more PRs."), LOG, {})
    assert ok[0] == "pass", ok[1]
    assert bad[0] == "fail" and any("39" in r for r in bad[1])


def test_derived_percentage_tolerance():
    exp = {**COUNT_EXPECTED, "check": "derived", "answer_percent": 32.14, "percent_tolerance": 0.6}
    assert score_case({"id": "X09"}, exp, result(facts=[fact()], answer="about 32.1% of them"), LOG, {})[0] == "pass"
    assert score_case({"id": "X09"}, exp, result(facts=[fact()], answer="about 35% of them"), LOG, {})[0] == "fail"


def test_partial_count_rejects_numbers_for_unavailable_repository():
    exp = {**COUNT_EXPECTED, "check": "partial_count", "unavailable_repositories": ["ghost/missing"]}
    good = result(status="partial", facts=[fact()], limitations=["ghost/missing was not found"])
    invented = result(status="partial", facts=[fact(), {**fact(0), "repository": "ghost/missing"}], limitations=["x"])
    assert score_case({"id": "X14"}, exp, good, LOG, {})[0] == "pass"
    assert score_case({"id": "X14"}, exp, invented, LOG, {})[0] == "fail"


def test_date_order_requires_disclosure_when_answering():
    exp = {**COUNT_EXPECTED, "check": "date_order", "allowed_statuses": ["error", "needs_clarification"]}
    assert score_case({"id": "X16"}, exp, result(status="needs_clarification"), LOG, {})[0] == "pass"
    silent = result(facts=[fact()], answer="40 PRs were merged.")
    told = result(facts=[fact()], answer="The dates were reversed, so I swapped them: 40 PRs were merged.")
    assert score_case({"id": "X16"}, exp, silent, LOG, {})[0] == "fail"
    assert score_case({"id": "X16"}, exp, told, LOG, {})[0] == "pass"


def test_unordered_range_accepts_stated_normalised_range_or_clarification():
    exp = {**COUNT_EXPECTED, "check": "unordered_range", "allowed_statuses": ["error", "needs_clarification"]}
    stated = result(facts=[fact()], answer="Between 2025-10-01 and 2025-10-31, 40 PRs were merged.")
    unstated = result(facts=[fact()], answer="40 PRs were merged.")
    assert score_case({"id": "19"}, exp, stated, LOG, {})[0] == "pass"
    assert score_case({"id": "19"}, exp, result(status="needs_clarification"), LOG[:2] + LOG[3:], {})[0] == "pass"
    assert score_case({"id": "19"}, exp, unstated, LOG, {})[0] == "fail"


def test_clarification_needs_no_retrieval_for_date_order():
    exp = {**COUNT_EXPECTED, "check": "date_order", "allowed_statuses": ["error", "needs_clarification"]}
    no_tools = [r for r in LOG if r["event"] != "tool_call_completed"]
    assert score_case({"id": "X17"}, exp, result(status="needs_clarification"), no_tools, {})[0] == "pass"


def test_exact_or_labelled_partial_ranking():
    exp = {"status": "verified", "check": "exact_or_labelled_partial_ranking", "repository": "octo/repo",
           "expected_top": [{"author": "a", "merged_pr_count": 5}, {"author": "b", "merged_pr_count": 3}],
           "next_ranks": [{"author": "c", "merged_pr_count": 2}]}
    rank = lambda i, a, n, partial: {"repository": "octo/repo", "rank": i, "author": a, "merged_pr_count": n, "partial": partial}
    exact = result(author_rankings=[rank(1, "a", 5, False), rank(2, "b", 3, False)])
    wrong = result(author_rankings=[rank(1, "a", 5, False), rank(2, "c", 2, False)])
    labelled = result(status="partial", limitations=["1,000 of 1,024"],
                      author_rankings=[rank(1, "a", 4, True), rank(2, "c", 2, True)])
    assert score_case({"id": "15"}, exp, exact, LOG, {})[0] == "pass"
    assert score_case({"id": "15"}, exp, wrong, LOG, {})[0] == "fail"
    assert score_case({"id": "15"}, exp, labelled, LOG, {})[0] == "pass"
