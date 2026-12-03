# RepoLens: Building and Improving an Observable GitHub Intelligence Agent

## 1. Objective, architecture and core decisions

**Objective.** Given one or two public GitHub repositories and a natural-language question about their merged pull requests, issues or pull-request authors, RepoLens retrieves the relevant GitHub data and returns a factually accurate answer with verifiable references, explicitly reporting incomplete retrieval or unsupported requests.

A question such as "who were the three most active PR authors in microsoft/vscode in January 2026?" needs dependent steps: interpret the dates, pick the right query (merge date, not creation date), paginate, aggregate, and explain any incompleteness. Because the questions vary, a fixed API wrapper would need a form for each one. RepoLens uses a model to plan and choose tools, while Python executes and checks every step.

```
User -> Streamlit (app.py) -> harness (agent.py) <-> Gemini: plan, pick tools, answer
                                  | validate, execute, log
                                  v
           tools.py -> GitHubClient + retrieval.py -> GitHub REST API (GET)
                                  |
                                  +-> logs/<phase>/<run_id>.jsonl -> Run Explorer
```

| Decision | Chosen | Rejected, and why |
|---|---|---|
| Model | `gemini-3.1-flash-lite`, `google-genai` SDK, `generate_content` with native [function calling](https://ai.google.dev/gemini-api/docs/function-calling) | `gemini-2.5-flash-lite` returned HTTP 404 for new API users. Larger models cost more for a task where Python does the numerical work. |
| Harness | Custom loop (`agent.py`); the SDK's automatic function calling is disabled | If the SDK ran tools, I would lose the single point where each call is validated, budgeted and logged. |
| GitHub access | Direct REST calls (`github_client.py`) | MCP adds a protocol layer and a server process for four read-only endpoints, and hides the HTTP details I want to log. |
| Framework | None | LangChain or LangGraph would hide the steps the assessment asks to show; a loop of about 350 lines is easier to inspect. |
| Arithmetic | Python only | The model restates tool numbers. Counting, sorting, ranking and comparisons are deterministic (`tools.py`, `agent.compute_comparisons`). |

**Tools** (strict Pydantic inputs; the model never writes raw search qualifiers or URLs): `get_repository` (metadata and the public-visibility check), `search_merged_prs` (count or list PRs by **merge** date), `search_issues` (count or list issues by state, label and creation date, PRs excluded) and `get_pr_author_stats` (a deterministic merged-PR author ranking).

## 2. Privacy, concurrency, observability and reliability

| Destination | Data |
|---|---|
| Gemini | System instructions and the four tool schemas; the question, the selected repositories and the UTC date; the plan; tool results: repository description, language, stars, forks; PR and issue numbers, titles (cut at 200 characters), author logins, dates, labels, public URLs. Bodies and comments are never requested or sent. |
| GitHub | Read-only `GET` requests: repository names, search qualifiers, pagination parameters, and the optional token in the `Authorization` header. |
| Local disk only | `logs/<phase>/<run_id>.jsonl` (git-ignored): question, plan, visible model output, tool arguments and results, HTTP metadata (endpoint, parameters, status, size, rate-limit headers), token usage, retries. No request headers and no model reasoning. |

**Privacy measures.** Credentials appear in the logged configuration only as `true`/`false` flags, and `logger.redact()` scrubs known token formats and the configured secrets before every write. Every search re-checks that the repository is public, so private repositories are refused whatever the token allows. Google states that free-tier Gemini content is used to improve its products, and paid-tier content is not ([pricing](https://ai.google.dev/gemini-api/docs/pricing)); I make no zero-retention claim. Sixteen run logs, scanned for credentials, are copied unedited to `evidence/runs/`; they hold public GitHub metadata and a local file path. During development, Claude Code could access the project folder, and the keys in `.env` were handled only by scripts that did not print them.

**Concurrency.** Execution is sequential because each step depends on the one before: the plan precedes tool calls, each tool result precedes the model's next decision, page *n+1* follows page *n*'s `next` link, a partition's total decides whether to split it, and ranking and the final answer need every result. The two halves of a split date range are independent and *could* run in parallel. I deferred bounded parallelism (at most two workers): GitHub asks clients to "make requests serially instead of concurrently" to avoid secondary rate limits ([best practices](https://docs.github.com/en/rest/using-the-rest-api/best-practices-for-using-the-rest-api)), search allows only 30 requests per minute ([search API](https://docs.github.com/en/rest/search/search)), and the logs show that Gemini, not GitHub, dominates latency.

Each Streamlit session runs in its own thread, and each run creates its own context, clients and log file (unique run ID, per-file lock), with no shared mutable state. Sessions do share API rate limits. This is not load-tested, so I claim no throughput guarantees.

**Observability.** Every event records a timestamp, sequence number, run ID, span, parent span, duration and data; spans nest run → model or tool call → HTTP request. Token counts come from the provider's `usage_metadata`. The Run Explorer opens any step by number, and evidence is cited as `run_id #sequence`. I chose local JSONL over a hosted tracing service because it keeps third-party data on my machine and needs no account.

| Error handling | Behaviour |
|---|---|
| GitHub (`github_client.py`) | Up to 2 retries for timeouts, network errors and 5xx; rate limits honour `retry-after`/`x-ratelimit-reset` (60 s for secondary limits), never beyond the run deadline; 404/401/422 become typed errors; redirects only to `api.github.com`. |
| Gemini (`model.py`) | Up to 2 retries on 408/429/5xx and timeouts; at most 60 s per call. |
| Run budgets | 8 model steps, 12 tool calls, 30 HTTP requests, 120 s; tool results capped at 20,000 characters. |
| Guards | A "success" without successful retrieval is discarded; budget exhaustion becomes `partial`. An empty result (`total_count = 0`, search succeeded) is never confused with a typed tool error. |

**Testing.** Three layers: **125 offline tests**, in which GitHub is mocked with an HTTPX transport (including a simulator that enforces the 1,000-result cap) and Gemini with real SDK response objects; **regression tests** for each Phase 2 bug; and **live evaluations** of 22 baseline and 18 exploratory cases. Ground truth comes from `verify_cases.py`, which imports no RepoLens code, enumerates populations (one day at a time above the cap) and cross-checks counts against the `/pulls` and `/issues` endpoints; it does share the query wording and tie-break rule with the agent. I rejected LLM-as-judge scoring because a judge model can share the agent's errors. Typed outputs are compared with verified values, and the one theme summary (case 05) needs a human reviewer.

## 3. Phase 2 debugging: merge order versus creation order

**Symptom.** Exploratory case X12 asked: *"List the first three PRs merged into pydantic/pydantic in October 2025, in the order they were merged."* Phase 1 answered #12179, #12147, #12001, "ordered by their merge date". The verified answer is **#12301, #12298, #12302**, all merged on 1 October between 12:07 and 12:53 UTC. 6 of 8 runs of the two ordering questions (X11, X12) were wrong.

**Investigation** (carried out with Claude Code on `logs/extended/phase1/run_20261203T070046_22fe15.jsonl`):

| Hypothesis | Evidence | Result |
|---|---|---|
| Stale expected answer | Past merges do not change; the verifier recorded every `merged_at` | Rejected |
| Wrong tool or arguments | #7: the only listing tool, with correct dates; no ordering option existed | Rejected |
| Tool selects by creation date | #13 `"ordering": "PR creation date ascending (GitHub sort=created, order=asc)"` | **Confirmed** |
| Model misreported | It re-sorted the 3 records it received and claimed merge order | Contributing |

**Root cause.** The qualifier `merged:2025-10-01..2025-10-31` filters by merge date but does not order by it. GitHub search sorts only by fields such as `created` or `updated`. The tool took the first `limit` results by creation time, which were the oldest-**created** PRs. One of them, #12001, was opened weeks earlier and merged on 7 October. Sorting those three by merge time cannot recover PRs that were never retrieved.

**Fix** (`tools.py`, commit `64b7809`). Retrieve all matching PRs, sort by actual merge time with the PR number as a tie-breaker, then apply the limit:

```python
ordered = sorted(items, key=lambda i: (_merged_at(i), int(i["number"])),
                 reverse=newest_first)
return [_pr_record(item) for item in ordered[:limit]]
```

A new `order` argument (`merged_asc` or `merged_desc`) selects the earliest or latest merges. The output states its basis, for example "sorted in Python over 71 of 71 matching PRs".

**Alternatives rejected:** a prompt-only rule (unenforceable, and it still gives no correct answer); sorting the retrieved subset (it never contains the right PRs); sorting by `updated` (PRs change after merging); refusing such questions (it removes a capability).

**Regression test.** `tests/test_merge_order.py` failed on the original code (`assert [1, 2, 3] == [4, 5, 6]`, saved in `evidence/phase2/regression_before_fix.txt`) and passes now. Correct ordering runs went from **2/8 to 8/8**.

**Related bug and regression.** List completeness was measured against the whole population, so correct "list five" answers were labelled partial (cases 04, 05, 10); this was fixed in `3f2f204`. That fix broke case 16 ("list *all* 128 PRs"): the agent requested 10 and the new rule called them complete. The Phase 2 evaluation caught it (`run_20261203T081642_4e9ca2`), and an explicit `all_requested` flag now separates "list N" from "list all" (`935151b`), with its own regression test.

## 4. Evidence-driven feature, results and limitations

**Evidence.** GitHub search returns at most 1,000 results per query ([search API](https://docs.github.com/en/rest/search/search)). In case 15 (vscode, October 2025), Phase 1 used 1,000 of 1,024 merged PRs: `run_20261203T032528_c917c8` #40 shows `total_prs_considered: 1000, ranking_is_partial: true`. Its fifth author (Copilot, 42) was wrong; the verified fifth is meganrogge (44). The answer was labelled partial, so this was a **reported retrieval limitation, not a bug**. More pagination cannot help, because the cap applies per query.

**Adaptive date partitioning** (`retrieval.py`, commit `8380cbf`). Page 1 of a range also returns its total. At 1,000 or fewer, the range is paginated as before; above 1,000, it is split into two **non-overlapping inclusive halves**, `[start, mid]` and `[mid+1, end]`, recursively. Records are de-duplicated by GitHub item ID and ranked in Python. Retrieval stops safely at the 30-request budget, the deadline, the retry limits, a split depth of 8, or a single day with more than 1,000 PRs, and labels the result partial with the reason. Count questions never enumerate. Execution stays sequential (§2). I deferred the GraphQL API (a second API and pagination model) and a larger request budget (one question could use a full minute of search quota). In `run_20261203T081552_b062b0` the log shows `adaptive_retrieval_started` (#13), then `partition_inspected` for 10-01..16 (**449**, #30) and 10-17..31 (**575**, #49), then `adaptive_retrieval_completed` (#50) with `retrieved_unique: 1024, complete: true`.

| Same corrected criteria for both phases | Phase 1 | Phase 2 |
|---|---|---|
| 22 baseline cases | 19 pass, 3 fail | **21 pass, 0 fail**, 1 awaiting review (05) |
| 18 exploratory cases | 16 / 18 | **17 / 18** |
| "First/last merged" runs correct | 2 / 8 | **8 / 8** |
| Automated tests | 93 | **125** |
| vscode October (case 15) | 1,000 / 1,024; 5th place wrong | **1,024 / 1,024**; top 5 exact |
| vscode January (X04) | 1,000 / 1,394; 3rd place wrong | **1,394 / 1,394**; top 3 exact |
| HTTP requests, January query | 12 | 17 |
| Average latency, baseline suite | 8.7 s | 24.7 s |

**Criteria and latency.** The historical Phase 1 score, **18/22** (`evaluation/results/phase1/eval_20261203T032117Z.json`), is preserved. Two criteria were corrected, with reasons in `evaluation/criteria_corrections.json`, and applied to both phases: case 19 ("between 2025-11-30 and 2025-11-01" is unordered, so a stated normalised range is acceptable), and case 15 and X04 (an exact full-population ranking is acceptable where the old rule demanded a "partial" label). Case 05 counts as unverified, not as a pass. **No speed improvement is claimed:** time inside Gemini calls rose from 132 s to 325 s, with 16 provider errors (503/504) against 2, and an earlier Phase 2 attempt abandoned after 48 such errors is kept as evidence.

**Limitations.** Ranges above roughly 3,000 PRs exceed the budget and remain partial; "from 2025-11-30 to 2025-11-01" is still reordered silently (X16); the model sometimes repeats tool calls (X02 made 8); results depend on Gemini and GitHub availability; and the verifier shares the query wording with the agent.

**AI assistance.** Claude Code implemented the code, tests, evaluation tooling and documentation from my specification, ran the evaluations and drafted this report. Its recorded mistakes (`docs/ai_assistance.md`) include over-redaction, a scoring rule that failed a correct clarification, two tests deleted during an edit, the case 16 regression, and runs filed under the wrong phase; each was caught by tests, the evaluation suite or my own use of the app. What I verified myself: [CONFIRM: only what you actually did, for example the GitHub links you opened, whether you reviewed case 05, and the traces you inspected.]
