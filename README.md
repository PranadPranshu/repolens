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

**Prerequisites**
- **Python 3.11 or newer.** Check with `python3 --version`. macOS ships 3.9, so install a newer version first: `brew install python@3.12`, then use `python3.12` in command 1.
- **A Gemini API key.** It is free to create at <https://aistudio.google.com/apikey>.
- **Optional: a GitHub token.** Create a fine-grained token with **"Public repositories (read-only)"** access only, at <https://github.com/settings/personal-access-tokens/new>. Without one, GitHub allows 60 requests per hour and 10 searches per minute.

From the repository folder (macOS/Linux):

```bash
python3 -m venv .venv && .venv/bin/python -m pip install -r requirements.txt
cp .env.example .env && nano .env
.venv/bin/python -m streamlit run app.py
```

1. Creates a virtual environment in `.venv/` and installs the pinned dependencies.
2. Creates your local configuration and opens it in an editor. Paste your key after `GEMINI_API_KEY=` (and, optionally, your token after `GITHUB_TOKEN=`), then save with Ctrl+O, Enter, Ctrl+X. This step is manual; `.env` is git-ignored and must never be committed.
3. Starts the app. Open <http://localhost:8501> if the browser does not open by itself. Stop it with Ctrl+C.

On Windows, use `.venv\Scripts\python` instead of `.venv/bin/python`, and `copy` instead of `cp`.

## Reviewing the saved work (no API key needed)

| To see | Do this |
|---|---|
| Saved execution traces | Run logs are git-ignored. Reviewed copies of the key runs are in `evidence/runs/`. To browse them in **Run Explorer**, first run `mkdir -p logs && cp -R evidence/runs/* logs/`, start the app, then choose a phase folder (`phase1`, `phase2`, `extended/phase1`, `extended/phase2`) and use **Inspect any step**. Run IDs are listed in [docs/submission_evidence.md](docs/submission_evidence.md). |
| Saved evaluation results | **Evaluation Dashboard** tab, or the files in `evaluation/results/<phase>/`. "Phase 1 vs Phase 2" compares two files you choose. |
| Original vs corrected criteria | Original results are unchanged (`eval_<time>.json`). `*_corrected.json` re-scores the same saved answers with the corrections in `evaluation/criteria_corrections.json` (case 19 and the case 15/X04 ranking rule, each with its reason). `*_rescored.json` re-scores with the current rules only. Historical Phase 1 score: 18/22. Under the corrected criteria: Phase 1 19/22, Phase 2 21/22 (case 05 awaiting manual review). |
| The bug fix | `tools.py`: `select_by_merge_time()` and the list branch of `search_merged_prs()`. Test: `tests/test_merge_order.py`. Write-up: [docs/debugging.md](docs/debugging.md). |
| The feature | `retrieval.py`: `collect_merged_prs()`. Tests: `tests/test_adaptive_retrieval.py`. Write-up: [docs/improvements.md](docs/improvements.md). |
| The two versions | `git tag -n1` lists `phase1-baseline` and `phase2-improved`. `git diff phase1-baseline phase2-improved --stat` shows what changed. `git checkout phase1-baseline` runs the Phase 1 code (`git checkout master` to return). |
| The report | [docs/submission_report.md](docs/submission_report.md). The DOCX/PDF are built by `docs/build_report.py`, whose tools are not app dependencies. |

## Tests and evaluations

```bash
.venv/bin/python -m pytest -q                       # 125 offline tests (mocked GitHub and Gemini; no API cost)
.venv/bin/python verify_cases.py                    # re-derive ground truth from GitHub -> evaluation/expected_results.json
.venv/bin/python evaluate.py --phase phase2         # live agent on the 22 baseline cases (Gemini key needed)
.venv/bin/python verify_cases.py --suite extended && .venv/bin/python evaluate.py --phase phase2 --suite extended
.venv/bin/python evaluate.py --rescore evaluation/results/phase1/eval_20261203T032117Z.json --corrected   # no API calls
```

