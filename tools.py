"""The four agent tools.

Each tool takes a validated Pydantic input, uses the shared GitHubClient and
returns a Pydantic output. Search queries are assembled here from validated
fields, so the model never controls raw qualifiers or URLs. All counting,
sorting and aggregation happen in Python.

`TOOL_REGISTRY` is the explicit allow-list the harness dispatches from.
"""

from __future__ import annotations

from collections import Counter, defaultdict
from dataclasses import dataclass
from datetime import date, datetime, timezone
from typing import Any, Callable
from urllib.parse import urlencode

from pydantic import BaseModel

from github_client import SEARCH_RESULT_CAP, GitHubClient, SearchResult, utc_timestamp
from retrieval import Collection, collect_merged_prs
from schemas import (
    AuthorCount, GetRepositoryInput, IssueRecord, PRAuthorStatsInput, PRAuthorStatsResult,
    PRRecord, RepositoryInfo, SearchIssuesInput, SearchIssuesResult, SearchMergedPRsInput,
    SearchMergedPRsResult,
)

MAX_TITLE_CHARS = 200
EVIDENCE_URLS_PER_AUTHOR = 3


def web_search_url(query: str, kind: str) -> str:
    """Public github.com search URL a human can open to verify a result."""
    return "https://github.com/search?" + urlencode({"q": query, "type": kind})


def _title(item: dict[str, Any]) -> str:
    title = str(item.get("title") or "")
    return title if len(title) <= MAX_TITLE_CHARS else title[:MAX_TITLE_CHARS] + "…"


def _login(item: dict[str, Any]) -> str | None:
    user = item.get("user") or {}
    return user.get("login")


def list_completeness(returned: int, limit: int, total: int, selection_exact: bool,
                      noun: str, all_requested: bool = False) -> tuple[bool, bool, str | None]:
    """(complete, more_records_exist, warning) for a list-mode result.

    A list is complete when it is exactly what was asked for: min(limit, total) records,
    chosen correctly. Phase 1 compared the list with the whole population instead, so a
    fully answered "list five" request was reported as truncated/partial (cases 04, 05, 10)."""
    wanted = total if all_requested else min(limit, total)
    complete = selection_exact and returned >= wanted
    more = total > returned
    if all_requested and more:
        return False, True, (f"Limited list: the user asked for all {total} matching {noun}, but only {returned} "
                             f"were returned (at most 50 per call). Report the answer as partial.")
    if not complete:
        return False, more, f"Limited list: {returned} of {total} matching {noun} returned (requested {limit})."
    if more:
        return True, True, (f"Returned {returned} of {total} matching {noun} (limit={limit}). This fully answers a "
                            f"request for {limit}; if the user asked for all of them, it is partial.")
    return True, False, None


def _common_warnings(result: SearchResult, end: date | None) -> list[str]:
    warnings = []
    if result.incomplete_results:
        warnings.append("GitHub reported incomplete_results=true (the search timed out); "
                        "api_total_count may be an underestimate.")
    if result.total_count > SEARCH_RESULT_CAP:
        warnings.append(f"{result.total_count} records match, but GitHub search returns at most "
                        f"{SEARCH_RESULT_CAP} records per query.")
    if result.stopped_reason == "page_limit":
        warnings.append(f"Stopped after {result.pages_fetched} pages (page limit).")
    if result.duplicates_removed:
        warnings.append(f"Removed {result.duplicates_removed} duplicate records returned across pages.")
    if end and end > datetime.now(timezone.utc).date():
        warnings.append("The date range extends into the future (UTC); results only cover data up to now.")
    if result.total_count == 0 and not result.incomplete_results:
        warnings.append("The search completed successfully and found no matching records.")
    return warnings


