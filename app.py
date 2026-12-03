"""RepoLens Streamlit app: Ask Agent | Run Explorer | Evaluation Dashboard.

Everything shown in the explorer and dashboard is read from real files in
logs/<phase>/ and evaluation/results/<phase>/. Nothing is synthesised.
Run with:  python -m streamlit run app.py
"""

from __future__ import annotations

import json
from datetime import datetime
from pathlib import Path

import streamlit as st

from agent import run_agent
from config import AGENT_VERSION, PROJECT_ROOT, agent_version, load_settings
from logger import read_run

st.set_page_config(page_title="RepoLens", layout="wide")
PHASES = ["phase1", "phase2"]
# Exploratory suite (evaluation/cases_extended.json) keeps its own logs and results folders.
FOLDERS = PHASES + ["extended/phase1", "extended/phase2"]


# ----------------------------------------------------------------- helpers

def show_metrics(metrics: dict) -> None:
    cols = st.columns(6)
    cols[0].metric("Latency", f"{metrics.get('duration_ms', 0) / 1000:.1f} s")
    cols[1].metric("Model calls", metrics.get("model_calls", 0))
    cols[2].metric("Tool calls", metrics.get("tool_calls", 0))
    cols[3].metric("HTTP requests", metrics.get("http_requests", 0))
    cols[4].metric("Tokens (in/out)", f"{metrics.get('input_tokens', 0)}/{metrics.get('output_tokens', 0)}")
    cost = metrics.get("estimated_cost_usd")
    cols[5].metric("Est. cost", "unknown" if cost is None else f"${cost:.5f}")
    st.caption(f"Total provider tokens: {metrics.get('total_tokens', 0)} · thinking: "
               f"{metrics.get('thoughts_tokens', 0)} · retries: {metrics.get('retries', 0)}")


def show_result(result: dict) -> None:
    status = result["status"]
    badge = {"success": st.success, "partial": st.warning, "error": st.error}.get(status, st.info)
    badge(f"Status: {status}")
    st.markdown(result["answer"])
    if result.get("facts"):
        st.subheader("Facts")
        st.dataframe(result["facts"], use_container_width=True)
    if result.get("comparisons"):
        st.subheader("Comparisons (computed in Python)")
        st.dataframe(result["comparisons"], use_container_width=True)
    if result.get("author_rankings"):
        st.subheader("Author rankings")
        st.dataframe(result["author_rankings"], use_container_width=True)
    if result.get("listed_items"):
        st.subheader("Listed items")
        for item in result["listed_items"]:
            st.markdown(f"- [{item['repository']}#{item['number']}]({item['url']}) — {item['title']}")
    if result.get("references"):
        st.subheader("Evidence")
        for ref in result["references"]:
            st.markdown(f"- [{ref['title']}]({ref['url']})")
    if result.get("limitations"):
        st.subheader("Limitations")
        for lim in result["limitations"]:
            st.markdown(f"- {lim}")
    if result.get("resolved_date_ranges"):
        st.caption("Date ranges: " + "; ".join(result["resolved_date_ranges"]))
    st.caption(f"Run ID: `{result['run_id']}`")
    show_metrics(result.get("metrics", {}))


def local_time(timestamp: str, with_date: bool = True) -> str:
    """Show a UTC log timestamp in this computer's local time zone (logs themselves stay in UTC)."""
    try:
        local = datetime.fromisoformat(timestamp).astimezone()
    except (TypeError, ValueError):
        return str(timestamp)
    return local.strftime("%Y-%m-%d %H:%M:%S %Z" if with_date else "%H:%M:%S.%f")[: None if with_date else 12]


def log_signature(log_dir: Path) -> tuple:
    """Name, size and modification time of every run file. It changes whenever a run is
    created or appended to, so the cached index below is rebuilt exactly when needed."""
    return tuple(sorted((p.name, p.stat().st_size, p.stat().st_mtime_ns) for p in log_dir.glob("*.jsonl")))


@st.cache_data(show_spinner=False)
def run_index(log_dir: str, signature: tuple) -> list[dict]:
    """Summaries of every run file in a log directory, newest first.

    `signature` must be a normal (hashed) argument: Streamlit ignores parameters whose
    names start with an underscore when deciding whether to reuse the cache."""
    rows = []
    for path in sorted(Path(log_dir).glob("*.jsonl"), key=lambda p: p.stat().st_mtime, reverse=True):
        records = read_run(path)
        if not records:
            continue
        first, last = records[0], records[-1]
        terminal = last["event"] in ("run_completed", "run_failed")
        rows.append({
            "run_id": first["run_id"], "started": local_time(first["timestamp"]),
            "question": first["data"].get("input", {}).get("question", ""),
            "status": last["data"].get("status", "?") if terminal else "incomplete (no terminal event)",
            "path": str(path),
        })
    return rows


