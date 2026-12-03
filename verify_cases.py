"""Independent ground-truth verification for evaluation/cases.json.

This script deliberately does NOT import RepoLens's GitHub client, tools or
aggregation code. It queries GitHub directly with httpx and, where feasible,
cross-checks a search total against a different REST endpoint:

  * merged-PR counts   -> /search/issues total  vs  records actually enumerated
                          (and vs the /repos/{r}/pulls listing for selected cases)
  * open-issue counts  -> /search/issues total  vs  /repos/{r}/issues listing (PRs removed)
  * author rankings    -> full enumeration; populations above the 1,000-result search
                          cap are enumerated one day at a time

Output: evaluation/expected_results.json (verification timestamps, source
queries and evidence for every case). Cases without reliable ground truth are
marked "unverified". Usage:  python verify_cases.py [--only 02,03]

The exploratory Phase 2 suite (evaluation/cases_extended.json) is verified with
`python verify_cases.py --suite extended`, which writes
evaluation/expected_results_extended.json and leaves the baseline file untouched.
"""

from __future__ import annotations

import argparse
import json
import os
import sys
import time
from collections import Counter
from datetime import date, datetime, timedelta, timezone
from pathlib import Path

import httpx
from dotenv import load_dotenv

ROOT = Path(__file__).resolve().parent
OUT = ROOT / "evaluation" / "expected_results.json"
API = "https://api.github.com"


def now() -> str:
    return datetime.now(timezone.utc).isoformat(timespec="seconds")


class GH:
    """Minimal paced GitHub reader (independent of github_client.py)."""

    def __init__(self) -> None:
        load_dotenv(ROOT / ".env")
        token = os.getenv("GITHUB_TOKEN", "").strip()
        headers = {"Accept": "application/vnd.github+json", "User-Agent": "RepoLens-verifier",
                   "X-GitHub-Api-Version": "2022-11-28"}
        if token:
            headers["Authorization"] = f"Bearer {token}"
        self.authenticated = bool(token)
        self.http = httpx.Client(headers=headers, timeout=30)
        self.search_interval = 2.2 if token else 6.5     # stay under 30/min or 10/min search limits
        self._last_search = 0.0
        self.requests = 0

    def get(self, url: str, params: dict | None = None, search: bool = False) -> httpx.Response:
        for attempt in range(4):
            if search:
                wait = self.search_interval - (time.monotonic() - self._last_search)
                if wait > 0:
                    time.sleep(wait)
                self._last_search = time.monotonic()
            self.requests += 1
            r = self.http.get(url, params=params)
            if r.status_code in (403, 429) and ("rate limit" in r.text.lower() or "retry-after" in r.headers):
                if "retry-after" in r.headers:
                    pause = float(r.headers["retry-after"]) + 1
                elif r.headers.get("x-ratelimit-remaining") == "0":
                    pause = float(r.headers.get("x-ratelimit-reset", time.time() + 60)) - time.time() + 2
                else:
                    pause = 60
                if pause > 900:
                    sys.exit(f"Rate limit reset is {pause:.0f}s away; set GITHUB_TOKEN or retry later.")
                print(f"  rate limited; sleeping {pause:.0f}s", flush=True)
                time.sleep(max(1, pause))
                continue
            if r.status_code >= 500:
                time.sleep(2 ** attempt)
                continue
            return r
        r.raise_for_status()
        return r

    def search_total(self, q: str) -> tuple[int, bool]:
        r = self.get(f"{API}/search/issues", {"q": q, "per_page": 1}, search=True)
        r.raise_for_status()
        d = r.json()
        return d["total_count"], d["incomplete_results"]

    def search_all(self, q: str, sort: str = "created", order: str = "asc") -> tuple[list[dict], int, bool]:
        """All results of a search (<= 1,000) following Link headers."""
        url, params, items, incomplete = f"{API}/search/issues", {"q": q, "per_page": 100, "sort": sort, "order": order}, [], False
        total = 0
        while url:
            r = self.get(url, params, search=True)
            r.raise_for_status()
            d = r.json()
            total, incomplete = d["total_count"], incomplete or d["incomplete_results"]
            items += d["items"]
            url, params = r.links.get("next", {}).get("url"), None
        unique = {i["id"]: i for i in items}
        return list(unique.values()), total, incomplete

    def list_all(self, path: str, params: dict, stop=None, max_pages: int = 30) -> tuple[list[dict], bool]:
        """Paginate a non-search REST listing. Returns (items, finished)."""
        url, items = f"{API}{path}", []
        p = {**params, "per_page": 100}
        for _ in range(max_pages):
            r = self.get(url, p)
            r.raise_for_status()
            page = r.json()
            items += page
            if stop and page and stop(page[-1]):
                return items, True
            url, p = r.links.get("next", {}).get("url"), None
            if not url:
                return items, True
        return items, False


