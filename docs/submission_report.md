# RepoLens: Observable GitHub Intelligence Agent

*Draft for the 4-page Google Doc. Items marked [AUTHOR] need the author's own input.*

## 1. Objective and architecture

**Measurable outcome.** Given one or two public GitHub repositories and a question about their merged pull requests, issues or PR authors, RepoLens retrieves the relevant GitHub data and returns a factually accurate answer with verifiable references. It says explicitly when retrieval is incomplete or a request is unsupported. Success means:
1. numbers agree with independently verified GitHub results;
2. references come from retrieved evidence;
3. incomplete retrieval is never presented as complete;
4. every run can be reconstructed from its log.

**Architecture.**

```
question ─► validate ─► PLAN (Gemini, JSON) ─► TOOL LOOP (Gemini picks tools; Python validates + runs them)
                                                   │  get_repository │ search_merged_prs │ search_issues │ get_pr_author_stats
                                                   ▼
                                     GitHubClient (HTTPX: retries, rate limits, pagination, public-only)
                                     retrieval.py (Phase 2: adaptive merge-date splitting)
         ◄─ guards + comparisons (Python) ◄─ FINAL ANSWER (Gemini, JSON schema)
every step ─► logs/<phase>/<run_id>.jsonl ─► Streamlit: Ask Agent · Run Explorer · Evaluation Dashboard
```

**Model, harness, tools.**
- **Model:** `gemini-3.1-flash-lite`, the cheapest Gemini model available to new API users with function calling (`gemini-2.5-flash-lite` returned HTTP 404 for new users).
- **Harness:** a custom harness in about 350 lines (`agent.py`). The SDK's automatic function calling is disabled, so every tool call passes through Python: lookup in an allow-list, Pydantic validation, budgeted execution and logging.
- **Tools:** four tools with strict input schemas. The model never writes raw search qualifiers or URLs.
- **Division of work:** the LLM plans, chooses tools and writes the answer. Python does all HTTP, counting, sorting, ranking and comparison.

**Retrieval methodology.**
- Every question is answered from the GitHub REST search API (`/search/issues`) with qualifiers built in code. Merged-PR questions use `is:merged merged:A..B`, the merge date rather than the creation or close date.
- Counts use GitHub's total. Lists and rankings download the matching records and compute in Python.
- Each search first confirms that the repository is public.

**Why direct API calls rather than MCP or an agent framework.** Four read-only endpoints do not justify a protocol layer or framework. Owning the loop gives exact control over validation, budgets and what is logged, which is the point of an observable agent. A framework would hide the very steps the assessment asks to show.

## 2. Engineering and evaluation

**Observability.**
- Each run writes one JSONL file. Every event has a timestamp, sequence number, span and parent span, duration and data. Spans nest: run → model call / tool call → HTTP request.
- Logged content: plans, visible model output, tool arguments and full results, every HTTP request (query, status, page, rate-limit headers, retries), token usage, retries and the terminal status.
- The Run Explorer can open any step by its `#` number.

**Privacy.**

| Destination | What it receives |
|---|---|
| GitHub | Repository names, query qualifiers and the optional token |
| Gemini | The question, plan and retrieved public metadata (titles, numbers, usernames, dates). Never bodies or comments. On the free tier, Google may use the content to improve its products. |
| Local only | Logs and results |

Credentials, headers and hidden reasoning are never logged, and redaction runs before every write. Retrieved titles are wrapped as untrusted data.

**Concurrency.**
- Execution is deliberately **sequential**. The plan must precede tool calls. A split decision depends on a partition's total. Next pages depend on `next` links. Ranking needs every partition.
- Independent partitions *could* run in parallel. GitHub asks integrators to avoid concurrent requests, and search is limited to 30 requests per minute, so parallelism would hit secondary rate limits (a 60-second wait) without real gains.

**Errors and limits.**
- Budgets per run: 8 model steps, 12 tool calls, 30 HTTP requests, 120 s, 8192 output tokens.
- Bounded retries honour `retry-after` and the rate-limit reset time.
- A redirect is followed only to `api.github.com`, and non-public repositories are refused.
- One terminal event is logged per run, even when the run fails.

**Tests.** 124 offline tests (93 in Phase 1). GitHub is faked with an HTTPX mock transport, including a search simulator that applies the 1,000-result cap. Gemini is faked with real SDK response objects.

**Evaluation methodology.**
- 22 baseline cases covering counts, lists, sorting, labels, rankings, comparisons, empty results, errors, ambiguity and unsupported requests.
- 18 exploratory cases designed in Phase 2 to probe specific failure modes.
- Ground truth comes from `verify_cases.py`, which imports no RepoLens code. It enumerates populations, splits by day above the cap, and cross-checks counts against the `/pulls` and `/issues` endpoints where feasible. It shares the query definition and the tie-break rule with the agent, which is stated as a limitation.
- Scoring uses the agent's typed output. References must appear in the retrieved evidence, and logs must be reconstructable.

**Phase 1 results** (`eval_20261203T032117Z`):
- 18/22 passed: average latency 8.7 s, median 6.4 s; 7,684 tokens per case; 59 HTTP requests.
- Failures:
  - Cases 04, 05 and 10 returned correct lists labelled "partial".
  - Case 19 normalised "between 2025-11-30 and 2025-11-01". On review this was an **evaluation defect**: "between" is unordered. The criterion was corrected, giving 19/22, with both scores kept.

