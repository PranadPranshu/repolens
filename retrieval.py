"""Adaptive date-range splitting for complete merged-PR retrieval (Phase 2 feature).

Why: one GitHub search returns at most 1,000 results. Phase 1 logs showed rankings
computed from the first 1,000 of 1,024 (case 15) and 1,000 of 1,394 (X04) merged PRs.
In X04 that put the wrong author in third place, and the top counts were about 35% low.

How: a merge-date range is fetched with ordinary pagination when it fits under the cap.
When it does not, it is split into two non-overlapping halves, [start, mid] and
[mid+1, end], and each half is handled the same way, recursively. Records are combined
and de-duplicated by GitHub's stable item id. All counting stays in Python.

Cost: every partition costs at least one search request. The first page of a range is
also its "inspection": it carries GitHub's total for that range, so ranges that fit need
no separate count request, and a range that must be split wastes exactly one page.

Execution is sequential, one request at a time. GitHub asks clients not to send
concurrent requests and enforces a 30-searches-per-minute limit, and partitions are
cheap. Bounded concurrency would complicate rate-limit handling and the trace for little
gain. See docs/improvements.md.

Stops safely: the existing HTTP budget, run deadline, retry limits and max page count
all still apply. A maximum split depth applies too, and a single day can never be split.
When retrieval cannot be completed, the result says so (`complete=False` plus reasons)
and keeps everything retrieved so far.
"""

from __future__ import annotations

import time
from dataclasses import dataclass, field
from datetime import date, timedelta
from typing import Any

from github_client import SEARCH_RESULT_CAP, GitHubClient, GitHubError

PER_PAGE = 100


@dataclass
class Partition:
    start: date
    end: date
    depth: int
    api_total_count: int | None = None
    retrieved: int = 0
    decision: str = ""            # fetched | split | unsplittable | failed | not_reached
    complete: bool = False

    def to_dict(self) -> dict[str, Any]:
        return {"start": self.start.isoformat(), "end": self.end.isoformat(), "depth": self.depth,
                "api_total_count": self.api_total_count, "retrieved": self.retrieved,
                "decision": self.decision, "complete": self.complete}


@dataclass
class Collection:
    """All merged PRs retrieved for a range, with completeness and provenance."""

    api_total_count: int = 0                  # GitHub's total for the whole original range
    items: list[dict[str, Any]] = field(default_factory=list)
    partitions: list[Partition] = field(default_factory=list)
    pages_fetched: int = 0
    duplicates_removed: int = 0
    incomplete_results: bool = False          # GitHub's timeout flag, on any page
    adaptive: bool = False                    # True if the range had to be split
    problems: list[str] = field(default_factory=list)

    @property
    def complete(self) -> bool:
        return (not self.problems and not self.incomplete_results
                and all(p.complete for p in self.partitions if p.decision != "split"))

    @property
    def leaf_count(self) -> int:
        return sum(1 for p in self.partitions if p.decision != "split")

    def method(self) -> str:
        if not self.adaptive:
            return "single search with pagination"
        return f"adaptive date splitting ({self.leaf_count} date partitions)"


