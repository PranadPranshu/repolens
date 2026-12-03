# AI assistance record

## Where a coding assistant was used

Claude Code (Anthropic's CLI coding agent) implemented Phase 1 from the written specification on 2026-12-03, and the Phase 2 investigation, fixes, feature, evaluation and documentation on the same day:
- The repository layout and all modules.
- The tests.
- The evaluation cases, `verify_cases.py` and `evaluate.py`.
- The Streamlit app.
- The documentation in `docs/`.

It also ran the commands recorded in `development_journal.md`: Python installation, the test runs, the live GitHub smoke test and the ground-truth verification.

## Actual incorrect or flawed output from the assistant, and how it was found

| Issue | How discovered | Resolution |
|---|---|---|
| `redact()` replaced the boolean `gemini_api_key: true` presence flag with `[REDACTED]`, which hid whether a key was configured | Failing test `tests/test_logger.py::test_secrets_redacted_from_logs` | Only string values under credential keys are redacted |
| First version of `verify_cases.py` enumerated every date range one day per search, which needed hundreds of search requests at 10/minute | The assistant's own review of the request budget before running it | Day-splitting is used only for populations above 1,000 |
| In count mode the search tools returned `truncated=true` / `complete=false` for any non-zero count (zero records returned compared with the total), so a correct count was reported as `partial` | The first live smoke run, `run_20261203T031639_d1d0ab` | Count mode now returns `complete=null`, `truncated=false`; regression test added |
| Recommended `gemini-2.5-flash-lite` from the docs; the live API rejects it for new users (HTTP 404) | First call with the author's key | Switched to `gemini-3.1-flash-lite`, after a one-call test of the candidate models |
| The Run Explorer's run list was cached under a parameter named `_mtime`; Streamlit does not hash underscore-prefixed parameters, so new runs never appeared | The author: a run they had just made was missing from Run Explorer | The cache key is now a hashed parameter covering every run file's name, size and modification time |
| Run start times were shown in UTC without saying so | The author noticed the times did not match their clock | Times are shown in local time with the zone named |
| The new exploratory `date_order` scoring check failed X17, where the agent correctly asked for clarification, because it kept the generic "needs a tool call" rule | Reading the X17 log after the exploratory run: the agent's answer was right | Rule fixed, test added, saved answers re-scored into a separate file; the original results file was kept |
| First version of `evaluate.py --rescore` crashed: `--phase` was still required, and `Path.relative_to` failed on a relative path | Running it | Fixed before any results were relied on |
| While rewriting two tests for adaptive retrieval, a text-slicing edit also deleted two unrelated tests in `tests/test_tools.py` (`test_canonical_repository_name_used_in_query`, `test_zero_results_are_reported_as_successful_empty_search`) | The test count dropped from 105 to 103 | Both tests restored from git; count back to 105 |
| An adaptive-retrieval test expected 15 HTTP requests for 1,395 PRs; the correct number is 16 (1 inspection page + 8 + 7 pages) | The test failed; a debug run showed the code was right and the expectation wrong | Test corrected, with the arithmetic in a comment |
| The extended X04 and baseline case 15 criteria (`partial_ranking`) required a 'partial' label whenever more than 1,000 PRs match, so an exact ranking from the new feature would score as a failure | The first live Phase 2 run of X04 returned the verified ranking but was scored 'fail' | Corrected criterion (`exact_or_labelled_partial_ranking`) recorded with its reason in `criteria_corrections.json`, applied to Phase 1 and Phase 2 alike; original criteria and scores kept |
| The list-completeness fix (Bug B) made a short list count as complete even when the user asked for **all** records, and its warning text ("not a retrieval shortfall") encouraged the model to call it success: a regression on case 16 | The first Phase 2 evaluation (`run_20261203T081642_4e9ca2`) | `all_requested` flag plus regression test (commit `935151b`); case 16 passes in the final run |
| When starting Phase 2, the assistant switched `REPOLENS_PHASE` in `.env` without noticing that a long-running Streamlit process keeps the old value (`load_dotenv` does not override). Phase 2 code filed 7 interactive runs under `logs/phase1/` | The author: a new question appeared under phase1 in Run Explorer | The phase now follows the running code's version; mismatched requests are refused; the 7 runs were moved unedited to `logs/phase2/`; regression test added |
| Repository validators were first written as `field_validator(...)(classmethod(lambda ...))`, which is valid but hard to read | The assistant's own review | Replaced with an `Annotated[str, AfterValidator(...)]` type |

## Assistant claims that are unverified

- No latency improvement or regression attributable to Phase 2 is established. The Phase 2 runs coincided with Gemini overload (503/504), and no repeated comparable runs were made.
- Case 05's theme summary has not been judged by a human.

- The live Gemini path (planning, tool loop, thought signatures, structured finalisation) has worked end to end with `gemini-3.1-flash-lite` in the smoke runs and the 22-case Phase 1 evaluation (`eval_20261203T032117Z`). Results on other models or dates are untested.

## Review by the author

_To be completed by the author: what you personally reviewed, verified or changed. Do not list anything you have not actually done._
