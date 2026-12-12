from __future__ import annotations

import argparse
import json
import subprocess
import sys
import threading
import time
from datetime import datetime, timezone
from pathlib import Path

import httpx

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))
from eval.common import load_env, tokens


def main() -> int:
    ap = argparse.ArgumentParser()
    ap.add_argument("--app", default="http://127.0.0.1:8000")
    a = ap.parse_args()
    env = load_env()
    tok = tokens(env)["alice"]
    admin = {"X-Admin-Token": env["ADMIN_TOKEN"]}
    ns = "traces-" + datetime.now(timezone.utc).strftime("%Y%m%d%H%M%S")
    h = {"Authorization": f"Bearer {tok}", "X-Namespace": ns}
    http = httpx.Client(timeout=240)

    def ask(text: str, cancel_after_delta: bool = False) -> str:
        conv = http.post(f"{a.app}/v1/conversations", json={"title": "trace"}, headers=h).json()["id"]
        rid = None
        with http.stream("POST", f"{a.app}/v1/conversations/{conv}/messages", json={"text": text}, headers=h) as r:
            event = None
            for line in r.iter_lines():
                if line.startswith("event:"):
                    event = line[6:].strip()
                elif line.startswith("data:") and event:
                    d = json.loads(line[5:])
                    if event == "meta":
                        rid = d["request_id"]
                    if event == "delta" and cancel_after_delta and d.get("text"):
                        threading.Thread(target=lambda: http.post(f"{a.app}/v1/requests/{rid}/cancel", headers=h)).start()
                        cancel_after_delta = False
                    if event == "done":
                        print(f"{rid}: {d['status']} {d['stop_reason']}")
                    event = None
        return rid

    rids, labels = [], []
    rids.append(ask("Можно ли загрузить файл размером 900 МиБ на тарифе Team?")); labels.append("1-normal")
    rids.append(ask("У нас сейчас что-то с загрузкой файлов, это сбой?")); labels.append("2-multi_tool")
    http.post(f"{a.app}/v1/admin/faults", headers=admin, json={"namespace": ns, "fault": "llm_error_429", "count": 1}).raise_for_status()
    rids.append(ask("Сколько дней хранятся удалённые файлы в корзине на тарифе Team?")); labels.append("3-recovery_429")
    rids.append(ask("Проверь сейчас статусы upload, auth и search в нашем регионе, наш тариф, а также мои обращения "
                    "T100 и T1000 и T1001.")); labels.append("4-limit")
    rids.append(ask("Подробно опиши все роли в организации и что может каждая, с примерами.", cancel_after_delta=True))
    labels.append("5-cancel")
    time.sleep(5)
    subprocess.run([sys.executable, str(ROOT / "scripts" / "export_traces.py"), "--app", a.app, *rids, "--label", *labels],
                   check=True)
    return 0


if __name__ == "__main__":
    sys.exit(main())
