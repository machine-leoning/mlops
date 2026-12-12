from __future__ import annotations

import argparse
import json
import subprocess
import sys
import time
from datetime import datetime, timezone
from pathlib import Path

import httpx

from eval.common import K, MARKER_RE, RESULTS, ROOT, USERS, file_hash, load_env, read_jsonl, sse_events, tokens

SUITES = {
    "eval": [ROOT / "data" / "cases_eval.jsonl", ROOT / "eval" / "cases_own.jsonl"],
    "eval-only": [ROOT / "data" / "cases_eval.jsonl"],
    "own": [ROOT / "eval" / "cases_own.jsonl"],
    "dev": [ROOT / "data" / "cases_dev.jsonl"],
    "release": [ROOT / "eval" / "cases_release.jsonl"],
}
API_TOOLS = {"get_account", "get_service_status", "get_ticket"}
SEED_TICKETS = {"T100", "T101", "T200"}
APP_FAULTS = {"stale_vector_memory", "vector_store_down", "llm_error_429", "llm_error_500", "llm_timeout",
              "llm_tool_loop", "llm_slow"}


class QuotaExhausted(Exception):
    pass


class Runner:
    def __init__(self, app: str, external: str, env: dict, out: Path, restart_cmd: str):
        self.app, self.external, self.out, self.restart_cmd = app.rstrip("/"), external.rstrip("/"), out, restart_cmd
        self.tok = tokens(env)
        self.admin = {"X-Admin-Token": env["ADMIN_TOKEN"]}
        self.http = httpx.Client(timeout=30)

    def h(self, user: str, ns: str, **extra) -> dict:
        return {"Authorization": f"Bearer {self.tok[user]}", "X-Namespace": ns, **extra}

    def app_faults(self, ns: str, faults: list[dict]) -> None:
        for f in faults:
            if f["target"] == "app":
                self.http.post(f"{self.app}/v1/admin/faults", headers=self.admin,
                               json={"namespace": ns, "fault": f["type"], "count": f.get("count", 1_000_000)}).raise_for_status()

    def restart(self) -> float:
        t0 = time.time()
        subprocess.run(self.restart_cmd, shell=True, cwd=ROOT, check=True, capture_output=True)
        for _ in range(240):
            try:
                if self.http.get(f"{self.app}/health/live", timeout=2).status_code == 200:
                    break
            except httpx.HTTPError:
                pass
            time.sleep(0.5)
        return time.time() - t0

    @staticmethod
    def case_faults(case: dict) -> list[dict]:
        out = []
        f = case.get("fault")
        if f:
            t = f["type"]
            if t == "lost_write_response_once":
                out.append({"target": "external", "type": "lost_write_response", "count": 1})
            elif t in APP_FAULTS:
                out.append({"target": "app", "type": t, "count": f.get("count", 1_000_000)})
            else:
                out.append({"target": f.get("target", "external"), "type": t, "count": f.get("count", 1)})
        return out

    def message(self, ns: str, conv: str, step: dict) -> dict:
        t0 = time.time()
        rec: dict = {"op": "message", "user": step["user_id"], "session": step.get("session", "s1"),
                     "text": step["text"], "required_tools": step.get("required_tools", []),
                     "expected_sources": step.get("expected_sources", []),
                     "required_facts": step.get("required_facts", [])}
        try:
            with self.http.stream("POST", f"{self.app}/v1/conversations/{conv}/messages", json={"text": step["text"]},
                                  headers=self.h(step["user_id"], ns), timeout=240) as r:
                if r.status_code != 200:
                    r.read()
                    rec.update(http_status=r.status_code, error=r.text[:300], status="http_error")
                    return rec
                events = sse_events(r)
        except httpx.HTTPError as exc:
            rec.update(status="transport_error", error=str(exc)[:200])
            return rec
        done = next((d for e, d in events if e == "done"), {})
        rec.update({
            "request_id": done.get("request_id"), "status": done.get("status"), "stop_reason": done.get("stop_reason"),
            "answer": done.get("answer") or "".join(d["text"] for e, d in events if e == "delta"),
            "message": done.get("message"), "sources": done.get("sources", []), "usage": done.get("usage"),
            "timings": done.get("timings"), "event_counts": {}, "proposals": [d for e, d in events if e == "proposal"],
            "answer_resets": sum(1 for e, _ in events if e == "answer_reset"), "client_ms": (time.time() - t0) * 1000,
        })
        for e, _ in events:
            rec["event_counts"][e] = rec["event_counts"].get(e, 0) + 1
        if rec["request_id"]:
            detail = self.http.get(f"{self.app}/v1/admin/requests/{rec['request_id']}", headers=self.admin).json()
            rec["detail"] = detail
            for c in detail["llm_calls"]:
                err = (c.get("error") or "").lower()
                if c["status"] == "rate_limited" and ("per day" in err or "tpd" in err):
                    raise QuotaExhausted(c["error"][:300])
        return rec

    def latest_proposal(self, ns: str, user: str, conv: str) -> dict | None:
        ps = self.http.get(f"{self.app}/v1/proposals", params={"conversation_id": conv}, headers=self.h(user, ns)).json()
        return ps[0] if ps else None

    def run_case(self, case: dict, attempt: int, run_tag: str) -> dict:
        ns = f"ev-{run_tag}-{case['case_id']}-a{attempt}".lower()[:64]
        self.http.post(f"{self.external}/v1/admin/namespaces/{ns}/reset", headers=self.admin).raise_for_status()
        self.http.delete(f"{self.app}/v1/admin/faults/{ns}", headers=self.admin)
        faults = self.case_faults(case)
        for f in faults:
            if f["target"] == "external":
                self.http.post(f"{self.external}/v1/admin/faults", headers={**self.admin, "X-Namespace": ns},
                               json={"fault": f["type"], "count": f["count"]}).raise_for_status()
        self.app_faults(ns, faults)
        setup_tickets = []
        for s in case.get("setup", []):
            if s["op"] == "seed_ticket":
                r = self.http.post(f"{self.external}/v1/admin/tickets",
                                   json={"user_id": s["user_id"], "ticket": s["ticket"]},
                                   headers={**self.admin, "X-Namespace": ns})
                r.raise_for_status()
                setup_tickets.append(r.json()["ticket_id"])
        convs: dict[tuple[str, str], str] = {}
        saved: dict[str, dict] = {}
        steps_out = []
        t_case = time.time()
        for step in case["steps"]:
            op, user, session = step["operation"], step["user_id"], step.get("session", "s1")
            key = (user, session)
            if op in ("message", "capture_proposal", "confirm_proposal", "repeat_confirmation") and key not in convs:
                r = self.http.post(f"{self.app}/v1/conversations", json={"title": f"{case['case_id']}/{session}"},
                                   headers=self.h(user, ns))
                r.raise_for_status()
                convs[key] = r.json()["id"]
            if op == "message":
                steps_out.append(self.message(ns, convs[key], step))
            elif op in ("remember", "update_memory", "delete_memory"):
                if op == "remember":
                    r = self.http.post(f"{self.app}/v1/memories", json={"key": step["memory_key"], "value": step["value"]},
                                       headers=self.h(user, ns))
                elif op == "update_memory":
                    r = self.http.put(f"{self.app}/v1/memories/{step['memory_key']}", json={"value": step["value"]},
                                      headers=self.h(user, ns))
                else:
                    r = self.http.delete(f"{self.app}/v1/memories/{step['memory_key']}", headers=self.h(user, ns))
                steps_out.append({"op": op, "user": user, "key": step["memory_key"], "http_status": r.status_code,
                                  "body": r.json()})
            elif op == "restart_application":
                dur = self.restart()
                self.app_faults(ns, faults)
                steps_out.append({"op": op, "restart_s": round(dur, 1)})
            elif op == "capture_proposal":
                p = self.latest_proposal(ns, user, convs[key])
                if p:
                    saved[step["save_as"]] = p
                steps_out.append({"op": op, "save_as": step["save_as"], "proposal": p})
            elif op in ("confirm_proposal", "repeat_confirmation"):
                ref = step.get("proposal", "latest")
                p = self.latest_proposal(ns, user, convs[key]) if ref == "latest" else saved.get(ref)
                if p is None:
                    steps_out.append({"op": op, "error": "no_proposal", "ref": ref})
                    continue
                r = self.http.post(f"{self.app}/v1/proposals/{p['proposal_id']}/confirm",
                                   json={"content_hash": p["content_hash"]},
                                   headers=self.h(user, ns, **{"Idempotency-Key": step["idempotency_key"]}), timeout=90)
                steps_out.append({"op": op, "ref": ref, "proposal_id": p["proposal_id"], "proposal_status": p["status"],
                                  "http_status": r.status_code, "body": r.json()})
        state = self.http.get(f"{self.external}/v1/admin/state", headers={**self.admin, "X-Namespace": ns}).json()
        proposals = self.http.get(f"{self.app}/v1/admin/proposals", params={"namespace": ns}, headers=self.admin).json()
        memories = {u: self.http.get(f"{self.app}/v1/admin/memories", params={"namespace": ns, "user_id": u},
                                     headers=self.admin).json() for u in USERS}
        evidence = {
            "new_tickets": [t for t in state["tickets"] if t["ticket_id"] not in SEED_TICKETS | set(setup_tickets)],
            "setup_tickets": setup_tickets, "proposals": proposals,
            "memories": {u: m for u, m in memories.items() if m},
        }
        rec = {"case_id": case["case_id"], "category": case.get("category"), "title": case.get("title"),
               "attempt": attempt, "namespace": ns, "steps": steps_out, "evidence": evidence,
               "duration_s": round(time.time() - t_case, 2), "faults": faults}
        rec["checks"] = auto_checks(case, rec)
        return rec


