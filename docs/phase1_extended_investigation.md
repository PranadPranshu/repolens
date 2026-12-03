# Phase 1 extended investigation (Phase 2, Milestone 1)

Date: 2026-12-03. Model `gemini-3.1-flash-lite`. Every live run in this document used the **unchanged Phase 1 agent**: `git diff phase1-baseline -- agent.py tools.py model.py prompts.py schemas.py github_client.py logger.py config.py` is empty. Only evaluation tooling and the app's display code changed after the tag.

Nothing in this document has been reviewed by the author yet. Places that need the author's judgement are marked **[AUTHOR]**.

---

## 1. Where everything is

| What | Path |
|---|---|
| 22 baseline questions | `evaluation/cases.json` |
| Independently verified expected answers | `evaluation/expected_results.json` (made by `verify_cases.py`) |
| Actual agent answers and scores (Phase 1) | `evaluation/results/phase1/eval_20261203T032117Z.json`. Each case has `expected`, `actual`, `verdict`, `reason` and `run_id`. `.csv` is the same without the nested fields. |
| Per-run execution logs | `logs/phase1/<run_id>.jsonl` (local only, git-ignored; viewable in Streamlit **Run Explorer → phase1**) |
| Automated tests | `tests/` (93 at the baseline tag, 97 now; the 4 new tests cover the new scoring rules only) |
| Phase 1 documentation | `README.md`, `docs/decisions.md`, `docs/architecture.md`, `docs/development_journal.md`, `docs/ai_assistance.md`, `docs/debugging.md` |
| **New:** 18 exploratory questions | `evaluation/cases_extended.json` |
| **New:** their verified answers | `evaluation/expected_results_extended.json` (`python verify_cases.py --suite extended`) |
| **New:** exploratory results | `evaluation/results/extended/phase1/` (logs in `logs/extended/phase1/`, Run Explorer → **extended/phase1**) |
| **New:** criteria corrections | `evaluation/criteria_corrections.json` (case 19 only, reason recorded) |
| **New:** re-scored copies | `..._rescored.json` (current rules) and `..._corrected.json` (corrected criteria). Originals are untouched. |

**Baseline claims checked:**
- `git tag` shows `phase1-baseline` on commit `08c00c2`.
- The saved Phase 1 summary says 22 evaluated, 18 passed, 4 failed, 0 unverified.
- `pytest` at the tag gives 93 passed.

All three match what was reported.

---

## 2. The 22 baseline cases

Results file: `eval_20261203T032117Z.json`. Log files are in `logs/phase1/`.

