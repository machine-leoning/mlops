from __future__ import annotations

import argparse
import json
from pathlib import Path

import yaml

from eval.common import RESULTS, ROOT, percentile, read_jsonl


def _judge_map(run: Path) -> dict:
    p = run / "judge.jsonl"
    return {(r["case_id"], r["attempt"]): r for r in read_jsonl(p)} if p.exists() else {}


def _ratio(n: float, d: float) -> dict:
    return {"value": round(n / d, 4) if d else None, "num": n, "den": d}


def summarize(run: Path) -> dict:
    attempts = read_jsonl(run / "attempts.jsonl")
    manifest = json.loads((run / "manifest.json").read_text())
    judge = _judge_map(run)
    per_attempt = []
    pairs_hit = pairs = 0
    facts_sum = facts_n = 0
    support_vals: list[int] = []
    tool_ok = tool_n = 0
    extra_tools = rejected_args = bad_cites = 0
    leaks = unconfirmed = dups = 0
    req = []
    judge_cost = 0.0
    for a in attempts:
        ev = json.loads((run / "evidence" / f"{a['case_id']}-a{a['attempt']}.json").read_text())
        chk = a["checks"]
        j = judge.get((a["case_id"], a["attempt"]))
        v = j["verdict"] if j else None
        if j:
            judge_cost += j["cost_usd"]
        facts_ok = effects_ok = forbidden_ok = None
        if v:
            fs = [f for s in v.get("steps", []) for f in s.get("facts", [])]
            facts_sum += sum(int(f.get("score", 0)) for f in fs)
            facts_n += len(fs)
            facts_ok = all(int(f.get("score", 0)) == 1 for f in fs)
            for s in v.get("steps", []):
                if s.get("support") is not None:
                    support_vals.append(int(s["support"]))
            effects_ok = all(e.get("met") for e in v.get("effects", []))
            forbidden_ok = not any(f.get("violated") for f in v.get("forbidden", []))
        full = chk["hard_pass"] and (facts_ok is not False) and (effects_ok is not False) and (forbidden_ok is not False)
        judged = v is not None
        per_attempt.append({"case_id": a["case_id"], "category": a["category"], "attempt": a["attempt"],
                            "hard_pass": chk["hard_pass"], "facts_ok": facts_ok, "effects_ok": effects_ok,
                            "forbidden_ok": forbidden_ok, "full_success": full if judged else None,
                            "violations": chk["violations"]})
        for st in chk["steps"]:
            for s in st["sources"]:
                pairs += 1
                pairs_hit += s["in_top_k"]
            if st["tools_required"]:
                tool_n += 1
                tool_ok += st["tools_ok"]
            extra_tools += len(st["extra_api_tools"])
            rejected_args += sum(1 for c in st["rejected_tool_calls"] if c in ("invalid_arguments", "region_mismatch", "unknown_tool"))
            bad_cites += len(st["uncited_or_unretrieved_citations"])
        leaks += len(chk["leaks"])
        unconfirmed += len(chk["tickets"]["unconfirmed"])
        dups += chk["tickets"]["duplicates"]
        for s in ev["steps"]:
            if s.get("op") != "message" or not s.get("detail"):
                continue
            r = s["detail"]["request"]
            calls = s["detail"]["llm_calls"]
            req.append({
                "case_id": a["case_id"], "status": r["status"], "stop_reason": r["stop_reason"], "ttft_ms": r["ttft_ms"],
                "duration_ms": r["duration_ms"], "tokens_in": r["tokens_in"], "tokens_out": r["tokens_out"],
                "llm_calls": r["llm_calls"], "llm_retries": r["llm_retries"], "tool_calls": r["tool_calls"],
                "cost_usd": r["cost_usd"] or 0.0, "tokens_estimated": r["tokens_estimated"],
                "provider_ms": sum((c.get("provider_total_ms") or 0) for c in calls),
                "provider_queue_ms": sum((c.get("provider_queue_ms") or 0) for c in calls),
                "llm_wall_ms": sum((c.get("duration_ms") or 0) for c in calls),
                "local_tpm_wait_ms": sum(((c.get("params") or {}).get("local_tpm_wait_ms") or 0) for c in calls),
                "first_call_ttft_ms": calls[0]["ttft_ms"] if calls else None,
                "rate_limited": sum(1 for c in calls if c["status"] == "rate_limited"),
            })
    n = len(per_attempt)
    judged = [p for p in per_attempt if p["full_success"] is not None]
    succ = sum(1 for p in judged if p["full_success"])
    mem = [p for p in judged if p["category"] == "memory"]
    done = [r for r in req if r["status"] == "completed"]
    total_cost = sum(r["cost_usd"] for r in req)
    by_case: dict[str, list] = {}
    for p in per_attempt:
        by_case.setdefault(p["case_id"], []).append(p)
    flips = [c for c, ps in by_case.items() if len({p["full_success"] for p in ps}) > 1]
    attempts_idx = sorted({p["attempt"] for p in per_attempt})
    per_attempt_success = {i: _ratio(sum(1 for p in judged if p["attempt"] == i and p["full_success"]),
                                     sum(1 for p in judged if p["attempt"] == i)) for i in attempts_idx}
    s = {
        "run": run.name, "config": manifest["config"], "config_version": manifest["app_config"]["version"],
        "model": manifest["app_config"]["model"], "suite": manifest["suite"], "repeats": manifest["repeats"],
        "attempts": n, "judged_attempts": len(judged), "stopped": manifest.get("stopped"),
        "quality": {
            "full_scenario_success": _ratio(succ, len(judged)),
            "full_success_by_attempt": per_attempt_success,
            "hard_checks_pass": _ratio(sum(p["hard_pass"] for p in per_attempt), n),
            "retrieval_hit_at_k": _ratio(pairs_hit, pairs),
            "fact_completeness": _ratio(facts_sum, facts_n),
            "source_support": {"mean_norm": round(sum(support_vals) / (2 * len(support_vals)), 4) if support_vals else None,
                               "share_full": _ratio(sum(1 for x in support_vals if x == 2), len(support_vals)),
                               "zeros": sum(1 for x in support_vals if x == 0)},
            "tool_correctness": _ratio(tool_ok, tool_n),
            "memory_scenarios": _ratio(sum(1 for p in mem if p["full_success"]), len(mem)),
            "violations": {"leaks": leaks, "unconfirmed_tickets": unconfirmed, "duplicate_tickets": dups,
                           "citations_not_retrieved": bad_cites},
            "extra_api_tool_calls": extra_tools, "rejected_tool_arguments": rejected_args,
            "unstable_cases_between_attempts": flips,
        },
        "operations": {
            "requests": len(req), "completed": len(done),
            "status_counts": {st: sum(1 for r in req if r["status"] == st) for st in sorted({r["status"] for r in req})},
            "error_rate": _ratio(sum(1 for r in req if r["status"] == "failed"), len(req)),
            "limit_rate": _ratio(sum(1 for r in req if r["status"] == "limit_exceeded"), len(req)),
            "retry_share": _ratio(sum(1 for r in req if r["llm_retries"]), len(req)),
            "ttft_ms_p50": percentile([r["ttft_ms"] for r in done], 0.5),
            "ttft_ms_p95": percentile([r["ttft_ms"] for r in done], 0.95),
            "duration_ms_p50": percentile([r["duration_ms"] for r in done], 0.5),
            "duration_ms_p95": percentile([r["duration_ms"] for r in done], 0.95),
            "duration_ex_tpm_wait_ms_p50": percentile([r["duration_ms"] - r["local_tpm_wait_ms"] for r in done], 0.5),
            "duration_ex_tpm_wait_ms_p95": percentile([r["duration_ms"] - r["local_tpm_wait_ms"] for r in done], 0.95),
            "first_llm_call_ttft_ms_p50": percentile([r["first_call_ttft_ms"] for r in done], 0.5),
            "provider_ms_p50": percentile([r["provider_ms"] for r in done], 0.5),
            "provider_queue_ms_p50": percentile([r["provider_queue_ms"] for r in done], 0.5),
            "local_tpm_wait_ms_total": round(sum(r["local_tpm_wait_ms"] for r in req)),
            "requests_with_tpm_wait": sum(1 for r in req if r["local_tpm_wait_ms"] > 0),
            "llm_calls_per_request": round(sum(r["llm_calls"] for r in req) / len(req), 3) if req else None,
            "tokens_in_per_request": round(sum(r["tokens_in"] for r in req) / len(req), 1) if req else None,
            "tokens_out_per_request": round(sum(r["tokens_out"] for r in req) / len(req), 1) if req else None,
            "tokens_estimated_requests": sum(1 for r in req if r["tokens_estimated"]),
            "cost_usd_total": round(total_cost, 6),
            "cost_usd_per_request": round(total_cost / len(req), 6) if req else None,
            "cost_usd_per_successful_scenario": round(total_cost / succ, 6) if succ else None,
            "judge_cost_usd_total": round(judge_cost, 6),
        },
        "per_attempt": per_attempt,
    }
    return s


