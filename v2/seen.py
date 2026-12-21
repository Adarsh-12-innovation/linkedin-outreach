"""Posts already fetched by an earlier real run (contacted or not), kept for a few days.

LinkedIn search only looks back 24 h, so a short memory is enough to (a) skip posts that were
already classified and (b) tell when a newest-first search has caught up with the previous run.
"""
from __future__ import annotations

import json
import re
from datetime import datetime, timedelta
from pathlib import Path

DEFAULT_PATH = Path("v2/.cache/seen_posts.json")  # gitignored with the rest of v2/.cache
MAX_AGE = timedelta(days=3)
_ID = re.compile(r"(\d{10,})")


def post_id(urn: str | None) -> str | None:
    m = _ID.search(urn or "")
    return m.group(1) if m else None


def load_seen(path: Path = DEFAULT_PATH, now: datetime | None = None) -> dict:
    """{numeric post id: ISO time first seen}, dropping entries older than MAX_AGE."""
    try:
        data = json.loads(Path(path).read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return {}
    if not isinstance(data, dict):
        return {}
    if now is None:
        return data
    out = {}
    for pid, ts in data.items():
        try:
            if now - datetime.fromisoformat(ts) <= MAX_AGE:
                out[pid] = ts
        except (TypeError, ValueError):
            continue
    return out


def remember(urns, now: datetime, path: Path = DEFAULT_PATH) -> int:
    """Add the posts' ids (keeping the first-seen time) and prune old ones. Returns the stored count."""
    seen = load_seen(path, now)
    stamp = now.isoformat()
    for urn in urns:
        pid = post_id(urn)
        if pid and pid not in seen:
            seen[pid] = stamp
    path = Path(path)
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(json.dumps(seen, indent=0, sort_keys=True), encoding="utf-8")
    return len(seen)