def _collection_warnings(c: Collection, end: date) -> list[str]:
    """Warnings for a merged-PR population retrieved by collect_merged_prs."""
    warnings = list(c.problems)
    if c.incomplete_results:
        warnings.append("GitHub reported incomplete_results=true (a search timed out); some PRs may be missing.")
    if c.adaptive:
        warnings.append(f"{c.api_total_count} PRs match, more than GitHub's {SEARCH_RESULT_CAP}-result search cap, so "
                        f"the merge-date range was split into {c.leaf_count} partitions and retrieved separately "
                        f"({len(c.items)} distinct PRs retrieved).")
    if c.duplicates_removed:
        warnings.append(f"Removed {c.duplicates_removed} duplicate records.")
    if end > datetime.now(timezone.utc).date():
        warnings.append("The date range extends into the future (UTC); results only cover data up to now.")
    if c.api_total_count == 0 and not c.incomplete_results:
        warnings.append("The search completed successfully and found no matching records.")
    return warnings


# ---------------------------------------------------------------- tool 1

def get_repository(args: GetRepositoryInput, client: GitHubClient) -> RepositoryInfo:
    """Repository metadata (identity, language, popularity, archived status)."""
    data = client.get_repository(args.repository)
    return RepositoryInfo(
        repository=data["full_name"],
        description=data.get("description"),
        url=data["html_url"],
        primary_language=data.get("language"),
        stars=int(data.get("stargazers_count", 0)),
        forks=int(data.get("forks_count", 0)),
        archived=bool(data.get("archived", False)),
        retrieved_at=utc_timestamp(),
    )


# ---------------------------------------------------------------- tool 2

def merged_pr_query(repository: str, start: date, end: date) -> str:
    # merged: filters on the actual merge date; is:merged excludes closed-unmerged PRs.
    return f"repo:{repository} is:pr is:merged merged:{start.isoformat()}..{end.isoformat()}"


def _pr_record(item: dict[str, Any]) -> PRRecord:
    return PRRecord(
        number=int(item["number"]),
        title=_title(item),
        author=_login(item),
        merged_at=(item.get("pull_request") or {}).get("merged_at"),
        url=item["html_url"],
    )


def _merged_at(item: dict[str, Any]) -> str:
    return (item.get("pull_request") or {}).get("merged_at") or ""


def select_by_merge_time(items: list[dict[str, Any]], order: str, limit: int) -> list[PRRecord]:
    """Deterministic merge-time ordering (ties broken by PR number), then the first `limit`."""
    newest_first = order == "merged_desc"
    ordered = sorted(items, key=lambda i: (_merged_at(i), int(i["number"])), reverse=newest_first)
    return [_pr_record(item) for item in ordered[:limit]]


def search_merged_prs(args: SearchMergedPRsInput, client: GitHubClient) -> SearchMergedPRsResult:
    """Count or list PRs merged within a merge-date range."""
    repository, warnings = client.verify_public_repository(args.repository)
    query = merged_pr_query(repository, args.start_date, args.end_date)
    if args.mode == "count":
        # One single-record page is enough: GitHub reports total_count for the whole query.
        result = client.search_issues(query, per_page=1, max_pages=1, max_records=1)
        records: list[PRRecord] = []
        ordering = None
        enumerated_all = True     # not applicable: nothing is listed
        warnings.append("Count mode: api_total_count is GitHub's total for the whole query "
                        "(not limited to retrieved records); no records were listed because none were requested.")
    else:
        # GitHub search cannot sort by merge date, and taking the first `limit` results of a
        # created-date sort returns the earliest-CREATED PRs, not the earliest-merged ones (the
        # Phase 1 bug). So retrieve every matching PR and select by merged_at in Python.
        collection = collect_merged_prs(client, repository, args.start_date, args.end_date, merged_pr_query)
        records = select_by_merge_time(collection.items, args.order, args.limit)
        enumerated_all = collection.complete
        which = "earliest merged first" if args.order == "merged_asc" else "most recently merged first"
        ordering = (f"merge time, {which} (sorted in Python over {len(collection.items)} of "
                    f"{collection.api_total_count} matching PRs)")
        if not enumerated_all:
            warnings.append(f"Only {len(collection.items)} of {collection.api_total_count} matching PRs could be "
                            f"retrieved, so this may not be the true {which} selection. Report it as partial.")
        result = SearchResult(query=query, total_count=collection.api_total_count,
                              incomplete_results=collection.incomplete_results, items=collection.items,
                              pages_fetched=collection.pages_fetched)
    warnings += (_common_warnings(result, args.end_date) if args.mode == "count"
                 else _collection_warnings(collection, args.end_date))
    # complete/more_records_exist describe a returned list; they do not apply to a count.
    complete, more = None, False
    if args.mode == "list":
        complete, more, note = list_completeness(len(records), args.limit, result.total_count,
                                                 enumerated_all, "PRs", args.all_requested)
        if note:
            warnings.append(note)
    return SearchMergedPRsResult(
        repository=repository,
        start_date=args.start_date.isoformat(),
        end_date=args.end_date.isoformat(),
        mode=args.mode,
        search_query=query,
        api_total_count=result.total_count,
        total_count_reliable=not result.incomplete_results,
        retrieved_count=len(result.items),
        pages_fetched=result.pages_fetched,
        complete=complete,
        more_records_exist=more,
        ordering=ordering,
        retrieval_method=collection.method() if args.mode == "list" else None,
        records=records,
        search_url=web_search_url(query, "pullrequests"),
        warnings=warnings,
    )