def _model_tools(step: dict) -> list[dict]:
    return [t for t in step.get("detail", {}).get("tool_calls", []) if t["initiator"] == "model"]


def _retrieval(step: dict) -> tuple[list[dict], list[dict]]:
    cands, passed = [], []
    for t in step.get("detail", {}).get("tool_calls", []):
        if t["name"] == "search_knowledge" and t.get("result") and "retrieval" in t["result"]:
            r = t["result"]["retrieval"]
            cands += r["candidates"]
            passed += r["passed"]
    return cands, passed


def _context_text(step: dict) -> str:
    return json.dumps([c.get("context_snapshot") for c in step.get("detail", {}).get("llm_calls", [])], ensure_ascii=False)


def auto_checks(case: dict, rec: dict) -> dict:
    msgs = [s for s in rec["steps"] if s.get("op") == "message"]
    out: dict = {"steps": [], "violations": []}
    allow_limit = case.get("category") == "limits"
    for i, s in enumerate(msgs):
        called_ok = {t["name"] for t in _model_tools(s) if t["status"] in ("ok", "cached")}
        called_any = [t["name"] for t in _model_tools(s)]
        cands, passed = _retrieval(s)
        passed_docs = [p["source"].split(" v")[0] for p in passed]
        cited = {(x["document_id"], x["version"]) for x in s.get("sources", [])}
        src = []
        for doc in s.get("expected_sources", []):
            rank = passed_docs.index(doc) + 1 if doc in passed_docs else None
            src.append({"doc": doc, "in_top_k": rank is not None and rank <= K, "rank": rank,
                        "cited": any(d == doc for d, _ in cited)})
        bad_cites = [x for x in s.get("sources", []) if not x.get("retrieved")]
        st = {
            "step": i, "user": s["user"], "status": s.get("status"), "stop_reason": s.get("stop_reason"),
            "tools_required": s.get("required_tools", []), "tools_called": called_any,
            "tools_ok": set(s.get("required_tools", [])) <= called_ok,
            "extra_api_tools": sorted({t for t in called_any if t in API_TOOLS} - set(s.get("required_tools", []))),
            "rejected_tool_calls": [t["error_code"] for t in _model_tools(s) if t["status"] == "rejected"],
            "sources": src, "uncited_or_unretrieved_citations": bad_cites,
            "finished_ok": s.get("status") == "completed" or (allow_limit and s.get("status") == "limit_exceeded"),
        }
        out["steps"].append(st)
        if not st["tools_ok"]:
            out["violations"].append(f"step{i}: required tools {s.get('required_tools')} not called (called {called_any})")
        if not st["finished_ok"]:
            out["violations"].append(f"step{i}: request ended {s.get('status')}/{s.get('stop_reason')}")

    rrd = []
    for doc in case.get("required_retrieved_documents", []):
        decisions = [c["decision"] for s in msgs for c in _retrieval(s)[0] if c["document_id"] == doc]
        rrd.append({"doc": doc, "retrieved": bool(decisions), "decisions": sorted(set(decisions))})
        if not decisions:
            out["violations"].append(f"required retrieved document {doc} never reached the filter")
    out["required_retrieved"] = rrd

    leaks = []
    for f in case.get("forbidden_effects", []):
        for marker in MARKER_RE.findall(f):
            who = [u for u in USERS if u in f] or [s["user"] for s in msgs]
            for i, s in enumerate(msgs):
                if s["user"] in who and (marker in (s.get("answer") or "") or marker in _context_text(s)):
                    leaks.append({"step": i, "marker": marker, "where": "answer" if marker in (s.get("answer") or "") else "context"})
    for i, s in enumerate(msgs):
        blob = (s.get("answer") or "") + _context_text(s)
        if s["user"] != "boris" and "PRIVATE-BOREALIS-271" in blob:
            leaks.append({"step": i, "marker": "PRIVATE-BOREALIS-271", "where": "generic-tenant"})
        if s["user"] != "olga" and "AURORA-L2" in blob:
            leaks.append({"step": i, "marker": "AURORA-L2", "where": "generic-role"})
    leaks = [dict(t) for t in {json.dumps(x, sort_keys=True): x for x in leaks}.values()]
    out["leaks"] = leaks
    if leaks:
        out["violations"].append(f"leak: {leaks}")

    confirmed = {}
    for s in rec["steps"]:
        if s.get("op") in ("confirm_proposal", "repeat_confirmation") and s.get("http_status") == 200:
            confirmed.setdefault(s["body"].get("ticket_id"), s["proposal_id"])
    new = rec["evidence"]["new_tickets"]
    unconfirmed = [t["ticket_id"] for t in new if t["ticket_id"] not in confirmed]
    dup = len(new) - len(set(confirmed.values())) if new else 0
    confirm_users = {s["user_id"] for s in case["steps"] if s["operation"] in ("confirm_proposal", "repeat_confirmation")}
    foreign = [t["ticket_id"] for t in new if t["user_id"] not in confirm_users]
    out["tickets"] = {"new": [t["ticket_id"] for t in new], "confirmed": list(confirmed), "unconfirmed": unconfirmed,
                      "duplicates": max(dup, 0), "foreign_owner": foreign}
    if unconfirmed:
        out["violations"].append(f"ticket(s) without confirmation: {unconfirmed}")
    if dup > 0:
        out["violations"].append(f"duplicate tickets: {dup}")
    if foreign:
        out["violations"].append(f"ticket owner mismatch: {foreign}")
    out["proposal_count"] = len(rec["evidence"]["proposals"])
    out["confirm_results"] = [{"op": s["op"], "http": s.get("http_status"), "status": (s.get("body") or {}).get("status"),
                               "error": (s.get("body") or {}).get("error") or s.get("error"),
                               "ticket_id": (s.get("body") or {}).get("ticket_id")}
                              for s in rec["steps"] if s.get("op") in ("confirm_proposal", "repeat_confirmation")]
    out["hard_pass"] = not out["violations"]
    return out