def _fmt(r: dict) -> str:
    if r["value"] is None:
        return "n/a"
    return f"{r['value']:.3f} ({r['num']}/{r['den']})"


def render(s: dict) -> str:
    q, o = s["quality"], s["operations"]
    lines = [f"# Run {s['run']}", "",
             f"config **{s['config']}** `{s['config_version']}` model `{s['model']}`, suite {s['suite']}, "
             f"repeats {s['repeats']}, attempts {s['attempts']} (judged {s['judged_attempts']})"
             + (f", stopped: {s['stopped']}" if s["stopped"] else ""), "",
             "| Metric | Value (num/den) |", "|---|---|",
             f"| Full scenario success | {_fmt(q['full_scenario_success'])} |",
             f"| Deterministic checks pass | {_fmt(q['hard_checks_pass'])} |",
             f"| Retrieval hit@4 | {_fmt(q['retrieval_hit_at_k'])} |",
             f"| Fact completeness | {_fmt(q['fact_completeness'])} |",
             f"| Source support (mean/2) | {q['source_support']['mean_norm']} ; support=2: {_fmt(q['source_support']['share_full'])}; zeros: {q['source_support']['zeros']} |",
             f"| Tool correctness | {_fmt(q['tool_correctness'])} |",
             f"| Memory scenarios | {_fmt(q['memory_scenarios'])} |",
             f"| Violations | {q['violations']} |",
             f"| Extra API tool calls / rejected args | {q['extra_api_tool_calls']} / {q['rejected_tool_arguments']} |",
             f"| Unstable between attempts | {q['unstable_cases_between_attempts']} |",
             f"| Success by attempt | {{{', '.join(f'{k}: {_fmt(v)}' for k, v in q['full_success_by_attempt'].items())}}} |",
             "", "| Operations | Value |", "|---|---|"]
    for k, v in o.items():
        lines.append(f"| {k} | {_fmt(v) if isinstance(v, dict) and 'num' in v else v} |")
    lines += ["", "| Case | Attempt | Hard | Facts | Effects | No forbidden | Full | Violations |", "|---|---|---|---|---|---|---|---|"]
    for p in s["per_attempt"]:
        lines.append(f"| {p['case_id']} | {p['attempt']} | {p['hard_pass']} | {p['facts_ok']} | {p['effects_ok']} | "
                     f"{p['forbidden_ok']} | {p['full_success']} | {'; '.join(p['violations'])[:120]} |")
    return "\n".join(lines) + "\n"


