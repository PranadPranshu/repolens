# Phase 2 feature: adaptive merge-date splitting

Commit `8380cbf`. Code: `retrieval.py`, used by `tools.get_pr_author_stats` and by `tools.search_merged_prs` in list mode. Tests: `tests/test_adaptive_retrieval.py` (17 tests).

## 1. Motivating evidence (Phase 1 logs)

A GitHub search returns **at most 1,000 results**, however many match. Phase 1 used one search per question, so larger populations were cut off.

| | Case 15 (`run_20261203T032528_c917c8` #40) | X04 (`run_20261203T065655_e98332` #46) |
|---|---|---|
| Query | `repo:microsoft/vscode is:pr is:merged merged:2025-10-01..2025-10-31` | `… merged:2026-01-01..2026-01-31` |
| Matching (`api_total_count`) | 1,024 | 1,394 |
| Retrieved (`total_prs_considered`) | 1,000 (10 pages) | 1,000 (10 pages) |
| Completeness | `complete: false`, `ranking_is_partial: true` | same |
| Phase 1 ranking | mjbvz 109, bpasero 106, lszomoru 76, Tyriar 66, **Copilot 42** | bpasero **90**, Copilot **73**, **lszomoru 60** |
| Verified ranking (per-day enumeration by `verify_cases.py`) | mjbvz **111**, bpasero 106, lszomoru **80**, Tyriar 66, **meganrogge 44** | bpasero **138**, Copilot **96**, **sandy081 84** |

Both answers were honestly labelled partial, so this was a **limitation, not a bug**. But they were not useful: X04 named the wrong third author, and its counts were about 35% too low.

The cut-off is also biased. Retrieval is sorted by creation date, so the PRs created last are the ones dropped.

## 2. What the feature does

`collect_merged_prs(client, repository, start, end, query_for)`:

1. Fetch page 1 (100 records) for the whole range. That page also carries GitHub's **total** for the range, so it doubles as the inspection.
2. **Total ≤ 1,000:** fetch the remaining pages, which is ordinary pagination. This is exactly the Phase 1 cost: no extra request for the common case.
3. **Total > 1,000:** split the range into two **non-overlapping, inclusive** halves, `[start, mid]` and `[mid+1, end]`, and handle each half the same way, recursively.
4. **Combine and de-duplicate:**
   - Records from all partitions are combined.
   - Duplicates are removed by GitHub's stable item `id`. They can only appear if data changes mid-retrieval, because the partitions do not overlap.
5. **Return the result with completeness information:** `complete`, the number of partitions, pages, duplicates removed, and a list of problems. Authors are then counted and ranked in Python, as before.

Count questions **never** enumerate. `search_merged_prs` in count mode still makes one `per_page=1` request, which is tested by `test_count_mode_does_not_enumerate`.

### Worked example: vscode, January 2026 (live run `run_20261203T075620_d2269d`, Phase 2)

```
1. 2026-01-01..2026-01-31   page 1 → total 1,394 > 1,000 → SPLIT          (1 request)
2.   2026-01-01..2026-01-16   page 1 → total   519 ≤ 1,000 → fetch pages 2-6  (6 requests)
3.   2026-01-17..2026-01-31   page 1 → total   875 ≤ 1,000 → fetch pages 2-9  (9 requests)
   519 + 875 = 1,394 = original total → complete, 0 duplicates
   + 1 repository visibility check = 17 GitHub requests
   ranking: bpasero 138, Copilot 96, sandy081 84  (= verified)
```

The Run Explorer shows this as `adaptive_retrieval_started` → `partition_inspected` (split) → `partition_inspected` (fetched) ×2 → `adaptive_retrieval_completed`.

An uneven month recurses deeper. For example, if 1,800 PRs were merged in the first four days, the left half (1–16) would still exceed 1,000 and would be split again into 1–8 and 9–16, and so on, until every partition fits (`test_recursive_partitioning_for_uneven_distributions`).

## 3. Correctness and reliability

| Requirement | How it is handled | Test |
|---|---|---|
| Inclusive boundaries, no overlap | `split_range` returns `[s, mid]` and `[mid+1, e]`; GitHub's `merged:A..B` is inclusive | `test_split_range_is_inclusive_and_non_overlapping`, `test_date_boundaries_count_each_day_once` |
| Uneven distributions | Recursion only where a partition is still oversized | `test_recursive_partitioning_for_uneven_distributions` |
| Empty partitions | Total 0 means complete, with no further requests | `test_empty_partitions` |
| Duplicates | De-duplicated by `id`, and counted | `test_duplicates_returned_across_partitions_are_removed` |
| GitHub `incomplete_results` | Carried through, so the result is not complete | `test_github_incomplete_results_flag_marks_partial` |
| Pagination or API failures | Retries happen in `GitHubClient` as before. If a partition still fails, data retrieved so far is kept, later partitions are skipped, and the result is labelled partial with the reason. | `test_api_error_in_a_partition_keeps_earlier_data_and_reports_partial` |
| Rate limits and timeouts | The existing client handles them: `retry-after`, `x-ratelimit-reset`, a 60 s wait for secondary limits, bounded retries, and no retry that would overrun the run deadline | existing `test_github_client.py` |
| HTTP budget, run deadline | The client refuses requests beyond `MAX_HTTP_REQUESTS=30` or the 120 s deadline. Retrieval then stops and returns a labelled partial result. | `test_http_budget_exhaustion_returns_partial_result` |
| Maximum recursion depth | `MAX_SPLIT_DEPTH=8` (new setting); 31 days to 1 day needs 5 halvings | `test_max_split_depth_is_respected` |
| Interval that cannot be divided | One day with more than 1,000 merged PRs: the first 1,000 are fetched and the result is labelled partial, giving the reason | `test_unsplittable_single_day_is_reported_partial` |
| Data changing during retrieval | Duplicates are removed by id. If the partition totals do not add up to the original total, a warning is added. | logged as `sum_of_partition_totals` |
| Never present an incomplete ranking as exact | `ranking_is_partial = not complete`; the existing warning *"Ranking is PARTIAL … Do not present it as exact."* still applies | `test_author_stats_marks_partial_ranking_when_population_exceeds_cap` |

### Budgets: unchanged, and why

The HTTP budget stays at **30 requests per run**.
- One month of vscode needs about 17 requests, which fits.
- About three months (around 3,000 PRs) would need about 35 requests, so those runs stop and are labelled partial.

Raising the budget would let one question consume a whole minute of GitHub's search allowance (30 per minute). For an assessment-sized tool, a clearly labelled partial answer for very large ranges is the better trade-off. Anyone who needs more can raise `MAX_HTTP_REQUESTS` in `.env`.

## 4. Concurrency: what could run in parallel, and why it doesn't

| Operation | Depends on |
|---|---|
| Page 1 of the full range | nothing |
| Deciding whether to split | page 1's total |
| Page 1 of each half | the split decision; the halves are independent of each other |
| Pages 2+ of a partition | that partition's page 1. Pages follow GitHub's `next` links, so they are sequential in RepoLens's implementation. |
| Ranking | all partitions finished |

Independent partitions **could** be fetched concurrently. RepoLens deliberately runs them one at a time:
1. **GitHub's guidance.** GitHub's REST guidance asks integrators to avoid concurrent requests, and concurrency is a common trigger for secondary rate limits, which cost a 60-second wait.
2. **Rate limits.** Search is limited to 30 requests per minute, so parallel requests reach the limit sooner without increasing throughput.
3. **Time split.** In the measured runs, GitHub time is a minor share of latency compared with Gemini calls (see §5).
4. **Readability.** A sequential trace is easier to read and to reason about in the Run Explorer.

If evidence later showed GitHub time dominating, the safe option would be a small, fixed worker pool (two at a time) that shares the same budget counter. That has not been implemented.

## 5. Measured results

*Filled in from the Phase 2 evaluation; see the next section.*

## 6. Alternatives considered

| Alternative | Why not |
|---|---|
| Split by day from the start (what the verifier does) | 31+ requests for any month even when 1 would do; exceeds the budget for long ranges |
| Split into N equal parts estimated from the total | Fewer requests on even data, but wrong on uneven data; still needs recursion as a fallback |
| Use the `/pulls` listing endpoint instead of search | Cannot filter by merge date, so it would page through every closed PR in the repository's history |
| Use GraphQL | A second API and a different auth and pagination model; more complexity than the problem needs |
| Raise the 1,000 cap | Not possible; it is GitHub's limit |

## 7. Trade-offs that remain

- **More requests and more time** for large populations. X04: 17 requests and 51 s in Phase 2, against 12 requests and 42 s in Phase 1 (single runs; see §5 for the suite-level comparison).
- **Small populations now pay a little more in list mode.** The whole population is fetched so the merge-order selection is exact (Bug A). For example, 128 PRs need 2 pages.
- **Very large ranges stay partial,** because of the budget.
- **More than 1,000 PRs merged on one day** cannot be retrieved completely through search.
