from __future__ import annotations

import json
import secrets
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]


def parse(text: str) -> dict[str, str]:
    out = {}
    for line in text.splitlines():
        if line.strip() and not line.lstrip().startswith("#") and "=" in line:
            k, _, v = line.partition("=")
            out[k.strip()] = v.strip()
    return out


def main() -> None:
    env_path = ROOT / ".env"
    example = parse((ROOT / ".env.example").read_text())
    current_text = env_path.read_text() if env_path.exists() else ""
    current = parse(current_text)
    users = [i["user_id"] for i in json.loads((ROOT / "data" / "service_state.json").read_text())["identities"]]
    generated = {
        "USER_TOKENS": ",".join(f"{u}:tok-{u}-{secrets.token_urlsafe(12)}" for u in users),
        "ADMIN_TOKEN": "adm-" + secrets.token_urlsafe(18),
        "TICKET_GRANT_SECRET": secrets.token_urlsafe(48),
    }
    added = []
    lines = [current_text.rstrip("\n")] if current_text else []
    for key, default in example.items():
        if current.get(key):
            continue
        if key in current and not current[key] and key not in generated:
            continue
        value = generated.get(key, default)
        if key in current:
            lines = [ln for ln in lines]
            text = "\n".join(lines)
            text = "\n".join(f"{key}={value}" if ln.strip() == f"{key}=" else ln for ln in text.splitlines())
            lines = [text]
        else:
            lines.append(f"{key}={value}")
        added.append(key)
    env_path.write_text("\n".join(lines).lstrip("\n") + "\n")
    print(f".env: added {added or 'nothing'}; existing values kept")


if __name__ == "__main__":
    main()
