from __future__ import annotations

from datetime import date

import pytest
from pydantic import ValidationError

import tools
from fakes import issue_item, pr_item, search_response, simple_github
from github_client import GitHubClient
from schemas import PRAuthorStatsInput, SearchIssuesInput, SearchMergedPRsInput


def client_for(settings, ctx, fake):
    return GitHubClient(settings, ctx, transport=fake.transport(), sleep=lambda s: None)


def search_params(fake):
    return [dict(r.url.params) for r in fake.requests if r.url.path == "/search/issues"]


def test_merged_pr_query_uses_merge_date_and_is_merged():
    q = tools.merged_pr_query("fastapi/fastapi", date(2025, 10, 1), date(2025, 10, 31))
    assert q == "repo:fastapi/fastapi is:pr is:merged merged:2025-10-01..2025-10-31"
    assert "closed:" not in q and "created:" not in q


def test_count_mode_fetches_a_single_record(settings, ctx):
    fake = simple_github([search_response([pr_item(1)], total=40)])
    out = tools.search_merged_prs(SearchMergedPRsInput(
        repository="octo/repo", start_date="2025-10-01", end_date="2025-10-31", mode="count"),
        client_for(settings, ctx, fake))
    assert out.api_total_count == 40 and out.records == [] and out.total_count_reliable
    assert search_params(fake)[0]["per_page"] == "1"
    assert search_params(fake)[0]["q"] == "repo:octo/repo is:pr is:merged merged:2025-10-01..2025-10-31"
    assert ctx.http_requests == 2      # visibility check + one search page


def test_count_mode_is_not_marked_truncated_or_incomplete(settings, ctx):
    """Regression: the first live smoke run (flask, Oct 2025, total=1) was reported as 'partial'
    because count mode returned truncated=True / complete=False for an exact count."""
    fake = simple_github([search_response([pr_item(1)], total=1), search_response([issue_item(1)], total=63)])
    client = client_for(settings, ctx, fake)
    prs = tools.search_merged_prs(SearchMergedPRsInput(
        repository="octo/repo", start_date="2025-10-01", end_date="2025-10-31", mode="count"), client)
    issues = tools.search_issues(SearchIssuesInput(repository="octo/repo", state="open", mode="count"), client)
    for out in (prs, issues):
        assert out.more_records_exist is False and out.complete is None and out.total_count_reliable
        assert not any("Limited list" in w for w in out.warnings)


def test_list_mode_retrieves_population_and_returns_limit(settings, ctx):
    # Phase 2: list mode downloads every matching PR (one 100-record page here) and selects
    # by merge time in Python; previously it fetched only `limit` records (see test_merge_order.py).
    items = [pr_item(i, merged_at=f"2025-10-{i:02d}T10:00:00Z") for i in range(1, 6)]
    fake = simple_github([search_response(items, total=5)])
    out = tools.search_merged_prs(SearchMergedPRsInput(
        repository="octo/repo", start_date="2025-10-01", end_date="2025-10-31", mode="list", limit=3),
        client_for(settings, ctx, fake))
    assert [r.number for r in out.records] == [1, 2, 3]
    assert out.retrieved_count == 5 and out.more_records_exist and out.complete
    params = search_params(fake)[0]
    assert params["sort"] == "created" and params["order"] == "asc" and params["per_page"] == "100"


def test_list_mode_marks_selection_partial_when_population_not_fully_retrieved(settings, ctx):
    # 1,500 PRs merged on ONE day: the range cannot be split, so only 1,000 are reachable.
    from fakes import SearchSimulator, dated_pr
    sim = SearchSimulator([dated_pr(i, "2025-10-01T00:00:00Z", "2025-10-05T10:00:00Z") for i in range(1, 1501)])
    client = GitHubClient(settings, ctx, transport=sim.github().transport(), sleep=lambda s: None)
    out = tools.search_merged_prs(SearchMergedPRsInput(
        repository="octo/repo", start_date="2025-10-05", end_date="2025-10-05", mode="list", limit=3), client)
    assert out.complete is False
    assert any("may not be the true earliest merged first selection" in w for w in out.warnings)


def test_canonical_repository_name_used_in_query(settings, ctx):
    from fakes import repo_json
    fake = simple_github([search_response([], total=0)], repo=repo_json("fastapi/fastapi"))
    out = tools.search_merged_prs(SearchMergedPRsInput(
        repository="tiangolo/fastapi", start_date="2025-10-01", end_date="2025-10-31", mode="count"),
        client_for(settings, ctx, fake))
    assert out.repository == "fastapi/fastapi"
    assert search_params(fake)[0]["q"].startswith("repo:fastapi/fastapi ")


def test_zero_results_are_reported_as_successful_empty_search(settings, ctx):
    fake = simple_github([search_response([], total=0)])
    out = tools.search_merged_prs(SearchMergedPRsInput(
        repository="octo/repo", start_date="2000-01-01", end_date="2000-01-31", mode="count"),
        client_for(settings, ctx, fake))
    assert out.api_total_count == 0 and out.complete is None and not out.more_records_exist
    assert any("found no matching records" in w for w in out.warnings)


