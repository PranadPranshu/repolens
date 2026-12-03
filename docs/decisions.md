# Engineering decisions

Each entry: problem → chosen approach → alternatives (and why rejected) → trade-offs → known limitations.

## 1. Model selection
- **Problem:** need a fast, inexpensive model with native function calling.
- **Requirement (from the author):** the least compute and fewest tokens, available on the free tier, while still doing the job.
- **Chosen:** `gemini-3.1-flash-lite` via `google-genai`, set through `GEMINI_MODEL` (also the code default). Facts from the Gemini docs, checked 2026-12-03:
  - It is stable, has a free tier, and is listed with function calling and structured outputs.
  - Paid-tier price: $0.25 input and $1.50 output per 1M tokens.
  - Thinking level defaults to "minimal" ("the model likely will not think").
- **How it was chosen:** the first choice, `gemini-2.5-flash-lite`, is the cheapest listed ($0.10/$0.40) and does not think. The live API rejected it with HTTP 404: *"no longer available to new users"*. The docs page did not say this.
  - `gemini-3.1-flash-lite` and `gemini-3.5-flash-lite` both answered a one-word test call with the author's key: 8 prompt tokens, 1 output token, no thinking tokens.
  - 3.1 was chosen because it is cheaper.
- **Alternatives considered:**
  - `gemini-3.5-flash-lite` ($0.30/$2.50): works, costs more.
  - `gemini-3.8-flash` ($0.75/$3.75 until 2026-12-31): the most capable Flash, but far more compute than this narrow task needs.
  - Pro models: unnecessary, because Python does all the calculations.
- **Trade-offs:** a Lite model is weaker at multi-step tool use. Mitigated by narrow, validated tools, deterministic Python aggregation and explicit instructions. If Phase 1 logs show poor tool selection, the fallback is `gemini-3.5-flash-lite`, a one-line `.env` change.
- **Limitations:** free-tier rate limits are only shown in AI Studio. Free-tier content is used by Google to improve its products, according to the pricing page. Gemini 3 models require thought signatures to be returned during function calling; the harness does this by appending the model's `Content` unchanged.

## 2. Custom harness vs. agent framework
- **Chosen:** ~300 lines of plain Python in `agent.py`: plan → tool loop → finalise → guards.
- **Alternatives:** LangChain/LangGraph, ADK, SDK automatic function calling. Rejected: they hide the loop, retries and message handling that this assessment needs to observe, log and explain; the SDK's automatic calling would execute tools before we can validate and log them.
- **Trade-offs:** we own conversation bookkeeping (function-call ids, thought signatures). Handled by appending the model's `Content` unchanged.
- **Limitations:** no streaming; no parallel tools.

## 3. Direct API integration vs. MCP
- **Chosen:** four Python functions registered in an explicit `TOOL_REGISTRY`.
- **Alternatives:** an MCP server (excluded by the brief, and adds a process boundary/transport with no benefit for four in-process read-only tools).
- **Trade-offs:** tools are not reusable by other MCP clients.

## 4. GitHub Search API vs. general web search
- **Chosen:** `GET /search/issues` with qualifiers built from validated fields, plus `GET /repos/{owner}/{repo}`.
- **Alternatives:** web search (unstructured, unverifiable counts); GraphQL (requires a token for every call); listing endpoints (`/pulls`) for counts (needs full pagination, no merge-date filter).
- **Trade-offs:** Search returns at most 1,000 results per query and can time out (`incomplete_results`); both are surfaced as `complete` / `total_count_reliable` / warnings instead of hidden.
- **Limitations:** rankings over >1,000 PRs are labelled partial (no automatic date-splitting in Phase 1).

## 5. Deterministic calculations vs. LLM calculations
- **Chosen:** Python counts, sorts, aggregates authors (tie-breaker: count desc, login asc case-insensitive, then exact login) and computes comparisons (`compute_comparisons`). The model only chooses tools/arguments and writes prose.
- **Alternatives:** let the model add up or compare numbers — rejected: unverifiable and error-prone.
- **Limitations:** the model still copies numbers from tool output into `facts`; a copy error is detectable by the evaluator but not prevented in Phase 1.

## 6. Final answer: separate structured-output call
- **Problem:** the final answer must be a validated JSON object.
- **Chosen:** after the tool loop ends, one extra model call with `response_json_schema=ModelFinalAnswer` and no tools; its prompt contains the question, plan, the loop's draft answer and the exact tool results (wrapped in `<tool_results>` as untrusted data). One bounded format-repair attempt if Pydantic validation fails.
- **Alternatives:** (a) structured output *combined* with function calling in the loop — the Gemini docs (checked 2026-12-03) describe this as a preview feature for selected Gemini 3/4 models, so it was not relied on; (b) asking for JSON in plain text — weaker guarantees; (c) a fifth "submit_answer" tool — the brief requires exactly four tools.
- **Trade-offs:** one additional model call per run and tool results are sent twice (tokens).

