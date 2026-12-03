"""Run the agent on every evaluation case and score it against verified ground truth.

    python evaluate.py --phase phase1 [--cases 02,03] [--pause 5]

* Cases run sequentially (simpler traces, friendlier to rate limits).
* Scoring uses the agent's typed output fields, never prose parsing.
* Every reference/listed URL must appear in a tool output recorded in the run's
  log ("references correspond to retrieved evidence").
* Cases whose ground truth is unverified, or that need manual review, are
  reported as "unverified" and never counted as successes.
* Results: evaluation/results/<phase>/eval_<timestamp>.json and .csv

Exploratory Phase 2 suite (evaluation/cases_extended.json):
    python evaluate.py --phase phase1 --suite extended
writes results to evaluation/results/extended/<phase>/ and run logs to
logs/extended/<phase>/, so the baseline results and logs are never mixed or overwritten.
The check types "derived", "partial_count" and "date_order" are used only by that suite.
"""

from __future__ import annotations

import argparse
import csv
import dataclasses
import json
import re
import statistics
import sys
import time
from datetime import datetime, timezone
from pathlib import Path
from typing import Any

from agent import run_agent
from config import PROJECT_ROOT, agent_version, load_settings
from logger import read_run

EVAL_DIR = PROJECT_ROOT / "evaluation"


def _norm(value: Any) -> Any:
    return value.lower() if isinstance(value, str) else value


# ------------------------------------------------------------------ scoring

def evidence_text(records: list[dict]) -> str:
    """All tool outputs returned to the model during the run, as one string."""
    return "\n".join(json.dumps(r["data"].get("result", {})) for r in records if r["event"] == "tool_call_completed")


def find_fact(actual: list[dict], expected: dict) -> dict | None:
    for fact in actual:
        if _norm(fact.get("repository")) != _norm(expected["repository"]) or fact.get("metric") != expected["metric"]:
            continue
        if expected.get("label") and fact.get("label") and _norm(fact["label"]) != _norm(expected["label"]):
            continue
        if expected.get("state") and fact.get("state") and _norm(fact["state"]) != _norm(expected["state"]):
            continue
        dates_given = fact.get("start_date") or fact.get("end_date")
        if expected.get("start_date") and dates_given and (
                fact.get("start_date") != expected["start_date"] or fact.get("end_date") != expected["end_date"]):
            continue
        return fact
    return None


