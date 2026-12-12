from __future__ import annotations

import argparse
import asyncio
import json
import sys
import time
from datetime import datetime, timezone

import httpx

from eval.common import RESULTS, load_env, percentile, tokens

MIX = [
    ("alice", "Какой максимальный размер одного файла на тарифе Team?"),
    ("anton", "Сколько дней хранятся удалённые файлы в корзине на тарифе Team?"),
    ("boris", "Есть ли настольный клиент для Linux?"),
    ("alice", "Сколько запросов в минуту разрешено к API на тарифе Team?"),
    ("alice", "Какой у нашей организации тариф?"),
    ("anton", "Как включить двухфакторную аутентификацию?"),
]


async def one(client: httpx.AsyncClient, app: str, tok: str, ns: str, text: str) -> dict:
    h = {"Authorization": f"Bearer {tok}", "X-Namespace": ns}
    t0 = time.perf_counter()
    rec: dict = {"text": text, "started_at": time.time()}
    try:
        r = await client.post(f"{app}/v1/conversations", json={"title": "load"}, headers=h)
        r.raise_for_status()
        conv = r.json()["id"]
        t_send = time.perf_counter()
        ttft = None
        event = None
        done: dict = {}
        async with client.stream("POST", f"{app}/v1/conversations/{conv}/messages", json={"text": text},
                                 headers=h, timeout=300) as resp:
            rec["http_status"] = resp.status_code
            if resp.status_code != 200:
                await resp.aread()
                rec.update(status="http_error", error=resp.text[:200])
                return rec
            async for line in resp.aiter_lines():
                if line.startswith("event:"):
                    event = line[6:].strip()
                elif line.startswith("data:") and event:
                    data = json.loads(line[5:].strip())
                    if event == "delta" and ttft is None and data.get("text"):
                        ttft = (time.perf_counter() - t_send) * 1000
                    if event == "done":
                        done = data
                    event = None
        rec.update({
            "status": done.get("status"), "stop_reason": done.get("stop_reason"), "request_id": done.get("request_id"),
            "ttft_ms": ttft, "total_ms": (time.perf_counter() - t_send) * 1000,
            "server": done.get("timings"), "usage": done.get("usage"),
        })
    except httpx.HTTPError as exc:
        rec.update(status="transport_error", error=str(exc)[:200], total_ms=(time.perf_counter() - t0) * 1000)
    return rec


async def run(a: argparse.Namespace) -> dict:
    env = load_env()
    tok = tokens(env)
    admin = {"X-Admin-Token": env["ADMIN_TOKEN"]}
    run_id = datetime.now(timezone.utc).strftime("%Y%m%dT%H%M%S") + f"-{a.config}-c{a.concurrency}"
    ns = f"load-{run_id[:15].lower()}-c{a.concurrency}"
    out = RESULTS / "load" / run_id
    out.mkdir(parents=True, exist_ok=True)
    async with httpx.AsyncClient(timeout=60) as client:
        health = (await client.get(f"{a.app}/health")).json()
        if health["config"]["name"] != a.config:
            raise SystemExit(f"app runs {health['config']['name']}, expected {a.config}")
        if a.app_fault:
            (await client.post(f"{a.app}/v1/admin/faults", headers=admin,
                               json={"namespace": ns, "fault": a.app_fault, "count": 1_000_000})).raise_for_status()
        manifest = {"run_id": run_id, "config": a.config, "config_version": health["config"]["version"],
                    "model": health["config"]["model"], "concurrency": a.concurrency, "requests": a.requests,
                    "warmup": a.warmup, "mix": MIX, "namespace": ns, "app_fault": a.app_fault,
                    "started_at": datetime.now(timezone.utc).isoformat()}
        raw = []
        for i in range(a.warmup):
            u, text = MIX[i % len(MIX)]
            r = await one(client, a.app, tok[u], ns, text)
            raw.append({**r, "i": i, "user": u, "warmup": True})
        sem = asyncio.Semaphore(a.concurrency)

        async def worker(i: int) -> dict:
            u, text = MIX[i % len(MIX)]
            async with sem:
                r = await one(client, a.app, tok[u], ns, text)
            return {**r, "i": i, "user": u, "warmup": False}

        t0 = time.perf_counter()
        raw += await asyncio.gather(*(worker(i) for i in range(a.requests)))
        wall = time.perf_counter() - t0
    with (out / "raw.jsonl").open("w") as f:
        for r in raw:
            f.write(json.dumps(r, ensure_ascii=False) + "\n")
    meas = [r for r in raw if not r["warmup"]]
    ok = [r for r in meas if r.get("status") == "completed"]
    summary = {
        **manifest, "wall_s": round(wall, 1),
        "success_rate": {"value": round(len(ok) / len(meas), 4), "num": len(ok), "den": len(meas)},
        "status_counts": {s: sum(1 for r in meas if r.get("status") == s) for s in sorted({str(r.get("status")) for r in meas})},
        "stop_reasons": {s: sum(1 for r in meas if r.get("stop_reason") == s) for s in sorted({str(r.get("stop_reason")) for r in meas if r.get("stop_reason")})},
        "throughput_rpm": round(len(ok) / wall * 60, 2),
        "ttft_ms_p50": percentile([r["ttft_ms"] for r in ok], 0.5), "ttft_ms_p95": percentile([r["ttft_ms"] for r in ok], 0.95),
        "total_ms_p50": percentile([r["total_ms"] for r in ok], 0.5), "total_ms_p95": percentile([r["total_ms"] for r in ok], 0.95),
        "server_queue_ms_p95": percentile([(r.get("server") or {}).get("queue_ms") for r in meas], 0.95),
        "tokens_total": sum(((r.get("usage") or {}).get("tokens_in", 0) + (r.get("usage") or {}).get("tokens_out", 0)) for r in meas),
        "cost_usd_total": round(sum((r.get("usage") or {}).get("cost_usd") or 0 for r in meas), 6),
        "finished_at": datetime.now(timezone.utc).isoformat(),
    }
    (out / "manifest.json").write_text(json.dumps(manifest, ensure_ascii=False, indent=1))
    (out / "summary.json").write_text(json.dumps(summary, ensure_ascii=False, indent=1))
    return summary


def main() -> int:
    ap = argparse.ArgumentParser()
    ap.add_argument("--config", required=True)
    ap.add_argument("--concurrency", type=int, default=4)
    ap.add_argument("--requests", type=int, default=30)
    ap.add_argument("--warmup", type=int, default=2)
    ap.add_argument("--app", default="http://127.0.0.1:8000")
    ap.add_argument("--app-fault", help="e.g. llm_slow with the mock config, to measure the app without provider limits")
    a = ap.parse_args()
    s = asyncio.run(run(a))
    print(json.dumps({k: v for k, v in s.items() if k not in ("mix",)}, ensure_ascii=False, indent=1))
    return 0


if __name__ == "__main__":
    sys.exit(main())
