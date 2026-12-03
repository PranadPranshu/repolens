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
        result = client.search_issues(query, per_page=100, max_pages=client.settings.max_pages_per_search,
                                      sort="created", order="asc")
        records = select_by_merge_time(result.items, args.order, args.limit)
        enumerated_all = len(result.items) >= result.total_count and not result.incomplete_results
        which = "earliest merged first" if args.order == "merged_asc" else "most recently merged first"
        ordering = (f"merge time, {which} (sorted in Python over {len(result.items)} of "
                    f"{result.total_count} matching PRs)")
        if not enumerated_all:
            warnings.append(f"Only {len(result.items)} of {result.total_count} matching PRs could be retrieved, "
                            f"so this may not be the true {which} selection. Report it as partial.")
    warnings += _common_warnings(result, args.end_date)
    # complete/truncated describe a returned list; they do not apply to a count.
    complete = (len(records) >= result.total_count and not result.incomplete_results) if args.mode == "list" else None
    if args.mode == "list" and not enumerated_all:
        complete = False
    if args.mode == "list" and not complete:
        warnings.append(f"Limited list: {len(records)} of {result.total_count} matching PRs returned.")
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
        truncated=args.mode == "list" and len(records) < result.total_count,
        ordering=ordering,
        records=records,
        search_url=web_search_url(query, "pullrequests"),
        warnings=warnings,
    )


# ---------------------------------------------------------------- tool 3