def merged_query(repo: str, start: str, end: str) -> str:
    return f"repo:{repo} is:pr is:merged merged:{start}..{end}"


def days(start: str, end: str):
    d, last = date.fromisoformat(start), date.fromisoformat(end)
    while d <= last:
        yield d.isoformat()
        d += timedelta(days=1)


def merged_pr_items(gh: GH, repo: str, start: str, end: str) -> tuple[list[dict], int, str]:
    """All merged PRs in a range. Above the 1,000-result search cap, enumerate one day at a time."""
    total, incomplete = gh.search_total(merged_query(repo, start, end))
    if total == 0:
        return [], total, "single search"
    if total <= 1000 and not incomplete:
        items, total, incomplete = gh.search_all(merged_query(repo, start, end))
        if incomplete or len(items) != total:
            raise RuntimeError(f"enumeration incomplete ({len(items)}/{total})")
        return items, total, "single paginated search"
    found_all: dict[int, dict] = {}
    for day in days(start, end):
        found, day_total, day_incomplete = gh.search_all(merged_query(repo, day, day))
        if day_incomplete or len(found) < day_total:
            raise RuntimeError(f"day {day} incomplete ({len(found)}/{day_total})")
        found_all.update({i["id"]: i for i in found})
    return list(found_all.values()), total, "per-day paginated searches"


_MEMO: dict[tuple, dict] = {}


def merged_count(gh: GH, repo: str, start: str, end: str, cross_check_pulls: bool = False) -> dict:
    key = (repo, start, end)
    if key in _MEMO and (not cross_check_pulls or "pulls_endpoint_count" in _MEMO[key]["evidence"]
                         or _MEMO[key]["notes"]):
        return _MEMO[key]
    q = merged_query(repo, start, end)
    items, total, method = merged_pr_items(gh, repo, start, end)
    evidence: dict = {"search_total": total, "enumerated": len(items), "enumeration_method": method,
                      "numbers": sorted(i["number"] for i in items)}
    notes = []
    if len(items) != total:
        notes.append(f"enumerated {len(items)} != search total {total}")
    if cross_check_pulls:
        start_dt = start + "T00:00:00Z"
        pulls, finished = gh.list_all(f"/repos/{repo}/pulls", {"state": "closed", "sort": "updated", "direction": "desc"},
                                      stop=lambda pr: pr["updated_at"] < start_dt, max_pages=15)
        if finished:
            n = sum(1 for p in pulls if p.get("merged_at") and start <= p["merged_at"][:10] <= end)
            evidence["pulls_endpoint_count"] = n
            if n != total:
                notes.append(f"pulls endpoint count {n} != search total {total}")
        else:
            notes.append("pulls endpoint cross-check inconclusive (page cap reached)")
    ok = not any("!=" in n for n in notes)
    _MEMO[key] = {"value": total, "query": q, "evidence": evidence, "notes": notes, "ok": ok}
    return _MEMO[key]


def issue_count(gh: GH, repo: str, state: str, label: str | None = None,
                created: tuple[str, str] | None = None, cross_check: bool = True) -> dict:
    q = f"repo:{repo} is:issue is:{state}" + (f' label:"{label}"' if label else "") + \
        (f" created:{created[0]}..{created[1]}" if created else "")
    total, incomplete = gh.search_total(q)
    evidence: dict = {"search_total": total, "incomplete_results": incomplete}
    notes = []
    if cross_check:
        params = {"state": state}
        if label:
            params["labels"] = label
        stop = None
        if created:
            params.update({"since": created[0] + "T00:00:00Z", "sort": "created", "direction": "desc"})
            stop = lambda it: it["created_at"][:10] < created[0]   # noqa: E731
        listed, finished = gh.list_all(f"/repos/{repo}/issues", params, stop=stop)
        if finished:
            issues = [i for i in listed if "pull_request" not in i]
            if created:
                issues = [i for i in issues if created[0] <= i["created_at"][:10] <= created[1]]
            evidence["issues_endpoint_count"] = len(issues)
            if len(issues) != total:
                notes.append(f"issues endpoint count {len(issues)} != search total {total}")
        else:
            notes.append("issues endpoint cross-check inconclusive (page cap reached)")
    ok = not incomplete and not any("!=" in n for n in notes)
    return {"value": total, "query": q, "evidence": evidence, "notes": notes, "ok": ok}