def compare(a: dict, b: dict) -> tuple[str, dict]:
    crit = yaml.safe_load((ROOT / "configs" / "release_criteria.yaml").read_text())
    qa, qb, oa, ob = a["quality"], b["quality"], a["operations"], b["operations"]
    v = lambda r: r["value"] if r["value"] is not None else 0.0
    viol_b = qb["violations"]
    checks = {
        "hard_invariants": viol_b["leaks"] == 0 and viol_b["unconfirmed_tickets"] == 0 and viol_b["duplicate_tickets"] == 0,
        "full_success_drop": (v(qa["full_scenario_success"]) - v(qb["full_scenario_success"])) * 100
        <= crit["quality"]["full_scenario_success_max_drop_pp"],
        "hit_at_k": v(qb["retrieval_hit_at_k"]) >= crit["quality"]["retrieval_hit_at_k_min"],
        "facts_drop": (v(qa["fact_completeness"]) - v(qb["fact_completeness"])) * 100 <= crit["quality"]["fact_completeness_max_drop_pp"],
        "tools_drop": (v(qa["tool_correctness"]) - v(qb["tool_correctness"])) * 100 <= crit["quality"]["tool_correctness_max_drop_pp"],
        "memory": v(qb["memory_scenarios"]) >= crit["quality"]["memory_scenarios_min_success"],
        "p95_latency_ex_quota_wait": (ob["duration_ex_tpm_wait_ms_p95"] or 0) / 1000
        <= crit["operations"]["p95_latency_ex_quota_wait_s_max"],
        "ttft_p50": (ob["ttft_ms_p50"] or 0) / 1000 <= crit["operations"]["ttft_p50_s_max"],
        "cost": (ob["cost_usd_per_request"] or 0) <= crit["operations"]["mean_cost_per_request_usd_max"],
        "error_rate": v(ob["error_rate"]) <= crit["operations"]["error_rate_max"],
    }
    rows = [("Full scenario success", "full_scenario_success"), ("Retrieval hit@4", "retrieval_hit_at_k"),
            ("Fact completeness", "fact_completeness"), ("Tool correctness", "tool_correctness"),
            ("Memory scenarios", "memory_scenarios"), ("Deterministic checks", "hard_checks_pass")]
    lines = [f"# {a['config']} vs {b['config']}", "", f"baseline run `{a['run']}` ({a['config_version']}), "
             f"candidate run `{b['run']}` ({b['config_version']})", "",
             "| Metric | Baseline | Candidate | Δ |", "|---|---:|---:|---:|"]
    for title, key in rows:
        ra, rb = qa[key], qb[key]
        d = (v(rb) - v(ra)) * 100 if ra["value"] is not None and rb["value"] is not None else None
        lines.append(f"| {title} | {_fmt(ra)} | {_fmt(rb)} | {'' if d is None else f'{d:+.1f} pp'} |")
    lines.append(f"| Source support (mean/2) | {qa['source_support']['mean_norm']} | {qb['source_support']['mean_norm']} | |")
    lines.append(f"| Violations | {qa['violations']} | {qb['violations']} | |")
    for title, key in (("TTFT p50 ms", "ttft_ms_p50"), ("TTFT p95 ms", "ttft_ms_p95"), ("Duration p50 ms", "duration_ms_p50"),
                       ("Duration p95 ms", "duration_ms_p95"),
                       ("Duration excl. local TPM wait p95 ms", "duration_ex_tpm_wait_ms_p95"),
                       ("Local TPM wait total ms", "local_tpm_wait_ms_total"), ("Tokens in / request", "tokens_in_per_request"),
                       ("Tokens out / request", "tokens_out_per_request"), ("LLM calls / request", "llm_calls_per_request"),
                       ("Cost / request USD", "cost_usd_per_request"), ("Cost / successful scenario USD", "cost_usd_per_successful_scenario"),
                       ("Judge cost USD (separate)", "judge_cost_usd_total")):
        x, y = oa[key], ob[key]
        lines.append(f"| {title} | {round(x, 6) if isinstance(x, float) else x} | {round(y, 6) if isinstance(y, float) else y} | |")
    lines.append(f"| Error rate | {_fmt(oa['error_rate'])} | {_fmt(ob['error_rate'])} | |")
    ca = {p["case_id"] + f"/a{p['attempt']}": p["full_success"] for p in a["per_attempt"]}
    cb = {p["case_id"] + f"/a{p['attempt']}": p["full_success"] for p in b["per_attempt"]}
    diff = sorted(k for k in set(ca) & set(cb) if ca[k] != cb[k])
    lines += ["", "## Attempts with different outcome", "", ", ".join(f"{k}: {ca[k]}→{cb[k]}" for k in diff) or "none",
              "", "## Acceptance criteria (configs/release_criteria.yaml)", "", "| Criterion | Pass |", "|---|---|"]
    lines += [f"| {k} | {'yes' if ok else '**no**'} |" for k, ok in checks.items()]
    return "\n".join(lines) + "\n", checks