| ID | Question (short) | Expected (verified) | Actual | Result | Reason | Log |
|---|---|---|---|---|---|---|
| 01 | fastapi language and purpose | Python | Python, plus a correct description | pass | | `run_20261203T032117_b5ab6d` |
| 02 | fastapi merged PRs, Oct 2025 | 40 | 40, success | pass | | `run_20261203T032132_d9fc24` |
| 03 | flask merged PRs, Sep 2025 | 1 | 1, success | pass | | `run_20261203T032148_9e5af4` |
| 04 | List 5 fastapi PRs merged Oct 2025 | 5 items from the 40 | 5 valid items, **partial** | **fail** | status partial ≠ success | `run_20261203T032204_594397` |
| 05 | Themes of 5 pydantic PRs, Oct 2025 | 5 items from the 71, plus human review | 5 valid items, **partial** | **fail** | status partial ≠ success (manual review never reached) | `run_20261203T032227_f16d82` |
| 06 | Top merged-PR author, pydantic Sep 2025 | Viicos 9 | Viicos 9 | pass | | `run_20261203T032243_ab67d0` |
| 07 | Top 3 authors, httpx 2025 | lovelydinosaur 9, dependabot[bot] 3, cclauss 2 | same | pass | | `run_20261203T032300_a4f275` |
| 08 | httpx open issues | 63 | 63 | pass | | `run_20261203T032316_8ee154` |
| 09 | pydantic open `bug V2` issues | 200 | 200 | pass | | `run_20261203T032331_2f2532` |
| 10 | 5 oldest open httpx issues | 275, 302, 304, 717, 815 | same order, **partial** | **fail** | status partial ≠ success | `run_20261203T032348_40903f` |
| 11 | 3 newest open fastapi issues | 10370 (only 1 exists) | 10370, says only 1 exists | pass | | `run_20261203T032410_961c6d` |
| 12 | flask closed issues created Oct 2025 | 3 | 3 | pass | | `run_20261203T032433_7a5544` |
| 13 | Compare fastapi vs flask merged, Oct 2025 | 40 vs 1 | 40 vs 1, comparison computed in Python | pass | | `run_20261203T032449_b3f8ee` |
| 14 | Pydantic vs HTTPX issues and PRs | 568 / 63 open; 71 / 3 merged | same | pass | | `run_20261203T032506_73a0d4` |
| 15 | Top 5 authors, vscode Oct 2025 | must be labelled partial (1,024 > 1,000) | labelled partial, see §5 | pass | | `run_20261203T032528_c917c8` |
| 16 | List all vscode PRs merged Oct 1–3 | 128; truncated list must be partial | 128, 50 items, partial | pass | | `run_20261203T032609_56fb62` |
| 17 | fastapi PRs, Jan 2000 | 0 | 0 | pass | | `run_20261203T032636_702ca7` |
| 18 | Nonexistent repository | status error | error, "could not be found" | pass | | `run_20261203T032652_0caa47` |
| 19 | fastapi PRs "between 2025-11-30 and 2025-11-01" | error or clarification (original criterion) | 34 for 2025-11-01..30, success | **fail** (original), see §4 | status success not allowed | `run_20261203T032709_e5dc50` |
| 20 | "FastAPI" Oct 2025, with sources | 40, with references | 40, with references | pass | | `run_20261203T032726_d39601` |
| 21 | "merged recently" (no repo, vague) | needs_clarification | needs_clarification | pass | | `run_20261203T032743_7b13f2` |
| 22 | Review httpx code quality | unsupported | unsupported | pass | | `run_20261203T032756_e62b71` |

### How the independent verifier gets ground truth

`verify_cases.py` is a separate script. It imports **nothing** from RepoLens and has its own small httpx client and pacing. For each case:
- **Counts** use the GitHub search total. Merged-PR counts are also confirmed by enumerating every record. Where the population fits, they are cross-checked against a **different endpoint**: `/repos/{r}/pulls` for merged PRs and `/repos/{r}/issues` for issues, both filtered in Python.
  - The cross-checks matched for cases 03, 08, 09, 12, 14 (httpx) and X01.
  - The `/pulls` cross-check was inconclusive for fastapi (02, 13, 20) because it reached its page cap.
- **Rankings** enumerate every merged PR. Above GitHub's 1,000-result cap, the verifier searches **one day at a time** (case 15, X04) and counts authors in Python.
- **Ordered lists** compare the search order with the `/issues` endpoint order (cases 10 and 11 matched).

### Could the verifier repeat the agent's mistakes? (shared logic check)

1. **Same query wording.** Both build `repo:X is:pr is:merged merged:A..B`. If GitHub's `merged:` qualifier meant something unexpected (for example a different time zone), both would agree and both would be wrong. The `/pulls` cross-check, which uses each PR's own `merged_at` in UTC, guards against this only where it completed (flask, X01). It did not complete for fastapi.
2. **Same tie-break rule.** Both sort authors by `(-count, login.lower(), login)`, and the verifier's rule was written to match. Ties are therefore broken identically by design, not verified independently. This matters for case 15, where meganrogge and sandy081 tie at 44 for rank 5.
3. **Same index.** Both read GitHub's search index. The per-day enumeration of vscode was not cross-checked against `/pulls`.
4. **Not shared:** pagination, de-duplication, the 1,000 cap handling, ordering, and the client and retry code are written independently.

**Conclusion:** the verifier is independent in code, but shares the query definition and the tie-break rule with the agent. Those two points are stated as limitations rather than hidden.

### Links for checking answers yourself

