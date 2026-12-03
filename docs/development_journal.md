# Development journal

## 2026-12-03 — Phase 1 implementation (Milestones 1–6, Milestone 7 partially)

**Environment.** macOS shipped Python 3.9.6, below the 3.11 requirement. Python 3.12.16 was installed with Homebrew and a virtualenv created. Pinned packages: google-genai 3.7.0, httpx 0.29.0, pydantic 2.14.4, streamlit 1.68.0, python-dotenv 1.2.4, pytest 9.2.0.

**Credentials.** No `GEMINI_API_KEY` or `GITHUB_TOKEN` was available in the development environment. Consequences:
- The Gemini integration is covered by mocked tests only. The live agent has **not** been run, and no live evaluation exists yet.
- GitHub was used unauthenticated (60 core requests/hour, 10 searches/minute).

**SDK verification.** Before writing `model.py`, the generateContent function-calling and thought-signature docs were read (`aistudio.google.com/docs/function-calling.md?generate-content=true`; `ai.google.dev` now redirects to `aistudio.google.com`). The installed SDK was then inspected:
- `FunctionDeclaration.parameters_json_schema`.
- `AutomaticFunctionCallingConfig(disable=True)`.
- `FunctionCall.id`.
- `Part.from_function_response(name, response, id)`.
- `usage_metadata` fields: prompt, candidates, thoughts, tool_use_prompt, cached, total.
- `HttpRetryOptions`: `retry_args(None)` stops after one attempt.

The default docs page now describes a newer "Interactions API". RepoLens uses `generate_content`, which the SDK still supports and which the brief asks for ("native Gemini function calling").

**Data checks before writing cases.**
- `pydantic/pydantic` has no `bug` label, only `bug V1`/`bug V2`, so case 09 uses `bug V2`.
- `microsoft/vscode` merged 1,024 PRs in October 2025, which exceeds the 1,000 search cap, so case 15 genuinely tests partial rankings.
- 2025-10-01..03 has 128 PRs (two pages), which is used for case 16.
- `tiangolo/fastapi` redirects (HTTP 301) to `/repositories/{id}`, which led to safe redirect handling.

**Live retrieval smoke test** (unauthenticated, before the agent existed):
- fastapi/fastapi October 2025 count = 40.
- The `tiangolo/fastapi` list request resolved to `fastapi/fastapi`.
- pydantic September 2025 author ranking was complete (28/28 PRs, top `Viicos` 9).
- A nonexistent repository gave `not_found`.

8 HTTP requests in total, all logged.

