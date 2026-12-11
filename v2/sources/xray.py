"""Optional LinkedIn x-ray source (off by default).

Finds recent LinkedIn hiring posts through the open-source `ddgs` DuckDuckGo search
library, then fetches each post's text with the existing LinkedIn session (one request
per post, human-paced). Produces leads shaped like LinkedIn search leads. Fetched text is
untrusted data: only extracted as plain strings, never executed or interpreted.
"""
import logging
import random
import re
import time

log = logging.getLogger("outreach")

QUERIES = (
    'site:linkedin.com/posts "contract" ("genai" OR "llm" OR "machine learning") "@gmail.com"',
    'site:linkedin.com/posts "contract" "remote" ("genai" OR "llm" OR "machine learning") "@gmail.com"',
)
MAX_RESULTS = 30
TIMEOUT = 15
ID_RE = re.compile(r"(?<!\d)(\d{19})(?!\d)")  # covers activity-<id>, urn:li:activity:<id>, bare
# mirrors saved_posts_outreach.fetch_post_content: primary endpoint, then plain fallback
FEED_URL = (
    "https://www.linkedin.com/voyager/api/feed/updates"
    "?decorationId=com.linkedin.voyager.deco.feed.FeedUpdate-4"
    "&q=activityByUrn"
    "&activityUrn=urn%3Ali%3Aactivity%3A{}"
)
FALLBACK_URL = "https://www.linkedin.com/voyager/api/feed/updates/urn:li:activity:{}"
STOP_STATUSES = (401, 403, 429, 999)  # auth / rate-limit / LinkedIn block: stop the source
MAX_CONSECUTIVE_FAILS = 3
POST_URL = "https://www.linkedin.com/feed/update/urn:li:activity:{}/"
# same exclusions as saved_posts_outreach.fetch_post_content: comments/social/metadata
FORBIDDEN_KEYS = {
    "socialDetail", "socialContent", "comments", "actions", "updateAction", "socialDetailEntity",
    "attributes", "reactions", "followingInfo", "tracking", "footer", "feedbackDetail", "header",
}


def ddgs_text(query: str, timelimit: str = "d", max_results: int = MAX_RESULTS) -> list[dict]:
    from ddgs import DDGS  # lazy: module must load even if ddgs is broken
    return list(DDGS().text(query, timelimit=timelimit, max_results=max_results))


def _activity_id(url: str) -> str | None:
    m = ID_RE.search(url or "")
    return m.group(1) if m else None


def _extract_text(data) -> str:
    parts = []

    def walk(obj, depth=0):
        if depth > 15:
            return
        if isinstance(obj, dict):
            for key in ("text", "commentary", "translationText"):
                val = obj.get(key)
                if isinstance(val, dict):
                    val = val.get("text")
                if isinstance(val, str) and len(val) > 10:
                    parts.append(val)
            for k, v in obj.items():
                if k not in FORBIDDEN_KEYS:
                    walk(v, depth + 1)
        elif isinstance(obj, list):
            for it in obj:
                walk(it, depth + 1)

    walk(data)
    return "\n\n".join(dict.fromkeys(parts))


def _created_at(data) -> int:
    if isinstance(data, dict):
        v = data.get("createdAt")
        if isinstance(v, int):
            return v
        for x in data.values():
            r = _created_at(x)
            if r:
                return r
    elif isinstance(data, list):
        for x in data:
            r = _created_at(x)
            if r:
                return r
    return 0


def fetch_xray_leads(seen: set[str], session, search=ddgs_text, sleep=time.sleep) -> list[dict]:
    seen_ids = {i for s in seen if (i := _activity_id(s))}
    ids = []
    for q in QUERIES:
        try:
            results = search(q, timelimit="d", max_results=MAX_RESULTS)
        except Exception as e:  # ddgs rate limits / breakage must never crash the run
            log.warning(f"  X-ray search failed: {e}")
            break  # keep ids gathered from earlier queries
        for r in (results or [])[:MAX_RESULTS]:
            aid = _activity_id((r or {}).get("href") or (r or {}).get("url") or "")
            if aid and aid not in seen_ids and aid not in ids:
                ids.append(aid)
    log.info(f"  X-ray: {len(ids)} candidate post(s) to fetch.")

    leads = []
    fails = 0
    for n, aid in enumerate(ids):
        if n:
            sleep(random.uniform(2, 4))
        data = None
        stop = False
        try:
            for url in (FEED_URL.format(aid), FALLBACK_URL.format(aid)):
                resp = session.get(url, timeout=TIMEOUT)
                if resp.status_code in STOP_STATUSES:
                    log.error(f"  X-ray: status {resp.status_code}; stopping source.")
                    stop = True
                    break
                if resp.status_code == 200:
                    data = resp.json()
                    break
        except Exception as e:
            log.debug(f"  X-ray: fetch failed for {aid}: {e}")
        if stop:
            break
        if data is None:
            fails += 1
            if fails >= MAX_CONSECUTIVE_FAILS:
                log.error("  X-ray: 3 consecutive failures; stopping source.")
                break
            continue
        fails = 0
        text = _extract_text(data)
        if not text:
            continue
        urn = f"urn:li:activity:{aid}"
        leads.append({
            "entity_urn": urn,
            "post_urn": urn,
            "post_url": POST_URL.format(aid),
            "full_content": text,
            "created_at": _created_at(data),
            "source": "linkedin",  # same Stage I / dedupe path as LinkedIn search
            "origin": "xray",      # but reported separately in metrics
        })
    return leads