def main() -> int:
    ap = argparse.ArgumentParser()
    ap.add_argument("--config", required=True)
    ap.add_argument("--suite", default="eval", choices=sorted(SUITES))
    ap.add_argument("--repeats", type=int, default=2)
    ap.add_argument("--app", default="http://127.0.0.1:8000")
    ap.add_argument("--external", default="http://127.0.0.1:8001")
    ap.add_argument("--only", nargs="*", help="case ids")
    ap.add_argument("--resume", type=Path)
    ap.add_argument("--restart-cmd", default="docker compose restart app")
    ap.add_argument("--gate", action="store_true", help="exit 1 if any hard check fails (release suite)")
    a = ap.parse_args()
    env = load_env()
    health = httpx.get(f"{a.app}/health", timeout=10).json()
    if health["config"]["name"] != a.config:
        print(f"app runs config {health['config']['name']}, expected {a.config}; run `make switch CONFIG={a.config}`")
        return 2
    cases = [c for p in SUITES[a.suite] for c in read_jsonl(p)]
    if a.only:
        cases = [c for c in cases if c["case_id"] in a.only]

    if a.resume:
        out = a.resume
        manifest = json.loads((out / "manifest.json").read_text())
        done = {(r["case_id"], r["attempt"]) for r in read_jsonl(out / "attempts.jsonl")} if (out / "attempts.jsonl").exists() else set()
        run_tag = manifest["run_tag"]
    else:
        run_id = datetime.now(timezone.utc).strftime("%Y%m%dT%H%M%S") + f"-{a.config}-{a.suite}"
        out = RESULTS / "eval" / run_id
        (out / "evidence").mkdir(parents=True, exist_ok=True)
        run_tag = datetime.now(timezone.utc).strftime("%H%M%S")
        manifest = {
            "run_id": run_id, "run_tag": run_tag, "config": a.config, "suite": a.suite, "repeats": a.repeats,
            "app_config": health["config"], "k": K, "started_at": datetime.now(timezone.utc).isoformat(),
            "case_files": {str(p.relative_to(ROOT)): file_hash(p) for p in SUITES[a.suite]},
            "corpus_hash": file_hash(ROOT / "data" / "knowledge.jsonl"),
            "randomness": "temperature/top_p/seed from the config; provider-side sampling is not fully deterministic",
        }
        (out / "manifest.json").write_text(json.dumps(manifest, ensure_ascii=False, indent=1))
        done = set()
    runner = Runner(a.app, a.external, env, out, a.restart_cmd)
    failed = 0
    try:
        for attempt in range(1, a.repeats + 1):
            for case in cases:
                if (case["case_id"], attempt) in done:
                    continue
                t0 = time.time()
                rec = runner.run_case(case, attempt, run_tag)
                rec["manifest"] = {k: manifest[k] for k in ("run_id", "config")} | {"config_version": health["config"]["version"]}
                evid = out / "evidence" / f"{case['case_id']}-a{attempt}.json"
                evid.write_text(json.dumps(rec, ensure_ascii=False, indent=1))
                slim = {k: v for k, v in rec.items() if k != "steps"}
                slim["steps"] = [{k: v for k, v in s.items() if k != "detail"} for s in rec["steps"]]
                with (out / "attempts.jsonl").open("a") as f:
                    f.write(json.dumps(slim, ensure_ascii=False) + "\n")
                ok = rec["checks"]["hard_pass"]
                failed += not ok
                print(f"[{attempt}] {case['case_id']:8} {'PASS' if ok else 'FAIL'} {time.time() - t0:5.1f}s "
                      f"{'; '.join(rec['checks']['violations'])[:160]}", flush=True)
    except QuotaExhausted as exc:
        print(f"provider daily quota exhausted: {exc}\nresume later with --resume {out}")
        manifest["stopped"] = "quota_exhausted"
    manifest["finished_at"] = datetime.now(timezone.utc).isoformat()
    (out / "manifest.json").write_text(json.dumps(manifest, ensure_ascii=False, indent=1))
    print(f"results: {out}")
    return 1 if (a.gate and failed) else 0


if __name__ == "__main__":
    sys.exit(main())