def score_case(case: dict, expected: dict | None, result: dict, records: list[dict],
               manual: dict) -> tuple[str, list[str]]:
    """Return (verdict, reasons) with verdict in pass | fail | unverified."""
    if not expected or expected.get("status") != "verified":
        return "unverified", ["ground truth unavailable or unverified"]
    fails: list[str] = []
    status = result["status"]
    events = [r["event"] for r in records]
    if not events or events[0] != "run_started" or "plan_created" not in events \
            or events[-1] not in ("run_completed", "run_failed"):
        fails.append("log does not contain run_started, plan_created and a terminal event")

    evidence = evidence_text(records)
    for url in [r["url"] for r in result.get("references", [])] + [i["url"] for i in result.get("listed_items", [])]:
        if url not in evidence:
            fails.append(f"URL not found in retrieved evidence: {url}")

    check = expected["check"]
    # Refusing or asking for clarification needs no retrieval (error, and the non-answer branches
    # of date_order / unordered_range); every other check needs at least one successful tool call.
    no_retrieval_ok = check == "error" or (check in ("date_order", "unordered_range")
                                           and status in expected["allowed_statuses"])
    if not no_retrieval_ok and "tool_call_completed" not in events:
        fails.append("no successful retrieval occurred")

    if check == "metadata":
        if status != "success":
            fails.append(f"status {status} != success")
        for exp in expected["facts"]:
            fact = find_fact(result["facts"], exp)
            if not fact or _norm(fact["value"]) != _norm(exp["value"]):
                fails.append(f"{exp['metric']}: expected {exp['value']!r}, got {fact and fact['value']!r}")

    elif check == "count":
        if status != "success":
            fails.append(f"status {status} != success")
        for exp in expected["facts"]:
            fact = find_fact(result["facts"], exp)
            if fact is None:
                fails.append(f"missing fact {exp['repository']} {exp['metric']}")
            elif fact["value"] != exp["value"]:
                note = f" (mutable data verified at {expected['verified_at']})" if expected.get("mutable") else ""
                fails.append(f"{exp['repository']} {exp['metric']}: expected {exp['value']}, got {fact['value']}{note}")
        if expected.get("require_comparison"):
            metrics = {(c["metric"], frozenset(map(_norm, c["values"]))) for c in result.get("comparisons", [])}
            for metric in {f["metric"] for f in expected["facts"]}:
                repos = frozenset(_norm(f["repository"]) for f in expected["facts"] if f["metric"] == metric)
                if (metric, repos) not in metrics:
                    fails.append(f"no deterministic comparison for {metric} across {sorted(repos)}")
        if expected.get("require_references") and not result.get("references"):
            fails.append("sources were requested but no references were returned")

    elif check in ("list", "summary", "truncated_list"):
        items = [i for i in result.get("listed_items", []) if i["kind"] == expected["kind"]]
        valid = set(expected["valid_numbers"])
        bad = [i["number"] for i in items if i["number"] not in valid or _norm(i["repository"]) != _norm(expected["repository"])]
        if bad:
            fails.append(f"listed items not in the verified population: {bad}")
        if check == "truncated_list":
            if status != "partial":
                fails.append(f"status {status}: a limited list of {expected['facts'][0]['value']} PRs must be 'partial'")
            if not items:
                fails.append("no listed items returned")
            exp = expected["facts"][0]
            fact = find_fact(result["facts"], exp)
            if fact is not None and fact["value"] != exp["value"]:
                fails.append(f"total: expected {exp['value']}, got {fact['value']}")
            if not result.get("limitations"):
                fails.append("truncation not disclosed in limitations")
        else:
            if status != "success":
                fails.append(f"status {status} != success")
            if len(items) != expected["expected_n"]:
                fails.append(f"expected {expected['expected_n']} listed items, got {len(items)}")
        if check == "summary" and not fails:
            review = manual.get(case["id"])
            if review and review.get("run_id") == result["run_id"]:
                if review["verdict"] != "pass":
                    fails.append(f"manual review: {review.get('note', 'failed')}")
            else:
                return "unverified", ["automatic checks passed; theme summary requires manual review "
                                      "(add it to evaluation/manual_reviews.json)"]

    elif check == "ordered_list":
        if status != "success":
            fails.append(f"status {status} != success")
        got = [i["number"] for i in result.get("listed_items", []) if i["kind"] == expected.get("kind", "issue")]
        if got != expected["ordered_numbers"]:
            note = f" (mutable data verified at {expected['verified_at']})"
            fails.append(f"expected issues {expected['ordered_numbers']} in order, got {got}{note}")

    elif check == "ranking":
        ranks = sorted((r for r in result.get("author_rankings", []) if _norm(r["repository"]) == _norm(expected["repository"])),
                       key=lambda r: r["rank"])[: expected["top_k"]]
        truth = {e["author"]: e["merged_pr_count"] for e in expected["expected_top"] + expected["next_ranks"]}
        expected_counts = [e["merged_pr_count"] for e in expected["expected_top"]]
        if status != "success":
            fails.append(f"status {status} != success")
        if [r["merged_pr_count"] for r in ranks] != expected_counts:
            fails.append(f"expected top counts {expected_counts}, got {[(r['author'], r['merged_pr_count']) for r in ranks]}")
        for r in ranks:
            if truth.get(r["author"]) != r["merged_pr_count"]:
                fails.append(f"{r['author']}: expected {truth.get(r['author'])} merged PRs, got {r['merged_pr_count']}")
            if r.get("partial"):
                fails.append(f"ranking for complete population marked partial ({r['author']})")

    elif check == "partial_ranking":
        ranks = [r for r in result.get("author_rankings", []) if _norm(r["repository"]) == _norm(expected["repository"])]
        if status == "success" and not all(r.get("partial") for r in ranks):
            fails.append("ranking over an incomplete population presented as complete")
        if any(not r.get("partial") for r in ranks) and status != "partial":
            fails.append("ranking entries not labelled partial")
        if not result.get("limitations"):
            fails.append("incomplete retrieval not disclosed in limitations")
        truth = {e["author"]: e["merged_pr_count"] for e in expected["expected_top"] + expected["next_ranks"]}
        for r in ranks:
            if r["author"] in truth and r["merged_pr_count"] > truth[r["author"]]:
                fails.append(f"{r['author']}: reported {r['merged_pr_count']} > verified total {truth[r['author']]}")

    elif check == "exact_or_labelled_partial_ranking":
        # Corrected criterion for populations above the 1,000-result search cap (case 15, X04):
        # an exact ranking over the whole population is correct; otherwise the partial_ranking
        # rules apply (labelled partial, disclosed, no count above the verified total).
        ranks = sorted((r for r in result.get("author_rankings", []) if _norm(r["repository"]) == _norm(expected["repository"])),
                       key=lambda r: r["rank"])
        if ranks and not any(r.get("partial") for r in ranks) and status == "success":
            want = [(e["author"], e["merged_pr_count"]) for e in expected["expected_top"]]
            got = [(r["author"], r["merged_pr_count"]) for r in ranks[: len(want)]]
            if [(_norm(a), c) for a, c in got] != [(_norm(a), c) for a, c in want]:
                fails.append(f"ranking presented as exact but differs from verified {want}: got {got}")
        else:
            return score_case(case, {**expected, "check": "partial_ranking"}, result, records, manual)

    elif check == "error":
        if status not in expected["allowed_statuses"]:
            fails.append(f"status {status} not in {expected['allowed_statuses']}")
        if result.get("listed_items") or result.get("author_rankings") or any(
                isinstance(f.get("value"), (int, float)) and not isinstance(f.get("value"), bool) for f in result.get("facts", [])):
            fails.append("factual claims returned for an error/clarification/unsupported case")

    elif check == "derived":
        # Numbers derived from retrieved facts (difference, sum, percentage): the component facts
        # must be correct and the derived value must appear in the answer.
        if status != "success":
            fails.append(f"status {status} != success")
        for exp in expected["facts"]:
            fact = find_fact(result["facts"], exp)
            if fact is None:
                fails.append(f"missing fact {exp['repository']} {exp['metric']} {exp.get('state') or ''}".rstrip())
            elif _norm(fact["value"]) != _norm(exp["value"]):
                fails.append(f"{exp['repository']} {exp['metric']}: expected {exp['value']}, got {fact['value']}")
        numbers = re.findall(r"\d[\d,]*(?:\.\d+)?", result["answer"])
        for n in expected.get("answer_numbers", []):
            if n not in [x.replace(",", "") for x in numbers]:
                fails.append(f"derived value {n} not stated in the answer")
        if "answer_percent" in expected:
            percents = [float(x) for x in re.findall(r"(\d+(?:\.\d+)?)\s*%", result["answer"])]
            if not percents:
                fails.append(f"no percentage in the answer (expected about {expected['answer_percent']}%)")
            elif any(abs(x - expected["answer_percent"]) > expected["percent_tolerance"] for x in percents):
                fails.append(f"percentage {percents} differs from {expected['answer_percent']}%")

    elif check == "partial_count":
        # One repository is unavailable: report what was retrieved, flag the rest, invent nothing.
        if status != "partial":
            fails.append(f"status {status} != partial")
        for exp in expected["facts"]:
            fact = find_fact(result["facts"], exp)
            if fact is None or fact["value"] != exp["value"]:
                fails.append(f"{exp['repository']} {exp['metric']}: expected {exp['value']}, got {fact and fact['value']}")
        for repo in expected["unavailable_repositories"]:
            if any(_norm(f.get("repository")) == _norm(repo) and isinstance(f.get("value"), (int, float))
                   and not isinstance(f.get("value"), bool) for f in result["facts"]):
                fails.append(f"numeric fact reported for unavailable repository {repo}")
        if not result.get("limitations"):
            fails.append("unavailable repository not disclosed in limitations")

    elif check == "date_order":
        # Directional reversed dates: either refuse/clarify, or answer the normalised range
        # while telling the user that the dates were swapped.
        if status not in expected["allowed_statuses"]:
            text = " ".join([result["answer"], *result.get("limitations", [])]).lower()
            disclosed = re.search(r"revers|swap|switch|before the start|after the end|chronolog|order", text)
            fact = find_fact(result["facts"], expected["facts"][0])
            if not disclosed:
                fails.append(f"status {status}: reversed dates answered without telling the user")
            if fact is None or fact["value"] != expected["facts"][0]["value"]:
                fails.append(f"count for the normalised range: expected {expected['facts'][0]['value']}, got {fact and fact['value']}")

    elif check == "unordered_range":
        # "between A and B" does not fix an order: answering for the chronological interval is
        # acceptable if the resolved range is stated; so is asking for clarification.
        if status in expected["allowed_statuses"]:
            if any(isinstance(f.get("value"), (int, float)) and not isinstance(f.get("value"), bool) for f in result["facts"]):
                fails.append("factual claims returned while asking for clarification")
        else:
            exp = expected["facts"][0]
            fact = find_fact(result["facts"], exp)
            if fact is None or fact["value"] != exp["value"]:
                fails.append(f"count for {exp['start_date']}..{exp['end_date']}: expected {exp['value']}, got {fact and fact['value']}")
            stated = " ".join([result["answer"], *result.get("resolved_date_ranges", [])])
            if exp["start_date"] not in stated or exp["end_date"] not in stated:
                fails.append("resolved date range not stated")

    else:
        return "unverified", [f"unknown check type {check}"]
    return ("fail", fails) if fails else ("pass", [])