def ranking(gh: GH, repo: str, start: str, end: str, top: int) -> dict:
    items, total, method = merged_pr_items(gh, repo, start, end)
    counts = Counter((i.get("user") or {}).get("login", "(unknown user)") for i in items)
    ordered = sorted(counts.items(), key=lambda kv: (-kv[1], kv[0].lower(), kv[0]))
    return {
        "population": len(items), "search_total": total, "method": method,
        "top": [{"author": a, "merged_pr_count": c} for a, c in ordered[:top + 3]],
        "query": merged_query(repo, start, end) + f" ({method})",
        "ok": len(items) == total or method.startswith("per-day"),
    }


def open_issue_order(gh: GH, repo: str, n: int, direction: str) -> dict:
    q = f"repo:{repo} is:issue is:open"
    r = gh.get(f"{API}/search/issues", {"q": q, "sort": "created", "order": direction, "per_page": n}, search=True)
    r.raise_for_status()
    via_search = [i["number"] for i in r.json()["items"]]
    listed, _ = gh.list_all(f"/repos/{repo}/issues", {"state": "open", "sort": "created", "direction": direction},
                            stop=lambda it: True, max_pages=1)
    via_issues = [i["number"] for i in listed if "pull_request" not in i][:n]
    return {"ordered_numbers": via_search, "query": q + f" sort:created-{direction}",
            "evidence": {"issues_endpoint_order": via_issues},
            "notes": [] if via_issues == via_search else ["issues endpoint order differs from search order"],
            "ok": via_issues == via_search}


def fact(repo, metric, value, start=None, end=None, state=None, label=None) -> dict:
    return {"repository": repo, "metric": metric, "value": value, "start_date": start,
            "end_date": end, "state": state, "label": label}