## 7. Planning
- **Chosen:** a separate first model call that returns `{"steps": [...]}` (2–6 user-readable steps), logged as `plan_created` and included in the tool-loop prompt.
- **Alternatives:** asking for the plan inside the first tool-loop turn (harder to log reliably).
- **Trade-offs:** one more model call per run.

## 8. Logging format and location
- **Chosen:** JSONL, one file per run in `logs/<phase>/<run_id>.jsonl`; each record has timestamp (UTC), per-run sequence number, span id, parent span id, duration (monotonic clock) and `data`. HTTP events are children of the tool-call span; tool and model events are children of the run span.
- **Alternatives:** a single shared log file (interleaving under concurrency); SQLite (less transparent); hosted observability platforms (excluded; data would leave the machine).
- **Concurrency:** separate files per run + a per-logger lock with whole-line writes; sequence numbers are assigned under the lock.
- **Redaction:** every record passes through `redact()` (credential keys, GitHub/Google token patterns, literal configured secrets) before being written. Request headers are never logged.

## 9. Sequential vs. concurrent execution
- **Chosen:** tool calls run sequentially in the order the model requested them; evaluation cases run sequentially.
- **Why:** simpler traces, one mutable `RunContext`, predictable rate-limit behaviour.
- **Trade-off:** higher latency when the model requests independent calls (e.g. two repositories).
- **Also:** synchronous HTTPX and SDK calls. Both libraries have async variants; async adds complexity without benefit while execution is sequential.

## 10. Retry strategy
- **GitHub:** retry only timeouts, network errors, 5xx, and 403/429 rate limits; at most `MAX_RETRIES` retries. Waits use `retry-after`, else `x-ratelimit-reset` when remaining is 0, else 60 s for secondary limits (GitHub's documented guidance), else exponential backoff (1 s, 2 s, …). A retry whose wait would exceed the remaining run budget is not attempted; the error is returned instead. 401/404/422 and other 4xx are never retried.
- **Gemini:** SDK retries disabled (`HttpRetryOptions(attempts=1)`, verified to mean a single attempt in google-genai 3.7.0 source), so every retry is ours and logged. Retry 408/429/5xx/timeouts/network errors up to `MAX_RETRIES` with 2 s, 4 s backoff.
- **Limitation:** no jitter (single client, sequential calls).

## 11. Privacy
- Public repositories only: every search tool first calls `/repos/{owner}/{repo}` and refuses anything where `private` is not `false`, before searching — even if the configured token could read private data.
- Only necessary fields reach the model (no issue bodies, comments, emails). Titles are capped at 200 characters.
- See README "Privacy and data flow" for exactly what goes where.

## 12. Testing
- pytest with `httpx.MockTransport` (built into httpx, no extra dependency) for GitHub, and a fake Gemini client that returns real `google-genai` response objects, so the real `GeminiModel` code (logging, usage, retries) runs in harness tests. No unit test uses the network or a paid API.
- Mocked tests check control flow only; they are not evaluations of model quality.

## 13. Evaluation methodology
- Inputs (`cases.json`) and ground truth (`expected_results.json`) are separate; the model never sees expected values.
- `verify_cases.py` does not import RepoLens code; it queries GitHub directly and cross-checks against different endpoints where feasible (`/pulls`, `/issues` listings), enumerates large populations day-by-day to get beyond the 1,000-result cap, and records timestamps and source queries. Cases without reliable ground truth are "unverified" and never counted as passes.
- Scoring uses typed fields (`facts`, `listed_items`, `author_rankings`, `comparisons`, `status`), checks that every reference URL appears in a logged tool output, and checks that the run log is reconstructable (start, plan, terminal event).
- Theme summaries need manual review (`evaluation/manual_reviews.json`); no LLM judge is used.
- Mutable data (open issues) is compared exactly against values verified shortly before the run; mismatches are reported with the verification timestamp.

## 14. Streamlit vs. a larger frontend/backend
- **Chosen:** one Streamlit file reading the same JSONL/JSON files the CLI writes.
- **Alternatives:** FastAPI + React (excluded; more moving parts with no assessment benefit).
- **Trade-off:** a long agent run blocks that browser session; acceptable for a single-user tool.

## 15. Repository canonicalisation
- **Problem:** renamed repositories (e.g. `tiangolo/fastapi`) return HTTP 301 to `/repositories/{id}`.
- **Chosen:** follow at most two redirects, only to `https://api.github.com`; searches use the canonical `full_name`, and a warning records the resolution.
- **Alternative:** treat 301 as an error — rejected, it would fail common questions.