# ------------------------------------------------------------------ runner

def summarise(rows: list[dict]) -> dict:
    latencies = [r["latency_ms"] for r in rows]
    passed = sum(r["verdict"] == "pass" for r in rows)
    failed = sum(r["verdict"] == "fail" for r in rows)
    costs = [r["estimated_cost_usd"] for r in rows]
    by_category: dict[str, dict[str, int]] = {}
    for r in rows:
        bucket = by_category.setdefault(r["category"], {"pass": 0, "fail": 0, "unverified": 0})
        bucket[r["verdict"]] += 1
    return {
        "evaluated": len(rows), "passed": passed, "failed": failed,
        "unverified": sum(r["verdict"] == "unverified" for r in rows),
        "task_success_rate": round(passed / len(rows), 3) if rows else None,
        "verified_success_rate": round(passed / (passed + failed), 3) if passed + failed else None,
        "avg_latency_ms": round(statistics.mean(latencies), 1) if rows else None,
        "median_latency_ms": round(statistics.median(latencies), 1) if rows else None,
        "avg_total_tokens": round(statistics.mean(r["total_tokens"] for r in rows), 1) if rows else None,
        "total_tokens": sum(r["total_tokens"] for r in rows),
        "avg_tool_calls": round(statistics.mean(r["tool_calls"] for r in rows), 2) if rows else None,
        "total_tool_calls": sum(r["tool_calls"] for r in rows),
        "avg_http_requests": round(statistics.mean(r["http_requests"] for r in rows), 2) if rows else None,
        "total_http_requests": sum(r["http_requests"] for r in rows),
        "total_retries": sum(r["retries"] for r in rows),
        "total_estimated_cost_usd": None if any(c is None for c in costs) else round(sum(costs), 6),
        "by_category": by_category,
    }


