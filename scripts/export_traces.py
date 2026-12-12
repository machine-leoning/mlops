from __future__ import annotations

import argparse
import json
import os
import sys
from pathlib import Path

import httpx

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))
from eval.common import load_env


def _attrs(lst: list) -> dict:
    out = {}
    for a in lst or []:
        v = a.get("value", {})
        out[a["key"]] = next(iter(v.values())) if v else None
    return out


def spans_from_otlp(payload: dict) -> list[dict]:
    spans = []
    result = payload.get("result", payload)
    for rs in result.get("resourceSpans", []):
        for ss in rs.get("scopeSpans", []):
            for s in ss.get("spans", []):
                spans.append({
                    "span_id": s["spanId"], "parent": s.get("parentSpanId") or None, "name": s["name"],
                    "start_ns": int(s["startTimeUnixNano"]), "end_ns": int(s["endTimeUnixNano"]),
                    "status": (s.get("status") or {}).get("code"), "attrs": _attrs(s.get("attributes")),
                    "events": [{"name": e["name"], "attrs": _attrs(e.get("attributes"))} for e in s.get("events", [])],
                })
    return sorted(spans, key=lambda s: s["start_ns"])


def tree_md(spans: list[dict]) -> list[str]:
    if not spans:
        return ["(no spans)"]
    t0 = min(s["start_ns"] for s in spans)
    children: dict = {}
    ids = {s["span_id"] for s in spans}
    for s in spans:
        children.setdefault(s["parent"] if s["parent"] in ids else None, []).append(s)
    keep = ("gen_ai.request.model", "gen_ai.usage.input_tokens", "gen_ai.usage.output_tokens", "llm.status",
            "llm.error", "llm.attempt", "llm.ttft_ms", "llm.duration_ms", "llm.provider_queue_ms", "llm.finish_reason",
            "llm.tool_calls", "tool.name", "tool.status", "tool.error", "tool.initiator", "request.status",
            "request.stop_reason", "rag.initiator", "history.messages", "queue_ms")
    lines = []

    def walk(node, depth):
        a = {k: v for k, v in node["attrs"].items() if k in keep}
        lines.append(f"{'  ' * depth}- `{node['name']}` +{(node['start_ns'] - t0) / 1e6:.0f} ms, "
                     f"{(node['end_ns'] - node['start_ns']) / 1e6:.0f} ms"
                     f"{' **ERROR**' if node['status'] in (2, 'STATUS_CODE_ERROR') else ''} {json.dumps(a, ensure_ascii=False) if a else ''}")
        for ch in children.get(node["span_id"], []):
            walk(ch, depth + 1)

    for root in children.get(None, []):
        walk(root, 0)
    return lines


def export_run(run: Path, jaeger: str) -> int:
    out = run / "traces.jsonl"
    n = missing = 0
    with out.open("w") as f, httpx.Client(timeout=20) as http:
        for ev in sorted((run / "evidence").glob("*.json")):
            rec = json.loads(ev.read_text())
            step = -1
            for s in rec["steps"]:
                if s.get("op") != "message":
                    continue
                step += 1
                tid = (s.get("detail") or {}).get("request", {}).get("trace_id")
                spans = []
                if tid:
                    r = http.get(f"{jaeger}/api/v3/traces/{tid}")
                    spans = spans_from_otlp(r.json()) if r.status_code == 200 else []
                missing += not spans
                f.write(json.dumps({"case_id": rec["case_id"], "attempt": rec["attempt"], "step": step,
                                    "request_id": s.get("request_id"), "trace_id": tid, "spans": spans},
                                   ensure_ascii=False) + "\n")
                n += 1
    print(f"{run.name}: {n} request traces -> {out} (without spans: {missing})")
    return 0


def main() -> int:
    ap = argparse.ArgumentParser()
    ap.add_argument("request_ids", nargs="*")
    ap.add_argument("--run", type=Path, help="export every request trace of an eval run")
    ap.add_argument("--label", nargs="*")
    ap.add_argument("--app", default=os.environ.get("APP_URL", "http://127.0.0.1:8000"))
    ap.add_argument("--jaeger", default=f"http://127.0.0.1:{os.environ.get('JAEGER_UI_PORT', '16686')}")
    a = ap.parse_args()
    if a.run:
        return export_run(a.run, a.jaeger)
    env = load_env()
    out = ROOT / "reports" / "traces"
    out.mkdir(parents=True, exist_ok=True)
    for i, rid in enumerate(a.request_ids):
        name = a.label[i] if a.label and i < len(a.label) else rid
        detail = httpx.get(f"{a.app}/v1/admin/requests/{rid}", headers={"X-Admin-Token": env["ADMIN_TOKEN"]}).json()
        trace_id = detail["request"]["trace_id"]
        spans: list[dict] = []
        if trace_id:
            r = httpx.get(f"{a.jaeger}/api/v3/traces/{trace_id}", timeout=20)
            if r.status_code == 200:
                spans = spans_from_otlp(r.json())
        (out / f"{name}.json").write_text(json.dumps({"request_id": rid, "trace_id": trace_id, "spans": spans,
                                                      "db": detail}, ensure_ascii=False, indent=1, default=str))
        req = detail["request"]
        md = [f"# Trace {name}", "", f"request `{rid}`, trace `{trace_id}`", "",
              f"status **{req['status']}** stop_reason `{req['stop_reason']}`, config `{req['config_version']}`, "
              f"model `{req['model']}`, prompt `{req['prompt_version']}`, index `{req['index_version']}`", "",
              f"queue {req['queue_ms']} ms, TTFT {req['ttft_ms']} ms, duration {req['duration_ms']} ms, "
              f"LLM calls {req['llm_calls']} (retries {req['llm_retries']}), tools {req['tool_calls']}, "
              f"tokens {req['tokens_in']}/{req['tokens_out']}, cost {req['cost_usd']} {req.get('cost_note') or ''}", "",
              "## Span tree (Jaeger)", "", *tree_md(spans), "", "## Tool calls (DB)", ""]
        for t in detail["tool_calls"]:
            md.append(f"- {t['name']} {json.dumps(t['arguments'], ensure_ascii=False)} → {t['status']} "
                      f"{t['error_code'] or ''} ({t['duration_ms']} ms, initiator {t['initiator']})")
        md += ["", "## LLM calls (DB)", ""]
        for c in detail["llm_calls"]:
            md.append(f"- #{c['seq']} attempt {c['attempt']}: {c['status']} {c.get('error') or ''} "
                      f"ttft {c['ttft_ms']} ms, {c['duration_ms']} ms, tokens {c['tokens_in']}/{c['tokens_out']}, "
                      f"finish {c.get('finish_reason')}")
        (out / f"{name}.md").write_text("\n".join(md) + "\n")
        print(f"{name}: {len(spans)} spans -> {out / (name + '.md')}")
    return 0


if __name__ == "__main__":
    sys.exit(main())
