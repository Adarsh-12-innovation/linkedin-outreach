"""Hacker News source: current-month "Who is hiring?" / "Freelancer? Seeking freelancer?" comments.

Uses the free public Algolia HN API. Fetched text is untrusted data: it is only
stripped to plain text, never executed or interpreted.
"""
import html
import logging
import re
import time
from datetime import datetime, timezone
from pathlib import Path

import requests

log = logging.getLogger("outreach")

SEARCH_URL = "https://hn.algolia.com/api/v1/search_by_date?tags=story,author_whoishiring&hitsPerPage=10"
ITEM_URL = "https://hn.algolia.com/api/v1/items/{}"
HN_ITEM_URL = "https://news.ycombinator.com/item?id={}"
GATE_PATH = Path(__file__).resolve().parent.parent / ".cache" / "hn_last_run"
GATE_SECONDS = 20 * 3600
TIMEOUT = 15
HEADERS = {"User-Agent": "outreach-lead-fetcher/2.0"}

HIRING_TITLE = "ask hn: who is hiring?"
FREELANCER_TITLE = "ask hn: freelancer? seeking freelancer?"
CONTRACT_RE = re.compile(r"contract|freelance|contractor|c2h", re.IGNORECASE)


def _to_text(raw: str) -> str:
    s = re.sub(r"<\s*(?:p|br)\s*/?>", "\n", raw or "", flags=re.IGNORECASE)
    s = re.sub(r"<[^>]+>", "", s)
    s = html.unescape(s)
    return re.sub(r"[ \t]+", " ", s).strip()


def _gate_ok(path: Path, now_ts: float) -> bool:
    try:
        last = float(path.read_text(encoding="utf-8").strip())
    except (OSError, ValueError):
        return True
    return now_ts - last >= GATE_SECONDS


def _write_gate(path: Path, now_ts: float) -> None:
    try:
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text(str(now_ts), encoding="utf-8")
    except OSError as e:
        log.warning(f"  HN: could not write gate file: {e}")


def fetch_hn_leads(seen: set[str], http=requests, now=None, gate_path=None, update_gate=True) -> list[dict]:
    now = now or datetime.now(timezone.utc)
    gate = Path(gate_path) if gate_path else GATE_PATH
    if not _gate_ok(gate, now.timestamp()):
        log.info("  HN: last run < 20h ago; skipping.")
        return []
    try:
        resp = http.get(SEARCH_URL, timeout=TIMEOUT, headers=HEADERS)
        resp.raise_for_status()
        hits = resp.json().get("hits", [])
        threads = []  # (story_id, kind)
        for h in hits:
            title = (h.get("title") or "").lower()
            ts = h.get("created_at_i")
            if not ts:
                continue
            d = datetime.fromtimestamp(ts, timezone.utc)
            if (d.year, d.month) != (now.year, now.month):
                continue
            if title.startswith(HIRING_TITLE):
                threads.append((h["objectID"], "hiring"))
            elif title.startswith(FREELANCER_TITLE):
                threads.append((h["objectID"], "freelancer"))

        leads = []
        for story_id, kind in threads:
            r = http.get(ITEM_URL.format(story_id), timeout=TIMEOUT, headers=HEADERS)
            r.raise_for_status()
            children = r.json().get("children") or []
            kept = 0
            for c in children:
                text = _to_text(c.get("text") or "")
                cid = c.get("id")
                if not text or cid is None:
                    continue
                if kind == "freelancer":
                    if not text.startswith("SEEKING FREELANCER"):
                        continue
                elif not CONTRACT_RE.search(text):
                    continue
                urn = f"hn:{cid}"
                if urn in seen:
                    continue
                kept += 1
                leads.append({
                    "entity_urn": urn,
                    "post_urn": urn,
                    "post_url": HN_ITEM_URL.format(cid),
                    "full_content": text,
                    "created_at": int(c.get("created_at_i") or 0) * 1000,
                    "source": "hn",
                })
            log.info(f"  HN thread {story_id} ({kind}): {len(children)} comments, {kept} kept")
    except Exception as e:  # network / JSON errors must never crash the run
        log.warning(f"  HN fetch failed: {e}")
        return []
    if update_gate:
        _write_gate(gate, now.timestamp())
    return leads
