from __future__ import annotations

import httpx
import pytest

from fakes import FakeGitHub, next_page_url, pr_item, repo_json, search_response, simple_github
from github_client import GitHubClient, GitHubError, is_safe_api_url
from logger import read_run


def make_client(settings, ctx, fake: FakeGitHub, sleeps: list | None = None, clock=None):
    kwargs = {"clock": clock} if clock else {}
    return GitHubClient(settings, ctx, transport=fake.transport(),
                        sleep=(sleeps.append if sleeps is not None else (lambda s: None)), **kwargs)


def events(ctx):
    return [r["event"] for r in read_run(ctx.logger.path)]


def test_get_repository_success(settings, ctx):
    fake = simple_github(repo=repo_json("encode/httpx"))
    data = make_client(settings, ctx, fake).get_repository("encode/httpx")
    assert data["full_name"] == "encode/httpx"
    assert ctx.http_requests == 1
    assert events(ctx) == ["http_request_started", "http_request_completed"]


def test_multi_page_search_follows_next_links_and_dedupes(settings, ctx):
    page1 = search_response([pr_item(1), pr_item(2)], total=3, next_url=next_page_url(2, q="x"))
    page2 = search_response([pr_item(2), pr_item(3)], total=3)   # PR 2 repeated across pages
    fake = simple_github([page1, page2])
    result = make_client(settings, ctx, fake).search_issues("x", per_page=2, max_pages=10)
    assert [i["number"] for i in result.items] == [1, 2, 3]
    assert result.pages_fetched == 2
    assert result.duplicates_removed == 1
    assert result.stopped_reason == "exhausted"
    assert events(ctx).count("pagination_progress") == 2


def test_rate_limit_403_waits_for_reset_then_retries(settings, ctx):
    responses = [
        httpx.Response(403, json={"message": "API rate limit exceeded"},
                       headers={"x-ratelimit-remaining": "0", "x-ratelimit-reset": "1005"}),
        httpx.Response(200, json=repo_json()),
    ]
    fake = FakeGitHub(lambda req: responses.pop(0))
    sleeps: list[float] = []
    make_client(settings, ctx, fake, sleeps, clock=lambda: 1000.0).get_repository("octo/repo")
    assert sleeps == [6.0]                         # reset - now + 1s margin
    assert ctx.retries == 1 and ctx.http_requests == 2
    assert "retry_scheduled" in events(ctx)


def test_rate_limit_429_uses_retry_after(settings, ctx):
    responses = [httpx.Response(429, json={"message": "slow down"}, headers={"retry-after": "3"}),
                 httpx.Response(200, json=repo_json())]
    fake = FakeGitHub(lambda req: responses.pop(0))
    sleeps: list[float] = []
    make_client(settings, ctx, fake, sleeps).get_repository("octo/repo")
    assert sleeps == [3.0]


def test_rate_limit_wait_beyond_run_budget_is_not_attempted(settings, ctx):
    fake = FakeGitHub(lambda req: httpx.Response(
        403, json={"message": "API rate limit exceeded"},
        headers={"x-ratelimit-remaining": "0", "x-ratelimit-reset": "999999"}))
    sleeps: list[float] = []
    with pytest.raises(GitHubError) as err:
        make_client(settings, ctx, fake, sleeps, clock=lambda: 0.0).get_repository("octo/repo")
    assert err.value.kind == "rate_limited"
    assert "exceeding the run time budget" in str(err.value)
    assert sleeps == [] and ctx.http_requests == 1


def test_timeout_is_retried_a_bounded_number_of_times(settings, ctx):
    def handler(request):
        raise httpx.ReadTimeout("timed out", request=request)
    fake = FakeGitHub(handler)
    with pytest.raises(GitHubError) as err:
        make_client(settings, ctx, fake).get_repository("octo/repo")
    assert err.value.kind == "timeout"
    assert ctx.http_requests == settings.max_retries + 1
    assert events(ctx).count("http_request_failed") == settings.max_retries + 1


def test_server_error_retried_then_succeeds(settings, ctx):
    responses = [httpx.Response(502, text="bad gateway"), httpx.Response(200, json=repo_json())]
    fake = FakeGitHub(lambda req: responses.pop(0))
    make_client(settings, ctx, fake).get_repository("octo/repo")
    assert ctx.retries == 1


@pytest.mark.parametrize("status,kind", [(404, "not_found"), (422, "search_rejected"), (401, "auth_error"),
                                         (400, "http_error")])
def test_client_errors_are_not_retried(settings, ctx, status, kind):
    fake = FakeGitHub(lambda req: httpx.Response(status, json={"message": "nope"}))
    with pytest.raises(GitHubError) as err:
        make_client(settings, ctx, fake).search_issues("x", per_page=1, max_pages=1)
    assert err.value.kind == kind and ctx.http_requests == 1 and ctx.retries == 0