def split_range(start: date, end: date) -> tuple[tuple[date, date], tuple[date, date]]:
    """Two non-overlapping, inclusive halves covering every day exactly once."""
    mid = start + timedelta(days=(end - start).days // 2)
    return (start, mid), (mid + timedelta(days=1), end)


def collect_merged_prs(client: GitHubClient, repository: str, start: date, end: date,
                       query_for) -> Collection:
    """Retrieve every PR merged in [start, end], splitting the range when GitHub's cap requires it.

    `query_for(repository, start, end)` builds the search query, the same one the tools use."""
    ctx, settings = client.ctx, client.settings
    out = Collection()
    seen: set[Any] = set()
    started, http_before = time.monotonic(), ctx.http_requests
    stop: list[str] = []                       # set once, then every remaining partition is skipped

    def add(items: list[dict[str, Any]]) -> int:
        added = 0
        for item in items:
            key = item.get("id", item.get("number"))
            if key in seen:
                out.duplicates_removed += 1
                continue
            seen.add(key)
            out.items.append(item)
            added += 1
        return added

    def visit(s: date, e: date, depth: int) -> None:
        part = Partition(s, e, depth)
        out.partitions.append(part)
        if stop:
            part.decision = "not_reached"
            return
        query = query_for(repository, s, e)
        try:
            first = client.search_issues(query, per_page=PER_PAGE, max_pages=1, sort="created", order="asc")
        except GitHubError as exc:
            if depth == 0:
                raise                          # nothing retrieved at all: a normal tool error
            part.decision = "failed"
            stop.append(f"{exc.kind}: {exc}")
            ctx.log("partition_failed", {**part.to_dict(), "error": exc.to_dict()})
            return
        out.pages_fetched += first.pages_fetched
        out.incomplete_results |= first.incomplete_results
        part.api_total_count = first.total_count
        if depth == 0:
            out.api_total_count = first.total_count

        oversized = first.total_count > SEARCH_RESULT_CAP
        can_split = s < e and depth < settings.max_split_depth
        if oversized and can_split:
            part.decision = "split"
            if depth == 0:
                out.adaptive = True
                ctx.log("adaptive_retrieval_started", {
                    "reason": f"{first.total_count} matching PRs exceed GitHub's {SEARCH_RESULT_CAP}-result search cap",
                    "query": query, "interval": [s.isoformat(), e.isoformat()],
                    "api_total_count": first.total_count, "max_split_depth": settings.max_split_depth,
                })
            left, right = split_range(s, e)
            ctx.log("partition_inspected", {**part.to_dict(), "children": [
                [left[0].isoformat(), left[1].isoformat()], [right[0].isoformat(), right[1].isoformat()]]})
            visit(*left, depth + 1)
            visit(*right, depth + 1)
            return

        # Fetch this partition: page 1 is in hand, continue with page 2 onwards if needed.
        part.decision = "unsplittable" if oversized else "fetched"
        reachable = min(first.total_count, SEARCH_RESULT_CAP)
        part.retrieved = add(first.items)
        got = len(first.items)
        if got < reachable and not stop:
            try:
                rest = client.search_issues(query, per_page=PER_PAGE, max_pages=settings.max_pages_per_search - 1,
                                            sort="created", order="asc", start_page=2)
                out.pages_fetched += rest.pages_fetched
                out.incomplete_results |= rest.incomplete_results
                part.retrieved += add(rest.items)
                got += len(rest.items)
            except GitHubError as exc:
                stop.append(f"{exc.kind}: {exc}")
                ctx.log("partition_failed", {**part.to_dict(), "error": exc.to_dict()})
        part.complete = not oversized and got >= first.total_count and not first.incomplete_results
        if oversized:
            why = "a single day cannot be split further" if s == e else f"maximum split depth {settings.max_split_depth} reached"
            out.problems.append(f"{s.isoformat()}..{e.isoformat()} has {first.total_count} merged PRs and {why}; "
                                f"only the first {SEARCH_RESULT_CAP} could be retrieved.")
        if out.adaptive or depth > 0:
            ctx.log("partition_inspected", part.to_dict())

    visit(start, end, 0)

    if stop:
        out.problems.append(f"Retrieval stopped early ({stop[0]}); later date partitions were not retrieved.")
    leaf_total = sum(p.api_total_count or 0 for p in out.partitions if p.decision in ("fetched", "unsplittable"))
    if out.adaptive and not stop and leaf_total != out.api_total_count:
        # GitHub data can change between requests (a PR merged or re-indexed mid-retrieval).
        out.problems.append(f"Partition totals sum to {leaf_total} but the original search reported "
                            f"{out.api_total_count}; GitHub data changed during retrieval.")
    if out.adaptive:
        ctx.log("adaptive_retrieval_completed", {
            "interval": [start.isoformat(), end.isoformat()], "original_api_total_count": out.api_total_count,
            "partitions_inspected": len(out.partitions), "leaf_partitions": out.leaf_count,
            "max_depth_reached": max(p.depth for p in out.partitions),
            "sum_of_partition_totals": leaf_total, "retrieved_unique": len(out.items),
            "duplicates_removed": out.duplicates_removed, "pages_fetched": out.pages_fetched,
            "http_requests_used": ctx.http_requests - http_before,
            "duration_ms": round((time.monotonic() - started) * 1000, 1),
            "complete": out.complete, "problems": out.problems,
        })
    return out
