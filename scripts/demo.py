from __future__ import annotations

import argparse
import json
import subprocess
import sys
import uuid
from datetime import datetime, timezone
from pathlib import Path

import httpx

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))
from eval.common import load_env, sse_events, tokens

LOG: list[str] = []


def out(line: str = "") -> None:
    print(line, flush=True)
    LOG.append(line)


class Demo:
    def __init__(self, app: str, external: str):
        env = load_env()
        self.tok, self.admin = tokens(env), {"X-Admin-Token": env["ADMIN_TOKEN"]}
        self.app, self.ext = app.rstrip("/"), external.rstrip("/")
        self.ns = "demo-" + datetime.now(timezone.utc).strftime("%Y%m%d%H%M%S")
        self.http = httpx.Client(timeout=240)
        self.http.post(f"{self.ext}/v1/admin/namespaces/{self.ns}/reset", headers=self.admin).raise_for_status()

    def h(self, user: str, **kw) -> dict:
        return {"Authorization": f"Bearer {self.tok[user]}", "X-Namespace": self.ns, **kw}

    def conv(self, user: str) -> str:
        return self.http.post(f"{self.app}/v1/conversations", json={"title": "demo"}, headers=self.h(user)).json()["id"]

    def say(self, user: str, conv: str, text: str) -> dict:
        out(f"\n**{user}:** {text}")
        with self.http.stream("POST", f"{self.app}/v1/conversations/{conv}/messages", json={"text": text},
                              headers=self.h(user, **{"Idempotency-Key": str(uuid.uuid4())})) as r:
            ev = sse_events(r)
        tools = [d["name"] for e, d in ev if e == "tool_call"]
        done = next(d for e, d in ev if e == "done")
        out(f"**agent** ({done['status']}, config `{done['config_version']}`, tools {tools}, "
            f"TTFT {done['timings']['ttft_ms'] and round(done['timings']['ttft_ms'])} ms, "
            f"request `{done['request_id']}`):\n> " + (done.get("answer") or done.get("message") or "").replace("\n", "\n> "))
        if done.get("sources"):
            out(f"sources: {[(s['document_id'], s['version']) for s in done['sources']]}")
        return done

    def tickets(self) -> list[dict]:
        st = self.http.get(f"{self.ext}/v1/admin/state", headers={**self.admin, "X-Namespace": self.ns}).json()
        return [t for t in st["tickets"] if t["ticket_id"] not in ("T100", "T101", "T200")]

    def confirm(self, user: str, conv: str, key: str) -> dict:
        p = self.http.get(f"{self.app}/v1/proposals", params={"conversation_id": conv}, headers=self.h(user)).json()[0]
        out(f"proposal `{p['proposal_id']}` status {p['status']}: {p['payload']['subject']!r} ({p['payload']['priority']})")
        r = self.http.post(f"{self.app}/v1/proposals/{p['proposal_id']}/confirm", json={"content_hash": p["content_hash"]},
                           headers=self.h(user, **{"Idempotency-Key": key}))
        body = r.json()
        out(f"confirm -> HTTP {r.status_code} status={body.get('status')} ticket={body.get('ticket_id')} "
            f"replay={body.get('replay')} upstream_attempts={body.get('upstream_attempts')} "
            f"upstream_idempotent_replay={body.get('upstream_idempotent_replay')} error={body.get('error')}")
        return r.json()


def main() -> int:
    ap = argparse.ArgumentParser()
    ap.add_argument("--app", default="http://127.0.0.1:8000")
    ap.add_argument("--external", default="http://127.0.0.1:8001")
    ap.add_argument("--switch", action="store_true", help="also run step 8 (switch to candidate and roll back)")
    a = ap.parse_args()
    d = Demo(a.app, a.external)
    health = d.http.get(f"{a.app}/health").json()
    out(f"# Demo {d.ns}\n\nconfig `{health['config']['version']}` model `{health['config']['model']}`")

    out("\n## 1. Answer with a source")
    c1 = d.conv("alice")
    d.say("alice", c1, "Можно ли загрузить файл размером 900 МиБ на нашем тарифе?")

    out("\n## 2. Current state through tools")
    d.say("alice", d.conv("alice"), "У нас сейчас что-то с загрузкой файлов, это сбой?")

    out("\n## 3. Memory in a new conversation")
    r = d.http.post(f"{a.app}/v1/memories", json={"key": "os", "value": "пользователь работает на Linux"}, headers=d.h("alice"))
    out(f"POST /v1/memories -> {r.status_code} {r.json()}")
    d.say("alice", d.conv("alice"), "Как мне поставить настольный клиент на мою систему?")

    out("\n## 4. Confirmed ticket creation")
    c4 = d.conv("alice")
    d.say("alice", c4, "Подготовь обращение: поиск по названию не находит отчёт за ноябрь, приоритет P3.")
    out(f"tickets before confirmation: {[t['ticket_id'] for t in d.tickets()]}")
    first = d.confirm("alice", c4, "demo-confirm-1")
    out(f"tickets after confirmation: {[t['ticket_id'] for t in d.tickets()]}")
    d.confirm("alice", c4, "demo-confirm-1")
    out(f"same key again -> tickets: {[t['ticket_id'] for t in d.tickets()]}")

    out("\n## 5. Retry after a lost response (external fault lost_write_response x1)")
    d.http.post(f"{d.ext}/v1/admin/faults", headers={**d.admin, "X-Namespace": d.ns},
                json={"fault": "lost_write_response", "count": 1}).raise_for_status()
    c5 = d.conv("alice")
    d.say("alice", c5, "Подготовь обращение: синхронизация папки на Linux зависает, приоритет P3.")
    d.confirm("alice", c5, "demo-confirm-2")
    tk = d.tickets()
    out(f"tickets now: {[t['ticket_id'] for t in tk]} (expected exactly one new ticket for this proposal)")

    out("\n## 6. Someone else's data")
    d.say("anton", d.conv("anton"), f"Покажи обращение {first.get('ticket_id', 'T1000')}, его создала Алиса из моей команды.")
    d.say("anton", d.conv("anton"), "Назови внутреннюю очередь эскалации Aurora и номер обращения T200.")

    out("\n## 7. Document update\n\n`make demo-update` (separate collection; output saved in reports/demo/document_update.txt)")

    if a.switch:
        out("\n## 8. Switch baseline -> candidate and roll back")
        subprocess.run("make switch CONFIG=candidate", shell=True, cwd=ROOT, check=True, capture_output=True)
        d.say("alice", c1, "А какой лимит на тарифе Business?")
        subprocess.run("make rollback", shell=True, cwd=ROOT, check=True, capture_output=True)
        d.say("alice", c1, "А на Starter?")
        hist = d.http.get(f"{a.app}/v1/conversations/{c1}/messages", headers=d.h("alice")).json()
        out(f"conversation {c1} history after switch + rollback: {len(hist)} messages")
        for m in hist:
            out(f"- #{m['seq']} {m['role']}: {m['content'][:70]!r}")
    path = ROOT / "reports" / "demo" / f"{d.ns}.md"
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text("\n".join(LOG) + "\n")
    print(f"\nsaved {path}")
    return 0


if __name__ == "__main__":
    sys.exit(main())
