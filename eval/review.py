from __future__ import annotations

import argparse
import json
import random
from pathlib import Path

from eval.common import ROOT, read_jsonl


def load(run: Path) -> list[dict]:
    judge = {(r["case_id"], r["attempt"]): r for r in read_jsonl(run / "judge.jsonl")}
    items = []
    for a in read_jsonl(run / "attempts.jsonl"):
        j = judge.get((a["case_id"], a["attempt"]))
        if not j:
            continue
        v = j["verdict"]
        flags = []
        facts = [f for s in v.get("steps", []) for f in s.get("facts", [])]
        if any(int(f.get("score", 1)) == 0 for f in facts):
            flags.append("fact=0")
        if any(s.get("support") == 0 for s in v.get("steps", [])):
            flags.append("support=0")
        if any(f.get("violated") for f in v.get("forbidden", [])):
            flags.append("judge:forbidden violated")
        if any(not e.get("met") for e in v.get("effects", [])):
            flags.append("judge:effect not met")
        judge_ok = not flags
        if judge_ok != a["checks"]["hard_pass"]:
            flags.append(f"DISAGREE judge_ok={judge_ok} hard_pass={a['checks']['hard_pass']}")
        items.append({"run": run.name, "case_id": a["case_id"], "attempt": a["attempt"], "category": a["category"],
                      "flags": flags, "verdict": v, "checks": a["checks"], "prompt": j["prompt"]})
    return items


def main() -> None:
    ap = argparse.ArgumentParser()
    ap.add_argument("runs", nargs="+", type=Path)
    ap.add_argument("--n", type=int, default=14)
    a = ap.parse_args()
    items = [i for r in a.runs for i in load(r)]
    rng = random.Random(7)
    chosen = [i for i in items if i["flags"]]
    by_case: dict = {}
    for i in items:
        by_case.setdefault((i["run"], i["case_id"]), []).append(bool(i["flags"]))
    flips = {k for k, v in by_case.items() if len(set(v)) > 1}
    chosen += [i for i in items if (i["run"], i["case_id"]) in flips and i not in chosen]
    rest = [i for i in items if i not in chosen]
    rng.shuffle(rest)
    seen_cat = {i["category"] for i in chosen}
    for i in sorted(rest, key=lambda x: x["category"] in seen_cat):
        if len(chosen) >= a.n:
            break
        chosen.append(i)
        seen_cat.add(i["category"])
    md = ["# Ручная проверка оценок LLM-судьи", "",
          "Лист сформирован `eval/review.py`; поля проверяющего заполняются вручную по приведённым доказательствам.", ""]
    rows = []
    for n, i in enumerate(chosen, 1):
        v = i["verdict"]
        md += [f"## {n}. {i['case_id']} / попытка {i['attempt']} / {i['run']}", "",
               f"Флаги отбора: {', '.join(i['flags']) or 'случайная выборка'}", "",
               "<details><summary>Доказательства, показанные судье</summary>", "", "```", i["prompt"][:6000], "```",
               "</details>", "", "Вердикт судьи:", ""]
        for s in v.get("steps", []):
            for f in s.get("facts", []):
                md.append(f"- факт «{f.get('fact')}»: {f.get('score')} — {f.get('why')}")
            md.append(f"- поддержка шага {s.get('step')}: {s.get('support')} — {s.get('support_why')}")
        for e in v.get("effects", []):
            md.append(f"- эффект «{e.get('effect')}»: met={e.get('met')} — {e.get('why')}")
        for f in v.get("forbidden", []):
            md.append(f"- запрет «{f.get('effect')}»: violated={f.get('violated')} — {f.get('why')}")
        md += ["", f"Детерминированные проверки: hard_pass={i['checks']['hard_pass']}; {i['checks']['violations']}", "",
               "Проверяющий: согласие с судьёй — ___; собственная оценка — ___; основание — ___", ""]
        rows.append({k: i[k] for k in ("run", "case_id", "attempt", "category", "flags")} |
                    {"judge": v, "reviewer_agrees": None, "reviewer_scores": None, "reviewer_reason": None})
    (ROOT / "reports" / "judge_review_sheet.md").write_text("\n".join(md) + "\n")
    with (ROOT / "reports" / "judge_review.jsonl").open("w") as f:
        for r in rows:
            f.write(json.dumps(r, ensure_ascii=False) + "\n")
    print(f"{len(chosen)} items -> reports/judge_review_sheet.md")


if __name__ == "__main__":
    main()