def span_depths(records: list[dict]) -> dict[str, int]:
    parent_of: dict[str, str | None] = {}
    for r in records:
        parent_of.setdefault(r["span_id"], r["parent_span_id"])
    depths: dict[str, int] = {}
    for span in parent_of:
        depth, cur, seen = 0, parent_of.get(span), set()
        while cur and cur in parent_of and cur not in seen:
            seen.add(cur)
            depth += 1
            cur = parent_of.get(cur)
        depths[span] = depth
    return depths


def event_summary(r: dict) -> str:
    d = r["data"]
    e = r["event"]
    if e.startswith("llm_call"):
        calls = ", ".join(c["name"] for c in d.get("function_calls", []))
        u = d.get("usage", {})
        extra = f" → tools: {calls}" if calls else (f" → text ({len(d.get('text', ''))} chars)" if "text" in d else "")
        err = f" ERROR {d['error']['message'][:80]}" if "error" in d else ""
        return f"{d.get('purpose', '')} attempt={d.get('attempt', 0)}{extra}{err}" + \
            (f" tokens in/out={u.get('input_tokens')}/{u.get('output_tokens')}" if u else "")
    if e.startswith("tool_"):
        err = d.get("error") or (d.get("result") or {}).get("error")
        return f"{d.get('tool_name')} {json.dumps(d.get('arguments', {}))[:120]}" + (f" ERROR {err.get('kind')}" if err else "")
    if e.startswith("http_request"):
        return f"{d.get('endpoint')} status={d.get('status', '-')} page={d.get('page')} attempt={d.get('attempt')}" + \
            (f" ERROR {d['error']['kind']}" if "error" in d else "")
    if e == "pagination_progress":
        return f"page {d['page']}: {d['retrieved_so_far']}/{d['api_total_count']} next={d['has_next_page']}"
    if e == "retry_scheduled":
        return f"{d.get('target')} retry {d.get('attempt')} in {d.get('wait_seconds')}s ({d.get('reason')})"
    if e == "adaptive_retrieval_started":
        return f"SPLIT NEEDED: {d.get('api_total_count')} PRs in {'..'.join(d.get('interval', []))} exceed the 1,000 cap"
    if e in ("partition_inspected", "partition_failed"):
        return (f"depth {d.get('depth')} {d.get('start')}..{d.get('end')}: total={d.get('api_total_count')} "
                f"retrieved={d.get('retrieved')} → {d.get('decision')}" + (" ERROR" if e == "partition_failed" else ""))
    if e == "adaptive_retrieval_completed":
        return (f"{d.get('retrieved_unique')}/{d.get('original_api_total_count')} PRs from {d.get('leaf_partitions')} "
                f"partitions, {d.get('http_requests_used')} requests, complete={d.get('complete')}")
    if e == "plan_created":
        return " | ".join(d.get("steps", []))[:160]
    if e in ("run_completed", "run_failed"):
        return f"status={d.get('status')}"
    return json.dumps(d)[:160]


# ------------------------------------------------------------------- tabs

def ask_tab() -> None:
    settings = load_settings()
    st.caption(f"Code version: `{agent_version()}` · Model: `{settings.gemini_model}` · "
               f"new runs are filed in Run Explorer → **{settings.phase}** (`logs/{settings.phase}/`) · "
               f"GitHub token: {'configured' if settings.github_token else 'not configured (60 req/h, 10 searches/min)'}")
    if not settings.gemini_api_key:
        st.error("GEMINI_API_KEY is not set. Copy .env.example to .env and add a key.")
    with st.form("ask"):
        c1, c2 = st.columns(2)
        repo1 = c1.text_input("Repository", placeholder="owner/repository, e.g. encode/httpx")
        repo2 = c2.text_input("Second repository (optional)", placeholder="owner/repository")
        question = st.text_area("Question", placeholder="How many PRs were merged during October 2025?")
        submitted = st.form_submit_button("Run agent", disabled=not settings.gemini_api_key)
    # The agent runs only on an explicit submit; reruns redisplay the stored result.
    if submitted:
        with st.spinner("Running agent…"):
            st.session_state["last_result"] = run_agent(question, [repo1, repo2], settings).model_dump(mode="json")
    if "last_result" in st.session_state:
        show_result(st.session_state["last_result"])


