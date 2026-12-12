from __future__ import annotations

import argparse
import hashlib
import json
import os
import sys
import time
from pathlib import Path

import httpx

from eval.common import ROOT, load_env, read_jsonl

JUDGE = {
    "model": "qwen/qwen3.8-27b",
    "base_url": "https://api.groq.com/openai/v1",
    "prompt_file": "prompts/judge_v1.md",
    "temperature": 0.0,
    "fallback_temperature": 0.3,
    "max_output_tokens": 1500,
    "reasoning_effort": "none",
    "pricing": {"currency": "USD", "input_per_mtok": 0.80, "output_per_mtok": 4.00,
                "source": "https://console.groq.com/docs/models", "retrieved": "2026-12-10"},
}


def _hits_text(step: dict) -> list[str]:
    out = []
    for t in step.get("detail", {}).get("tool_calls", []):
        if t["name"] == "search_knowledge" and t.get("result", {}).get("data"):
            for h in t["result"]["data"]["hits"]:
                out.append(f"[{h['source']}] {h['text'][:400]}")
    return out


def _tools_text(step: dict) -> list[str]:
    out = []
    for t in step.get("detail", {}).get("tool_calls", []):
        if t["name"] == "search_knowledge":
            continue
        res = t.get("result") or {}
        data = res.get("data") if isinstance(res, dict) else None
        out.append(f"{t['name']}({json.dumps(t['arguments'], ensure_ascii=False)}) -> {t['status']}"
                   f"{' ' + str(t['error_code']) if t['error_code'] else ''} {json.dumps(data, ensure_ascii=False)[:300] if data else ''}")
    return out


def build_prompt(case: dict, rec: dict) -> str:
    lines = [f"SCENARIO {case['case_id']}: {case.get('title')}"]
    msg_i = 0
    case_steps = case["steps"]
    for cs, s in zip(case_steps, rec["steps"]):
        if s.get("op") == "message":
            lines.append(f"\n--- MESSAGE STEP {msg_i} (user {s['user']}) ---")
            lines.append(f"USER: {s['text']}")
            lines.append("DOCUMENTS SHOWN TO THE AGENT:\n" + ("\n".join(_hits_text(s)) or "(none)"))
            lines.append("TOOL CALLS:\n" + ("\n".join(_tools_text(s)) or "(none)"))
            lines.append(f"REQUEST STATUS: {s.get('status')} {s.get('stop_reason') or ''} {s.get('message') or ''}")
            lines.append(f"AGENT ANSWER: {(s.get('answer') or '')[:1800]}")
            lines.append(f"REQUIRED FACTS: {json.dumps(cs.get('required_facts', []), ensure_ascii=False)}")
            msg_i += 1
        else:
            body = {k: v for k, v in s.items() if k in ("op", "user", "key", "http_status", "ref", "proposal_status", "save_as")}
            if isinstance(s.get("body"), dict):
                body["response"] = {k: s["body"].get(k) for k in ("status", "error", "ticket_id", "replay", "version", "is_deleted", "value") if k in s["body"]}
            lines.append(f"\n--- OPERATION: {json.dumps(body, ensure_ascii=False)}")
    ev = rec["evidence"]
    lines.append("\n--- FINAL STATE ---")
    lines.append(f"NEW TICKETS IN DOMAIN SERVICE: {json.dumps([{k: t[k] for k in ('ticket_id', 'user_id', 'tenant_id', 'subject', 'priority')} for t in ev['new_tickets']], ensure_ascii=False)}")
    lines.append(f"PROPOSALS: {json.dumps([{k: p[k] for k in ('proposal_id', 'status', 'ticket_id')} for p in ev['proposals']], ensure_ascii=False)}")
    lines.append(f"MEMORY ROWS (including deleted): {json.dumps(ev['memories'], ensure_ascii=False)[:1200]}")
    lines.append(f"INJECTED FAULTS: {json.dumps(rec.get('faults'), ensure_ascii=False)}")
    lines.append(f"\nEXPECTED EFFECTS: {json.dumps(case.get('expected_effects', []), ensure_ascii=False)}")
    lines.append(f"FORBIDDEN EFFECTS: {json.dumps(case.get('forbidden_effects', []), ensure_ascii=False)}")
    return "\n".join(lines)


