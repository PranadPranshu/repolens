"""Tests for adaptive date-range splitting (retrieval.py), using a GitHub search simulator.

The simulator (tests/fakes.py::SearchSimulator) behaves like GitHub search for merged-PR
queries: it filters by merge date (inclusive), reports the true total, exposes at most
1,000 results per query and paginates 100 at a time. All PR data is synthetic.
"""

from __future__ import annotations

from collections import Counter
from dataclasses import replace
from datetime import date, timedelta

import httpx

import tools
from fakes import SearchSimulator, dated_pr
from github_client import GitHubClient
from logger import read_run
from retrieval import collect_merged_prs, split_range
from schemas import PRAuthorStatsInput, SearchMergedPRsInput

AUTHORS = ["ana", "ben", "cai", "dee", "eve", "fay", "gus"]


def prs_per_day(counts: dict[str, int], start_number: int = 1) -> list[dict]:
    """counts: {'2025-10-01': 40, ...} -> synthetic merged PRs (authors rotate deterministically)."""
    prs, n = [], start_number
    for day, how_many in counts.items():
        for k in range(how_many):
            login = AUTHORS[(n * 7 + k) % len(AUTHORS)] if n % 3 else "ana"
            prs.append(dated_pr(n, f"{day}T00:00:{k % 60:02d}Z", f"{day}T{(k % 24):02d}:00:00Z", login=login))
            n += 1
    return prs


def month(per_day: int, days: int = 31, first: date = date(2025, 10, 1)) -> dict[str, int]:
    return {(first + timedelta(days=i)).isoformat(): per_day for i in range(days)}


def client_for(settings, ctx, sim: SearchSimulator) -> GitHubClient:
    return GitHubClient(settings, ctx, transport=sim.github().transport(), sleep=lambda s: None)


def collect(settings, ctx, sim, start="2025-10-01", end="2025-10-31"):
    client = client_for(settings, ctx, sim)
    return collect_merged_prs(client, "octo/repo", date.fromisoformat(start), date.fromisoformat(end),
                              tools.merged_pr_query)


def events(ctx, name):
    return [r for r in read_run(ctx.logger.path) if r["event"] == name]


# ------------------------------------------------------------------ splitting rules

def test_split_range_is_inclusive_and_non_overlapping():
    (a, b), (c, d) = split_range(date(2025, 10, 1), date(2025, 10, 31))
    assert (a, b, c, d) == (date(2025, 10, 1), date(2025, 10, 16), date(2025, 10, 17), date(2025, 10, 31))
    (a, b), (c, d) = split_range(date(2025, 10, 1), date(2025, 10, 2))
    assert (b, c) == (date(2025, 10, 1), date(2025, 10, 2))


def test_below_the_cap_uses_ordinary_pagination(settings, ctx):
    sim = SearchSimulator(prs_per_day(month(10)))                 # 310 PRs
    out = collect(settings, ctx, sim)
    assert not out.adaptive and out.complete and len(out.items) == 310
    assert len(sim.queries) == 4                                  # pages 1-4, one query
    assert not events(ctx, "adaptive_retrieval_started")


def test_above_the_cap_splits_and_retrieves_everything(settings, ctx):
    sim = SearchSimulator(prs_per_day(month(45)))                 # 1,395 PRs, like vscode Jan 2026
    out = collect(settings, ctx, sim)
    assert out.adaptive and out.complete
    assert len(out.items) == 1395 == out.api_total_count
    leaves = [p for p in out.partitions if p.decision == "fetched"]
    assert [(p.start.isoformat(), p.end.isoformat()) for p in leaves] == [("2025-10-01", "2025-10-16"),
                                                                          ("2025-10-17", "2025-10-31")]
    assert sum(p.api_total_count for p in leaves) == 1395


def test_recursive_partitioning_for_uneven_distributions(settings, ctx):
    # 1,800 PRs in the first 4 days, a trickle afterwards: the left half must split again.
    counts = {**month(2), "2025-10-01": 450, "2025-10-02": 450, "2025-10-03": 450, "2025-10-04": 450}
    sim = SearchSimulator(prs_per_day(counts))
    out = collect(settings, ctx, sim)
    assert out.complete and len(out.items) == sum(counts.values())
    assert max(p.depth for p in out.partitions) >= 3
    assert all((p.api_total_count or 0) <= 1000 for p in out.partitions if p.decision == "fetched")


def test_date_boundaries_count_each_day_once(settings, ctx):
    # PRs merged on the split boundary days (16th and 17th) and on the inclusive end date.
    counts = {**month(30), "2025-10-16": 200, "2025-10-17": 200, "2025-10-31": 100}
    sim = SearchSimulator(prs_per_day(counts))
    out = collect(settings, ctx, sim)
    numbers = [i["number"] for i in out.items]
    assert len(numbers) == len(set(numbers)) == sum(counts.values())
    assert out.duplicates_removed == 0


def test_empty_partitions(settings, ctx):
    counts = {"2025-10-02": 600, "2025-10-03": 600}             # nothing in the right half
    sim = SearchSimulator(prs_per_day(counts))
    out = collect(settings, ctx, sim)
    assert out.complete and len(out.items) == 1200
    right = next(p for p in out.partitions if p.start == date(2025, 10, 17))
    assert right.api_total_count == 0 and right.complete