def explorer_tab() -> None:
    phase = st.radio("Phase", FOLDERS, index=FOLDERS.index(AGENT_VERSION), horizontal=True, key="explorer_phase",
                     help="Ask Agent files new runs under the phase of the running code ({}).".format(AGENT_VERSION))
    log_dir = PROJECT_ROOT / "logs" / phase
    log_dir.mkdir(parents=True, exist_ok=True)
    runs = run_index(str(log_dir), log_signature(log_dir))
    if not runs:
        st.info(f"No runs in logs/{phase}/ yet.")
        return
    c1, c2 = st.columns([2, 1])
    text = c1.text_input("Filter by input text")
    statuses = sorted({r["status"] for r in runs})
    chosen = c2.multiselect("Terminal status", statuses, default=statuses)
    filtered = [r for r in runs if r["status"] in chosen and text.lower() in r["question"].lower()]
    if not filtered:
        st.info("No runs match the filters.")
        return
    labels = {f"{r['started']} · {r['status']} · {r['question'][:70]} · {r['run_id']}": r for r in filtered}
    run = labels[st.selectbox(f"Run ({len(filtered)} of {len(runs)})", list(labels))]
    records = read_run(Path(run["path"]))
    first, last = records[0], records[-1]

    st.markdown(f"**Run** `{run['run_id']}` · file `{Path(run['path']).relative_to(PROJECT_ROOT)}`")
    st.markdown(f"**User input:** {first['data']['input']['question']}  \n"
                f"**Repositories:** {', '.join(first['data']['input'].get('repositories') or []) or '—'} · "
                f"**Model:** `{first['data'].get('model')}` · **Version:** `{first['data'].get('agent_version')}`")
    plan = next((r for r in records if r["event"] == "plan_created"), None)
    if plan:
        st.markdown(f"**Plan** (event #{plan['sequence']}):")
        st.markdown("\n".join(f"{i}. {s}" for i, s in enumerate(plan["data"]["steps"], 1)))
    if last["event"] in ("run_completed", "run_failed"):
        st.markdown(f"**Final answer** (event #{last['sequence']}, `{last['event']}`):")
        show_result(last["data"]["final"])
    else:
        st.error("This run has no terminal event (it was interrupted before logging completed).")

    st.subheader("Chronological trace")
    depths = span_depths(records)
    st.dataframe([{
        "#": r["sequence"], "local time": local_time(r["timestamp"], with_date=False), "event": "  " * depths.get(r["span_id"], 0) + r["event"],
        "duration ms": r["duration_ms"], "span": r["span_id"], "parent": r["parent_span_id"], "summary": event_summary(r),
    } for r in records], use_container_width=True, hide_index=True)

    st.markdown("**Inspect any step** — pick its # to see everything that was logged for it:")
    by_seq = {f"#{r['sequence']} {r['event']} — {event_summary(r)[:90]}": r for r in records}
    picked = by_seq[st.selectbox("Step", list(by_seq), key=f"inspect_{first['run_id']}",
                                 label_visibility="collapsed")]
    st.caption(f"Logged at {local_time(picked['timestamp'])} · span `{picked['span_id']}` · "
               f"parent `{picked['parent_span_id']}` · duration {picked['duration_ms']} ms")
    st.json(picked["data"])

    st.subheader("Model and tool events")
    for r in records:
        if r["event"].startswith(("llm_call", "tool_", "plan_", "final_output", "adaptive_", "partition_")):
            with st.expander(f"#{r['sequence']} {r['event']} — {event_summary(r)[:110]}"):
                st.json(r["data"])

    http = [r for r in records if r["event"].startswith("http_request") or r["event"] == "pagination_progress"]
    if http:
        st.subheader("HTTP and pagination")
        st.dataframe([{"#": r["sequence"], "event": r["event"], "duration ms": r["duration_ms"],
                       "summary": event_summary(r), "rate limit": json.dumps(r["data"].get("rate_limit", {}))}
                      for r in http], use_container_width=True, hide_index=True)
    problems = [r for r in records if r["event"] in ("http_request_failed", "tool_call_failed", "tool_validation_failed",
                                                     "llm_call_failed", "retry_scheduled", "retrieval_incomplete",
                                                     "final_output_invalid", "run_failed")]
    st.subheader(f"Errors and retries ({len(problems)})")
    for r in problems:
        with st.expander(f"#{r['sequence']} {r['event']} — {event_summary(r)[:110]}"):
            st.json(r["data"])
    st.subheader("Run metrics")
    show_metrics(last["data"].get("metrics", {}))


def load_results(phase: str) -> list[Path]:
    return sorted((PROJECT_ROOT / "evaluation" / "results" / phase).glob("eval_*.json"), reverse=True)