# ---------------------------------------------------------------- tool 3

def issue_query(args: SearchIssuesInput, repository: str) -> str:
    # is:issue excludes pull requests from the issue search.
    parts = [f"repo:{repository}", "is:issue", f"is:{args.state}"]
    if args.label:
        parts.append(f'label:"{args.label}"')
    if args.created_start and args.created_end:
        parts.append(f"created:{args.created_start.isoformat()}..{args.created_end.isoformat()}")
    elif args.created_start:
        parts.append(f"created:>={args.created_start.isoformat()}")
    elif args.created_end:
        parts.append(f"created:<={args.created_end.isoformat()}")
    return " ".join(parts)


def search_issues(args: SearchIssuesInput, client: GitHubClient) -> SearchIssuesResult:
    """Count or list issues by state, label and creation date (pull requests excluded)."""
    repository, warnings = client.verify_public_repository(args.repository)
    query = issue_query(args, repository)
    if args.mode == "count":
        result = client.search_issues(query, per_page=1, max_pages=1, max_records=1)
        records: list[IssueRecord] = []
        ordering = None
        warnings.append("Count mode: api_total_count is GitHub's total for the whole query "
                        "(not limited to retrieved records); no records were listed because none were requested.")
    else:
        result = client.search_issues(query, per_page=args.limit, max_pages=1,
                                      max_records=args.limit, sort=args.sort, order=args.direction)
        records = [
            IssueRecord(
                number=int(item["number"]),
                title=_title(item),
                state=item.get("state", ""),
                created_at=item.get("created_at", ""),
                updated_at=item.get("updated_at", ""),
                labels=[label.get("name", "") for label in item.get("labels", [])][:10],
                url=item["html_url"],
            )
            for item in result.items
            if "pull_request" not in item      # defence in depth: never report PRs as issues
        ]
        ordering = f"{args.sort} {args.direction} (GitHub server-side sort)"
    warnings += _common_warnings(result, args.created_end)
    # complete/more_records_exist describe a returned list; they do not apply to a count.
    complete, more = None, False
    if args.mode == "list":
        # GitHub sorts issues server-side by the requested field, so the first page is the exact selection.
        complete, more, note = list_completeness(len(records), args.limit, result.total_count,
                                                 not result.incomplete_results, "issues", args.all_requested)
        if note:
            warnings.append(note)
    return SearchIssuesResult(
        repository=repository,
        state=args.state,
        label=args.label,
        created_start=args.created_start.isoformat() if args.created_start else None,
        created_end=args.created_end.isoformat() if args.created_end else None,
        mode=args.mode,
        search_query=query,
        api_total_count=result.total_count,
        total_count_reliable=not result.incomplete_results,
        retrieved_count=len(result.items),
        pages_fetched=result.pages_fetched,
        complete=complete,
        more_records_exist=more,
        ordering=ordering,
        records=records,
        search_url=web_search_url(query, "issues"),
        warnings=warnings,
    )