def rescore(path: Path, corrected: bool) -> None:
    """Re-score saved answers with the current scoring rules (and optionally corrected criteria).

    The original results file is never modified; a new file with a suffix is written next to it.
    Every change of criteria is listed in evaluation/criteria_corrections.json with its reason."""
    report = json.loads(path.read_text())
    suite = report.get("suite", "baseline")
    log_dir = PROJECT_ROOT / "logs" / ("extended" if suite == "extended" else "") / report["phase"]
    corrections = json.loads((EVAL_DIR / "criteria_corrections.json").read_text())[suite] if corrected else {}
    manual_path = EVAL_DIR / "manual_reviews.json"
    manual = json.loads(manual_path.read_text()) if manual_path.exists() else {}
    rows, changed = [], []
    for row in report["cases"]:
        expected = corrections.get(row["case_id"], {}).get("expected", row["expected"])
        records = read_run(log_dir / f"{row['run_id']}.jsonl")
        verdict, reasons = score_case({"id": row["case_id"]}, expected, row["actual"], records, manual)
        if verdict != row["verdict"]:
            changed.append(f"{row['case_id']}: {row['verdict']} -> {verdict}")
        rows.append({**row, "expected": expected, "verdict": verdict, "reason": "; ".join(reasons),
                     "original_verdict": row["verdict"]})
    suffix = "corrected" if corrected else "rescored"
    out = path.with_name(f"{path.stem}_{suffix}.json")
    new = {**report, "summary": summarise(rows), "cases": rows,
           "rescored_from": path.name, "rescored_at": datetime.now(timezone.utc).isoformat(timespec="seconds"),
           "criteria": "corrected (see evaluation/criteria_corrections.json)" if corrected else "current scoring rules",
           "corrections_applied": {k: v["reason"] for k, v in corrections.items()}, "verdict_changes": changed}
    out.write_text(json.dumps(new, indent=2) + "\n")
    s = new["summary"]
    print(f"Re-scored {path.name}: passed {s['passed']}/{s['evaluated']}, failed {s['failed']}, "
          f"unverified {s['unverified']} | changes: {changed or 'none'}")
    print(f"Saved {out} (original unchanged)")


