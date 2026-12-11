"""Compare v1 keyword resume picks with the v2 router on historical leads."""
from __future__ import annotations

import csv
import glob
import json
import re
import sys
from collections import Counter
from pathlib import Path

from v2.config import SETTINGS
from v2.resume_index import relative_index
from v2.router import route
from v2.skills import extract_jd_skills

DEFAULT_OLD = "Adarsh Bansal_CV_2026.pdf"
OUT_CSV = Path("results/backtest_routing.csv")


def old_pick(content: str, mapping: dict, default: str) -> str:
    """Exact v1 select_resume first-match logic (no file-exists check)."""
    if not mapping:
        return default
    clean = re.sub(r"[^a-z0-9\s]", " ", content.lower())
    for keywords_str, resume_file in mapping.items():
        for kw in (k.strip().lower() for k in keywords_str.split(",")):
            if re.search(rf"\b{re.escape(kw)}s?\b", clean):
                return resume_file
    return default


def load_leads(n: int, pattern: str = "results/search_run_*.json") -> list:
    leads = []
    for f in sorted(glob.glob(pattern)):
        try:
            data = json.loads(Path(f).read_text(encoding="utf-8"))
            items = data.get("extracted", []) if isinstance(data, dict) else []
        except Exception:
            continue
        for e in items:
            if isinstance(e, dict) and e.get("poster_email"):
                leads.append(e)
    return leads[-n:] if n > 0 else leads


def _mapping() -> dict:
    from dotenv import dotenv_values
    raw = dotenv_values(".env").get("RESUME_MAPPING") or "{}"
    try:
        return json.loads(raw)
    except Exception:
        return {}


def _name(p: str) -> str:
    return Path(p.replace("\\", "/")).name


def main(n: int) -> None:
    mapping = _mapping()
    index = relative_index()
    rows, old_c, new_c = [], Counter(), Counter()
    for e in load_leads(n):
        content = e.get("full_content") or ""
        title = e.get("role_title") or ""
        old = old_pick(content, mapping, DEFAULT_OLD)
        res = route(extract_jd_skills(content, title=title), index, SETTINGS.latest_resume)
        old_c[_name(old)] += 1
        new_c[_name(res.file)] += 1
        rows.append([e.get("post_url", ""), title, _name(old), _name(res.file), res.reason])
    OUT_CSV.parent.mkdir(parents=True, exist_ok=True)
    with OUT_CSV.open("w", newline="", encoding="utf-8") as f:
        w = csv.writer(f)
        w.writerow(["post_url", "role_title", "old_resume", "new_resume", "new_reason"])
        w.writerows(rows)
    print(f"Leads: {len(rows)}")
    print("OLD picks:")
    for k, v in old_c.most_common():
        print(f"  {v:5d}  {k}")
    print("NEW picks:")
    for k, v in new_c.most_common():
        print(f"  {v:5d}  {k}")
    print(f"CSV: {OUT_CSV}")


if __name__ == "__main__":
    main(int(sys.argv[1]) if len(sys.argv) > 1 else 880)
