from __future__ import annotations

import argparse
import asyncio
import json
import os

import httpx

from app.config import get_agent_config, get_settings
from app.rag.indexer import index_corpus


async def main(kb_only: bool) -> None:
    cfg = get_agent_config()
    stats = await index_corpus(cfg)
    print("knowledge:", json.dumps(stats, ensure_ascii=False))
    if kb_only:
        return
    s = get_settings()
    r = httpx.post(f"{s.external_service_url}/v1/admin/seed", headers={"X-Admin-Token": os.environ.get("ADMIN_TOKEN", "")},
                   timeout=10)
    r.raise_for_status()
    print("domain service:", json.dumps(r.json(), ensure_ascii=False))


if __name__ == "__main__":
    ap = argparse.ArgumentParser()
    ap.add_argument("--kb-only", action="store_true")
    asyncio.run(main(ap.parse_args().kb_only))