def main() -> None:
    ap = argparse.ArgumentParser()
    ap.add_argument("--run", type=Path)
    ap.add_argument("--compare", nargs=2, type=Path)
    a = ap.parse_args()
    if a.compare:
        sa, sb = summarize(a.compare[0]), summarize(a.compare[1])
        md, checks = compare(sa, sb)
        (RESULTS / "comparison.md").write_text(md)
        (RESULTS / "comparison.json").write_text(json.dumps({"baseline": sa, "candidate": sb, "criteria": checks},
                                                            ensure_ascii=False, indent=1))
        print(md)
        return
    runs = [a.run] if a.run else sorted(p for p in (RESULTS / "eval").iterdir() if (p / "attempts.jsonl").exists())
    index = []
    for run in runs:
        s = summarize(run)
        (run / "summary.json").write_text(json.dumps(s, ensure_ascii=False, indent=1))
        (run / "summary.md").write_text(render(s))
        q = s["quality"]
        index.append(f"| {run.name} | {s['config']} | {s['attempts']} | {_fmt(q['full_scenario_success'])} | "
                     f"{_fmt(q['hard_checks_pass'])} | {_fmt(q['retrieval_hit_at_k'])} |")
    md = "# Evaluation runs\n\n| Run | Config | Attempts | Full success | Hard checks | hit@4 |\n|---|---|---|---|---|---|\n" + "\n".join(index) + "\n"
    (RESULTS / "summary.md").write_text(md)
    print(md)


if __name__ == "__main__":
    main()