# ---------------------------------------------------------------- tool 4

def rank_authors(items: list[dict[str, Any]], top_k: int) -> list[AuthorCount]:
    """Deterministic ranking: count desc, then login asc (case-insensitive), then login."""
    counts: Counter[str] = Counter()
    urls: dict[str, list[tuple[int, str]]] = defaultdict(list)
    bots: set[str] = set()
    for item in items:
        login = _login(item) or "(unknown user)"
        counts[login] += 1
        urls[login].append((int(item["number"]), item["html_url"]))
        if (item.get("user") or {}).get("type") == "Bot":
            bots.add(login)
    ordered = sorted(counts.items(), key=lambda kv: (-kv[1], kv[0].lower(), kv[0]))
    return [
        AuthorCount(
            rank=index + 1,
            author=login,
            merged_pr_count=count,
            is_bot=login in bots,
            evidence_pr_urls=[url for _, url in sorted(urls[login])[:EVIDENCE_URLS_PER_AUTHOR]],
        )
        for index, (login, count) in enumerate(ordered[:top_k])
    ]


def get_pr_author_stats(args: PRAuthorStatsInput, client: GitHubClient) -> PRAuthorStatsResult:
    """Rank authors by number of merged PRs in a merge-date range."""
    repository, warnings = client.verify_public_repository(args.repository)
    query = merged_pr_query(repository, args.start_date, args.end_date)
    # Phase 2: retrieve the whole population, splitting the merge-date range when it exceeds
    # GitHub's 1,000-result search cap (Phase 1 ranked only the first 1,000 records).
    collection = collect_merged_prs(client, repository, args.start_date, args.end_date, merged_pr_query)
    warnings += _collection_warnings(collection, args.end_date)
    complete = collection.complete
    if not complete:
        warnings.append(f"Ranking is PARTIAL: computed from {len(collection.items)} of "
                        f"{collection.api_total_count} matching merged PRs. Do not present it as exact.")
    return PRAuthorStatsResult(
        repository=repository,
        start_date=args.start_date.isoformat(),
        end_date=args.end_date.isoformat(),
        search_query=query,
        search_url=web_search_url(query, "pullrequests"),
        api_total_count=collection.api_total_count,
        total_prs_considered=len(collection.items),
        pages_fetched=collection.pages_fetched,
        complete=complete,
        ranking_is_partial=not complete,
        retrieval_method=collection.method(),
        authors=rank_authors(collection.items, args.top_k),
        warnings=warnings,
    )


# ------------------------------------------------------------- registry

@dataclass(frozen=True)
class ToolSpec:
    name: str
    description: str
    input_model: type[BaseModel]
    function: Callable[[Any, GitHubClient], BaseModel]


TOOL_REGISTRY: dict[str, ToolSpec] = {
    spec.name: spec
    for spec in [
        ToolSpec(
            "get_repository",
            "Get public repository metadata: description, primary language, stars, forks, "
            "archived status and canonical URL. Also confirms the repository exists and is public.",
            GetRepositoryInput, get_repository,
        ),
        ToolSpec(
            "search_merged_prs",
            "Count or list pull requests MERGED (not merely closed) in a repository within an "
            "inclusive merge-date range. Use mode='count' for 'how many' questions. In list mode the "
            "tool orders PRs by actual merge time itself: order='merged_asc' for the first/earliest "
            "merged, order='merged_desc' for the latest/most recently merged.",
            SearchMergedPRsInput, search_merged_prs,
        ),
        ToolSpec(
            "search_issues",
            "Count or list issues (pull requests excluded) by state, optional exact label and "
            "optional creation-date range, with sorting by created/updated/comments.",
            SearchIssuesInput, search_issues,
        ),
        ToolSpec(
            "get_pr_author_stats",
            "Rank pull-request authors by number of merged PRs within an inclusive merge-date "
            "range. Counts are computed deterministically; reports whether the ranking is partial.",
            PRAuthorStatsInput, get_pr_author_stats,
        ),
    ]
}