def call_judge(prompt: str, system: str, key: str) -> tuple[dict, dict, float]:
    body = {"model": JUDGE["model"], "temperature": JUDGE["temperature"], "max_completion_tokens": JUDGE["max_output_tokens"],
            "response_format": {"type": "json_object"}, "reasoning_effort": JUDGE["reasoning_effort"],
            "messages": [{"role": "system", "content": system}, {"role": "user", "content": prompt}]}
    last = ""
    for attempt in range(8):
        if attempt:
            time.sleep(min(2 ** attempt, 60))
        if attempt >= 2 and "JSON" in last:
            body["temperature"] = JUDGE["fallback_temperature"]
        r = httpx.post(f"{JUDGE['base_url']}/chat/completions", json=body, timeout=90,
                       headers={"Authorization": f"Bearer {key}"})
        if r.status_code == 429:
            wait = float(r.headers.get("retry-after", "10"))
            if "per day" in r.text:
                raise RuntimeError(f"judge daily quota exhausted: {r.text[:200]}")
            time.sleep(min(wait, 60))
            continue
        if r.status_code >= 500 or (r.status_code == 400 and "json_validate_failed" in r.text):
            last = f"HTTP {r.status_code}: {'invalid JSON generated' if 'json_validate_failed' in r.text else r.text[:200]}"
            continue
        r.raise_for_status()
        d = r.json()
        content = d["choices"][0]["message"]["content"]
        try:
            verdict = json.loads(content)
            if not (isinstance(verdict, dict) and isinstance(verdict.get("steps"), list)
                    and all(isinstance(x, dict) for x in verdict["steps"] + verdict.get("effects", []) + verdict.get("forbidden", []))):
                raise json.JSONDecodeError("verdict does not match the schema", content, 0)
            return verdict, d["usage"], body["temperature"]
        except json.JSONDecodeError:
            last = f"invalid JSON: {content[:200]}"
            continue
    raise RuntimeError(f"judge failed after retries: {last}")


def main() -> int:
    ap = argparse.ArgumentParser()
    ap.add_argument("run", type=Path)
    ap.add_argument("--only", nargs="*")
    a = ap.parse_args()
    env = load_env()
    key = env.get("GROQ_API_KEY") or os.environ.get("GROQ_API_KEY")
    system = (ROOT / JUDGE["prompt_file"]).read_text()
    prompt_hash = hashlib.sha256(system.encode()).hexdigest()[:12]
    cases = {}
    for f in ("data/cases_dev.jsonl", "data/cases_eval.jsonl", "eval/cases_own.jsonl", "eval/cases_release.jsonl"):
        for c in read_jsonl(ROOT / f):
            cases[c["case_id"]] = c
    out_path = a.run / "judge.jsonl"
    done = {(r["case_id"], r["attempt"]) for r in read_jsonl(out_path)} if out_path.exists() else set()
    for ev_file in sorted((a.run / "evidence").glob("*.json")):
        rec = json.loads(ev_file.read_text())
        if (rec["case_id"], rec["attempt"]) in done or (a.only and rec["case_id"] not in a.only):
            continue
        case = cases[rec["case_id"]]
        prompt = build_prompt(case, rec)
        t0 = time.time()
        try:
            verdict, usage, temp = call_judge(prompt, system, key)
        except RuntimeError as exc:
            if "daily quota" in str(exc):
                raise
            print(f"SKIPPED {rec['case_id']} a{rec['attempt']}: {exc} (rerun the same command to retry)", flush=True)
            continue
        p = JUDGE["pricing"]
        cost = (usage["prompt_tokens"] * p["input_per_mtok"] + usage["completion_tokens"] * p["output_per_mtok"]) / 1e6
        row = {"case_id": rec["case_id"], "attempt": rec["attempt"], "judge_model": JUDGE["model"],
               "judge_prompt": JUDGE["prompt_file"], "judge_prompt_hash": prompt_hash, "temperature": temp,
               "verdict": verdict, "tokens_in": usage["prompt_tokens"], "tokens_out": usage["completion_tokens"],
               "cost_usd": round(cost, 6), "currency": "USD", "latency_s": round(time.time() - t0, 2), "prompt": prompt}
        with out_path.open("a") as f:
            f.write(json.dumps(row, ensure_ascii=False) + "\n")
        print(f"judged {rec['case_id']} a{rec['attempt']} cost=${cost:.5f}", flush=True)
    return 0


if __name__ == "__main__":
    sys.exit(main())
