"""GitHub REST client: HTTP, retries, rate limits, pagination and safety checks.

Only two endpoints are used:
  GET /repos/{owner}/{repo}   repository metadata + public-visibility check
  GET /search/issues          issue / pull-request search

Every request is counted against the run's HTTP budget and logged with
sanitised metadata (endpoint, query parameters, status, size, latency,
rate-limit headers, retry count). Request headers are never logged.
"""

from __future__ import annotations

import time
from dataclasses import dataclass, field
from datetime import datetime, timezone
from typing import Any, Callable

import httpx

from config import Settings
from logger import RunContext, new_id

API_ROOT = "https://api.github.com"
API_HOST = "api.github.com"
SEARCH_PATH = "/search/issues"
SEARCH_RESULT_CAP = 1000          # GitHub returns at most 1,000 results per search
MAX_REDIRECTS = 2
MAX_BACKOFF_SECONDS = 30.0
_RATE_LIMIT_HEADERS = ("x-ratelimit-limit", "x-ratelimit-remaining", "x-ratelimit-reset",
                       "x-ratelimit-resource", "retry-after")


class GitHubError(Exception):
    """A structured, user-explainable retrieval failure.

    kind is one of: not_found, private_repository, rate_limited, timeout,
    network, http_error, auth_error, search_rejected, unsafe_url,
    budget_exhausted, invalid_response.
    """

    def __init__(self, kind: str, message: str, status: int | None = None):
        super().__init__(message)
        self.kind = kind
        self.status = status

    def to_dict(self) -> dict[str, Any]:
        return {"kind": self.kind, "message": str(self), "http_status": self.status}


@dataclass
class SearchResult:
    query: str
    total_count: int = 0
    incomplete_results: bool = False      # GitHub's own timeout flag, OR-ed across pages
    items: list[dict[str, Any]] = field(default_factory=list)
    pages_fetched: int = 0
    duplicates_removed: int = 0
    stopped_reason: str = "exhausted"     # exhausted | record_limit | page_limit | result_cap


def is_safe_api_url(url: str, required_path: str | None = None) -> bool:
    """Only allow https://api.github.com URLs (optionally with a fixed path)."""
    try:
        parsed = httpx.URL(url)
    except (httpx.InvalidURL, TypeError):
        return False
    if parsed.scheme != "https" or parsed.host != API_HOST:
        return False
    if parsed.userinfo or parsed.port not in (None, 443):
        return False
    if required_path is not None and parsed.path != required_path:
        return False
    return True


def _rate_limit_meta(response: httpx.Response) -> dict[str, str]:
    return {h: response.headers[h] for h in _RATE_LIMIT_HEADERS if h in response.headers}


def _error_message(response: httpx.Response) -> str:
    try:
        return str(response.json().get("message", ""))[:300]
    except ValueError:
        return response.text[:300]