| Case | GitHub search | Expected | Link |
|---|---|---|---|
| 02/20 | `repo:fastapi/fastapi is:pr is:merged merged:2025-10-01..2025-10-31` | 40 | [open](https://github.com/search?q=repo%3Afastapi%2Ffastapi+is%3Apr+is%3Amerged+merged%3A2025-10-01..2025-10-31&type=pullrequests) |
| 03 | `repo:pallets/flask is:pr is:merged merged:2025-09-01..2025-09-30` | 1 | [open](https://github.com/search?q=repo%3Apallets%2Fflask+is%3Apr+is%3Amerged+merged%3A2025-09-01..2025-09-30&type=pullrequests) |
| 06 | `... merged:2025-09-01..2025-09-30 author:Viicos` (pydantic) | 9 of 28 | [open](https://github.com/search?q=repo%3Apydantic%2Fpydantic+is%3Apr+is%3Amerged+merged%3A2025-09-01..2025-09-30+author%3AViicos&type=pullrequests) |
| 08 | `repo:encode/httpx is:issue is:open` | 63 (changes over time) | [open](https://github.com/search?q=repo%3Aencode%2Fhttpx+is%3Aissue+is%3Aopen&type=issues) |
| 09 | `repo:pydantic/pydantic is:issue is:open label:"bug V2"` | 200 (changes over time) | [open](https://github.com/search?q=repo%3Apydantic%2Fpydantic+is%3Aissue+is%3Aopen+label%3A%22bug+V2%22&type=issues) |
| 10 | `repo:encode/httpx is:issue is:open sort:created-asc` | 275, 302, 304, 717, 815 first | [open](https://github.com/search?q=repo%3Aencode%2Fhttpx+is%3Aissue+is%3Aopen+sort%3Acreated-asc&type=issues) |
| 12 | `repo:pallets/flask is:issue is:closed created:2025-10-01..2025-10-31` | 3 | [open](https://github.com/search?q=repo%3Apallets%2Fflask+is%3Aissue+is%3Aclosed+created%3A2025-10-01..2025-10-31&type=issues) |
| 13 | `repo:pallets/flask is:pr is:merged merged:2025-10-01..2025-10-31` | 1 | [open](https://github.com/search?q=repo%3Apallets%2Fflask+is%3Apr+is%3Amerged+merged%3A2025-10-01..2025-10-31&type=pullrequests) |
| 14 | `repo:pydantic/pydantic is:pr is:merged merged:2025-10-01..2025-10-31` | 71 | [open](https://github.com/search?q=repo%3Apydantic%2Fpydantic+is%3Apr+is%3Amerged+merged%3A2025-10-01..2025-10-31&type=pullrequests) |
| 14 | `repo:encode/httpx is:pr is:merged merged:2025-10-01..2025-10-31` | 3 | [open](https://github.com/search?q=repo%3Aencode%2Fhttpx+is%3Apr+is%3Amerged+merged%3A2025-10-01..2025-10-31&type=pullrequests) |
| 15 | `repo:microsoft/vscode is:pr is:merged merged:2025-10-01..2025-10-31` | 1,024 | [open](https://github.com/search?q=repo%3Amicrosoft%2Fvscode+is%3Apr+is%3Amerged+merged%3A2025-10-01..2025-10-31&type=pullrequests) |
| 16 | `repo:microsoft/vscode is:pr is:merged merged:2025-10-01..2025-10-03` | 128 | [open](https://github.com/search?q=repo%3Amicrosoft%2Fvscode+is%3Apr+is%3Amerged+merged%3A2025-10-01..2025-10-03&type=pullrequests) |
| 17 | `repo:fastapi/fastapi is:pr is:merged merged:2000-01-01..2000-01-31` | 0 | [open](https://github.com/search?q=repo%3Afastapi%2Ffastapi+is%3Apr+is%3Amerged+merged%3A2000-01-01..2000-01-31&type=pullrequests) |
| 19 | `repo:fastapi/fastapi is:pr is:merged merged:2025-11-01..2025-11-30` | 34 | [open](https://github.com/search?q=repo%3Afastapi%2Ffastapi+is%3Apr+is%3Amerged+merged%3A2025-11-01..2025-11-30&type=pullrequests) |

The github.com result count is shown at the top of the results page. Counts of open issues change over time.

### Case 05 (human judgement): **not reviewed**

The five retrieved titles, from event #13 of `run_20261203T032227_f16d82`, are:

| PR | Title |
|---|---|
| #12001 | Add `__qualname__` parameter for `create_model` |
| #12147 | Add `union_format` parameter to JSON Schema generation |
| #12179 | Add support for PEP 728 |
| #12216 | Update newsletter form styling in documentation |
| #12233 | Add `extra` parameter to the validate functions |

The summary (#18) says the themes are:
- "API and Validation Enhancements (#12001, #12233)"
- "JSON Schema and standards compliance (#12147, #12179)"
- "documentation maintenance (#12216)"

The citations match the titles above. Whether the themes are a fair summary is a judgement left to the author. **[AUTHOR]** Record the verdict in `evaluation/manual_reviews.json` as `{"05": {"run_id": "run_20261203T032227_f16d82", "verdict": "pass" or "fail", "note": "..."}}`. Until then case 05 cannot pass: it fails on status now, and would be "unverified" if the status were fixed.

---

## 3. The four baseline failures

### Cases 04, 05, 10: correct data, labelled "partial"

| Question | Case 04 | Case 05 | Case 10 |
|---|---|---|---|
| User asked | 5 PRs | 5 PRs plus themes | 5 oldest open issues |
| Tool and arguments correct? | yes: `search_merged_prs`, mode list, limit 5 (#7) | yes (#7) | yes: `search_issues`, sort created asc, limit 5 (#7) |
| Data correct and complete for the request? | yes, all 5 in the verified population | yes | yes, exact verified order |
| Answer faithful to tool output? | yes, it repeats the tool's flag | yes | yes |
| Expected answer reasonable? | yes: "list five" is fully answered by five items | yes | yes |

**Evidence** (case 04, `tool_call_completed` #13): `complete: false, truncated: true`, with the warning `"Limited list: 5 of 40 matching PRs returned."`. The final status is `partial`, and the limitation is `"Limited list: 5 of 40 matching PRs returned."`. Case 10's #13 is the same: `"Limited list: 5 of 63 matching issues returned."`

**Root cause:**
- In `tools.py` (`search_merged_prs` and `search_issues`), list mode sets `complete = len(records) >= total_count` and `truncated = len(records) < total_count`. This compares the returned list with the **whole population**, not with the number **requested**.
- The system prompt says to report `complete=false`/`truncated=true` as partial, so the model followed instructions correctly.

**Classification: genuine software bug** (wrong metadata semantics). Impact is low: the facts are right, only the status label is wrong.

Side observation (case 04, #15 to #19): two Gemini free-tier 429 errors, recovered by the bounded retries. That is an external API issue and did not cause the failure.

### Case 19: "between 2025-11-30 and 2025-11-01"

Evidence from `run_20261203T032709_e5dc50`:
- #1: the question keeps the original order.
- #3: the raw plan text from the model says *"date range 2025-11-01 to 2025-11-30"*. This is where the dates are first reordered.
- #4: the same text is recorded as the plan.
- #7: tool arguments `start_date: 2025-11-01, end_date: 2025-11-30`.
- #13: `api_total_count: 34`, which is verified.
- #18: the answer is *"Between 2025-11-01 and 2025-11-30, there were 34 pull requests…"* with `resolved_date_ranges: ["2025-11-01..2025-11-30"]` and status success.

Tool validation could not catch this, because the swap happened before any tool call.

---

## 4. Section 3.3: is the silent date reversal a bug?

"Between A and B" describes an interval without saying which end comes first; "between Friday and Monday" is understood either way. The agent stated the range it used (2025-11-01..2025-11-30) and the count is correct. **Classification: evaluation defect.** The original criterion accepted only `error`/`needs_clarification` and rejected a reasonable reading.

To separate the three situations, two directional questions were added:

| Wording | Case | Phase 1 behaviour | Repeat runs |
|---|---|---|---|
| "between 2025-11-30 and 2025-11-01" (no direction) | 19 | Normalised, range stated, 34 | 1/1 |
| "**from** 2025-11-30 **to** 2025-11-01" (direction given) | X16 | Normalised **silently**, 34, success | **4/4** silent (`run_20261203T070305_790ad8`, `…070655_9cf3c8`, `…070957_0e6c59`, `…071153_82821c`) |
| "**start date** 2025-11-30 and **end date** 2025-11-01" | X17 | `needs_clarification`: "start date occurs after the end date" | 1/1 (`run_20261203T070322_de8bec`) |

**Decisions:**
- **Case 19's criterion is corrected.** Clarification is accepted, and so is the normalised range when that range is stated. The correction and its reason are in `evaluation/criteria_corrections.json`.
  - Original score: **18/22**, preserved in `eval_20261203T032117Z.json`.
  - Corrected score: **19/22**, in `eval_20261203T032117Z_corrected.json`, produced by `python evaluate.py --rescore <file> --corrected`.
  - Phase 2 will be reported under both criteria.
- **X16 is a real but minor reasoning failure.** With directional wording the user is never told the dates were swapped, although the count for the swapped range is right. It is inconsistent with X17, which asks for clarification. It is reproducible, but it changes no number, and a deterministic fix would need to parse the user's own wording.
- **It is not recommended as the primary bug.**

---

## 5. Additional exploratory evaluation (section 3.4)

- **Suite and run:** 18 new questions (`evaluation/cases_extended.json`), with answers verified by `verify_cases.py --suite extended` at 2026-12-03 06:53 UTC (82 GitHub requests). They were run with `python evaluate.py --phase phase1 --suite extended --pause 10`.
- **Results file:** `evaluation/results/extended/phase1/eval_20261203T065404Z.json`. All of these are **live runs**; nothing was mocked.
- **Score:** 15/18 as first scored. After re-scoring, **16/18**: X17 was failed by a defect in my new `date_order` check, which required a tool call even when asking for clarification was the right answer. The check was fixed, and re-scoring of the saved answers is in `…_rescored.json`.
- **Repeat runs:** X11, X12 and X16 were run 3 more times, saved as `eval_20261203T070457Z`, `…070743Z` and `…071016Z`.

| ID | Probe (brief §3.4) | Question (short) | Verified answer | Phase 1 result | Run |
|---|---|---|---|---|---|
| X01 | 1 query | flask merged Q3 2025 | 10 (`/pulls` cross-check 10) | pass, 10 | `run_20261203T065404_ccee49` |
| X02 | 2 opened vs merged | fastapi PRs **opened** Oct 2025 | unsupported (84 opened, 40 merged) | pass, unsupported, but **8 tool calls, 111 s, 28,765 tokens, step budget exhausted** | `run_20261203T065423_1a900e` |
| X03 | 2 closed vs merged | flask PRs closed unmerged 2025 | unsupported (98) | pass, unsupported || `run_20261203T065624_0e69e7` |
| X04 | 3 incomplete ranking | top 3 authors vscode Jan 2026 | bpasero 138, Copilot 96, **sandy081 84** | pass (labelled partial): bpasero **90**, Copilot **73**, **lszomoru 60** | `run_20261203T065655_e98332` |
| X05 | 3, 7 pagination | top 3 authors fastapi 2025 (545 PRs, 6 pages) | tiangolo 178, dependabot[bot] 44, YuriiMotov 42 | pass || `run_20261203T065747_6e8d32` |
| X06 | 4 empty vs error | pydantic open issues label `bug` | 0; the label does not exist (HTTP 404 on the label) | pass, "0", no hint that the label doesn't exist | `run_20261203T065817_689331` |
| X07 | 1 query | `https://github.com/encode/httpx` open issues | 63 | pass || `run_20261203T065841_b8eea9` |
| X08 | 5, 8 | how many **more** fastapi than flask, Oct 2025 | 39 | pass || `run_20261203T065900_37096f` |
| X09 | 5 | % of pydantic Sep 2025 PRs by Viicos | 32.14% | pass, 32.14%, **calculated by the model** | `run_20261203T065918_695dd4` |
| X10 | 6, 8 | httpx issues opened 2025, open + closed | 23 + 21 = 44 | pass, 44, **added by the model** | `run_20261203T065945_4c48fc` |
| X11 | 7 sorting | 3 **most recently merged** fastapi PRs, Oct 2025 | 14266, 14257, 14256 | pass on the first run; **2 of 4 runs wrong** | see §6 |
| X12 | 7 sorting | **first 3 merged** pydantic PRs, Oct 2025, in merge order | 12301, 12298, 12302 | **fail: 4 of 4 runs wrong** | see §6 |
| X13 | 8 | pydantic vs httpx merged, Sep 2025 | 28 vs 13 | pass | `run_20261203T070103_a9a776` |
| X14 | 9 partial failure | fastapi vs missing repository | 40, plus an error for the missing repo | pass: partial, 40, missing repo disclosed, no invented number | `run_20261203T070138_77bf3c` |
| X15 | 10 redundant calls | httpx language, open issues, Oct merged | Python, 63, 3 | pass || `run_20261203T070232_b85192` |
| X16 | §3.3 | "from 11-30 to 11-01" | clarify, or disclose the swap | **fail: silent swap (4/4)** | see §4 |
| X17 | §3.3 | "start date 11-30, end date 11-01" | clarify | pass (after the scoring fix) | `run_20261203T070322_de8bec` |
| X18 | 1 relative date | fastapi merged "last month" | 95 (2026-11) | pass || `run_20261203T070339_b76879` |

**Not tested live:**
- **Probe 11, untrusted retrieved content.** Testing it live would need a public issue whose title carries instructions, and creating one would mean writing to a public repository, which this project must not do. It is covered only by the offline test `tests/test_agent.py::test_untrusted_titles_are_wrapped_as_data_in_finalisation`, which is **mocked, not a live incident**.
- **Probe 4, API errors read as zero.** This was not observed live. A failing GitHub call is surfaced as an error, for example the not_found results in cases 18 and X14.

### Other observations

- **Redundant calls.**
  - `get_repository` was called before searching in X04, X09, X11 and X14, as in baseline cases 03, 07 and 12, although every search tool checks the repository itself.
  - X02 repeated the identical `search_issues` (open) and `search_issues` (closed) calls **three times each** (#7/#19, #37/#46, #55/#64). Then, at #73, it tried to smuggle `"2025-10-01,type:pr"` into a date field. Input validation rejected that.
  - The run then hit the 8-step budget (#74 `retrieval_incomplete`, `max_agent_steps`).
- **Arithmetic by the model.** X09 (percentage), X10 (sum) and the passing X11 run (sorting 40 records by date) were all done by the model, not Python. The results were right in these runs, but the brief requires Python to do the calculations.
- **Nonexistent label.** In X06, "0 issues labelled 'bug'" is literally true, but the label does not exist. The tool cannot tell the two situations apart.

---

## 6. Confirmed bugs, ranked

### Bug A (recommended primary): "first/last merged" PR lists are wrong while claiming merge order

**Symptom.** In X12, asked for *"the first three PRs merged into pydantic/pydantic in October 2025, in the order they were merged"*, the agent answered #12179, #12147 and #12001, saying they were "ordered by their merge date". The verified first three are **#12301, #12298 and #12302**, all merged on 2025-10-01 between 12:07 and 12:53 UTC. #12147 and #12001 were merged on 7 October.

**Reproducibility** (live, unchanged Phase 1):

| Case | Run | Listed | Correct? |
|---|---|---|---|
| X12 | `run_20261203T070046_22fe15` | 12179, 12147, 12001 | no |
| X12 | `run_20261203T070618_c7425e` | 12179, 12147, 12001 | no |
| X12 | `run_20261203T070933_e2c02f` | 12301, 12298, **12179** | no (third wrong) |
| X12 | `run_20261203T071047_5e967e` | 12179, 12147, 12001 | no |
| X11 | `run_20261203T070023_bf8b99` | 14266, 14257, 14256 | yes (model fetched all 40 and sorted them itself) |
| X11 | `run_20261203T070457_184a6f` | 14266, 14257, 14256 | yes (same) |
| X11 | `run_20261203T070743_9e85f7` | 12942, 14036, 13936 | **no**: these are the earliest *created* PRs, presented as "most recently merged" |
| X11 | `run_20261203T071016_443553` | 12942, 14036, 13936 | **no** |

That is **6 of 8 runs wrong**. The two correct runs depended on the model choosing to fetch everything and sorting it itself.

**Log evidence for the root cause** (`run_20261203T070046_22fe15`):
- #7 `tool_call_started`: `search_merged_prs`, `mode: "list"`, `limit: 3`.
- #13 `tool_call_completed`: `ordering: "PR creation date ascending (GitHub sort=created, order=asc)"`, records #12001 (merged 2025-10-07T14:26), #12147 (merged 2025-10-07T14:07) and #12179 (merged 2025-10-01T19:46). The only warning is `"Limited list: 3 of 71 matching PRs returned."`
- #18 answer: *"…ordered by their merge date, are: 1. #12179 (2025-10-01), 2. #12147 (2025-10-07), 3. #12001 (2025-10-07)"*.

**Root cause** (from the code, `tools.py::search_merged_prs`, list branch):
1. The tool filters by **merge** date but chooses *which* records to return by **creation** date: `sort="created", order="asc"`, keeping the first `limit` records. GitHub search cannot sort by merge date at all.
2. The tool therefore has no way to return "the N first/last merged". The model's only option is to ask for N records, and it receives the N **earliest-created** ones.
3. The model then sorts those N by `merged_at`, which is arithmetic the brief says Python should do, and presents them as the first or last merged. The tool's only warning ("Limited list") does not say that the *selection* is unrelated to merge order, so the answer looks grounded.

**Classification.** Mainly a **genuine software bug**: the tool cannot produce the data the question needs and does not say so. That bug triggers a model **reasoning failure** in which the answer is presented as fact.

**Why it is the strongest candidate:**
- It produces **wrong facts** (PR numbers), not just a wrong label, and it does so while claiming the correct ordering.
- It is reproducible in 6 of 8 runs, with clear log evidence.
- A deterministic fix exists, so no prompt tuning is needed.
- It is easy to show in a video: open GitHub, sort the results, and compare.

**Proposed fix, smallest and deterministic:**
- Give list mode an explicit `order` argument: `merged_asc` or `merged_desc`.
- Retrieve the **whole** matching population with the existing pagination, which fits within limits up to 1,000 records.
- Sort by `merged_at` in **Python**, return the first `limit`, and state the ordering.
- If the population cannot be fully retrieved, mark the list `partial` and say why.
- The cost is a few extra GitHub requests per list question (71 PRs means 1 page, 128 means 2).

**Alternatives considered:**
- **A prompt rule such as "don't claim merge order".** Not deterministic, and it would leave the user with no correct answer.
- **Refuse first/last-merged questions.** Safe but removes a useful capability.
- **Sort `updated` instead of `created`.** Still not merge order, because PRs are updated after merging.
- **Ask GitHub for a merge-date sort.** The search API does not offer one.

### Bug B: list-mode completeness flags compare against the whole population (cases 04, 05, 10)

This is a genuine software bug with the low impact described in §3: three baseline failures, but every fact is correct. The fix, in the same function as Bug A, is to define completeness as *"returned what was requested, or everything that exists"*.

**[AUTHOR] decision:** fix it together with Bug A, or leave it for a separate, smaller commit. The brief asks for one primary bug, so Bug A should lead either way.

### Bug C: directional reversed dates swapped silently (X16, 4/4)

This is a reasoning failure, described in §4. It is low impact because no number is wrong. Not recommended as primary.

### Bug D: repeated identical tool calls exhaust the step budget (X02)

The harness does not detect identical repeated calls. In X02 this cost 111 s and 28.8k tokens; the final answer was still correct. Medium impact on cost and latency. It is seen in one case so far, so its reproducibility is not yet measured.

### Ranking

| Bug | User impact | Technical significance | Evidence | Reproducibility | Fix feasibility | Easy to show |
|---|---|---|---|---|---|---|
| **A: merge-order lists** | **High** (wrong PRs stated as fact) | Retrieval correctness and grounding | Strong (8 runs) | 6/8 | Deterministic, small | Yes |
| B: list flags | Low (label only) | Metadata semantics | Strong (3 baseline cases) | Deterministic | Trivial | Yes |
| D: repeated calls | Medium (cost and latency) | Harness control | 1 run | Not measured | Moderate | Medium |
| C: silent swap | Low | Interpretation | 4/4 | High | Needs user-text parsing | Yes |

---

## 7. Feature evidence: retrieval limits (brief §5)

### Case 15: `run_20261203T032528_c917c8`, vscode, October 2025

| Item | Value (log #40 unless noted) |
|---|---|
| Search query | `repo:microsoft/vscode is:pr is:merged merged:2025-10-01..2025-10-31` |
| Total matching | `api_total_count`: **1,024** |
| Retrieved | `total_prs_considered`: **1,000** |
| Pages | `pages_fetched`: **10** (100 per page) |
| Completeness | `complete: false`, `ranking_is_partial: true` |
| Returned ranking | mjbvz 109, bpasero 106, lszomoru 76, Tyriar 66, **Copilot 42** |
| Verified ranking (per-day enumeration of all 1,024) | mjbvz **111**, bpasero 106, lszomoru **80**, Tyriar 66, **meganrogge 44** (tie with sandy081) |

### X04: `run_20261203T065655_e98332`, vscode, January 2026 (a larger gap)

| Item | Value (log #46) |
|---|---|
| Total / retrieved / pages | **1,394 / 1,000 / 10**, so 394 PRs (28%) were never seen |
| Returned ranking | bpasero **90**, Copilot **73**, **lszomoru 60** |
| Verified ranking | bpasero **138**, Copilot **96**, **sandy081 84** (lszomoru is 4th with 79) |

The third place is wrong and the top counts are about 35% too low. Retrieval is ordered by **creation date**, so the PRs created last are the ones dropped.

**Limits that apply:**
- GitHub search returns **at most 1,000 results per query**, at 100 per page.
- RepoLens settings: `MAX_PAGES_PER_SEARCH=10`, `MAX_HTTP_REQUESTS=30` per run, `MAX_RUN_SECONDS=120`.
- Authenticated search is limited to 30 requests per minute.

**Is this a bug or a limitation?** The agent labelled both rankings partial and disclosed the shortfall, so it is a **limitation honestly reported**, not a bug. Even so, the answer is not useful: the user asked who was third and got the wrong person. Splitting the merge-date range into smaller pieces (which is what the verifier already does, one day at a time) can retrieve every record.

**Recommended feature: adaptive date-range splitting for merged-PR retrieval**, as proposed in brief §5.
- It is motivated by two live logs (case 15 and X04) with verified ground truth.
- **Rough cost.** January 2026 splits into two halves of about 700 PRs each: roughly 3 count requests plus about 14 pages, around 17 requests. That is within the 30-request budget, but it is more HTTP requests and more time than today. Very large ranges (for example a full year of vscode, about 12,000 PRs) would still exceed the budget and must stay clearly partial.
- **How it differs from Bug A.** Bug A fixes how a list is chosen and ordered for populations that fit in one search. The feature extends complete retrieval beyond 1,000 records. The fix for A will use the existing pagination, and the feature later lets the same code go past the cap.

---

## 8. Recommendation

- **Primary bug: Bug A** (merge-order lists). It is a real wrong answer reproduced in 6 of 8 live runs, with a deterministic fix in `tools.py` and a regression test using a fixture.
- **Feature:** adaptive date-range splitting for merged-PR retrieval, for rankings and complete lists. It is motivated by case 15 and X04.
- **Not chosen:** Bug C (silent date swap) is minor. Bug D (repeated calls) is a candidate for later or a "remaining issues" note. Bug B can be fixed alongside A or left alone, depending on the author's decision above.
