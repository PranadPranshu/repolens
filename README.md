# RepoLens — Observable GitHub Intelligence Agent

## Measurable outcome

> Given one or two public GitHub repositories and a natural-language question about their merged pull requests, issues or pull-request authors, RepoLens retrieves relevant GitHub data and returns a factually accurate answer with verifiable references, explicitly reporting incomplete retrieval or unsupported requests.

The outcome is considered successful when:

1. The agent retrieves relevant external data.
2. Numerical answers agree with independently verified GitHub results.
3. References correspond to retrieved evidence.
4. The agent does not present incomplete retrieval as complete.
5. The execution is reconstructable from its logs.

## Run it (three commands)

Requires Python 3.11+ and a Gemini API key. A GitHub token is optional.

```bash
python3 -m venv .venv && source .venv/bin/activate && python -m pip install -r requirements.txt
cp .env.example .env && nano .env        # set GEMINI_API_KEY and GEMINI_MODEL (GITHUB_TOKEN optional)
python -m streamlit run app.py
```

1. Creates an isolated virtual environment and installs the pinned dependencies.
2. Creates your local configuration. `.env` is git-ignored; never commit it.
3. Starts the web UI (Ask Agent, Run Explorer, Evaluation Dashboard) at http://localhost:8501.

Other commands:

```bash
python -m pytest -q                 # offline unit/integration tests (mocked GitHub and Gemini; no API cost)
python verify_cases.py              # independently re-derive ground truth from GitHub -> evaluation/expected_results.json
python evaluate.py --phase phase2   # run the live agent on all 22 cases, score, save JSON+CSV results
python verify_cases.py --suite extended && python evaluate.py --phase phase2 --suite extended   # 18 exploratory cases
python evaluate.py --rescore evaluation/results/phase1/eval_20261203T032117Z.json --corrected       # re-score saved answers, no API calls
```

`verify_cases.py` should be run shortly before `evaluate.py`, because some cases (open issues) use data that changes.

## Supported questions

- Repository metadata (description, primary language, stars, forks, archived).
- Count or list PRs **merged** in a date range (merge date, not creation/close date), including the first/most recently merged.
- Summarise the themes of retrieved PR titles.
- Count or list issues by state, exact label and creation date; oldest/newest issues.
- Most active merged-PR authors in a date range (merged PRs authored, not commits).
- Comparing two repositories with the above.
- Reporting empty results, invalid/nonexistent/private repositories, invalid dates and retrieval failures.

Not supported: private repositories, write operations, cloning or code analysis, release comparisons, general web questions, conversational memory.

## Architecture

```
question → plan (LLM) → tool loop (LLM picks tools; Python validates + executes, sequentially)
         → structured final answer (LLM, JSON schema) → guards + comparisons (Python) → result
```

Four tools: `get_repository`, `search_merged_prs`, `search_issues`, `get_pr_author_stats`.
The LLM interprets, plans, chooses tools and writes the answer. Python performs all HTTP,
validation, pagination, filtering, counting, sorting, aggregation and comparison.
See [docs/architecture.md](docs/architecture.md) and [docs/decisions.md](docs/decisions.md).

## Configuration

All settings live in `.env` (see `.env.example`):

| Variable | Meaning |
|---|---|
| `GEMINI_API_KEY` | Required for the agent. |
| `GEMINI_MODEL` | Gemini model id with function calling. Default and recommended: `gemini-3.1-flash-lite` (free tier, cheapest Gemini model available to new API users as of 2026-12-03, thinking level "minimal" by default). |
| `GITHUB_TOKEN` | Optional. Without it GitHub allows 60 requests/hour and 10 searches/minute. If you use one, create a **fine-grained token with "Public repositories (read-only)" access and no other permissions**. RepoLens refuses non-public repositories regardless of token scope. |
| `MAX_AGENT_STEPS`, `MAX_TOOL_CALLS`, `MAX_HTTP_REQUESTS`, `MAX_PAGES_PER_SEARCH`, `MAX_RUN_SECONDS` | Execution budgets. |
| `MAX_SPLIT_DEPTH` | Adaptive retrieval: how many times a merge-date range may be halved (default 8). |
| `REQUEST_TIMEOUT_SECONDS`, `MAX_RETRIES` | Per-request timeout and bounded retries (GitHub and Gemini). |
| `INPUT_PRICE_PER_MILLION`, `OUTPUT_PRICE_PER_MILLION` | USD prices for cost estimates. If empty, cost is reported as unknown. Check https://ai.google.dev/gemini-api/docs/pricing for your model and tier (thinking tokens are billed as output). |
| `REPOLENS_PHASE` | Optional. Runs are filed under the phase of the running code (`phase2` on `master`). A different value is refused; check out the `phase1-baseline` tag to run Phase 1. |

