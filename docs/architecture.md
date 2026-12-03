# Architecture

```
User question (+ up to two repositories)              app.py / evaluate.py
        │
        ▼
agent.run_agent ─────────────── logs/<phase>/<run_id>.jsonl  (logger.RunLogger)
   1. validate input (no model/GitHub call if invalid)
   2. plan            ── model.generate(purpose="plan", JSON {"steps": [...]})
   3. tool loop       ── model.generate(tools=4 declarations, automatic calling disabled)
        │   for each requested call, sequentially:
        │      TOOL_REGISTRY lookup → Pydantic validation → tools.<fn>(args, GitHubClient)
        │      → result/error dict returned as a function response (same call id)
        │   stops when the model answers in text, or a budget is reached
   4. finalise        ── model.generate(response_json_schema=ModelFinalAnswer) (+1 repair)
   5. guards          ── no success without retrieval; budget exhaustion → partial
   6. comparisons     ── computed in Python from facts
        ▼
AgentResult (status, answer, facts, listed_items, author_rankings, comparisons,
             references, limitations, run_id, metrics)
```

## Modules

| Module | Responsibility |
|---|---|
| `agent.py` | Run lifecycle, tool dispatch, budgets, finalisation, guards, terminal events |
| `model.py` | Gemini calls, timeouts, retries, token accounting, tool declarations |
| `tools.py` | The four tools and `TOOL_REGISTRY`; query construction, aggregation, merge-time selection (Phase 2), list completeness |
| `retrieval.py` | Phase 2: adaptive merge-date splitting. Retrieves every merged PR in a range, splitting it when GitHub's 1,000-result cap requires (sequential, budget-aware) |
| `github_client.py` | HTTPX client: auth, timeouts, retries, rate limits, pagination, URL safety, public-repo check |
| `schemas.py` | Pydantic contracts for tool inputs/outputs and the final answer |
| `logger.py` | JSONL writer, redaction, `RunContext` (budgets, counters, span nesting) |
| `config.py` | Environment → `Settings` (all limits) |
| `prompts.py` | System instructions and prompt builders |
| `app.py` | Streamlit UI: Ask Agent, Run Explorer, Evaluation Dashboard |
| `evaluate.py` | Runs all cases, scores typed outputs, writes JSON/CSV |
| `verify_cases.py` | Independent ground truth (does not import RepoLens code) |

## Span tree in a log

```
run_started                       (run span, root)
├─ llm_call_started/completed     (purpose=plan)
├─ plan_created
├─ llm_call_started/completed     (tool_loop_step_1 → function calls)
├─ tool_call_started              (tool span)
│  ├─ http_request_started/completed   /repos/{owner}/{repo}   (public check)
│  ├─ http_request_started/completed   /search/issues page 1
│  └─ pagination_progress
├─ tool_call_completed            (same tool span)
├─ llm_call_started/completed     (tool_loop_step_2 → draft text)
├─ llm_call_started/completed     (finalize)
└─ run_completed | run_failed
```

## Budgets (config.py / .env)

| Budget | Default | Enforced in |
|---|---|---|
| `MAX_AGENT_STEPS` (tool-loop model iterations) | 8 | `run_tool_loop` |
| `MAX_TOOL_CALLS` | 12 | `run_tool_loop` |
| `MAX_HTTP_REQUESTS` | 30 | `GitHubClient._check_budget` |
| `MAX_PAGES_PER_SEARCH` | 10 (×100 = search cap) | `get_pr_author_stats` |
| `MAX_RUN_SECONDS` | 120 | `RunContext.check_deadline`, per-call timeouts, retry waits |
| `max_output_tokens` per model call | 8192 | `GeminiModel.generate` |
| tool result size | 20,000 chars | `execute_tool_call` |
