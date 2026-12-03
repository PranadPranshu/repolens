def search_merged_prs(args: SearchMergedPRsInput, client: GitHubClient) -> SearchMergedPRsResult:
    """Count or list PRs merged within a merge-date range."""
    repository, warnings = client.verify_public_repository(args.repository)
    query = merged_pr_query(repository, args.start_date, args.end_date)
    if args.mode == "count":
        # One single-record page is enough: GitHub reports total_count for the whole query.
        result = client.search_issues(query, per_page=1, max_pages=1, max_records=1)
        records: list[PRRecord] = []
        ordering = None
        warnings.append("Count mode: api_total_count is GitHub's total for the whole query "
                        "(not limited to retrieved records); no records were listed because none were requested.")
    else:
        # Deterministic server-side ordering: PR creation time, oldest first.
        result = client.search_issues(query, per_page=args.limit, max_pages=1,
                                      max_records=args.limit, sort="created", order="asc")
        records = [_pr_record(item) for item in result.items]
        ordering = "PR creation date ascending (GitHub sort=created, order=asc)"
    warnings += _common_warnings(result, args.end_date)
    # complete/truncated describe a returned list; they do not apply to a count.
    complete = (len(records) >= result.total_count and not result.incomplete_results) if args.mode == "list" else None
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
