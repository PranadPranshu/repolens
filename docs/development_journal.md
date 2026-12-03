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
