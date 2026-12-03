"""Regression tests for the Phase 1 list-mode completeness bug (baseline cases 04, 05, 10).

Live evidence: run_20261203T032204_594397 #13 (case 04): the user asked for five PRs, the
tool returned five correct PRs with complete=false / "Limited list: 5 of 40", and the run
ended 'partial'. The flags compared the list with the whole population (40), not with the
number requested (5).
"""

from __future__ import annotations

import tools
from fakes import issue_item, pr_item, search_response, simple_github
from github_client import GitHubClient
from schemas import SearchIssuesInput, SearchMergedPRsInput


def client_for(settings, ctx, fake):
    return GitHubClient(settings, ctx, transport=fake.transport(), sleep=lambda s: None)


def test_list_of_five_out_of_forty_prs_is_complete(settings, ctx):
    items = [pr_item(i, merged_at=f"2025-10-{i:02d}T10:00:00Z") for i in range(1, 41)]
    out = tools.search_merged_prs(SearchMergedPRsInput(
        repository="octo/repo", start_date="2025-10-01", end_date="2025-10-31", mode="list", limit=5),
        client_for(settings, ctx, simple_github([search_response(items, total=40)])))
    assert len(out.records) == 5
    assert out.complete is True, "five of five requested records were returned"
    assert not any(w.startswith("Limited list") for w in out.warnings)


def test_five_oldest_issues_out_of_63_is_complete(settings, ctx):
    page = search_response([issue_item(i) for i in (275, 302, 304, 717, 815)], total=63)
    out = tools.search_issues(SearchIssuesInput(repository="octo/repo", state="open", mode="list", limit=5,
                                                sort="created", direction="asc"),
                              client_for(settings, ctx, simple_github([page])))
    assert out.complete is True
    assert not any(w.startswith("Limited list") for w in out.warnings)


def test_shortfall_is_still_reported_as_incomplete(settings, ctx):
    # Asked for 5, GitHub flagged the search as timed out: not complete.
    page = search_response([issue_item(i) for i in range(1, 6)], total=63, incomplete=True)
    out = tools.search_issues(SearchIssuesInput(repository="octo/repo", state="open", mode="list", limit=5),
                              client_for(settings, ctx, simple_github([page])))
    assert out.complete is False
    assert any(w.startswith("Limited list") for w in out.warnings)


def test_list_all_with_more_records_than_returned_is_incomplete(settings, ctx):
    """Regression (Phase 2 evaluation, case 16, run_20261203T081642_4e9ca2): asked to list ALL 128
    PRs, the agent requested 10 and the run ended 'success' because a list of the requested
    size was reported complete. With all_requested=true the tool reports the shortfall itself."""
    from fakes import SearchSimulator, dated_pr
    sim = SearchSimulator([dated_pr(i, "2025-09-01T00:00:00Z", f"2025-10-0{1 + i % 3}T10:00:00Z") for i in range(1, 129)])
    client = GitHubClient(settings, ctx, transport=sim.github().transport(), sleep=lambda s: None)
    out = tools.search_merged_prs(SearchMergedPRsInput(
        repository="octo/repo", start_date="2025-10-01", end_date="2025-10-03", mode="list", limit=50,
        all_requested=True), client)
    assert len(out.records) == 50 and out.complete is False and out.more_records_exist
    assert any("asked for all 128" in w for w in out.warnings)