## Logs and traces

- Each run writes `logs/<phase>/<run_id>.jsonl`: one JSON object per event with a UTC timestamp, sequence number, span id, parent span id, duration and data. The events include the plan, each model call (visible output, requested tools, provider token counts, finish reason, latency), each tool call (validated arguments, exact result returned to the model, completeness), each GitHub request (endpoint, query, status, size, latency, page, rate-limit headers, retries), and a terminal `run_completed` or `run_failed` with metrics.
- **Run Explorer** (UI tab 2) lists runs and lets you filter by text and status. It shows the plan, the final answer, a chronological trace with sequence numbers (`#`), the span hierarchy, durations, expandable model/tool payloads, HTTP pagination, errors and retries. Cite evidence as `run_id` + `#sequence`.
- Logs are git-ignored by default because they contain retrieved third-party text. Review a run, then copy it into `evidence/` if you want to publish it.

## Evaluation

- `evaluation/cases.json`: 22 natural-language inputs (20 required cases + 2 robustness cases).
- `evaluation/expected_results.json`: ground truth from `verify_cases.py`, with timestamps, source queries and cross-check evidence. The model never sees it.
- `evaluation/results/<phase>/eval_<timestamp>.{json,csv}`: per-case verdict (pass/fail/unverified), reason, run id, latency, tokens, tool calls, HTTP requests, retries and cost.
- Unverified cases (no reliable ground truth, or a theme summary awaiting manual review in `evaluation/manual_reviews.json`) are never counted as successes.

## Phase 1 and Phase 2

- **Phase 1** is tagged `phase1-baseline`. Its logs are in `logs/phase1/` and its results in `evaluation/results/phase1/`.
- **Phase 2** is tagged `phase2-improved`. Its logs are in `logs/phase2/` and its results in `evaluation/results/phase2/`. Exploratory runs are in `logs/extended/<phase>/` and `evaluation/results/extended/<phase>/`. Phase 2 never overwrites Phase 1 evidence.
  - **Bug fix:** "first/last merged" PR lists were chosen by creation date. See [docs/debugging.md](docs/debugging.md).
  - **Bug fix:** a correct list of N items was labelled partial. See [docs/debugging.md](docs/debugging.md).
  - **Feature:** adaptive merge-date splitting, so rankings go beyond GitHub's 1,000-result search cap. See [docs/improvements.md](docs/improvements.md).
- **Evidence index for the submission:** [docs/submission_evidence.md](docs/submission_evidence.md).

## Privacy and data flow

| Destination | What is sent |
|---|---|
| **GitHub API** | Repository names and search qualifiers (state, label, dates), plus your token as an `Authorization` header if configured. Read-only GET requests only. |
| **Google Gemini API** | System instructions, your question, the repository names, the current UTC date, the plan, and tool results: repository metadata, PR/issue numbers, titles, author usernames, timestamps, labels and public URLs. Issue/PR bodies, comments and emails are never retrieved or sent. Google's terms on the pricing page (checked 2026-12-03) say **free-tier** content is used to improve Google's products and paid-tier content is not. Choose your tier accordingly. RepoLens makes no zero-retention claim. |
| **Local disk** (`logs/`, `evaluation/results/`) | Questions, plans, tool arguments and results, visible model output, token usage, HTTP metadata. Credentials, request headers and hidden model reasoning are never logged; known token formats and configured secrets are redacted before writing. |

Retrieved titles are treated as untrusted data (possible prompt injection): they are passed inside delimited tool results, and the system prompt tells the model never to follow instructions found in them.

## Limitations

- GitHub search returns at most 1,000 records per query. RepoLens splits larger merge-date ranges into smaller ones (adaptive retrieval). Rankings are still labelled **partial** in three cases: the HTTP budget (30 requests) runs out, which happens for roughly three months or more of a very busy repository; more than 1,000 PRs were merged on one day; or a request fails mid-way.
- `api_total_count` is GitHub's search-index count. It can lag slightly behind the live state and is flagged unreliable if GitHub reports `incomplete_results`.
- Merged-PR listings are ordered by actual merge time in Python (earliest or most recently merged first), over the whole matching population, and return at most 50 records. This costs one request per 100 matching PRs.
- Bots (e.g. `dependabot[bot]`) are counted as authors and flagged with `is_bot`.
- Each search tool call re-checks repository visibility, which costs one extra GitHub request. The model also sometimes calls `get_repository` first, which is redundant.
- Retrieval is sequential (one GitHub request at a time); see docs/improvements.md §4.