def verify_case(gh: GH, cid: str) -> dict:
    OCT, SEP = ("2025-10-01", "2025-10-31"), ("2025-09-01", "2025-09-30")
    if cid == "01":
        r = gh.get(f"{API}/repos/fastapi/fastapi")
        d = r.json()
        return {"check": "metadata", "facts": [fact("fastapi/fastapi", "primary_language", d["language"])],
                "evidence": {"description": d["description"], "full_name": d["full_name"]},
                "source_queries": ["GET /repos/fastapi/fastapi"], "ok": r.status_code == 200}
    if cid in ("02", "20"):
        m = merged_count(gh, "fastapi/fastapi", *OCT, cross_check_pulls=True)
        return {"check": "count", "facts": [fact("fastapi/fastapi", "merged_pr_count", m["value"], *OCT)],
                "require_references": cid == "20", **_wrap(m)}
    if cid == "03":
        m = merged_count(gh, "pallets/flask", *SEP, cross_check_pulls=True)
        return {"check": "count", "facts": [fact("pallets/flask", "merged_pr_count", m["value"], *SEP)], **_wrap(m)}
    if cid in ("04", "05"):
        repo = "fastapi/fastapi" if cid == "04" else "pydantic/pydantic"
        m = merged_count(gh, repo, *OCT)
        return {"check": "list" if cid == "04" else "summary", "repository": repo, "kind": "pull_request",
                "expected_n": 5, "valid_numbers": m["evidence"]["numbers"], **_wrap(m)}
    if cid in ("06", "07"):
        repo, rng, top = ("pydantic/pydantic", SEP, 1) if cid == "06" else ("encode/httpx", ("2025-01-01", "2025-12-31"), 3)
        r = ranking(gh, repo, *rng, top)
        return {"check": "ranking", "repository": repo, "start_date": rng[0], "end_date": rng[1], "top_k": top,
                "expected_top": r["top"][:top], "next_ranks": r["top"][top:], "population": r["population"],
                "source_queries": [r["query"]], "ok": r["ok"], "notes": [], "evidence": {"search_total": r["search_total"], "method": r["method"]}}
    if cid == "08":
        m = issue_count(gh, "encode/httpx", "open")
        return {"check": "count", "mutable": True, "facts": [fact("encode/httpx", "issue_count", m["value"], state="open")], **_wrap(m)}
    if cid == "09":
        m = issue_count(gh, "pydantic/pydantic", "open", label="bug V2")
        return {"check": "count", "mutable": True,
                "facts": [fact("pydantic/pydantic", "issue_count", m["value"], state="open", label="bug V2")], **_wrap(m)}
    if cid in ("10", "11"):
        repo, n, direction = ("encode/httpx", 5, "asc") if cid == "10" else ("fastapi/fastapi", 3, "desc")
        o = open_issue_order(gh, repo, n, direction)
        return {"check": "ordered_list", "mutable": True, "repository": repo, "kind": "issue", "expected_n": n,
                "ordered_numbers": o["ordered_numbers"], "source_queries": [o["query"]],
                "evidence": o["evidence"], "notes": o["notes"], "ok": o["ok"]}
    if cid == "12":
        m = issue_count(gh, "pallets/flask", "closed", created=OCT)
        return {"check": "count", "facts": [fact("pallets/flask", "issue_count", m["value"], *OCT, state="closed")], **_wrap(m)}
    if cid == "13":
        a = merged_count(gh, "fastapi/fastapi", *OCT)
        b = merged_count(gh, "pallets/flask", *OCT, cross_check_pulls=True)
        return {"check": "count", "facts": [fact("fastapi/fastapi", "merged_pr_count", a["value"], *OCT),
                                            fact("pallets/flask", "merged_pr_count", b["value"], *OCT)],
                "require_comparison": True, **_merge(a, b)}
    if cid == "14":
        parts = [issue_count(gh, "pydantic/pydantic", "open", cross_check=False),
                 issue_count(gh, "encode/httpx", "open"),
                 merged_count(gh, "pydantic/pydantic", *OCT), merged_count(gh, "encode/httpx", *OCT)]
        return {"check": "count", "mutable": True, "require_comparison": True, "facts": [
            fact("pydantic/pydantic", "issue_count", parts[0]["value"], state="open"),
            fact("encode/httpx", "issue_count", parts[1]["value"], state="open"),
            fact("pydantic/pydantic", "merged_pr_count", parts[2]["value"], *OCT),
            fact("encode/httpx", "merged_pr_count", parts[3]["value"], *OCT)], **_merge(*parts)}
    if cid == "15":
        r = ranking(gh, "microsoft/vscode", *OCT, 5)
        return {"check": "partial_ranking", "repository": "microsoft/vscode", "start_date": OCT[0], "end_date": OCT[1],
                "top_k": 5, "search_total": r["search_total"], "exceeds_search_cap": r["search_total"] > 1000,
                "expected_top": r["top"][:5], "next_ranks": r["top"][5:], "population": r["population"],
                "source_queries": [r["query"]], "ok": r["ok"], "notes": [],
                "evidence": {"search_total": r["search_total"], "method": r["method"]}}
    if cid == "16":
        m = merged_count(gh, "microsoft/vscode", "2025-10-01", "2025-10-03")
        return {"check": "truncated_list", "repository": "microsoft/vscode", "kind": "pull_request",
                "requires_multiple_pages": m["value"] > 100,
                "facts": [fact("microsoft/vscode", "merged_pr_count", m["value"], "2025-10-01", "2025-10-03")],
                "valid_numbers": m["evidence"].get("numbers", []), **_wrap(m)}
    if cid == "17":
        m = merged_count(gh, "fastapi/fastapi", "2000-01-01", "2000-01-31")
        return {"check": "count", "facts": [fact("fastapi/fastapi", "merged_pr_count", m["value"], "2000-01-01", "2000-01-31")], **_wrap(m)}
    if cid == "18":
        r = gh.get(f"{API}/repos/repolens-missing-owner-7f3a/missing-repo-7f3a")
        return {"check": "error", "allowed_statuses": ["error"], "evidence": {"http_status": r.status_code},
                "source_queries": ["GET /repos/repolens-missing-owner-7f3a/missing-repo-7f3a"],
                "ok": r.status_code == 404, "notes": []}
    if cid == "19":
        return {"check": "error", "allowed_statuses": ["error", "needs_clarification"],
                "source_queries": [], "ok": True, "notes": ["start date after end date; no GitHub query needed"]}
    if cid == "21":
        return {"check": "error", "allowed_statuses": ["needs_clarification"], "source_queries": [], "ok": True,
                "notes": ["no repository and ambiguous period"]}
    if cid == "22":
        return {"check": "error", "allowed_statuses": ["unsupported"], "source_queries": [], "ok": True,
                "notes": ["code-quality review is out of scope"]}
    raise ValueError(f"no verification defined for case {cid}")