@pytest.mark.parametrize("model,kwargs", [
    (SearchMergedPRsInput, {"start_date": "2025-11-30", "end_date": "2025-11-01", "mode": "count"}),
    (PRAuthorStatsInput, {"start_date": "2025-11-30", "end_date": "2025-11-01"}),
    (SearchIssuesInput, {"state": "open", "mode": "count", "created_start": "2025-11-30", "created_end": "2025-11-01"}),
    (SearchMergedPRsInput, {"start_date": "2025-02-30", "end_date": "2025-03-01", "mode": "count"}),
])
def test_invalid_date_ranges_rejected(model, kwargs):
    with pytest.raises(ValidationError):
        model(repository="octo/repo", **kwargs)


@pytest.mark.parametrize("repo", ["octo", "octo/repo/extra", "https://evil.com/x/y", "octo/..", "-bad/repo", ""])
def test_invalid_repository_identifiers_rejected(repo):
    with pytest.raises(ValidationError):
        SearchMergedPRsInput(repository=repo, start_date="2025-10-01", end_date="2025-10-31", mode="count")


def test_unexpected_fields_rejected():
    with pytest.raises(ValidationError):
        SearchIssuesInput(repository="octo/repo", state="open", mode="count", query="is:pr")


@pytest.mark.parametrize("label", ['bug" repo:other/private', "a\nb", "x\\y"])
def test_label_injection_rejected(label):
    with pytest.raises(ValidationError):
        SearchIssuesInput(repository="octo/repo", state="open", mode="count", label=label)


def test_issue_query_excludes_prs_and_quotes_label():
    args = SearchIssuesInput(repository="octo/repo", state="open", label="bug V2", mode="count",
                             created_start="2025-10-01", created_end="2025-10-31")
    assert tools.issue_query(args, "octo/repo") == \
        'repo:octo/repo is:issue is:open label:"bug V2" created:2025-10-01..2025-10-31'
    only_start = SearchIssuesInput(repository="octo/repo", state="closed", mode="count", created_start="2025-10-01")
    assert tools.issue_query(only_start, "octo/repo").endswith("created:>=2025-10-01")


def test_issue_list_drops_pull_requests_and_bodies(settings, ctx):
    fake = simple_github([search_response([issue_item(1), issue_item(2, is_pr=True), issue_item(3)], total=3)])
    out = tools.search_issues(SearchIssuesInput(repository="octo/repo", state="open", mode="list", limit=3,
                                                sort="created", direction="asc"),
                              client_for(settings, ctx, fake))
    assert [r.number for r in out.records] == [1, 3]
    assert "SECRET BODY TEXT" not in out.model_dump_json()
    assert search_params(fake)[0]["sort"] == "created" and search_params(fake)[0]["order"] == "asc"


def test_author_ranking_is_deterministic_with_tie_breaker():
    items = [pr_item(1, "zed"), pr_item(2, "Bob"), pr_item(3, "alice"), pr_item(4, "zed"),
             pr_item(5, "alice"), pr_item(6, "bob-bot", user_type="Bot"), pr_item(7, "Bob")]
    ranking = tools.rank_authors(items, top_k=4)
    assert [(a.author, a.merged_pr_count) for a in ranking] == [("alice", 2), ("Bob", 2), ("zed", 2), ("bob-bot", 1)]
    assert [a.rank for a in ranking] == [1, 2, 3, 4]
    assert ranking[3].is_bot
    assert tools.rank_authors(list(reversed(items)), top_k=4) == ranking    # input order irrelevant


def test_author_stats_complete_population(settings, ctx):
    items = [pr_item(i, "alice" if i % 2 else "bob") for i in range(1, 6)]
    fake = simple_github([search_response(items, total=5)])
    out = tools.get_pr_author_stats(PRAuthorStatsInput(
        repository="octo/repo", start_date="2025-10-01", end_date="2025-10-31", top_k=2),
        client_for(settings, ctx, fake))
    assert out.complete and not out.ranking_is_partial
    assert [(a.author, a.merged_pr_count) for a in out.authors] == [("alice", 3), ("bob", 2)]
    assert out.authors[0].evidence_pr_urls == ["https://github.com/octo/repo/pull/1",
                                               "https://github.com/octo/repo/pull/3",
                                               "https://github.com/octo/repo/pull/5"]


def test_author_stats_marks_partial_ranking_when_population_exceeds_cap(settings, ctx):
    # 1,024 PRs on a single day: adaptive splitting cannot help, so the ranking stays PARTIAL.
    from fakes import SearchSimulator, dated_pr
    sim = SearchSimulator([dated_pr(i, "2025-10-01T00:00:00Z", "2025-10-05T10:00:00Z") for i in range(1, 1025)])
    client = GitHubClient(settings, ctx, transport=sim.github().transport(), sleep=lambda s: None)
    out = tools.get_pr_author_stats(PRAuthorStatsInput(
        repository="octo/repo", start_date="2025-10-05", end_date="2025-10-05"), client)
    assert out.ranking_is_partial and not out.complete and out.total_prs_considered == 1000
    assert any("PARTIAL" in w for w in out.warnings)
    assert any("single day cannot be split" in w for w in out.warnings)


def test_long_titles_truncated():
    item = pr_item(1)
    item["title"] = "x" * 500
    assert len(tools._pr_record(item).title) == tools.MAX_TITLE_CHARS + 1


def test_list_limit_bounded_by_schema():
    with pytest.raises(ValidationError):
        SearchMergedPRsInput(repository="octo/repo", start_date="2025-10-01", end_date="2025-10-31",
                             mode="list", limit=500)
