from __future__ import annotations

import json
import sys
import time
from pathlib import Path

USAGE = """Persist the active agent config in .env and keep a switch history for rollback.

    python3 scripts/switch_config.py candidate   # record switch to candidate
    python3 scripts/switch_config.py --previous  # print the config before the current one
"""

ROOT = Path(__file__).resolve().parents[1]
HISTORY = ROOT / "var" / "config_history.jsonl"


def history() -> list[dict]:
    if not HISTORY.exists():
        return []
    return [json.loads(line) for line in HISTORY.read_text().splitlines() if line.strip()]


def main() -> int:
    if len(sys.argv) != 2:
        print(USAGE)
        return 2
    arg = sys.argv[1]
    if arg == "--previous":
        h = [e["config"] for e in history()]
        current = h[-1] if h else None
        prev = next((c for c in reversed(h[:-1]) if c != current), None)
        if prev is None:
            print("no previous config in var/config_history.jsonl", file=sys.stderr)
            return 1
        print(prev)
        return 0
    if not (ROOT / "configs" / f"{arg}.yaml").exists():
        print(f"unknown config {arg}", file=sys.stderr)
        return 1
    env = ROOT / ".env"
    lines = env.read_text().splitlines() if env.exists() else []
    found = False
    for i, line in enumerate(lines):
        if line.startswith("AGENT_CONFIG="):
            lines[i] = f"AGENT_CONFIG={arg}"
            found = True
    if not found:
        lines.append(f"AGENT_CONFIG={arg}")
    env.write_text("\n".join(lines) + "\n")
    h = history()
    if not h or h[-1]["config"] != arg:
        HISTORY.parent.mkdir(exist_ok=True)
        with HISTORY.open("a") as f:
            f.write(json.dumps({"config": arg, "at": time.strftime("%Y-%m-%dT%H:%M:%S%z")}) + "\n")
    print(f"active config -> {arg}")
    return 0


if __name__ == "__main__":
    sys.exit(main())
