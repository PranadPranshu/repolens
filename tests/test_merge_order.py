"""Regression tests for the Phase 2 bug: "first/last merged" PR lists.

Live evidence (Phase 1, unchanged agent): X12 asked for the first three PRs
merged into pydantic/pydantic in October 2025; the tool returned the three
earliest-*created* PRs (#12001, #12147, #12179) and the answer presented them
as merge-ordered. Verified answer: #12301, #12298, #12302.

The fixture below reproduces the same shape with synthetic PRs: PRs created
long before the window are merged late in it, so creation order != merge order.
"""

from __future__ import annotations

import tools
from fakes import SearchSimulator, dated_pr
from github_client import GitHubClient
from schemas import SearchMergedPRsInput

# number, created, merged   (all merged in October 2025)
PRS = [
    dated_pr(1, "2025-08-01T09:00:00Z", "2025-10-07T14:26:05Z"),   # oldest created, merged a week in
    dated_pr(2, "2025-09-10T09:00:00Z", "2025-10-07T14:07:30Z"),
    dated_pr(3, "2025-09-20T09:00:00Z", "2025-10-01T19:46:30Z"),
    dated_pr(4, "2025-09-30T09:00:00Z", "2025-10-01T12:07:47Z"),   # merged first
    dated_pr(5, "2025-09-30T10:00:00Z", "2025-10-01T12:21:48Z"),   # merged second
    dated_pr(6, "2025-09-30T11:00:00Z", "2025-10-01T12:53:41Z"),   # merged third
    dated_pr(7, "2025-10-20T09:00:00Z", "2025-10-31T18:34:30Z"),   # merged last
    dated_pr(8, "2025-10-21T09:00:00Z", "2025-10-30T19:50:38Z"),
    dated_pr(9, "2025-10-02T09:00:00Z", "2025-10-30T19:35:04Z"),
]


def run(settings, ctx, **kwargs):
    sim = SearchSimulator(PRS)
    client = GitHubClient(settings, ctx, transport=sim.github().transport(), sleep=lambda s: None)
    args = SearchMergedPRsInput(repository="octo/repo", start_date="2025-10-01", end_date="2025-10-31",
                                mode="list", **kwargs)
    return tools.search_merged_prs(args, client)


def test_list_returns_the_earliest_merged_prs_not_the_earliest_created(settings, ctx):
    out = run(settings, ctx, limit=3)
    assert [r.number for r in out.records] == [4, 5, 6], (
        "the first three MERGED PRs are 4, 5, 6; the first three CREATED are 1, 2, 3")
    assert "merge" in (out.ordering or "").lower()


def test_list_can_return_the_most_recently_merged_prs(settings, ctx):
    out = run(settings, ctx, limit=3, order="merged_desc")
    assert [r.number for r in out.records] == [7, 8, 9]
