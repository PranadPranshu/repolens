"""Test doubles for GitHub (httpx.MockTransport) and Gemini (fake SDK client).

The GitHub payload shapes mirror the minimised real responses in
tests/fixtures/ (trimmed from live api.github.com responses). Record contents
produced by the helpers below are synthetic test data, not real GitHub events.
"""

from __future__ import annotations

import json
from pathlib import Path
from typing import Any, Callable
from urllib.parse import urlencode

import httpx
from google.genai import types

FIXTURES = Path(__file__).resolve().parent / "fixtures"


def load_fixture(name: str) -> Any:
    return json.loads((FIXTURES / name).read_text())


# --------------------------------------------------------------- GitHub

def repo_json(full_name: str = "octo/repo", private: bool = False, **extra: Any) -> dict:
    data = load_fixture("repository.json")
    data.update({"full_name": full_name, "html_url": f"https://github.com/{full_name}",
                 "private": private, "visibility": "private" if private else "public"})
    data.update(extra)
    return data


def pr_item(number: int, login: str = "alice", merged_at: str = "2025-10-05T10:00:00Z",
            user_type: str = "User", repo: str = "octo/repo") -> dict:
    return {
        "id": 10_000 + number, "number": number, "title": f"PR {number}", "state": "closed",
        "user": {"login": login, "type": user_type},
        "html_url": f"https://github.com/{repo}/pull/{number}",
        "created_at": "2025-10-01T00:00:00Z", "updated_at": "2025-10-06T00:00:00Z",
        "labels": [], "pull_request": {"merged_at": merged_at},
    }


def issue_item(number: int, repo: str = "octo/repo", is_pr: bool = False) -> dict:
    item = {
        "id": 20_000 + number, "number": number, "title": f"Issue {number}", "state": "open",
        "user": {"login": "bob", "type": "User"}, "body": "SECRET BODY TEXT",
        "html_url": f"https://github.com/{repo}/issues/{number}",
        "created_at": "2024-01-01T00:00:00Z", "updated_at": "2024-02-01T00:00:00Z",
        "labels": [{"name": "bug"}],
    }
    if is_pr:
        item["pull_request"] = {"merged_at": None}
    return item


def search_response(items: list[dict], total: int | None = None, next_url: str | None = None,
                    incomplete: bool = False) -> httpx.Response:
    headers = {"x-ratelimit-remaining": "29", "x-ratelimit-limit": "30"}
    if next_url:
        headers["link"] = f'<{next_url}>; rel="next"'
    body = {"total_count": len(items) if total is None else total,
            "incomplete_results": incomplete, "items": items}
    return httpx.Response(200, json=body, headers=headers)


def next_page_url(page: int, **params: Any) -> str:
    return "https://api.github.com/search/issues?" + urlencode({"page": page, **params})


class FakeGitHub:
    """Routes requests to a handler and records every request it saw."""

    def __init__(self, handler: Callable[[httpx.Request], httpx.Response]):
        self.handler = handler
        self.requests: list[httpx.Request] = []

    def transport(self) -> httpx.MockTransport:
        def _handle(request: httpx.Request) -> httpx.Response:
            self.requests.append(request)
            return self.handler(request)
        return httpx.MockTransport(_handle)

    def paths(self) -> list[str]:
        return [r.url.path for r in self.requests]


def simple_github(search_pages: list[httpx.Response] | None = None, repo: dict | None = None) -> FakeGitHub:
    """Repo endpoint always succeeds; search endpoint returns pages in order."""
    pages = list(search_pages or [])

    def handler(request: httpx.Request) -> httpx.Response:
        if request.url.path.startswith("/repos/"):
            return httpx.Response(200, json=repo or repo_json(request.url.path.removeprefix("/repos/")))
        if request.url.path == "/search/issues":
            return pages.pop(0)
        return httpx.Response(404, json={"message": "Not Found"})
    return FakeGitHub(handler)


# --------------------------------------------------------------- Gemini

def usage(prompt: int = 100, output: int = 20, thoughts: int = 0) -> types.GenerateContentResponseUsageMetadata:
    return types.GenerateContentResponseUsageMetadata(
        prompt_token_count=prompt, candidates_token_count=output, thoughts_token_count=thoughts,
        total_token_count=prompt + output + thoughts)