Run `verify_cases.py` shortly before `evaluate.py`, because some cases (open issues) use data that changes. A live run takes about 10–20 minutes and is subject to the Gemini free tier's rate limits.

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

```mermaid
flowchart LR
    user(["User"])

    subgraph local["Your computer"]
        direction LR
        subgraph ui["Streamlit UI: app.py"]
            ask["Ask Agent"]
            explorer["Run Explorer"]
            dash["Evaluation Dashboard"]
        end

        subgraph harness["Python harness: agent.py"]
            agentloop["validate input<br/>plan<br/>tool loop<br/>final answer<br/>guards + comparisons"]
        end

        model["model.py<br/>Gemini calls, retries,<br/>token accounting"]
        tools["tools.py: 4 tools<br/>get_repository<br/>search_merged_prs<br/>search_issues<br/>get_pr_author_stats"]
        retrieval["retrieval.py<br/>adaptive merge-date splitting"]
        client["github_client.py<br/>retries, rate limits,<br/>pagination, public-only"]
        logger["logger.py<br/>redaction"]
        logs[("logs/phase/run_id.jsonl")]

        subgraph evalbox["Evaluation"]
            evaluate["evaluate.py"]
            verify["verify_cases.py<br/>independent ground truth"]
            results[("evaluation/results/")]
        end
    end

    gemini["Google Gemini API<br/>gemini-3.1-flash-lite"]
    github["GitHub REST API<br/>read-only GET"]

    user --> ask
    ask --> agentloop
    agentloop <-->|"prompts, tool schemas,<br/>tool results"| model
    model <--> gemini
    agentloop -->|"validated tool calls"| tools
    tools --> retrieval
    tools --> client
    retrieval --> client
    client <-->|"repository names,<br/>search queries"| github
    agentloop --> logger
    tools --> logger
    client --> logger
    logger --> logs
    logs --> explorer

    evaluate -->|"runs every case"| agentloop
    evaluate --> results
    verify -->|"own HTTP client,<br/>no RepoLens code"| github
    verify -.->|"expected answers"| evaluate
    results --> dash
```

What happens during one question:

```mermaid
sequenceDiagram
    autonumber
    actor U as User
    participant H as Harness (agent.py)
    participant G as Gemini
    participant T as Tools (Python)
    participant GH as GitHub API
    participant L as JSONL log

    U->>H: question (+ optional repositories)
    H->>L: run_started
    H->>G: plan request
    G-->>H: plan steps
    loop until Gemini answers in text, or a budget runs out
        H->>G: question + plan + previous tool results
        G-->>H: function call (tool name + arguments)
        H->>T: validate arguments, then run the tool
        T->>GH: GET /repos/... and /search/issues (paginated)
        GH-->>T: JSON pages
        T-->>H: counts, records, completeness flags (computed in Python)
        H->>L: tool_call and http_request events
    end
    H->>G: finalise: structured JSON answer from the tool results only
    G-->>H: status, answer, facts, references, limitations
    H->>H: guards (no success without retrieval), comparisons in Python
    H->>L: run_completed (metrics, tokens)
    H-->>U: answer with evidence links
```

The responsibilities are split deliberately:
- **Gemini** interprets the question, plans, chooses tools and writes the answer.
- **Python** does all HTTP, validation, pagination, filtering, counting, sorting, aggregation and comparison.
- Every step is logged locally and can be inspected in the Run Explorer.

The four tools are `get_repository`, `search_merged_prs`, `search_issues` and `get_pr_author_stats`. See [docs/architecture.md](docs/architecture.md) and [docs/decisions.md](docs/decisions.md).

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
  - **Regression fix:** "list all" is now distinguished from "list N" (`all_requested`).
  - **Runs are filed by the version of the code that produced them.** See the development journal.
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
- Directional reversed dates ("from 2025-11-30 to 2025-11-01") are still reordered without telling the user (exploratory case X16).
- The model sometimes repeats identical tool calls (exploratory case X02).
- Logged configuration and evaluation results include the absolute path of the local `logs/` folder.