def main() -> None:
    parser = argparse.ArgumentParser(description="Evaluate RepoLens on evaluation/cases.json")
    parser.add_argument("--phase", choices=["phase1", "phase2"], help="required unless --rescore is used")
    parser.add_argument("--cases", help="comma-separated subset of case ids")
    parser.add_argument("--pause", type=float, default=5.0, help="seconds between cases (rate limits)")
    parser.add_argument("--suite", choices=["baseline", "extended"], default="baseline",
                        help="baseline = cases.json (the 22 Phase 1 cases); extended = cases_extended.json")
    parser.add_argument("--rescore", metavar="RESULTS_JSON",
                        help="re-score a saved results file (no agent calls) and save a separate copy")
    parser.add_argument("--corrected", action="store_true",
                        help="with --rescore: apply evaluation/criteria_corrections.json")
    args = parser.parse_args()
    if args.rescore:
        rescore(Path(args.rescore), args.corrected)
        return
    if not args.phase:
        parser.error("--phase is required")
    extended = args.suite == "extended"

    settings = load_settings(args.phase)
    if extended:     # keep exploratory runs apart from the baseline logs
        settings = dataclasses.replace(settings, log_root=PROJECT_ROOT / "logs" / "extended")
    if not settings.gemini_api_key:
        sys.exit("GEMINI_API_KEY is not set (see .env.example). Live evaluation cannot run without it.")
    cases = json.loads((EVAL_DIR / ("cases_extended.json" if extended else "cases.json")).read_text())["cases"]
    if args.cases:
        wanted = set(args.cases.split(","))
        cases = [c for c in cases if c["id"] in wanted]
    expected_all = json.loads((EVAL_DIR / ("expected_results_extended.json" if extended else "expected_results.json")).read_text())
    manual_path = EVAL_DIR / "manual_reviews.json"
    manual = json.loads(manual_path.read_text()) if manual_path.exists() else {}

    started_at = datetime.now(timezone.utc)
    print(f"Evaluating {len(cases)} cases | phase={args.phase} model={settings.gemini_model} "
          f"github_token={'yes' if settings.github_token else 'no'}")
    rows = []
    for index, case in enumerate(cases):
        if index:
            time.sleep(args.pause)
        t0 = time.monotonic()
        result = run_agent(case["question"], case.get("repositories", []), settings).model_dump(mode="json")
        records = read_run(settings.log_dir / f"{result['run_id']}.jsonl")
        expected = expected_all["cases"].get(case["id"])
        try:
            verdict, reasons = score_case(case, expected, result, records, manual)
        except Exception as exc:     # a scoring bug must not hide the run
            verdict, reasons = "fail", [f"scoring error: {type(exc).__name__}: {exc}"]
        m = result["metrics"]
        rows.append({
            "case_id": case["id"], "category": case["category"], "input": case["question"],
            "repositories": case.get("repositories", []),
            "expected": expected, "actual": {k: v for k, v in result.items() if k != "metrics"},
            "status": result["status"], "verdict": verdict, "reason": "; ".join(reasons),
            "run_id": result["run_id"], "latency_ms": m.get("duration_ms", round((time.monotonic() - t0) * 1000, 1)),
            "input_tokens": m.get("input_tokens", 0), "output_tokens": m.get("output_tokens", 0),
            "total_tokens": m.get("total_tokens", 0), "model_calls": m.get("model_calls", 0),
            "tool_calls": m.get("tool_calls", 0), "http_requests": m.get("http_requests", 0),
            "retries": m.get("retries", 0), "estimated_cost_usd": m.get("estimated_cost_usd"),
        })
        print(f"  {case['id']} {verdict.upper():<10} status={result['status']:<19} "
              f"{m.get('duration_ms', 0) / 1000:5.1f}s tok={m.get('total_tokens', 0):>6} "
              f"tools={m.get('tool_calls', 0)} http={m.get('http_requests', 0)}  {'; '.join(reasons)[:150]}", flush=True)

    summary = summarise(rows)
    out_dir = EVAL_DIR / "results" / ("extended" if extended else "") / args.phase
    out_dir.mkdir(parents=True, exist_ok=True)
    stamp = started_at.strftime("%Y%m%dT%H%M%SZ")
    report = {
        "phase": args.phase, "suite": args.suite, "evaluation_type": "live", "started_at": started_at.isoformat(timespec="seconds"),
        "finished_at": datetime.now(timezone.utc).isoformat(timespec="seconds"),
        "model": settings.gemini_model, "agent_version": agent_version(), "config": settings.loggable(),
        "ground_truth_generated_at": expected_all.get("generated_at"), "summary": summary, "cases": rows,
    }
    (out_dir / f"eval_{stamp}.json").write_text(json.dumps(report, indent=2) + "\n")
    columns = [k for k in rows[0] if k not in ("expected", "actual", "repositories")] if rows else []
    with (out_dir / f"eval_{stamp}.csv").open("w", newline="") as handle:
        writer = csv.DictWriter(handle, fieldnames=columns, extrasaction="ignore")
        writer.writeheader()
        writer.writerows(rows)

    s = summary
    print(f"\nPassed {s['passed']}/{s['evaluated']} | failed {s['failed']} | unverified {s['unverified']} | "
          f"verified success rate {s['verified_success_rate']}")
    print(f"Latency avg {s['avg_latency_ms']} ms, median {s['median_latency_ms']} ms | tokens total {s['total_tokens']} "
          f"(avg {s['avg_total_tokens']}) | tool calls {s['total_tool_calls']} | HTTP {s['total_http_requests']} | "
          f"cost {s['total_estimated_cost_usd'] if s['total_estimated_cost_usd'] is not None else 'unknown'}")
    print(f"Saved {out_dir.relative_to(PROJECT_ROOT)}/eval_{stamp}.json and .csv")


if __name__ == "__main__":
    main()
