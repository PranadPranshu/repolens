# Submission evidence index

Every item below is a real artifact in this repository or in the local logs. How to open a run:
1. Start the app: `.venv/bin/streamlit run app.py`.
2. Go to **Run Explorer**, pick the **Phase** folder and type part of the run ID or question in the filter.
3. Use **"Inspect any step"** to open a step by its `#` number.

Run logs are git-ignored. The key runs are copied, unedited, to `evidence/runs/` (see §10).

**[AUTHOR]** Nothing here has been personally reviewed by the author yet.

## 1. Successful Phase 1 demonstration

| What | Where |
|---|---|
| Question | "How many PRs were merged into fastapi/fastapi during October 2025?" (case 02) |
| Run | `logs/phase1/run_20261203T032132_d9fc24.jsonl` (Run Explorer → phase1) |
| Plan | #4 `plan_created` |
| Tool call | #7 `tool_call_started`: `search_merged_prs`, `fastapi/fastapi`, 2025-10-01..2025-10-31, `mode: count` |
| GitHub query | #10 `http_request_started` `params.q` = `repo:fastapi/fastapi is:pr is:merged merged:2025-10-01..2025-10-31` |
| Result | #13 `tool_call_completed` `api_total_count: 40`; #18 `run_completed` status success, answer 40 |
| Independent check on GitHub | [github.com search: 40 results](https://github.com/search?q=repo%3Afastapi%2Ffastapi+is%3Apr+is%3Amerged+merged%3A2025-10-01..2025-10-31&type=pullrequests) |
| Independent verifier | `evaluation/expected_results.json` case "02": value 40, enumerated 40 records |

## 2. Original (Phase 1) evaluation

- `evaluation/results/phase1/eval_20261203T032117Z.json` / `.csv`: **18/22 passed**, 4 failed, 0 unverified. Average latency 8.7 s (median 6.4 s), 169,038 tokens, 27 tool calls, 59 HTTP requests, 2 retries.
- Same answers under corrected criteria: `…_corrected.json`, **19/22**. Only case 19 changes; reasons are in `evaluation/criteria_corrections.json`.
- Exploratory Phase 1 suite: `evaluation/results/extended/phase1/eval_20261203T065404Z.json`, 15/18 as scored then (16/18 re-scored, `…_rescored.json`). Repeat runs are in `…070457Z`, `…070743Z` and `…071016Z`.
- Full investigation: `docs/phase1_extended_investigation.md`.

## 3. The bug: original failing trace

| What | Where |
|---|---|
| Question (X12) | "List the first three PRs merged into pydantic/pydantic in October 2025, in the order they were merged." |
| Run | `logs/extended/phase1/run_20261203T070046_22fe15.jsonl` (Run Explorer → extended/phase1) |
| Tool arguments | #7: `mode: "list", limit: 3`; no way to ask for merge order |
| **Root-cause log line** | #13 `tool_call_completed` → `ordering: "PR creation date ascending (GitHub sort=created, order=asc)"`; records #12001 (merged 10-07), #12147 (10-07), #12179 (10-01); warning only `"Limited list: 3 of 71 matching PRs returned."` |
| Wrong answer | #18: "…ordered by their merge date, are: 1. #12179 …, 2. #12147 …, 3. #12001 …" |
| Verified answer | #12301, #12298, #12302 (all merged 2025-10-01, 12:07–12:53 UTC); `evaluation/expected_results_extended.json` X12 |
| How often | 6 of 8 Phase 1 runs of X11/X12 were wrong (`docs/debugging.md` §3) |
| Check on GitHub | [pydantic merged PRs, October 2025](https://github.com/search?q=repo%3Apydantic%2Fpydantic+is%3Apr+is%3Amerged+merged%3A2025-10-01..2025-10-31&type=pullrequests) |

## 4. Source code before and after the fix

| | File |
|---|---|
| Before | `evidence/phase2/search_merged_prs_before_fix.py` (from `git show 1ac8b6d:tools.py`). Key line: `client.search_issues(query, per_page=args.limit, max_pages=1, max_records=args.limit, sort="created", order="asc")` |
| After | `evidence/phase2/search_merged_prs_after_fix.py`; in VS Code, `tools.py` → `select_by_merge_time()` and the list branch of `search_merged_prs()` |
| Diff | `git show 64b7809 -- tools.py schemas.py prompts.py` |

## 5. Regression tests

| Defect | Test | Before the fix | After the fix |
|---|---|---|---|
| A: merge order | `tests/test_merge_order.py` | `evidence/phase2/regression_before_fix.txt`: `assert [1, 2, 3] == [4, 5, 6]` | `evidence/phase2/regression_after_fix.txt`: 2 passed |
| B: list completeness | `tests/test_list_completeness.py` | `evidence/phase2/list_completeness_before_fix.txt`: 2 failed | `…_after_fix.txt`: 3 passed |
| Case 16 regression | `test_list_all_with_more_records_than_returned_is_incomplete` | `evidence/phase2/case16_regression_before_fix.txt` | passes |

Whole suite: `python -m pytest -q` gives **124 passed** (93 at `phase1-baseline`).

## 6. Corrected execution trace (bug)

| What | Where |
|---|---|
| Run | `logs/extended/phase2/run_20261203T075039_a29563.jsonl` (Run Explorer → extended/phase2) |
| Tool arguments | #7: `order: "merged_asc"`, `limit: 3` |
| Tool output | #13: `ordering: "merge time, earliest merged first (sorted in Python over 71 of 71 matching PRs)"`; records 12301, 12298, 12302 |
| Answer | #18: "…were #12301, #12298, and #12302" |
| Repeats | 6 of 6 correct (`evaluation/results/extended/phase2/eval_20261203T0750*`, `075103Z`, `075202Z`) |

## 7. Feature: motivating trace and adaptive trace

| | Phase 1 (motivation) | Phase 2 (adaptive) |
|---|---|---|
| Case 15 run | `logs/phase1/run_20261203T032528_c917c8` #40 | `logs/phase2/run_20261203T081552_b062b0` #13 → #50 |
| Case 15 coverage | 1,000 of 1,024 (10 pages) | **1,024 of 1,024**: partitions 10-01..16 (449) and 10-17..31 (575) |
| Case 15 ranking | mjbvz 109, bpasero 106, lszomoru 76, Tyriar 66, Copilot 42 (partial) | **mjbvz 111, bpasero 106, lszomoru 80, Tyriar 66, meganrogge 44** = verified |
| X04 run | `logs/extended/phase1/run_20261203T065655_e98332` #46 | `logs/extended/phase2/run_20261203T075620_d2269d` #13 → #62 |
| X04 coverage | 1,000 of 1,394 | **1,394 of 1,394**: 01-01..16 (519) and 01-17..31 (875) |
| X04 ranking | bpasero 90, Copilot 73, lszomoru 60 (partial) | **bpasero 138, Copilot 96, sandy081 84** = verified |
| X04 cost (single run each) | 12 HTTP requests, 41.6 s | 17 HTTP requests, 51.1 s |

Log fields to show:
- `adaptive_retrieval_started.reason`
- `partition_inspected` (`start`, `end`, `depth`, `api_total_count`, `decision`)
- `adaptive_retrieval_completed` (`retrieved_unique`, `leaf_partitions`, `http_requests_used`, `complete`)

## 8. Final evaluation results

Full tables are in `docs/improvements.md` §5.

- Phase 2 baseline: `evaluation/results/phase2/eval_20261203T084953Z.json`. Original criteria 19/22 (1 unverified); corrected criteria (`…_corrected.json`) **21/22, 0 failed, 1 unverified (case 05)**.
- Phase 2 exploratory: `evaluation/results/extended/phase2/eval_20261203T090227Z.json`, 16/18; corrected **17/18** (X16 fails).
- Phase 1 under the same corrected criteria: 19/22 and 16/18.
- In the dashboard: Evaluation Dashboard → phase1 → "Phase 1 vs Phase 2" → choose the two `_corrected` files.
- The degraded first attempt (Gemini outage) is kept: `eval_20261203T080409Z`, `eval_20261203T082420Z`.
- Latency: **no improvement claimed**. Phase 2 runs were slower, mostly inside Gemini calls (325 s against 132 s, with 16 provider errors).

## 9. Limitations, privacy, concurrency, AI assistance

- **Limitations:**
  - `README.md` → Limitations, `docs/improvements.md` §7 and `docs/debugging.md` (remaining limitations).
  - The silent swap of directional reversed dates (X16) is **not fixed**.
  - Redundant `get_repository` calls remain.
- **Privacy:** `README.md` → Privacy and data flow.
  - GitHub receives repository names, query qualifiers and the token.
  - Gemini receives the question, the plan and the retrieved public metadata (titles, numbers, usernames, dates).
  - Logs and results stay local, and credentials are never logged.
- **Concurrency:** `docs/improvements.md` §4. Retrieval is deliberately sequential.
- **AI assistance:** `docs/ai_assistance.md` lists the actual mistakes made by the coding assistant and how they were caught.

## 10. Copied run logs

`evidence/runs/` holds unedited copies of the runs cited above. They were scanned for credential patterns before copying. **[AUTHOR]** Open each in the Run Explorer and review it before publishing the repository.
