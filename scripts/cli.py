from __future__ import annotations

import argparse
import json
import os
import sys
import uuid

import httpx

USAGE = """Minimal CLI client.

    uv run python scripts/cli.py --user alice                 # interactive
    uv run python scripts/cli.py --user alice -m "вопрос"     # one-shot

Commands: /new  /history  /proposals  /confirm [proposal_id]  /cancelproposal <id>
          /remember <key> <value>  /update <key> <value>  /forget <key>  /memories  /quit
Confirmation is an explicit client command bound to the proposal id and its content hash.
"""


def token_for(user: str) -> str:
    for part in os.environ.get("USER_TOKENS", "").split(","):
        u, _, t = part.partition(":")
        if u.strip() == user:
            return t.strip()
    sys.exit(f"no token for {user} in USER_TOKENS (run `make env` and export it)")


class Client:
    def __init__(self, app: str, user: str, namespace: str | None):
        self.app = app.rstrip("/")
        self.h = {"Authorization": f"Bearer {token_for(user)}"}
        if namespace:
            self.h["X-Namespace"] = namespace
        self.conv: str | None = None
        self.last_proposal: dict | None = None

    def new(self) -> None:
        r = httpx.post(f"{self.app}/v1/conversations", json={}, headers=self.h)
        r.raise_for_status()
        self.conv = r.json()["id"]
        print(f"[conversation {self.conv}]")

    def send(self, text: str) -> None:
        if not self.conv:
            self.new()
        with httpx.stream("POST", f"{self.app}/v1/conversations/{self.conv}/messages", json={"text": text},
                          headers={**self.h, "Idempotency-Key": str(uuid.uuid4())}, timeout=180) as r:
            if r.status_code != 200:
                r.read()
                print(f"[HTTP {r.status_code}] {r.text}")
                return
            event = None
            for line in r.iter_lines():
                if line.startswith("event:"):
                    event = line[6:].strip()
                    continue
                if not line.startswith("data:"):
                    continue
                d = json.loads(line[5:])
                if event == "delta":
                    print(d["text"], end="", flush=True)
                elif event == "answer_reset":
                    print(f"\n[discarded partial generation: {d['reason']}]")
                elif event == "tool_call":
                    print(f"\n  · tool {d['name']} {d['arguments']}", file=sys.stderr)
                elif event == "tool_result":
                    print(f"  · {d['name']} -> {'ok' if d['ok'] else d['error']}", file=sys.stderr)
                elif event == "warning":
                    print(f"  ! {d}", file=sys.stderr)
                elif event == "proposal":
                    self.last_proposal = d
                    print(f"\n[proposal {d['proposal_id']}] {json.dumps(d['payload'], ensure_ascii=False)}"
                          f"\n  confirm with: /confirm {d['proposal_id']}")
                elif event == "done":
                    u = d.get("usage") or {}
                    t = d.get("timings") or {}
                    if d["status"] != "completed":
                        print(f"\n[{d['status']}: {d.get('stop_reason')}] {d.get('message') or ''}")
                    print(f"\n  [request {d['request_id']} | {d.get('config')} | ttft={t.get('ttft_ms') and round(t['ttft_ms'])}ms "
                          f"total={t.get('duration_ms') and round(t['duration_ms'])}ms | llm={u.get('llm_calls')} "
                          f"tools={u.get('tool_calls')} tok={u.get('tokens_in')}/{u.get('tokens_out')} "
                          f"cost≈{u.get('cost_usd')} {u.get('currency', '')}]", file=sys.stderr)

    def confirm(self, pid: str | None) -> None:
        p = self.last_proposal if pid is None else httpx.get(f"{self.app}/v1/proposals/{pid}", headers=self.h).json()
        if not p:
            print("no proposal")
            return
        pid = p["proposal_id"]
        print(f"confirming {pid}: {json.dumps(p['payload'], ensure_ascii=False)}")
        r = httpx.post(f"{self.app}/v1/proposals/{pid}/confirm", json={"content_hash": p["content_hash"]},
                       headers={**self.h, "Idempotency-Key": f"cli-{pid}"}, timeout=60)
        print(r.status_code, json.dumps(r.json(), ensure_ascii=False, indent=1))


def main() -> None:
    ap = argparse.ArgumentParser()
    ap.add_argument("--user", default="alice")
    ap.add_argument("--app", default=f"http://127.0.0.1:{os.environ.get('APP_PORT', '8000')}")
    ap.add_argument("--namespace")
    ap.add_argument("-m", "--message")
    a = ap.parse_args()
    c = Client(a.app, a.user, a.namespace)
    if a.message:
        c.send(a.message)
        print()
        return
    while True:
        try:
            line = input(f"\n{a.user}> ").strip()
        except (EOFError, KeyboardInterrupt):
            break
        if not line:
            continue
        cmd, *rest = line.split(maxsplit=2)
        if cmd == "/quit":
            break
        elif cmd == "/new":
            c.new()
        elif cmd == "/history" and c.conv:
            for m in httpx.get(f"{c.app}/v1/conversations/{c.conv}/messages", headers=c.h).json():
                print(f"{m['seq']:>3} {m['role']}: {m['content']}")
        elif cmd == "/proposals":
            print(json.dumps(httpx.get(f"{c.app}/v1/proposals", headers=c.h).json(), ensure_ascii=False, indent=1))
        elif cmd == "/confirm":
            c.confirm(rest[0] if rest else None)
        elif cmd == "/cancelproposal" and rest:
            print(httpx.post(f"{c.app}/v1/proposals/{rest[0]}/cancel", headers=c.h).json())
        elif cmd == "/remember" and len(rest) == 2:
            print(httpx.post(f"{c.app}/v1/memories", json={"key": rest[0], "value": rest[1]}, headers=c.h).json())
        elif cmd == "/update" and len(rest) == 2:
            print(httpx.put(f"{c.app}/v1/memories/{rest[0]}", json={"value": rest[1]}, headers=c.h).json())
        elif cmd == "/forget" and rest:
            print(httpx.delete(f"{c.app}/v1/memories/{rest[0]}", headers=c.h).json())
        elif cmd == "/memories":
            print(json.dumps(httpx.get(f"{c.app}/v1/memories", headers=c.h).json(), ensure_ascii=False, indent=1))
        elif cmd.startswith("/"):
            print(USAGE)
        else:
            c.send(line)


if __name__ == "__main__":
    main()