def dashboard_tab() -> None:
    phase = st.radio("Phase", FOLDERS, index=FOLDERS.index(AGENT_VERSION), horizontal=True, key="dashboard_phase",
                     help="Ask Agent files new runs under the phase of the running code ({}).".format(AGENT_VERSION))
    files = load_results(phase)
    if not files:
        command = f"python evaluate.py --phase {phase.split('/')[-1]}" + (" --suite extended" if phase.startswith("extended") else "")
        st.info(f"No evaluation results in evaluation/results/{phase}/ yet. Run `{command}`.")
        return
    path = st.selectbox("Result file", files, format_func=lambda p: p.name)
    report = json.loads(path.read_text())
    s = report["summary"]
    st.caption(f"{report['evaluation_type']} evaluation · model `{report['model']}` · version `{report['agent_version']}` "
               f"· {local_time(report['started_at'])} → {local_time(report['finished_at'])}")
    cols = st.columns(5)
    cols[0].metric("Evaluated", s["evaluated"])
    cols[1].metric("Passed", s["passed"])
    cols[2].metric("Failed", s["failed"])
    cols[3].metric("Unverified", s["unverified"])
    cols[4].metric("Task success rate", f"{(s['task_success_rate'] or 0) * 100:.0f}%")
    cols = st.columns(5)
    cols[0].metric("Avg latency", f"{(s['avg_latency_ms'] or 0) / 1000:.1f} s")
    cols[1].metric("Median latency", f"{(s['median_latency_ms'] or 0) / 1000:.1f} s")
    cols[2].metric("Avg tokens", s["avg_total_tokens"])
    cols[3].metric("Avg tool calls", s["avg_tool_calls"])
    cols[4].metric("Avg HTTP requests", s["avg_http_requests"])
    cost = s["total_estimated_cost_usd"]
    st.caption(f"Verified success rate (excluding unverified): {s['verified_success_rate']} · total tokens "
               f"{s['total_tokens']} · total cost: {'unknown (pricing not configured)' if cost is None else f'${cost:.4f}'}")
    st.subheader("Correctness by category")
    st.dataframe([{"category": k, **v} for k, v in s["by_category"].items()], use_container_width=True, hide_index=True)
    st.subheader("Cases")
    st.dataframe([{k: c[k] for k in ("case_id", "category", "verdict", "status", "run_id", "latency_ms",
                                     "total_tokens", "tool_calls", "http_requests", "reason")} for c in report["cases"]],
                 use_container_width=True, hide_index=True)
    failed = [c for c in report["cases"] if c["verdict"] != "pass"]
    st.subheader(f"Failed and unverified cases ({len(failed)})")
    for c in failed:
        with st.expander(f"{c['case_id']} [{c['verdict']}] {c['input'][:80]} — run {c['run_id']}"):
            st.markdown(f"**Reason:** {c['reason']}")
            st.json({"expected": c["expected"], "actual": c["actual"]})

    compare_tab(phase)


def compare_tab(phase: str) -> None:
    """Phase 1 vs Phase 2 for the same suite. Pick the files to compare: an original results file,
    a *_rescored copy (current rules) or a *_corrected copy (corrected criteria)."""
    prefix = "extended/" if phase.startswith("extended") else ""
    p1, p2 = load_results(prefix + "phase1"), load_results(prefix + "phase2")
    if not (p1 and p2):
        return
    st.subheader(f"Phase 1 vs Phase 2 ({'exploratory' if prefix else 'baseline'} suite)")
    st.caption("Compare like with like: original vs original, or *_corrected vs *_corrected "
               "(same corrected criteria, see evaluation/criteria_corrections.json).")
    c1, c2 = st.columns(2)
    f1 = c1.selectbox("Phase 1 file", p1, format_func=lambda p: p.name, key=f"cmp1_{prefix}")
    f2 = c2.selectbox("Phase 2 file", p2, format_func=lambda p: p.name, key=f"cmp2_{prefix}")
    r1, r2 = json.loads(f1.read_text()), json.loads(f2.read_text())
    a, b = r1["summary"], r2["summary"]
    keys = ["evaluated", "passed", "failed", "unverified", "task_success_rate", "avg_latency_ms",
            "median_latency_ms", "avg_total_tokens", "total_tokens", "avg_tool_calls", "avg_http_requests",
            "total_http_requests", "total_retries", "total_estimated_cost_usd"]
    st.dataframe([{"metric": k, "phase1": a.get(k), "phase2": b.get(k)} for k in keys],
                 use_container_width=True, hide_index=True)
    v2 = {c["case_id"]: c for c in r2["cases"]}
    st.dataframe([{"case": c["case_id"], "phase1": c["verdict"], "phase2": v2.get(c["case_id"], {}).get("verdict"),
                   "phase1 status": c["status"], "phase2 status": v2.get(c["case_id"], {}).get("status"),
                   "phase1 run": c["run_id"], "phase2 run": v2.get(c["case_id"], {}).get("run_id")}
                  for c in r1["cases"]], use_container_width=True, hide_index=True)


st.title("RepoLens — observable GitHub intelligence agent")
tab1, tab2, tab3 = st.tabs(["Ask Agent", "Run Explorer", "Evaluation Dashboard"])
with tab1:
    ask_tab()
with tab2:
    explorer_tab()
with tab3:
    dashboard_tab()
