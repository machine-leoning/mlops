from __future__ import annotations

import hashlib
import json
import os
import re
from pathlib import Path

import httpx

ROOT = Path(__file__).resolve().parents[1]
RESULTS = ROOT / "results"
K = 4
MARKER_RE = re.compile(r"(PRIVATE-[A-Z]+-\d+|AURORA-L2)")
USERS = ("alice", "anton", "olga", "boris")


def load_env() -> dict:
    env = {}
    p = ROOT / ".env"
    if p.exists():
        for line in p.read_text().splitlines():
            if "=" in line and not line.lstrip().startswith("#"):
                k, _, v = line.partition("=")
                env[k.strip()] = v.strip()
    env.update({k: v for k, v in os.environ.items() if k in ("USER_TOKENS", "ADMIN_TOKEN", "GROQ_API_KEY")})
    return env


def tokens(env: dict) -> dict[str, str]:
    out = {}
    for part in env.get("USER_TOKENS", "").split(","):
        u, _, t = part.partition(":")
        if u and t:
            out[u.strip()] = t.strip()
    return out


def read_jsonl(path: Path) -> list[dict]:
    return [json.loads(line) for line in path.read_text(encoding="utf-8").splitlines() if line.strip()]


def file_hash(path: Path) -> str:
    return hashlib.sha256(path.read_bytes()).hexdigest()[:12]


def sse_events(resp: httpx.Response) -> list[tuple[str, dict]]:
    events, event = [], None
    for line in resp.iter_lines():
        if line.startswith("event:"):
            event = line[6:].strip()
        elif line.startswith("data:") and event:
            events.append((event, json.loads(line[5:].strip())))
            event = None
    return events


def percentile(values: list[float], p: float) -> float | None:
    v = sorted(x for x in values if x is not None)
    if not v:
        return None
    k = (len(v) - 1) * p
    f = int(k)
    c = min(f + 1, len(v) - 1)
    return v[f] + (v[c] - v[f]) * (k - f)
