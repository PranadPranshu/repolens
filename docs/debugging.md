# Phase 2 debugging log

Two defects were fixed. They were found in live execution logs of the unchanged Phase 1 agent (see `docs/phase1_extended_investigation.md`).
- **Bug A (primary): "first/last merged" PR lists.** Commit `64b7809`.
- **Bug B (secondary): list results labelled partial.** Commit `3f2f204`.

The author has not yet reviewed this document. Places that need the author are marked **[AUTHOR]**.

---

## Bug A: "first/last merged" PR lists selected by creation date (primary)

### 1. Observed symptom

Exploratory case **X12**: *"List the first three PRs merged into pydantic/pydantic in October 2025, in the order they were merged."*

Phase 1 answer (`logs/extended/phase1/run_20261203T070046_22fe15.jsonl` #18):
> "The first three pull requests merged into pydantic/pydantic in October 2025 (2025-10-01 to 2025-10-31), ordered by their merge date, are: 1. #12179 (2025-10-01), 2. #12147 (2025-10-07), 3. #12001 (2025-10-07)."

### 2. Expected behaviour

The verified first three merged are **#12301** (2025-10-01 12:07 UTC), **#12298** (12:21) and **#12302** (12:53). `verify_cases.py --suite extended` found them by enumerating all 71 merged PRs and sorting by `merged_at`. You can check them on GitHub: [pydantic merged PRs, October 2025](https://github.com/search?q=repo%3Apydantic%2Fpydantic+is%3Apr+is%3Amerged+merged%3A2025-10-01..2025-10-31&type=pullrequests).

### 3. Actual behaviour, and how often

The question was run 4 times for X12 and 4 times for the mirror question X11 ("three most recently merged"), all with the unchanged Phase 1 agent. **6 of 8 answers were wrong.**

| Run | Listed | Verified | Correct? |
|---|---|---|---|
| X12 `run_20261203T070046_22fe15` | 12179, 12147, 12001 | 12301, 12298, 12302 | no |
| X12 `run_20261203T070618_c7425e` | 12179, 12147, 12001 | | no |
| X12 `run_20261203T070933_e2c02f` | 12301, 12298, 12179 | | no |
| X12 `run_20261203T071047_5e967e` | 12179, 12147, 12001 | | no |
| X11 `run_20261203T070023_bf8b99` | 14266, 14257, 14256 | 14266, 14257, 14256 | yes |
| X11 `run_20261203T070457_184a6f` | 14266, 14257, 14256 | | yes |
| X11 `run_20261203T070743_9e85f7` | 12942, 14036, 13936 | | no |
| X11 `run_20261203T071016_443553` | 12942, 14036, 13936 | | no |

All eight are in `logs/extended/phase1/`, and the results files are in `evaluation/results/extended/phase1/`.

### 4. Initial hypotheses (as actually considered)

X11 and X12 were written to probe sorting (brief §3.4, item 7). Their questions were chosen after reading `tools.search_merged_prs`, which sorted list results by creation date, so hypothesis H3 existed **before** the runs. The verifier therefore also recorded `first_by_creation_date` for comparison.

When X12 failed, these were checked:
- **H1 – the expected answer was wrong or stale.** The scorer's message mentioned "mutable data".
- **H2 – the model chose the wrong tool or arguments.**
- **H3 – the tool returns the earliest-*created* PRs, not the earliest-*merged*.**
- **H4 – the tool output was right and the model misreported it.**

### 5. Evidence for and against each hypothesis

| Hypothesis | Evidence | Verdict |
|---|---|---|
| H1 | Merged PRs in a closed past month do not change. The verifier's evidence lists `merged_at` for #12301, #12298 and #12302, all on 2025-10-01 between 12:07 and 12:53, and records that the first three by creation date are 12001, 12147 and 12179, exactly the agent's answer. The scorer's "mutable data" note is a generic suffix of the `ordered_list` check. | **Rejected** |
| H2 | #7 `tool_call_started`: `search_merged_prs`, `mode: "list"`, `limit: 3`, correct dates. This is the only tool that can list merged PRs, and it had no ordering argument. | **Rejected**: the model could not have asked for anything better |
| H3 | #13 `tool_call_completed`: `ordering: "PR creation date ascending (GitHub sort=created, order=asc)"`. The records were #12001 (merged 10-07 14:26), #12147 (10-07 14:07) and #12179 (10-01 19:46). The code (`tools.py`, Phase 1) calls `client.search_issues(query, per_page=args.limit, max_pages=1, sort="created", order="asc")`. | **Confirmed** |
| H4 | The model re-sorted the three records it received by `merged_at` and called them "ordered by their merge date". The `ordering` field said creation date, and the only warning was `"Limited list: 3 of 71 matching PRs returned."` The two correct X11 runs happened because the model chose to fetch all 40 records (`limit: 50`, #22 in `run_20261203T070023_bf8b99`) and sorted them itself. | **Contributing**: the model filled a gap that the tool should not have left |

### 6. Confirmed root cause

`search_merged_prs` filters by **merge** date but chooses **which** records to return by **creation** date. GitHub search can sort by `created`, `updated`, `comments` and `reactions`, but not by merge date. Taking the first `limit` results of that sort therefore returns the earliest-created PRs.

No argument let the model ask for "first/last merged". The tool's warnings did not say that the selection is unrelated to merge order. The model then performed the selection itself on an unrepresentative subset and presented the result as fact.

Original code: `evidence/phase2/search_merged_prs_before_fix.py`, from `git show 1ac8b6d:tools.py`, lines 100–138.

### 7. Alternative fixes considered

| Alternative | Why rejected |
|---|---|
| Add a prompt rule such as "don't claim merge order" | Not enforceable. It relies on the model, and it leaves the user with no correct answer. |
| Refuse "first/last merged" questions | Safe, but removes a useful, answerable capability. |
| Sort by `updated` instead of `created` | Still not merge order: PRs are updated after merging (labels, comments). |
| Ask GitHub to sort by merge date | The search API does not support it. |
| Let the model fetch everything and sort it (what happened in the 2 correct runs) | Nondeterministic, uses more tokens, and the brief requires Python to do the calculations. |

### 8. Chosen fix and justification

Commit `64b7809`, in `tools.py`, `schemas.py` and `prompts.py`:
- `SearchMergedPRsInput.order`: `"merged_asc"` (earliest merged first, the default) or `"merged_desc"` (most recently merged first).
- List mode retrieves the **whole** matching population with the existing pagination. From commit `8380cbf` onwards it uses `retrieval.collect_merged_prs`, so this also works beyond 1,000 PRs.
- `select_by_merge_time()` sorts by `(merged_at, number)` in **Python** and returns the first `limit`. Ties are broken deterministically by PR number.
- `ordering` states the true basis, for example *"merge time, earliest merged first (sorted in Python over 71 of 71 matching PRs)"*.
- If the population cannot be fully retrieved, the list is marked `complete=false` with the warning *"this may not be the true … selection. Report it as partial."*
- The system prompt tells the model not to select or re-order records itself, and to use `order`.

**Why this approach:** it is deterministic and enforced in code, not left to the model.

**Cost:** list mode now downloads every matching PR, at one request per 100 PRs. X12 needs 1 page (71 PRs). Case 16 needs 2 pages (128 PRs). Fixed code: `evidence/phase2/search_merged_prs_after_fix.py`.

### 9. Verification

**Regression test:** `tests/test_merge_order.py`.
- It uses synthetic PRs whose creation order differs from their merge order, served by `tests/fakes.py::SearchSimulator`, which filters by merge date, sorts by creation date and paginates like GitHub.
- **Before the fix**, run on commit `ed3c85e` (the original list-mode code): `AssertionError: the first three MERGED PRs are 4, 5, 6; the first three CREATED are 1, 2, 3 — assert [1, 2, 3] == [4, 5, 6]`. Full output: `evidence/phase2/regression_before_fix.txt`.
- **After the fix:** both tests pass, and the full suite passed (102 tests at that commit). See `evidence/phase2/regression_after_fix.txt`.

**Live runs with the fixed agent:** X11 and X12, 3 times each, at commit `64b7809`, saved in `evaluation/results/extended/phase2/eval_20261203T0750*Z`, `…075103Z` and `…075202Z`.
- All **6 of 6** listed the verified PRs in the verified order. Example: `run_20261203T075039_a29563` #7 called `order: "merged_asc"` and #13 reported *"merge time, earliest merged first (sorted in Python over 71 of 71 matching PRs)"*, listing **12301, 12298, 12302**.
- They were still scored "fail" at that commit, with status `partial`. The reason was Bug B, below, which had not been fixed yet.
- After both fixes, see the Phase 2 evaluation in `docs/improvements.md` §5 and `docs/submission_evidence.md`.

**Remaining limitations:**
- List mode costs more requests than before.
- If more than 1,000 PRs fall on a single day, the selection cannot be exact, and it is labelled partial.
- The model must still pass the right `order`. In every live run it did, but that remains model behaviour.

---

## Bug B: list results labelled "partial" when the requested number was returned

### 1–3. Symptom, expected behaviour, actual behaviour

Baseline cases **04**, **05** and **10** asked for five items and received five correct items, but the runs ended with status `partial`. These three cases account for three of the four Phase 1 failures.

Evidence from case 04 (`logs/phase1/run_20261203T032204_594397.jsonl`):
- #13: `complete: false, truncated: true`, warning `"Limited list: 5 of 40 matching PRs returned."`
- #24: status `partial`, limitation `"Limited list: 5 of 40 matching PRs returned."`

Case 10 (`run_20261203T032348_40903f` #13) is the same, with *"Limited list: 5 of 63 matching issues returned."*

### 4–5. Hypotheses and evidence

- **The model misread a correct tool output.** Rejected. The tool itself said `complete: false`, and the system prompt instructs: "If a tool reports complete=false, truncated=true … say so explicitly". The model followed the instructions.
- **The data was incomplete.** Rejected. All five items are in the verified population, and case 10's order matches exactly.
- **The flags measure the wrong thing.** Confirmed. The Phase 1 code set `complete = len(records) >= total_count` and `truncated = len(records) < total_count`, comparing the list with the whole population (40) instead of the number requested (5).

### 6. Root cause

The completeness semantics were wrong in `tools.search_merged_prs` and `tools.search_issues`.

### 7. Alternatives considered

- **Only reword the prompt ("truncated is fine for list N").** This leaves a misleading `truncated: true` in the data and relies on the model.
- **Change the evaluation criterion so "partial" passes for lists.** Rejected: the brief forbids changing criteria merely to improve the score, and "list five" really is fully answered by five items.

### 8. Chosen fix

Commit `3f2f204`:
- **`complete`:** now means *"exactly what was requested"*: `min(limit, total)` records, correctly chosen.
- **`more_records_exist`:** replaces `truncated` and is informational only.
- **`list_completeness()`:** a new function that computes both flags and the warning text. A shortfall, such as GitHub's timeout flag, is still reported as `Limited list …`.
- **Prompts:** a list of N is a full answer unless the user asked for **all** records.

### 9. Verification

**Regression tests:** `tests/test_list_completeness.py`.
- Before the fix, 2 of the 3 tests fail with `assert False is True` on `.complete`; see `evidence/phase2/list_completeness_before_fix.txt`.
- The third test, "a shortfall is still incomplete", passes before and after, which shows that the fix did not hide genuine shortfalls.
- After the fix, all 3 pass; see `evidence/phase2/list_completeness_after_fix.txt`.

**Live:** see the Phase 2 evaluation (cases 04, 05, 10, 16, X11, X12) in `docs/improvements.md` §5.

**Remaining limitation:** "list all" versus "list N" is decided by the model. Case 16 ("list all …", 128 PRs with a 50-record maximum) must still be reported as partial, and that relies on the prompt.

**[AUTHOR]** Add what you personally checked, for example re-running the regression tests or opening the GitHub link, if and only if you did it.
