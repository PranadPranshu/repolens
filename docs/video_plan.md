# Video plan (target 3:45–3:50, hard limit 4:00)

**Before you record:**
1. Start the app with `.venv/bin/streamlit run app.py` and wait for it to load. Do not record the terminal.
2. Open three browser tabs:
   - **A: the Streamlit app.**
   - **B:** [fastapi Oct 2025 search](https://github.com/search?q=repo%3Afastapi%2Ffastapi+is%3Apr+is%3Amerged+merged%3A2025-10-01..2025-10-31&type=pullrequests)
   - **C:** [pydantic Oct 2025 search](https://github.com/search?q=repo%3Apydantic%2Fpydantic+is%3Apr+is%3Amerged+merged%3A2025-10-01..2025-10-31&type=pullrequests)
3. In VS Code, open `tools.py`, scrolled to `select_by_merge_time`, and `retrieval.py`, scrolled to `collect_merged_prs`. Close `.env`.
4. Zoom the browser to about 125% so the log fields are readable.
5. Rehearse once. Every trace used below is a **saved** run except scene 2, which is live. Say "saved run" when showing one.

About 78% of the time is Streamlit or GitHub, and 22% is VS Code.

---

### Scene 1 — 0:00–0:20: what RepoLens is (Streamlit, Ask Agent tab)

**Screen:** the app title and the Ask Agent tab.

**Say:** "This is RepoLens, an agent that answers questions about public GitHub repositories with Gemini, a custom Python harness and four read-only GitHub tools. Success is measurable: every number must match an independently verified GitHub result, every reference must come from retrieved data, and incomplete data must be labelled as incomplete."

**Establishes:** the objective and the measurable outcome.

### Scene 2 — 0:20–0:50: a live Phase 1-style question, checked on GitHub

**Screen:** Ask Agent. Type *"How many PRs were merged into fastapi/fastapi during October 2025?"* and submit. While it runs, switch to **Tab B**.

**Say:** "I'll ask a live question. While it runs, here is the same search on github.com: forty merged pull requests." Switch back. "RepoLens says forty, with the search link as its reference."

**Highlight:** the answer (40), the Evidence link and the metrics row (tool calls, HTTP requests, tokens).

**Establishes:** a working agent with an independently verified answer.

**Fallback if the run is slow:** Run Explorer → phase1 → `run_20261203T032132_d9fc24`. Say "here is the saved baseline run of the same question."

### Scene 3 — 0:50–1:20: logs and the baseline evaluation (Run Explorer, then Evaluation Dashboard)

**Screen:** Run Explorer → your run, or the saved one. Point at the trace table, then **Inspect any step**:
- `#7 tool_call_started`: the arguments.
- `#10 http_request_started`: `params.q`, the exact GitHub query.

Then open **Evaluation Dashboard** → phase1 → `eval_20261203T032117Z.json`.

**Say:** "Every step is logged with a sequence number and its parent span: the plan, each model call, the tool arguments, and every GitHub request with its exact query. The baseline evaluation ran twenty-two cases against independently verified answers: eighteen passed. Three failures were correct lists wrongly labelled partial. The fourth was a flaw in my own test, which I corrected and documented."

**Highlight:** Passed 18, Failed 4, and the Cases table.

### Scene 4 — 1:20–2:25: the bug (Run Explorer, GitHub, VS Code, Run Explorer)

1. **1:20–1:40.** Run Explorer → **extended/phase1** → filter `first three` → `run_20261203T070046_22fe15`. Show the final answer at the top: #12179, #12147, #12001.
   - **Say:** "To find deeper failures I ran eighteen extra questions. Asked for the first three PRs merged into pydantic in October, the agent answered these three, and said they were in merge order."
2. **1:40–1:50.** Switch to **Tab C** and scroll to the oldest merges on 1 October.
   - **Say:** "They're wrong. The first merges were 12301, 12298 and 12302. Six of eight runs of these questions were wrong."
3. **1:50–2:05.** Back in Run Explorer, inspect **#13 tool_call_completed** and highlight `ordering: "PR creation date ascending"` and the three records.
   - **Say:** "The log shows the root cause. The tool picked records by creation date, because GitHub search can't sort by merge date, so it returned the oldest-*created* PRs. The model then sorted those three and presented them as fact."
4. **2:05–2:15.** VS Code, `tools.py`, `select_by_merge_time` and the list branch.
   - **Say:** "The fix is deterministic: download every matching PR, sort by merge time in Python, and let the model choose earliest or latest. A regression test reproduces the bug with synthetic data. It failed before the fix and passes now."
5. **2:15–2:25.** Run Explorer → **extended/phase2** → `run_20261203T075039_a29563`: #7 `order: merged_asc`, then #13 `ordering: "merge time … 71 of 71"`.
   - **Say:** "After the fix, the agent asks for merge order and gets 12301, 12298, 12302: six out of six runs correct."

**Establishes:** the genuine symptom, the log evidence, the root cause, the code fix, the regression test and the corrected trace.

### Scene 5 — 2:25–3:25: the feature (Run Explorer, then VS Code)

1. **2:25–2:45.** Run Explorer → **phase1** → `run_20261203T032528_c917c8` (case 15), inspect **#40**: `api_total_count: 1024`, `total_prs_considered: 1000`, `ranking_is_partial: true`, and Copilot at rank 5.
   - **Say:** "The logs also showed a retrieval limit. A GitHub search returns at most a thousand results. For VS Code in October there were 1,024 merged PRs, so the ranking was partial. It was honestly labelled, but fifth place was wrong."
2. **2:45–3:00.** VS Code, `retrieval.py`, `collect_merged_prs`.
   - **Say:** "The feature is adaptive date splitting. If a merge-date range has more than a thousand PRs, it's split into two non-overlapping halves, recursively, until each half fits. Results are de-duplicated and ranked in Python. It runs sequentially, because GitHub discourages parallel requests. It stops safely at the request budget and labels anything incomplete."
3. **3:00–3:25.** Run Explorer → **phase2** → `run_20261203T081552_b062b0`: show `#13 adaptive_retrieval_started`, the two `partition_inspected` rows (449 and 575), `#50 adaptive_retrieval_completed` (1,024 of 1,024, complete true) and the final answer.
   - **Say:** "Now all 1,024 are retrieved in two partitions, and the ranking matches the verified count exactly: meganrogge fifth, not Copilot. For January 2026 it recovers 394 missing PRs and fixes the third place. The cost is more requests: seventeen instead of twelve."

**Establishes:** the motivating evidence, the algorithm, the trade-off and the before/after coverage and ranking.

### Scene 6 — 3:25–3:50: results and limitations (Evaluation Dashboard)

**Screen:** Evaluation Dashboard → phase1 → scroll to **Phase 1 vs Phase 2**. Select `…032117Z_corrected.json` and the Phase 2 `_corrected` file.

**Say:** "Under the same criteria, Phase 1 passed nineteen of twenty-two cases; Phase 2 passes twenty-one, with the summary case awaiting my manual review. First-and-last-merged questions went from two of eight correct runs to eight of eight, and both large rankings are now complete and exact. Latency was higher, but most of that was Gemini being overloaded on the day, so I make no speed claim." "What's left: reversed dates given with 'from … to' are still swapped silently, and very large ranges stay partial by design. Everything shown is in the saved logs and the documentation. Thank you."

**Establishes:** measured before/after results, honest limitations and the conclusion.

---

**Timing check:** 20 + 30 + 30 + 65 + 60 + 25 = **230 s = 3:50**. If you run long, cut the GitHub scroll in scene 4.2, and say instead: "verified first merges are 12301, 12298 and 12302".

**Do not show:** `.env`, the terminal, API keys, the long evaluation run, or unrelated code.