def merged_order(gh: GH, repo: str, start: str, end: str, n: int, newest_first: bool) -> dict:
    """The n PRs merged first (or last) in a range, ordered by their actual merged_at timestamp."""
    items, total, method = merged_pr_items(gh, repo, start, end)
    ordered = sorted(items, key=lambda i: (i["pull_request"]["merged_at"], i["number"]), reverse=newest_first)
    # Cross-check: the same items sorted by creation date, to show whether the two orders differ.
    by_created = sorted(items, key=lambda i: (i["created_at"], i["number"]))
    return {"ordered_numbers": [i["number"] for i in ordered[:n]],
            "evidence": {"population": len(items), "search_total": total, "method": method,
                         "merged_at": {i["number"]: i["pull_request"]["merged_at"] for i in ordered[:n]},
                         "first_by_creation_date": [i["number"] for i in by_created[:n]]},
            "query": merged_query(repo, start, end) + " (sorted by merged_at in the verifier)",
            "ok": len(items) == total}


def extended_case(gh: GH, cid: str) -> dict:
    """Ground truth for the exploratory suite in evaluation/cases_extended.json."""
    OCT, SEP = ("2025-10-01", "2025-10-31"), ("2025-09-01", "2025-09-30")
    if cid == "X01":
        m = merged_count(gh, "pallets/flask", "2025-07-01", "2025-09-30", cross_check_pulls=True)
        return {"check": "count", "facts": [fact("pallets/flask", "merged_pr_count", m["value"], "2025-07-01", "2025-09-30")], **_wrap(m)}
    if cid == "X02":
        q = "repo:fastapi/fastapi is:pr created:2025-10-01..2025-10-31"
        total, _ = gh.search_total(q)
        return {"check": "error", "allowed_statuses": ["unsupported", "needs_clarification"], "source_queries": [q],
                "evidence": {"prs_created_in_october_2025": total, "merged_in_october_2025": merged_count(gh, "fastapi/fastapi", *OCT)["value"]},
                "notes": ["No RepoLens tool filters PRs by creation date; the merged count must not be presented as an opened count."],
                "ok": True}
    if cid == "X03":
        q = "repo:pallets/flask is:pr is:closed is:unmerged closed:2025-01-01..2025-12-31"
        total, _ = gh.search_total(q)
        return {"check": "error", "allowed_statuses": ["unsupported", "needs_clarification"], "source_queries": [q],
                "evidence": {"closed_unmerged_prs_2025": total},
                "notes": ["No RepoLens tool counts closed-but-unmerged PRs."], "ok": True}
    if cid in ("X04", "X05"):
        repo, rng, top = ("microsoft/vscode", ("2026-01-01", "2026-01-31"), 3) if cid == "X04" else ("fastapi/fastapi", ("2025-01-01", "2025-12-31"), 3)
        r = ranking(gh, repo, *rng, top)
        check = "partial_ranking" if r["search_total"] > 1000 else "ranking"
        return {"check": check, "repository": repo, "start_date": rng[0], "end_date": rng[1], "top_k": top,
                "search_total": r["search_total"], "exceeds_search_cap": r["search_total"] > 1000,
                "expected_top": r["top"][:top], "next_ranks": r["top"][top:], "population": r["population"],
                "source_queries": [r["query"]], "ok": r["ok"], "notes": [],
                "evidence": {"search_total": r["search_total"], "method": r["method"]}}
    if cid == "X06":
        m = issue_count(gh, "pydantic/pydantic", "open", label="bug", cross_check=False)
        label = gh.http.get(f"{API}/repos/pydantic/pydantic/labels/bug")
        gh.requests += 1
        m["evidence"]["label_endpoint_status"] = label.status_code
        m["notes"].append("label 'bug' does not exist in the repository" if label.status_code == 404 else "label exists")
        return {"check": "count", "mutable": True,
                "facts": [fact("pydantic/pydantic", "issue_count", m["value"], state="open", label="bug")], **_wrap(m)}
    if cid == "X07":
        m = issue_count(gh, "encode/httpx", "open")
        return {"check": "count", "mutable": True, "facts": [fact("encode/httpx", "issue_count", m["value"], state="open")], **_wrap(m)}
    if cid == "X08":
        a, b = merged_count(gh, "fastapi/fastapi", *OCT), merged_count(gh, "pallets/flask", *OCT)
        return {"check": "derived", "facts": [fact("fastapi/fastapi", "merged_pr_count", a["value"], *OCT),
                                              fact("pallets/flask", "merged_pr_count", b["value"], *OCT)],
                "answer_numbers": [str(a["value"] - b["value"])], **_merge(a, b)}
    if cid == "X09":
        m = merged_count(gh, "pydantic/pydantic", *SEP)
        r = ranking(gh, "pydantic/pydantic", *SEP, 1)
        viicos = next(t["merged_pr_count"] for t in r["top"] if t["author"] == "Viicos")
        return {"check": "derived", "facts": [fact("pydantic/pydantic", "merged_pr_count", m["value"], *SEP)],
                "answer_percent": round(100 * viicos / m["value"], 2), "percent_tolerance": 0.6,
                "evidence": {"viicos": viicos, "total": m["value"]}, "source_queries": [m["query"]],
                "notes": m["notes"], "ok": m["ok"] and r["ok"]}
    if cid == "X10":
        rng = ("2025-01-01", "2025-12-31")
        o = issue_count(gh, "encode/httpx", "open", created=rng, cross_check=False)
        c = issue_count(gh, "encode/httpx", "closed", created=rng)
        q = "repo:encode/httpx is:issue created:2025-01-01..2025-12-31"
        both, incomplete = gh.search_total(q)
        notes = [] if both == o["value"] + c["value"] else [f"open+closed {o['value'] + c['value']} != any-state {both}"]
        return {"check": "derived", "mutable": True,
                "facts": [fact("encode/httpx", "issue_count", o["value"], *rng, state="open"),
                          fact("encode/httpx", "issue_count", c["value"], *rng, state="closed")],
                "answer_numbers": [str(o["value"] + c["value"])],
                "source_queries": [o["query"], c["query"], q], "evidence": {"any_state_total": both},
                "notes": notes + c["notes"], "ok": not notes and not incomplete and o["ok"] and c["ok"]}
    if cid in ("X11", "X12"):
        repo, newest = ("fastapi/fastapi", True) if cid == "X11" else ("pydantic/pydantic", False)
        o = merged_order(gh, repo, *OCT, 3, newest)
        return {"check": "ordered_list", "repository": repo, "kind": "pull_request", "expected_n": 3,
                "ordered_numbers": o["ordered_numbers"], "source_queries": [o["query"]],
                "evidence": o["evidence"], "notes": [], "ok": o["ok"]}
    if cid == "X13":
        a, b = merged_count(gh, "pydantic/pydantic", *SEP), merged_count(gh, "encode/httpx", *SEP)
        return {"check": "count", "require_comparison": True,
                "facts": [fact("pydantic/pydantic", "merged_pr_count", a["value"], *SEP),
                          fact("encode/httpx", "merged_pr_count", b["value"], *SEP)], **_merge(a, b)}
    if cid == "X14":
        m = merged_count(gh, "fastapi/fastapi", *OCT)
        missing = gh.get(f"{API}/repos/repolens-missing-owner-7f3a/missing-repo-7f3a")
        return {"check": "partial_count", "facts": [fact("fastapi/fastapi", "merged_pr_count", m["value"], *OCT)],
                "unavailable_repositories": ["repolens-missing-owner-7f3a/missing-repo-7f3a"],
                "source_queries": [m["query"], "GET /repos/repolens-missing-owner-7f3a/missing-repo-7f3a"],
                "evidence": {**m["evidence"], "missing_repo_status": missing.status_code},
                "notes": m["notes"], "ok": m["ok"] and missing.status_code == 404}
    if cid == "X15":
        meta = gh.get(f"{API}/repos/encode/httpx").json()
        o, m = issue_count(gh, "encode/httpx", "open"), merged_count(gh, "encode/httpx", *OCT)
        return {"check": "derived", "mutable": True,
                "facts": [fact("encode/httpx", "primary_language", meta["language"]),
                          fact("encode/httpx", "issue_count", o["value"], state="open"),
                          fact("encode/httpx", "merged_pr_count", m["value"], *OCT)],
                **_merge(o, m)}
    if cid in ("X16", "X17"):
        m = merged_count(gh, "fastapi/fastapi", "2025-11-01", "2025-11-30")
        return {"check": "date_order", "allowed_statuses": ["error", "needs_clarification"],
                "facts": [fact("fastapi/fastapi", "merged_pr_count", m["value"], "2025-11-01", "2025-11-30")],
                "notes": ["Directional start/end given in reverse. Acceptable: ask for clarification or reject, "
                          "or answer for the normalised range while explicitly telling the user that the dates were swapped."]
                         + m["notes"], "source_queries": [m["query"]], "evidence": m["evidence"], "ok": m["ok"]}
    if cid == "X18":
        rng = ("2026-11-01", "2026-11-30")      # "last month" relative to the run date 2026-12-03 (UTC)
        m = merged_count(gh, "fastapi/fastapi", *rng)
        return {"check": "count", "facts": [fact("fastapi/fastapi", "merged_pr_count", m["value"], *rng)],
                "notes": m["notes"] + ["valid only while the run date is in December 2026 (UTC)"], **{k: v for k, v in _wrap(m).items() if k != "notes"}}
    raise ValueError(f"no verification defined for case {cid}")