class GitHubClient:
    """Reusable, budget-aware GitHub client bound to one agent run."""

    def __init__(
        self,
        settings: Settings,
        ctx: RunContext,
        transport: httpx.BaseTransport | None = None,
        sleep: Callable[[float], None] = time.sleep,
        clock: Callable[[], float] = time.time,
    ):
        self.settings = settings
        self.ctx = ctx
        self._sleep = sleep
        self._clock = clock
        headers = {
            "Accept": "application/vnd.github+json",
            "X-GitHub-Api-Version": "2022-11-28",
            "User-Agent": "RepoLens-agent",
        }
        if settings.github_token:
            headers["Authorization"] = f"Bearer {settings.github_token}"
        self._http = httpx.Client(
            headers=headers,
            timeout=settings.request_timeout_seconds,
            follow_redirects=False,      # redirects are followed manually after URL validation
            transport=transport,
        )

    def close(self) -> None:
        self._http.close()

    # ------------------------------------------------------------------ core

    def _check_budget(self) -> None:
        if self.ctx.http_requests >= self.settings.max_http_requests:
            raise GitHubError("budget_exhausted",
                              f"HTTP request budget of {self.settings.max_http_requests} exhausted")
        if self.ctx.remaining_seconds() <= 1:
            raise GitHubError("budget_exhausted", "run time budget exhausted before HTTP request")

    def _classify_failure(self, response: httpx.Response) -> tuple[GitHubError, bool, float]:
        """Map an HTTP failure to (error, retryable, wait_seconds)."""
        status = response.status_code
        message = _error_message(response)
        headers = response.headers
        is_rate_limit = status in (403, 429) and (
            headers.get("x-ratelimit-remaining") == "0"
            or "retry-after" in headers
            or "rate limit" in message.lower()
        )
        if is_rate_limit:
            if "retry-after" in headers:
                wait = float(headers["retry-after"])
            elif headers.get("x-ratelimit-remaining") == "0" and "x-ratelimit-reset" in headers:
                wait = max(0.0, float(headers["x-ratelimit-reset"]) - self._clock()) + 1
            else:
                wait = 60.0   # GitHub: secondary limit without headers -> wait at least a minute
            return (GitHubError("rate_limited", f"GitHub rate limit exceeded: {message}", status),
                    True, wait)
        if status >= 500:
            return GitHubError("http_error", f"GitHub server error {status}: {message}", status), True, 0.0
        if status == 404:
            return GitHubError("not_found", "Not found (or not publicly accessible) on GitHub", status), False, 0.0
        if status == 401:
            return GitHubError("auth_error", "GitHub rejected the configured token (HTTP 401)", status), False, 0.0
        if status == 422:
            return GitHubError("search_rejected", f"GitHub rejected the request: {message}", status), False, 0.0
        return GitHubError("http_error", f"GitHub HTTP {status}: {message}", status), False, 0.0

    def _get(self, url: str, params: dict[str, Any] | None = None, *, page: int | None = None) -> httpx.Response:
        """GET with bounded retries, rate-limit handling and safe redirects."""
        attempt = 0
        redirects = 0
        while True:
            self._check_budget()
            self.ctx.http_requests += 1
            span_id = new_id("s_")
            endpoint = httpx.URL(url).path
            log_params = dict(params) if params else dict(httpx.URL(url).params)
            self.ctx.log("http_request_started", {
                "method": "GET", "endpoint": endpoint, "params": log_params,
                "page": page, "attempt": attempt,
            }, span_id=span_id)
            started = time.monotonic()
            timeout = max(1.0, min(self.settings.request_timeout_seconds, self.ctx.remaining_seconds()))

            try:
                response = self._http.get(url, params=params, timeout=timeout)
            except httpx.TimeoutException as exc:
                error, retryable, wait = GitHubError("timeout", f"GitHub request timed out ({type(exc).__name__})"), True, 0.0
                fail_data: dict[str, Any] = {"endpoint": endpoint, "error": error.to_dict(), "attempt": attempt}
            except httpx.TransportError as exc:
                error, retryable, wait = GitHubError("network", f"Network error contacting GitHub ({type(exc).__name__})"), True, 0.0
                fail_data = {"endpoint": endpoint, "error": error.to_dict(), "attempt": attempt}
            else:
                duration = (time.monotonic() - started) * 1000
                meta = {
                    "endpoint": endpoint, "status": response.status_code,
                    "response_bytes": len(response.content), "page": page, "attempt": attempt,
                    "rate_limit": _rate_limit_meta(response),
                    "has_next_page": "next" in response.links,
                }
                if response.status_code == 200:
                    self.ctx.log("http_request_completed", meta, span_id=span_id, duration_ms=duration)
                    return response
                if response.status_code in (301, 302, 307, 308):
                    location = response.headers.get("location", "")
                    if redirects < MAX_REDIRECTS and is_safe_api_url(location):
                        self.ctx.log("http_request_completed", {**meta, "redirect_to": httpx.URL(location).path},
                                     span_id=span_id, duration_ms=duration)
                        url, params, redirects = location, None, redirects + 1
                        continue
                    error = GitHubError("unsafe_url", f"Refused redirect to unvalidated location (HTTP {response.status_code})",
                                        response.status_code)
                    self.ctx.log("http_request_failed", {**meta, "error": error.to_dict()},
                                 span_id=span_id, duration_ms=duration)
                    raise error
                error, retryable, wait = self._classify_failure(response)
                fail_data = {**meta, "error": error.to_dict()}
            self.ctx.log("http_request_failed", fail_data, span_id=span_id,
                         duration_ms=(time.monotonic() - started) * 1000)

            if not retryable or attempt >= self.settings.max_retries:
                raise error
            if wait <= 0:
                wait = min(MAX_BACKOFF_SECONDS, 1.0 * (2 ** attempt))
            if wait > self.ctx.remaining_seconds() - 2:
                raise GitHubError(error.kind, f"{error} (retry would need {wait:.0f}s, exceeding the run time budget)",
                                  error.status)
            attempt += 1
            self.ctx.retries += 1
            self.ctx.log("retry_scheduled", {
                "target": "github", "endpoint": endpoint, "attempt": attempt,
                "wait_seconds": round(wait, 2), "reason": error.kind,
            })
            self._sleep(wait)

    # ------------------------------------------------------------- endpoints

    def get_repository(self, repository: str) -> dict[str, Any]:
        """Fetch repository metadata and refuse anything that is not public."""
        try:
            response = self._get(f"{API_ROOT}/repos/{repository}")
        except GitHubError as exc:
            if exc.kind == "not_found":
                raise GitHubError("not_found",
                                  f"Repository '{repository}' does not exist or is not publicly accessible",
                                  exc.status) from None
            raise
        try:
            data = response.json()
        except ValueError:
            raise GitHubError("invalid_response", "GitHub returned non-JSON repository data") from None
        if data.get("private") is not False or data.get("visibility", "public") != "public":
            raise GitHubError("private_repository",
                              f"Repository '{repository}' is not public; RepoLens only reads public repositories")
        return data

    def verify_public_repository(self, repository: str) -> tuple[str, list[str]]:
        """Return the canonical owner/name for a public repository (+ warnings)."""
        data = self.get_repository(repository)
        canonical = data["full_name"]
        warnings = []
        if canonical.lower() != repository.lower():
            warnings.append(f"Repository '{repository}' resolved to canonical name '{canonical}'.")
        return canonical, warnings

    def search_issues(
        self,
        query: str,
        *,
        per_page: int,
        max_pages: int,
        max_records: int | None = None,
        sort: str | None = None,
        order: str | None = None,
        start_page: int = 1,
    ) -> SearchResult:
        """Run a search and follow `next` links within page/record/budget limits.

        `start_page` > 1 continues a search whose earlier pages were already fetched
        (used by adaptive retrieval, which inspects page 1 before deciding to split)."""
        params: dict[str, Any] = {"q": query, "per_page": per_page}
        if sort:
            params["sort"] = sort
            params["order"] = order or "desc"
        if start_page > 1:
            params["page"] = start_page
        result = SearchResult(query=query)
        seen: set[int] = set()
        url: str = f"{API_ROOT}{SEARCH_PATH}"
        page = start_page
        while True:
            response = self._get(url, params, page=page)
            try:
                data = response.json()
                items = data["items"]
                total = int(data["total_count"])
            except (ValueError, KeyError, TypeError):
                raise GitHubError("invalid_response", "GitHub returned a malformed search response") from None
            result.pages_fetched += 1
            result.total_count = total
            result.incomplete_results = result.incomplete_results or bool(data.get("incomplete_results"))
            for item in items:
                if item.get("id") in seen:
                    result.duplicates_removed += 1
                    continue
                seen.add(item.get("id"))
                result.items.append(item)
            next_url = response.links.get("next", {}).get("url")
            self.ctx.log("pagination_progress", {
                "query": query, "page": page, "page_records": len(items),
                "retrieved_so_far": len(result.items), "api_total_count": total,
                "incomplete_results": bool(data.get("incomplete_results")),
                "has_next_page": bool(next_url),
            })
            if max_records is not None and len(result.items) >= max_records:
                result.items = result.items[:max_records]
                result.stopped_reason = "record_limit"
                break
            if not next_url:
                capped = total > SEARCH_RESULT_CAP and len(result.items) < total
                result.stopped_reason = "result_cap" if capped else "exhausted"
                break
            if result.pages_fetched >= max_pages:
                result.stopped_reason = "page_limit"
                break
            if not is_safe_api_url(next_url, required_path=SEARCH_PATH):
                raise GitHubError("unsafe_url", "Refused to follow a pagination link outside api.github.com/search/issues")
            url, params, page = next_url, None, page + 1
        return result


def utc_timestamp() -> str:
    return datetime.now(timezone.utc).isoformat(timespec="seconds")
