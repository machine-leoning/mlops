from __future__ import annotations

import argparse
import json
import sys
import time
import urllib.error
import urllib.request


def get(url: str) -> tuple[int, dict]:
    try:
        with urllib.request.urlopen(url, timeout=10) as r:
            return r.status, json.loads(r.read())
    except urllib.error.HTTPError as e:
        return e.code, json.loads(e.read() or b"{}")
    except Exception as e:
        return 0, {"error": str(e)}


def main() -> int:
    ap = argparse.ArgumentParser()
    ap.add_argument("app")
    ap.add_argument("--expect-config")
    ap.add_argument("--wait", type=float, default=60)
    a = ap.parse_args()
    t0 = time.time()
    while True:
        code, h = get(f"{a.app}/health")
        if code == 200 or time.time() - t0 > a.wait:
            break
        time.sleep(1)
    print(f"app            : {'OK' if code == 200 else 'FAIL'} ({a.app}, HTTP {code})")
    for name, c in (h.get("checks") or {}).items():
        extra = {k: v for k, v in c.items() if k not in ("ok",)}
        print(f"  {name:13}: {'OK' if c.get('ok') else 'FAIL'} {extra}")
    cfg = h.get("config") or {}
    print(f"config         : {cfg.get('name')} {cfg.get('version')} model={cfg.get('model')} prompt={cfg.get('prompt_version')}")
    lcode, llm = get(f"{a.app}/health/llm")
    print(f"LLM (separate) : {'OK' if llm.get('ok') else 'UNAVAILABLE'} {llm}")
    if a.expect_config and cfg.get("name") != a.expect_config:
        print(f"expected config {a.expect_config}, got {cfg.get('name')}")
        return 1
    return 0 if code == 200 else 1


if __name__ == "__main__":
    sys.exit(main())