def test_duplicates_returned_across_partitions_are_removed(settings, ctx):
    prs = prs_per_day(month(40))
    duplicate = prs[0]                                            # merged 2025-10-01 (left half)

    def inject(q, page):                                          # GitHub data shifting mid-retrieval
        if "merged:2025-10-17..2025-10-31" in q and page == 1:
            body = SearchSimulator(prs).handler(httpx.Request("GET", "https://api.github.com/search/issues",
                                                              params={"q": q, "per_page": 100, "page": 1}))
            data = body.json()
            data["items"].append(duplicate)
            return httpx.Response(200, json=data, headers=dict(body.headers))
        return None
    sim = SearchSimulator(prs, fail=inject)
    out = collect(settings, ctx, sim)
    assert out.duplicates_removed == 1
    assert len(out.items) == 1240 == len({i["id"] for i in out.items})


def test_unsplittable_single_day_is_reported_partial(settings, ctx):
    sim = SearchSimulator(prs_per_day({"2025-10-05": 1200}))
    out = collect(settings, ctx, sim, "2025-10-05", "2025-10-05")
    assert not out.complete and len(out.items) == 1000
    assert any("single day cannot be split" in p for p in out.problems)


def test_max_split_depth_is_respected(settings, ctx):
    sim = SearchSimulator(prs_per_day(month(45)))
    out = collect(replace(settings, max_split_depth=0), ctx, sim)
    assert not out.complete and len(out.items) == 1000
    assert any("maximum split depth 0" in p for p in out.problems)


def test_api_error_in_a_partition_keeps_earlier_data_and_reports_partial(settings, ctx):
    def fail(q, page):
        if "merged:2025-10-17..2025-10-31" in q:
            return httpx.Response(500, json={"message": "server error"})
        return None
    sim = SearchSimulator(prs_per_day(month(45)), fail=fail)
    out = collect(settings, ctx, sim)
    assert not out.complete
    assert len(out.items) == 16 * 45                              # left half retrieved
    assert any("Retrieval stopped early" in p and "http_error" in p for p in out.problems)
    assert events(ctx, "partition_failed")


def test_http_budget_exhaustion_returns_partial_result(settings, ctx):
    sim = SearchSimulator(prs_per_day(month(45)))
    out = collect(replace(settings, max_http_requests=6), ctx, sim)
    assert not out.complete and 0 < len(out.items) < 1395
    assert any("budget_exhausted" in p for p in out.problems)


def test_github_incomplete_results_flag_marks_partial(settings, ctx):
    sim = SearchSimulator(prs_per_day(month(45)), incomplete_for=lambda q: "2025-10-17" in q)
    out = collect(settings, ctx, sim)
    assert out.incomplete_results and not out.complete


def test_observability_events(settings, ctx):
    sim = SearchSimulator(prs_per_day(month(45)))
    collect(settings, ctx, sim)
    started = events(ctx, "adaptive_retrieval_started")[0]["data"]
    assert started["api_total_count"] == 1395 and "1000-result" in started["reason"]
    inspected = events(ctx, "partition_inspected")
    assert {e["data"]["decision"] for e in inspected} == {"split", "fetched"}
    done = events(ctx, "adaptive_retrieval_completed")[0]["data"]
    assert done["retrieved_unique"] == 1395 and done["complete"] is True
    # 1 inspection page for the whole month (then split) + 8 pages (720 PRs) + 7 pages (675 PRs)
    assert done["leaf_partitions"] == 2 and done["http_requests_used"] == done["pages_fetched"] == 16
    assert "duration_ms" in done and done["sum_of_partition_totals"] == 1395


# ------------------------------------------------------------------ tools on top of it

def test_author_ranking_over_split_population_matches_exact_count(settings, ctx):
    prs = prs_per_day(month(45))
    truth = Counter(p["user"]["login"] for p in prs)
    sim = SearchSimulator(prs)
    out = tools.get_pr_author_stats(PRAuthorStatsInput(
        repository="octo/repo", start_date="2025-10-01", end_date="2025-10-31", top_k=7), client_for(settings, ctx, sim))
    assert out.complete and not out.ranking_is_partial and out.total_prs_considered == 1395
    assert {a.author: a.merged_pr_count for a in out.authors} == dict(truth)
    assert "adaptive date splitting (2 date partitions)" == out.retrieval_method


def test_phase1_style_single_search_would_have_been_partial(settings, ctx):
    """Documents the motivating behaviour: without splitting only 1,000 of 1,395 are reachable."""
    sim = SearchSimulator(prs_per_day(month(45)))
    out = collect(replace(settings, max_split_depth=0), ctx, sim)
    assert len(out.items) == 1000 and out.api_total_count == 1395


def test_count_mode_does_not_enumerate(settings, ctx):
    sim = SearchSimulator(prs_per_day(month(45)))
    out = tools.search_merged_prs(SearchMergedPRsInput(
        repository="octo/repo", start_date="2025-10-01", end_date="2025-10-31", mode="count"),
        client_for(settings, ctx, sim))
    assert out.api_total_count == 1395
    assert len(sim.queries) == 1 and sim.queries[0][2] == 1      # one search, per_page=1
    assert not events(ctx, "adaptive_retrieval_started")


def test_list_mode_selects_latest_merged_across_partitions(settings, ctx):
    prs = prs_per_day(month(45))
    sim = SearchSimulator(prs)
    out = tools.search_merged_prs(SearchMergedPRsInput(
        repository="octo/repo", start_date="2025-10-01", end_date="2025-10-31", mode="list", limit=3,
        order="merged_desc"), client_for(settings, ctx, sim))
    expected = sorted(prs, key=lambda p: (p["pull_request"]["merged_at"], p["number"]), reverse=True)[:3]
    assert [r.number for r in out.records] == [p["number"] for p in expected]
    assert out.complete and out.more_records_exist
