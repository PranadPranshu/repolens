# AI assistance record

## Where a coding assistant was used

Claude Code (Anthropic's CLI coding agent) implemented Phase 1 from the written specification on 2026-12-03:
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
| Repository validators were first written as `field_validator(...)(classmethod(lambda ...))`, which is valid but hard to read | The assistant's own review | Replaced with an `Annotated[str, AfterValidator(...)]` type |

## Assistant claims that are unverified

- The live Gemini path (planning, tool loop, thought signatures, structured finalisation) has worked end to end with `gemini-3.1-flash-lite` in the smoke runs and the 22-case Phase 1 evaluation (`eval_20261203T032117Z`). Results on other models or dates are untested.

## Review by the author

_To be completed by the author: what you personally reviewed, verified or changed. Do not list anything you have not actually done._