**Defects found during ordinary development:**
- The redaction function replaced the boolean `gemini_api_key: true` flag in logged config with `[REDACTED]`. That's over-redaction, not a leak. It was caught by `test_secrets_redacted_from_logs` and fixed by redacting only string values under credential keys.
- The first `verify_cases.py` design enumerated every date range day by day, which would have needed hundreds of search requests (365 for httpx's 2025). It was changed before running so that day-splitting happens only above the 1,000-result cap.

**Tests.** 92 offline tests pass (`python -m pytest -q`).

**Ground truth.** `python verify_cases.py` ran unauthenticated (91 GitHub requests), with results in `evaluation/expected_results.json`. All 22 cases are marked verified.
- Cross-checks via a different endpoint matched for httpx open issues (63), pydantic `bug V2` open issues (200) and flask closed issues created in October 2025 (3).
- The fastapi `/pulls` cross-check was inconclusive at its 15-page cap. Its count (40) rests on the search total agreeing with the 40 records actually enumerated.
- The pydantic open-issue total (567, case 14) was not cross-checked, to save requests.
- vscode October 2025: all 1,024 merged PRs were enumerated with per-day searches, giving an exact ranking for case 15 (mjbvz 111, bpasero 106, lszomoru 80, Tyriar 66, then a tie at 44 between meganrogge and sandy081).
- Case 11 has only one open fastapi issue, so the agent must report fewer than the three requested.

**Not yet done.** The live Phase 1 evaluation (`python evaluate.py --phase phase1`) needs a Gemini key. The baseline commit and `phase1-baseline` tag should be made after that evaluation.

## 2026-12-03 — Credentials, model choice and live smoke tests

**Credentials.** The author supplied a Gemini API key and a GitHub token. They were first saved into the git-tracked `.env.example`. They were moved into the git-ignored `.env` (mode 600) before any commit, so they never entered git history.

**Model.**
- `gemini-2.5-flash-lite` was chosen for least compute and cost, but the live API rejected it: HTTP 404, *"no longer available to new users"*.
- `gemini-3.1-flash-lite` and `gemini-3.5-flash-lite` both answered a one-word test with no thinking tokens.
- `gemini-3.1-flash-lite` was chosen because it is cheaper. See `decisions.md` §1.

The GitHub token gives 5,000 core requests per hour and 30 searches per minute.

**Smoke run 1** — `run_20261203T031639_d1d0ab` (logs/phase1): *"How many PRs were merged into pallets/flask during October 2025?"*
- The value was correct (1, matching the ground truth), but the run ended with status **partial**.
- **Cause:** in count mode, `search_merged_prs` and `search_issues` returned `truncated = len(records) < total` and `complete = len(items) >= total`. A count request returns no records, so any non-zero count was flagged as truncated and incomplete. The model reported that faithfully, both as a limitation and in the status (see the `tool_call_completed` and `run_completed` events in that log).
- **Fix** (an ordinary development defect, Milestone 6): in count mode `complete` is `null` (not applicable) and `truncated` is `false`. The count-mode warning and system prompt now say that the API total is a complete count.
- **Regression test:** `tests/test_tools.py::test_count_mode_is_not_marked_truncated_or_incomplete`.

**Smoke run 2** — `run_20261203T031723_2f3f51`, same question after the fix: status **success**, value 1, no limitations. It used 4 model calls, 1 tool call, 2 HTTP requests and 6,463 tokens.

**Observation, not acted on.** In smoke run 1 the model called `get_repository` before `search_merged_prs`, although the search tool checks the repository itself. That cost 1 extra model call and about 2,200 extra tokens. Run 2 did not do this. It is recorded as a possible inefficiency for the Phase 1 evaluation to measure.

## 2026-12-03 — Phase 1 live evaluation (baseline)

**Command:** `python verify_cases.py` (authenticated, all 22 verified; pydantic open issues 567 → 568 since the earlier run) followed immediately by `python evaluate.py --phase phase1 --pause 10`. The model was `gemini-3.1-flash-lite`.

**Results file:** `evaluation/results/phase1/eval_20261203T032117Z.json` / `.csv`. Run logs are in `logs/phase1/`.

**Summary:**
- 18/22 passed, 4 failed, 0 unverified.
- Latency: average 8.7 s, median 6.4 s.
- Tokens: 169,038 in total, 7,684 per case on average.
- Tool calls 27, HTTP requests 59, retries 2.
- Estimated cost at paid-tier rates: $0.067. The actual charge on the free tier is $0.

**Failures (not fixed — Phase 1 baseline is preserved):**

| Case | Run | What the log shows |
|---|---|---|
| 04, 05, 10 | `run_20261203T032204_594397`, `run_20261203T032227_f16d82`, `run_20261203T032348_40903f` | The data was correct: listed items are in the verified population, and case 10's order matches exactly. Each status was `partial`. In each run's `tool_call_completed` (#13), the list-mode tool returned `complete=false`, `truncated=true` and "Limited list: 5 of N". These compare the returned items with the whole population, not with the number requested, so the model labelled a fully answered "list five" request as partial. |
| 19 | `run_20261203T032709_e5dc50` | The model reversed "2025-11-30 to 2025-11-01" already in its plan (#4), called the tool with valid swapped dates (#6), and answered 34 with `success`. The reversal is never mentioned. Tool-argument validation cannot see the user's original order. |

**Other observations from the logs:**
- Case 04 hit two Gemini free-tier quota errors (HTTP 429, #15 and #18). Bounded retries (2 s, 4 s) recovered.
- Cases 03, 07 and 12 called `get_repository` before searching, which is redundant because search tools check visibility themselves.
- Case 14 made 4 visibility checks for 2 repositories, one per tool call.
- Finalisation calls used 32% of all tokens (54,075 / 169,038). Case 16 used 22,003 tokens, because the 50-record list was sent to the loop model and again to the finalisation call.
- Case 15 was correctly labelled partial: 1,000 of 1,024 PRs, GitHub's cap. Its partial ranking shows `Copilot` (42) at rank 5, while the verified full-population rank 5 is `meganrogge` (44). The counts were 109 vs 111 and 76 vs 80 for the top authors.
- Case 11 correctly reported that only 1 open issue exists.

## 2026-12-03 — Run Explorer fixes found during the author's walkthrough

The author asked a question in the app and could not find the new run in Run Explorer. The run file existed (`run_20261203T051433_833047`, status success).
- **Cause:** `run_index` was cached with `st.cache_data`, keyed on a parameter named `_mtime`. Streamlit does not hash parameters whose names start with an underscore, so the cache never refreshed after the first page load.
- **Fix:** the key is now a normal parameter: the name, size and modification time of every run file. It changes whenever a run is created or appended to.

The author also found the start times misleading. They were UTC, but the run list did not say so.
- **Fix:** the app now shows times in the computer's local zone with the zone named, for example `08:57:26 IST`. The log files keep UTC timestamps.

These are display fixes in `app.py` only. The agent, the logs and the Phase 1 evaluation results are unchanged, and the `phase1-baseline` tag still points to the original version.

The trace table in Run Explorer is a read-only table, so clicking a row does nothing. Only model and tool events had expandable details, which left `run_started`, `run_completed` and the HTTP events with no way to see their full data. An "Inspect any step" picker was added under the table to show the full logged data for any event by its sequence number.

## 2026-12-03 — Phase 2, Milestone 1: investigation (agent unchanged)

The full write-up is in `docs/phase1_extended_investigation.md`. The agent source files are identical to `phase1-baseline`.

**What was added:**
- An 18-question exploratory suite: `evaluation/cases_extended.json`.
- Its ground truth from `verify_cases.py --suite extended` (82 GitHub requests, all verified).
- `evaluate.py --suite extended`. It writes results to `results/extended/phase1/` and logs to `logs/extended/phase1/`.
- `evaluate.py --rescore [--corrected]`, which re-scores saved answers and writes a separate copy.
- `evaluation/criteria_corrections.json`, covering case 19 only.

**Results:**
- Exploratory suite: 15/18 as first scored, 16/18 after a scoring fix (below).
- Baseline re-scored with the current rules: 18/22, unchanged, which confirms the new scoring code does not alter baseline verdicts. With the corrected case 19 criterion: 19/22.

**Scoring defect of my own.** The new `date_order` check kept the generic "needs a successful tool call" rule. X17, where the agent correctly asked for clarification, therefore failed. The check was fixed, a test was added, and the saved answers were re-scored (`eval_20261203T065404Z_rescored.json`). The original results file is unchanged.

**Main finding.** "First/last merged" list questions were wrong in 6 of 8 live runs (X11, X12, plus three repeats each). List mode selects the earliest-*created* PRs, and the model presents them as merge-ordered.

## 2026-12-03 — Phase 2, Milestones 2–4

**Bug A: merge-order lists** (commit `64b7809`).
- Regression test `tests/test_merge_order.py` fails on the original code (`[1, 2, 3] != [4, 5, 6]`) and passes after the fix.
- Live check: X11 and X12, 3 runs each, all 6 list the verified PRs (`evaluation/results/extended/phase2/eval_20261203T0750*`). They are still scored `partial` because Bug B was not yet fixed at that commit.

**Bug B: list completeness** (commit `3f2f204`).
- `complete` now means "exactly what was requested". `truncated` is replaced by `more_records_exist`.
- Regression tests: `tests/test_list_completeness.py`.

**Feature: adaptive merge-date splitting** (commit `8380cbf`).
- New module `retrieval.py`, with 17 tests.
- Live check, X04: all 1,394 PRs retrieved in 2 partitions, 17 requests, exact verified ranking (`run_20261203T075620_d2269d`).
- The X04 / case 15 criterion required a "partial" label above 1,000 PRs. It was corrected, with its reason recorded, in `criteria_corrections.json`. Phase 1 keeps 19/22 under the corrected criteria.

**First Phase 2 evaluation, 08:04–08:46 UTC: degraded by a Gemini outage, kept as evidence.**
- Results: `evaluation/results/phase2/eval_20261203T080409Z.json` (16/22 under the original criteria) and `evaluation/results/extended/phase2/eval_20261203T082420Z.json` (15/18).
- The logs show **48** Gemini `503 "This model is currently experiencing high demand"` or `504 "Deadline expired"` errors. The whole Phase 1 evaluation had 2.
- Cases 01, 04, 05, X10 and X15 ended `error` because the model calls failed after their bounded retries. That is an external API failure.
- X16 "passed" only because its model calls failed and `error` is an accepted status for that check. It is **not** counted as evidence of a fix.
- Latency (average 45 s, against 8.7 s in Phase 1) is dominated by the outage and is not comparable.
- Genuine findings in that run:
  - Case 15 returned the exact verified top 5 from all 1,024 PRs.
  - **Case 16 regressed.** Asked to list *all* 128 PRs, the agent requested 10, and the new completeness rule reported that as complete, so the run ended `success`.

**Regression fix** (commit `935151b`).
- List tools gain `all_requested`. When it is true and more records exist, the tool reports the list as incomplete.
- Regression test `test_list_all_with_more_records_than_returned_is_incomplete` fails before the fix and passes after.

**Gemini check after the fix:** 2 of 3 one-word calls still returned 503. The evaluation is re-run automatically once 5 consecutive calls succeed.

**Final Phase 2 evaluation** (08:49 and 09:02 UTC runs, after Gemini passed 5 consecutive health checks):
- `evaluation/results/phase2/eval_20261203T084953Z.json`: baseline 19/22 under the original criteria, **21/22 under the corrected criteria** (0 failed, case 05 unverified pending manual review).
- `evaluation/results/extended/phase2/eval_20261203T090227Z.json`: exploratory 16/18, **17/18 corrected** (X16 unfixed).
- Phase 1 under the same corrected criteria: 19/22 and 16/18.
- Gemini still produced 16 failures and retries in the baseline run. Model-call time was 325 s, against 132 s in Phase 1, so no latency comparison is claimed (`docs/improvements.md` §5).

Key run logs are copied, unedited, to `evidence/runs/` after a credential-pattern scan. They still need the author's review before publishing.

## 2026-12-03 — Phase folders in the Streamlit app (found by the author)

**What the author saw.** A question asked in Ask Agent appeared under Run Explorer → **phase1**, and not under phase2.

**Cause.**
- The author's Streamlit process started at 10:54 IST, while `.env` still said `REPOLENS_PHASE=phase1`.
- `.env` was changed to `phase2` when the Phase 2 code began, but `load_dotenv()` does not override variables that are already set.
- The running app therefore kept `phase1`, while Streamlit reloaded the changed modules. Phase 2 code wrote its runs into `logs/phase1/`.

**Scope.**
- A scan of `agent_version` in every log found **7** mismatched runs, all interactive Ask Agent questions between 07:58 and 09:44 UTC.
- No evaluation run was affected, and none of the 7 is cited in any document or results file.
- `logs/phase2`, `logs/extended/phase1` and `logs/extended/phase2` had no mismatches.

**Fix.**
- `config.load_settings` re-reads `.env` with `override=True`.
- The phase now defaults to the running code's `AGENT_VERSION`, and a request for a different phase is refused (it says to check out the tag instead). This also stops `evaluate.py --phase phase1` from filing Phase 2 code under Phase 1.
- Ask Agent shows the code version and the folder that new runs go to.
- Run Explorer and the Dashboard open on the current phase.
- Regression test: `tests/test_logger.py::test_runs_are_filed_under_the_phase_of_the_running_code`.

**Clean-up.**
- The 7 runs were **moved, unedited**, from `logs/phase1/` to `logs/phase2/` (`run_20261203T075838_9a01ab`, `…082736_afdab9`, `…083305_645196`, `…083407_65308a`, `…083552_959b6a`, `…083931_a2ffd1`, `…094425_fc4938`).
- After the move, every run's code version matches its folder: phase1 has 26 runs and phase2 has 51.

**Verified through the app.** Using Streamlit's `AppTest`, a question was submitted in Ask Agent. It was written to `logs/phase2/run_20261203T095000_6fa749.jsonl` and appears first under Run Explorer → phase2.