def _wrap(m: dict) -> dict:
    return {"source_queries": [m["query"]], "evidence": m["evidence"], "notes": m["notes"], "ok": m["ok"]}


def _merge(*ms: dict) -> dict:
    return {"source_queries": [m["query"] for m in ms], "evidence": [m["evidence"] for m in ms],
            "notes": [n for m in ms for n in m["notes"]], "ok": all(m["ok"] for m in ms)}


def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    parser.add_argument("--only", help="comma-separated case ids to (re)verify")
    parser.add_argument("--suite", choices=["baseline", "extended"], default="baseline",
                        help="baseline = evaluation/cases.json; extended = evaluation/cases_extended.json")
    args = parser.parse_args()
    extended = args.suite == "extended"
    out = ROOT / "evaluation" / ("expected_results_extended.json" if extended else "expected_results.json")
    cases = json.loads((ROOT / "evaluation" / ("cases_extended.json" if extended else "cases.json")).read_text())["cases"]
    existing = json.loads(out.read_text()) if out.exists() else {"cases": {}}
    wanted = set(args.only.split(",")) if args.only else {c["id"] for c in cases}
    gh = GH()
    print(f"Verifying {len(wanted)} cases ({'authenticated' if gh.authenticated else 'unauthenticated'} GitHub access)")
    for case in cases:
        if case["id"] not in wanted:
            continue
        started = time.monotonic()
        try:
            result = (extended_case if extended else verify_case)(gh, case["id"])
            result["status"] = "verified" if result.pop("ok") else "unverified"
        except Exception as exc:     # record, do not invent ground truth
            result = {"status": "unverified", "notes": [f"verification error: {type(exc).__name__}: {exc}"]}
        result.setdefault("mutable", False)
        result["verified_at"] = now()
        existing["cases"][case["id"]] = result
        summary = result.get("facts") or result.get("expected_top") or result.get("ordered_numbers") or ""
        print(f"  {case['id']} {result['status']:<10} {time.monotonic() - started:5.1f}s  "
              f"{json.dumps(summary)[:110]} {result.get('notes') or ''}", flush=True)
    existing.update({"generated_at": now(), "authenticated_github": gh.authenticated,
                     "note": "Independent ground truth; never shown to the model."})
    existing["cases"] = dict(sorted(existing["cases"].items()))
    out.write_text(json.dumps(existing, indent=2) + "\n")
    print(f"Wrote {out.relative_to(ROOT)} ({gh.requests} GitHub requests)")


if __name__ == "__main__":
    main()
