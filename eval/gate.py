from __future__ import annotations

import argparse
import json
import sys
from pathlib import Path

from eval.common import RESULTS
from eval.report import compare, summarize


def latest(config: str, suite: str) -> Path | None:
    runs = sorted(p for p in (RESULTS / "eval").glob(f"*-{config}-{suite}") if (p / "attempts.jsonl").exists())
    return runs[-1] if runs else None


def main() -> int:
    ap = argparse.ArgumentParser()
    ap.add_argument("--candidate", default="candidate")
    ap.add_argument("--baseline", default="baseline")
    ap.add_argument("--suite", default="eval")
    ap.add_argument("--baseline-run", type=Path)
    ap.add_argument("--candidate-run", type=Path)
    a = ap.parse_args()
    br = a.baseline_run or latest(a.baseline, a.suite)
    cr = a.candidate_run or latest(a.candidate, a.suite)
    if not br or not cr:
        print(f"missing runs: baseline={br} candidate={cr}; run `make eval CONFIG=...` and `make judge RUN=...` first")
        return 2
    sa, sb = summarize(br), summarize(cr)
    for s in (sa, sb):
        if s["judged_attempts"] < s["attempts"] or s["stopped"]:
            print(f"run {s['run']} incomplete: judged {s['judged_attempts']}/{s['attempts']}, stopped={s['stopped']}")
            return 2
    md, checks = compare(sa, sb)
    print(md)
    out = RESULTS / f"gate-{sb['config']}.json"
    out.write_text(json.dumps({"baseline_run": br.name, "candidate_run": cr.name, "criteria": checks,
                               "decision": "release" if all(checks.values()) else "reject"}, indent=1))
    print("DECISION:", "release" if all(checks.values()) else "reject", f"({out})")
    return 0 if all(checks.values()) else 1


if __name__ == "__main__":
    sys.exit(main())