## 3. Debugging investigation

**Symptom.**
- Exploratory case X12 asked for *"the first three PRs merged into pydantic/pydantic in October 2025, in merge order"*.
- RepoLens answered #12179, #12147, #12001, "ordered by their merge date".
- The verified answer is **#12301, #12298, #12302**, all merged on 1 October.
- 6 of 8 Phase 1 runs of X11/X12 were wrong.

**Hypotheses and evidence** (`run_20261203T070046_22fe15`):

| Hypothesis | Evidence | Verdict |
|---|---|---|
| Stale ground truth | October merges are fixed; the verifier recorded each `merged_at` | Rejected |
| Wrong tool or arguments | #7: the only listing tool, correct dates, and no ordering option existed | Rejected |
| Tool selects by creation date | #13 `ordering: "PR creation date ascending"`; the records were merged on 10-07, 10-07 and 10-01 | **Confirmed** |
| Model misreported | It re-sorted the three received records and claimed merge order | Contributing |

**Root cause.** List mode asked GitHub for the first N results **sorted by creation date**, because GitHub cannot sort by merge date. The "first/last merged" PRs were therefore never retrieved. The model then sorted an unrepresentative subset and presented it as fact.

**Alternatives.**
- A prompt rule: not enforceable.
- Refusing the question: loses a capability.
- Sorting by `updated`: still not merge order.
- Letting the model fetch everything and sort it: nondeterministic, and the arithmetic moves to the LLM.

**Fix** (deterministic):
- List mode downloads the whole matching population and sorts by `merged_at` **in Python**.
- A new `order` argument takes `merged_asc` or `merged_desc`.
- The tool states the real ordering basis and labels the result partial if the population could not be fully retrieved.

**Regression test.** `tests/test_merge_order.py` uses synthetic PRs whose creation order differs from their merge order. It fails on the original code (`[1, 2, 3] != [4, 5, 6]`) and passes after the fix.

**After the fix.**
- Live: 6 of 6 runs listed 12301, 12298, 12302 (or the X11 equivalent).
- A related bug was also fixed: list completeness had been measured against the whole population, which labelled correct "list five" answers partial.
- One regression introduced by that fix (case 16, "list **all**") was caught by the Phase 2 evaluation and fixed with an explicit `all_requested` flag and its own regression test.

## 4. Feature and measured results

**Evidence.** GitHub search returns at most 1,000 results.
- Case 15 (vscode, October 2025): ranked from 1,000 of 1,024 PRs, with Copilot at rank 5. The verified rank 5 is meganrogge.
- X04 (January 2026): 1,000 of 1,394 PRs. The third author was wrong (lszomoru 60 against the verified sandy081 84), and the top counts were about 35% low.
- Both were honestly labelled partial, but not useful.

**Algorithm** (`retrieval.py`):
1. Fetch page 1 of the range. It carries the range total, so ranges that fit need no separate count.
2. If the range fits under 1,000, paginate it. Otherwise split it into two non-overlapping inclusive halves and recurse.
3. De-duplicate by id and rank in Python.
4. Stop safely on the HTTP budget, deadline, retry limits, a maximum split depth of 8, or a single day that cannot be split, and return a labelled partial result with the reason.

Count questions never enumerate. Every split is logged (`adaptive_retrieval_started`, `partition_inspected`, `adaptive_retrieval_completed`).

**Trade-offs.**
- More requests and more time for large populations: X04 needed 17 requests against 12.
- List mode now downloads the whole population, at one request per 100 PRs.
- Ranges above about 3,000 PRs exceed the 30-request budget and stay partial.

**Measured results.**

| Same corrected criteria for both | Phase 1 | Phase 2 |
|---|---|---|
| Baseline cases passed (22) | 19 (3 failed) | **21** (0 failed, case 05 awaiting manual review) |
| Exploratory cases passed (18) | 16 | **17** (X16 unfixed) |
| "First/last merged" runs correct | 2 / 8 | **8 / 8** |
| Case 15 coverage, top-5 exact | 1,000 / 1,024, 2 of 5 | **1,024 / 1,024, 5 of 5** |
| X04 coverage, top-3 exact | 1,000 / 1,394, 0 of 3 | **1,394 / 1,394, 3 of 3** |
| HTTP requests: case 15 / X04 | 12 / 12 | 14 / 17 |
| Average latency, baseline | 8.7 s | 24.7 s (Gemini time 132 s → 325 s, 16 provider errors). No latency claim. |
| Tokens, baseline average | 7,684 | 8,450 (single runs; inconclusive) |

**Remaining limitations.**
- Directional reversed dates ("from 11-30 to 11-01") are still swapped silently (X16).
- The model sometimes makes redundant `get_repository` calls.
- More than 1,000 merges on one day cannot be retrieved completely through search.
- Rankings share the verifier's tie-break rule.

**AI assistance.** Claude Code wrote the implementation, tests, evaluation tooling and documentation from the written specification. Its actual mistakes are recorded in `docs/ai_assistance.md`, with how each was detected. Examples:
- Over-redaction.
- A scoring rule that failed a correct clarification.
- Two tests accidentally deleted during an edit.
- The case 16 regression.

[AUTHOR] What you personally reviewed, verified or changed.

**Key engineering learning.** [AUTHOR] In your own words. A candidate theme from the evidence: correct-looking answers can rest on a tool that cannot express the question (merge order); the fix belonged in deterministic code, not in the prompt.