def text_response(text: str, prompt: int = 100, output: int = 20) -> types.GenerateContentResponse:
    return types.GenerateContentResponse(
        candidates=[types.Candidate(content=types.Content(role="model", parts=[types.Part(text=text)]),
                                    finish_reason="STOP")],
        usage_metadata=usage(prompt, output))


def call_response(*calls: tuple[str, dict, str], prompt: int = 100, output: int = 20) -> types.GenerateContentResponse:
    parts = [types.Part(function_call=types.FunctionCall(name=name, args=args, id=call_id))
             for name, args, call_id in calls]
    parts[0].thought_signature = b"opaque-signature"
    return types.GenerateContentResponse(
        candidates=[types.Candidate(content=types.Content(role="model", parts=parts), finish_reason="STOP")],
        usage_metadata=usage(prompt, output))


def plan_response(*steps: str) -> types.GenerateContentResponse:
    return text_response(json.dumps({"steps": list(steps) or ["Retrieve data", "Answer"]}))


def final_response(**fields: Any) -> types.GenerateContentResponse:
    body = {"status": "success", "answer": "ok", "facts": [], "references": [], "limitations": []}
    body.update(fields)
    return text_response(json.dumps(body))


class FakeModels:
    def __init__(self, responses: list[Any]):
        self.responses = list(responses)
        self.calls: list[dict[str, Any]] = []

    def generate_content(self, *, model: str, contents: list, config: Any) -> Any:
        self.calls.append({"model": model, "contents": list(contents), "config": config})
        if not self.responses:
            raise AssertionError("FakeModels ran out of scripted responses")
        response = self.responses.pop(0)
        if isinstance(response, BaseException):
            raise response
        return response


class FakeGenaiClient:
    def __init__(self, responses: list[Any]):
        self.models = FakeModels(responses)


# ------------------------------------------- date-aware search simulation

def dated_pr(number: int, created: str, merged: str, login: str = "alice", repo: str = "octo/repo") -> dict:
    """A synthetic merged PR with explicit creation and merge timestamps (ISO, UTC)."""
    item = pr_item(number, login=login, merged_at=merged, repo=repo)
    item["created_at"] = created
    return item


class SearchSimulator:
    """Answers /search/issues like GitHub does for `repo:X is:pr is:merged merged:A..B`:

    * filters by the merge DATE (inclusive, UTC) in the query,
    * sorts by creation time (sort=created, ascending by default; the only sort RepoLens uses),
    * exposes at most 1,000 results per query (GitHub's search cap) while reporting the true total,
    * paginates with per_page and a `next` Link header.
    Optional hooks let tests inject failures for particular queries or pages.
    """

    CAP = 1000

    def __init__(self, prs: list[dict], fail: Callable[[str, int], httpx.Response | None] | None = None,
                 incomplete_for: Callable[[str], bool] | None = None):
        self.prs = prs
        self.fail = fail
        self.incomplete_for = incomplete_for
        self.queries: list[tuple[str, int, int]] = []     # (q, page, per_page)

    def matching(self, q: str) -> list[dict]:
        token = next(t for t in q.split() if t.startswith("merged:"))
        start, end = token.removeprefix("merged:").split("..")
        return [p for p in self.prs if start <= p["pull_request"]["merged_at"][:10] <= end]

    def handler(self, request: httpx.Request) -> httpx.Response:
        if request.url.path.startswith("/repos/"):
            return httpx.Response(200, json=repo_json(request.url.path.removeprefix("/repos/")))
        params = request.url.params
        q, page, per_page = params["q"], int(params.get("page", 1)), int(params.get("per_page", 30))
        self.queries.append((q, page, per_page))
        if self.fail and (response := self.fail(q, page)) is not None:
            return response
        hits = sorted(self.matching(q), key=lambda p: (p["created_at"], p["number"]),
                      reverse=params.get("order") == "desc")
        visible = hits[: self.CAP]
        chunk = visible[(page - 1) * per_page: page * per_page]
        more = page * per_page < len(visible)
        next_url = next_page_url(page + 1, q=q, per_page=per_page,
                                 **({"sort": params["sort"], "order": params["order"]} if "sort" in params else {})) if more else None
        incomplete = bool(self.incomplete_for and self.incomplete_for(q))
        return search_response(chunk, total=len(hits), next_url=next_url, incomplete=incomplete)

    def github(self) -> FakeGitHub:
        return FakeGitHub(self.handler)