def test_incomplete_results_flag_is_preserved(settings, ctx):
    fake = simple_github([search_response([pr_item(1)], total=50, incomplete=True)])
    result = make_client(settings, ctx, fake).search_issues("x", per_page=1, max_pages=1, max_records=1)
    assert result.incomplete_results is True
    assert result.stopped_reason == "record_limit"


def test_search_result_cap_detected_when_github_stops_paginating(settings, ctx):
    fake = simple_github([search_response([pr_item(i) for i in range(5)], total=1500)])
    result = make_client(settings, ctx, fake).search_issues("x", per_page=100, max_pages=10)
    assert result.stopped_reason == "result_cap"
    assert result.total_count == 1500 and len(result.items) == 5


def test_page_limit_stops_pagination(settings, ctx):
    pages = [search_response([pr_item(i)], total=10, next_url=next_page_url(i + 2)) for i in range(3)]
    fake = simple_github(pages)
    result = make_client(settings, ctx, fake).search_issues("x", per_page=1, max_pages=2)
    assert result.pages_fetched == 2 and result.stopped_reason == "page_limit"


@pytest.mark.parametrize("bad_url", [
    "https://evil.example.com/search/issues?page=2",
    "http://api.github.com/search/issues?page=2",
    "https://api.github.com/repos/octo/repo/issues?page=2",
    "https://user:pw@api.github.com/search/issues?page=2",
])
def test_unsafe_next_page_urls_are_refused(settings, ctx, bad_url):
    fake = simple_github([search_response([pr_item(1)], total=5, next_url=bad_url)])
    with pytest.raises(GitHubError) as err:
        make_client(settings, ctx, fake).search_issues("x", per_page=1, max_pages=5)
    assert err.value.kind == "unsafe_url"
    assert len(fake.requests) == 1          # the unsafe URL was never requested


def test_is_safe_api_url_accepts_github_api():
    assert is_safe_api_url("https://api.github.com/search/issues?page=2", "/search/issues")


def test_private_repository_rejected_before_search(settings, ctx):
    fake = simple_github([search_response([pr_item(1)])], repo=repo_json("octo/secret", private=True))
    client = make_client(settings, ctx, fake)
    with pytest.raises(GitHubError) as err:
        client.verify_public_repository("octo/secret")
    assert err.value.kind == "private_repository"
    assert fake.paths() == ["/repos/octo/secret"]


def test_nonexistent_repository_reports_not_found(settings, ctx):
    fake = FakeGitHub(lambda req: httpx.Response(404, json={"message": "Not Found"}))
    with pytest.raises(GitHubError) as err:
        make_client(settings, ctx, fake).get_repository("octo/missing")
    assert err.value.kind == "not_found" and "does not exist or is not publicly accessible" in str(err.value)


def test_safe_redirect_followed_and_canonical_name_returned(settings, ctx):
    def handler(request):
        if request.url.path == "/repos/old/name":
            return httpx.Response(301, headers={"location": "https://api.github.com/repositories/42"})
        return httpx.Response(200, json=repo_json("new/name"))
    fake = FakeGitHub(handler)
    canonical, warnings = make_client(settings, ctx, fake).verify_public_repository("old/name")
    assert canonical == "new/name" and "canonical name" in warnings[0]


def test_unsafe_redirect_refused(settings, ctx):
    fake = FakeGitHub(lambda req: httpx.Response(301, headers={"location": "https://evil.example.com/x"}))
    with pytest.raises(GitHubError) as err:
        make_client(settings, ctx, fake).get_repository("old/name")
    assert err.value.kind == "unsafe_url" and len(fake.requests) == 1


def test_http_request_budget_enforced(settings, ctx):
    from dataclasses import replace
    small = replace(settings, max_http_requests=2)
    ctx.settings = small
    pages = [search_response([pr_item(i)], total=10, next_url=next_page_url(i + 2)) for i in range(5)]
    fake = simple_github(pages)
    with pytest.raises(GitHubError) as err:
        GitHubClient(small, ctx, transport=fake.transport()).search_issues("x", per_page=1, max_pages=10)
    assert err.value.kind == "budget_exhausted" and len(fake.requests) == 2


def test_token_sent_to_github_but_never_logged(settings, ctx):
    fake = simple_github(repo=repo_json())
    make_client(settings, ctx, fake).get_repository("octo/repo")
    assert fake.requests[0].headers["authorization"] == f"Bearer {settings.github_token}"
    raw = ctx.logger.path.read_text()
    assert settings.github_token not in raw and "authorization" not in raw.lower()
