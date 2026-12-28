"""
Outreach Agent v2
=================
Searches LinkedIn for AI/ML contract hiring posts, filters them (keyword rules,
then one merged Gemini call per batch of 5), routes each lead to the best
resume, tailors the Latest docx when approved core skills are missing, and
sends / queues / re-engages with per-post emails. Follow-ups at 24 h,
reply classification, auto-replies to detail requests, and a summary email.

DESIGNED TO RUN LOCALLY (PC) — not on GitHub Actions.
Shares outreach_history.json with saved_posts_outreach.py via git.

Flow:
    git pull (auto-sync history)
    → refresh experience figures in the Latest docx + generated variants
    → Sources (LinkedIn search; HN / X-ray plug into SOURCES later)
    → dedupe vs history (source-aware)
    → Stage I: keyword rules + regex contact presence (no LLM)
    → Stage II: merged Gemini call (relevance, fit_score, contacts, core skills)
    → validate contacts (email in text + MX)
    → plan (v2/plan.py): throttle, route, tailor, compose
    → send in window / queue outside it → follow-ups → reply classes
    → auto-replies → summary email → save run → git push

Usage:
    python search_outreach_v2.py                       # Full pipeline (emails real people)
    python search_outreach_v2.py --test                # Dry run + no git sync (sends nothing)
    python search_outreach_v2.py --test --replay-results results/search_run_X.json
    python search_outreach_v2.py --backtest-routing 200
    python search_outreach_v2.py --sources linkedin
"""

import os
import sys
import json
import base64
import html
import re
import shutil
import time
import random
import argparse
import logging
import subprocess
from collections import Counter
from datetime import datetime, timezone, timedelta
from email.mime.multipart import MIMEMultipart
from email.mime.text import MIMEText
from email.mime.base import MIMEBase
from email import encoders
from pathlib import Path
from urllib.parse import quote
import requests

from dotenv import load_dotenv

load_dotenv()

from v2.autoreply import COMPOSE_SCOPE, run_autoreplies  # noqa: E402
from v2.classify import build_prompt, parse_response  # noqa: E402
from v2.compose import followup_body, load_evidence  # noqa: E402
from v2.config import SETTINGS  # noqa: E402
from v2.contacts import validate_lead  # noqa: E402
from v2.experience import refresh_docx  # noqa: E402
from v2.plan import (RECENT_CONTACT, action_dict, created_today_count, is_duplicate,  # noqa: E402
                     lead_id, manual_ids, normalize_domains, plan_actions)
from v2.htmlmail import body_part  # noqa: E402
from v2.publish import publish_variant, resume_url  # noqa: E402
from v2.replies import classify_thread, metrics, metrics_text  # noqa: E402
from v2.resume_index import ROOT as RESUME_ROOT, relative_index, root_docx_paths  # noqa: E402
from v2.seen import DEFAULT_PATH as SEEN_DEFAULT, load_seen, remember  # noqa: E402
from v2.tailor import APPROVED_PATH, attachment_name, load_variants, role_family  # noqa: E402
from v2.throttle import decide_recipient, in_send_window, queue_load, queue_save, recipient_log  # noqa: E402

# ─────────────────────────────────────────────
# CONFIGURATION
# ─────────────────────────────────────────────

CONFIG = {
    # LinkedIn
    "LINKEDIN_LI_AT": os.getenv("LINKEDIN_LI_AT", "YOUR_LI_AT_COOKIE"),
    "LINKEDIN_JSESSIONID": os.getenv("LINKEDIN_JSESSIONID", "YOUR_JSESSIONID_COOKIE"),

    # Gemini — merged classify keys (7 keys with 1 retry each); model from SETTINGS.bulk_model
    "GEMINI_API_KEY_1": os.getenv("GEMINI_API_KEY_1", ""),
    "GEMINI_API_KEY_2": os.getenv("GEMINI_API_KEY_2", ""),
    "GEMINI_API_KEY_3": os.getenv("GEMINI_API_KEY_3", ""),
    "GEMINI_API_KEY_4": os.getenv("GEMINI_API_KEY_4", ""),
    "GEMINI_API_KEY_5": os.getenv("GEMINI_API_KEY_5", ""),
    "GEMINI_API_KEY_6": os.getenv("GEMINI_API_KEY_6", ""),
    "GEMINI_API_KEY_7": os.getenv("GEMINI_API_KEY_7", ""),

    # Gmail OAuth2
    "GMAIL_CREDENTIALS_FILE": "credentials.json",
    "GMAIL_TOKEN_FILE": "token.json",
    "GMAIL_SCOPES": [
        "https://www.googleapis.com/auth/gmail.send",
        "https://www.googleapis.com/auth/gmail.readonly",
        COMPOSE_SCOPE,
    ],

    # Your details
    "SENDER_NAME": "Adarsh Bansal",
    "SENDER_EMAIL": "adarshbansal1995@gmail.com",

    # GitHub (for auto git sync)
    "GITHUB_REPO": "Adarsh-12-innovation/linkedin-outreach",

    # Tracking — SHARED with saved_posts_outreach.py
    "HISTORY_FILE": "outreach_history.json",
    "PHONE_LEADS_FILE": "phone_leads.json",
    "RESULTS_DIR": "results",
    "QUEUE_FILE": "send_queue.json",
    "WHATSAPP_QUEUE_FILE": "whatsapp_queue.html",
    "EXCLUDED_EMAILS": [e.strip().lower() for e in os.getenv("EXCLUDED_EMAILS", "").split(",") if e.strip()],

    # Search config (phrases share the MAX_POSTS_PER_RUN budget). Order matters: unused budget rolls
    # forward, so the busiest phrase goes last and gets whatever the quieter ones leave.
    "SEARCH_PHRASES": [
        "genai contract",
        "llm freelance",
        "machine learning c2h",
        "agentic ai contract remote",
        "freelance machine learning",
        "data scientist contract",
        "remote contract llm engineer",
        "ai consultant contract",
        "ai contract hiring",  # busiest: hit its share in every run when it was first
    ],
    "SEARCH_QUERYID": "voyagerSearchDashClusters.05111e1b90ee7fea15bebe9f9410ced9",
    "SEARCH_MAX_PAGES_PER_PHRASE": int(os.getenv("SEARCH_MAX_PAGES_PER_PHRASE") or 5),
    "SEARCH_MAX_PAGES_PER_RUN": int(os.getenv("SEARCH_MAX_PAGES_PER_RUN") or 25),  # ~5 min of page gaps
    "MAX_POSTS_PER_RUN": int(os.getenv("MAX_POSTS_PER_RUN") or 50),
    # First run after a long gap (e.g. overnight) finds a full day of posts: larger budgets.
    "CATCHUP_AFTER_HOURS": float(os.getenv("CATCHUP_AFTER_HOURS") or 8),
    "MAX_POSTS_PER_CATCHUP_RUN": int(os.getenv("MAX_POSTS_PER_CATCHUP_RUN") or 500),
    "SEARCH_MAX_PAGES_PER_CATCHUP_RUN": int(os.getenv("SEARCH_MAX_PAGES_PER_CATCHUP_RUN") or 40),
    "EXCLUDED_DOMAINS": normalize_domains(os.getenv("EXCLUDED_DOMAINS", "")),
}

DRYRUN_DIR = Path("v2/.cache/dryrun_variants")
DRYRUN_OUT = Path("v2/.cache/dryrun")  # run logs / WhatsApp queue of dry and test runs (gitignored)
CLASSIFY_BATCH = 10
PENDING_PATH = Path("v2/.cache/pending_classify.json")  # failed classify batches, retried next run
# Busiest phrase hit the 5-page cap in consecutive runs while still finding new posts.
PHRASE_PAGE_CAPS = {"ai contract hiring": 7}
SEEN_PATH = SEEN_DEFAULT  # posts fetched by earlier real runs (3 days)
PENDING_MAX_AGE = timedelta(hours=48)
PENDING_MAX_RETRY = 50                  # pending posts retried per run (oldest first); the rest stay stored
MANUAL_MAX = 20                         # manual-list entries shown per summary (top by fit)
FOLLOWUP_AFTER = timedelta(hours=24)
FOLLOWUP_MAX_AGE = timedelta(days=7)    # don't chase threads the scheduler missed for a week
REPLY_SCAN_DAYS = 14
QUEUE_MAX_AGE = timedelta(days=2)       # drop queued sends that went stale
KNOWN_SOURCES = ("linkedin", "hn", "xray")

# Notification emails to self (rate limit / LinkedIn auth). Disabled in --dry-run / --test.
_NOTIFY = {"enabled": True}

# ─────────────────────────────────────────────
# KEYWORD FILTERING RULES (Stage I)
# ─────────────────────────────────────────────

# All checked case-insensitively with word boundaries against post content (spec 4.13: recall-oriented).
MUST_HAVE_KEYWORDS = {
    "employment_type": [
        "contract", "contractual", "contractor", "c2c", "c2h", "contract-to-hire", "contract to hire",
        "freelance", "freelancer", "freelancing", "project-based", "project based", "project basis",
        "temporary",
    ],
    "domain": [
        "ai", "gen ai", "genai", "generative ai", "machine learning", "ml",
        "aiml", "ai ml", "data science", "ml engineer",
        "machine learning engineer", "data scientist", "llm", "nlp",
        "python", "agentic", "engineer", "developer", "software",
        "agentic ai", "ai/ml", "artificial intelligence",
        "ai engineer", "ai developer", "power apps", "power platform", "copilot","m365", "copilot studio"
        ],
}

# Always blocked: citizenship / work-authorisation / clearance requirements, internships.
HARD_BLOCK_KEYWORDS = [
    "us citizen", "us citizens", "u.s. citizen", "u.s. citizens", "usc", "citizens only", "citizen only",
    "citizenship required", "green card", "green card holder", "green card holders", "gc holder", "gc holders",
    "authorized to work in the us", "authorised to work in the uk", "authorized to work in the united states",
    "work authorization required", "work authorisation required", "must have work authorization",
    "must have work authorisation", "valid work permit required", "security clearance", "active clearance",
    "secret clearance", "ts/sci",
    "intern", "interns", "internship", "internships", "apprentice", "apprenticeship",
]

# Blocked only when the post has no remote cue.
CONDITIONAL_BLOCK_KEYWORDS = [
    "onsite", "on-site", "hybrid", "wfo", "work-from-office", "work from office", "work from offc",
    "work-from-offc", "in-office", "in office", "on site", "office-based", "office based",
]
REMOTE_CUES = [
    "remote", "wfh", "work from home", "work-from-home", "anywhere", "pan india", "pan-india", "global",
    "distributed", "fully remote", "remote-first", "remote first",
]

# v1 name, kept for tools that read it
MUST_NOT_HAVE_KEYWORDS = HARD_BLOCK_KEYWORDS + CONDITIONAL_BLOCK_KEYWORDS


# ─────────────────────────────────────────────
# LOGGING
# ─────────────────────────────────────────────

logging.basicConfig(
    level=logging.INFO,
    format="%(asctime)s [%(levelname)s] %(message)s",
    datefmt="%H:%M:%S",
)
log = logging.getLogger("search-outreach")


# ═══════════════════════════════════════════════
# ANTI-DETECTION: SESSION & HUMAN SIMULATION
# ═══════════════════════════════════════════════

def _human_delay(min_s: float = 2.0, max_s: float = 6.0):
    """Sleep a random human-like duration with gaussian jitter."""
    base = random.uniform(min_s, max_s)
    jitter = random.gauss(0, 0.3)
    time.sleep(max(0.5, base + jitter))


def create_linkedin_session(use_cffi: bool = False):
    """
    Create an authenticated LinkedIn session.

    Default: plain requests (proven to work with saved_posts_outreach.py).
    Optional: curl_cffi with --use-cffi flag for Chrome TLS fingerprinting.
    """
    li_at = CONFIG["LINKEDIN_LI_AT"]
    jsessionid = CONFIG["LINKEDIN_JSESSIONID"].strip('"')

    headers = {
        "User-Agent": (
            "Mozilla/5.0 (Windows NT 10.0; Win64; x64) "
            "AppleWebKit/537.36 (KHTML, like Gecko) "
            "Chrome/120.0.0.0 Safari/537.36"
        ),
        "Accept": "application/vnd.linkedin.normalized+json+2.1",
        "x-li-lang": "en_US",
        "x-restli-protocol-version": "2.0.0",
        "csrf-token": jsessionid,
    }

    if use_cffi:
        try:
            from curl_cffi.requests import Session as CffiSession
            session = CffiSession(impersonate="chrome")
            session.headers.update(headers)
            session.headers["Cookie"] = f"li_at={li_at}; JSESSIONID=\"{jsessionid}\""
            session._is_cffi = True
            log.info("LinkedIn session created with curl_cffi (Chrome TLS fingerprint)")
            return session
        except ImportError:
            log.warning("curl_cffi not installed. Falling back to requests.")

    # Default: plain requests (same as saved_posts_outreach.py — proven to work)
    import requests
    session = requests.Session()
    session.cookies.set("li_at", li_at, domain=".linkedin.com")
    session.cookies.set("JSESSIONID", f'"{jsessionid}"', domain=".linkedin.com")
    session.headers.update(headers)
    session._is_cffi = False
    log.info("LinkedIn session created with requests")
    return session


def decoy_request(session):
    """
    Make a random 'noise' request to look like normal browsing.
    LinkedIn expects ancillary traffic alongside API calls.
    """
    decoys = [
        "https://www.linkedin.com/voyager/api/me",
        "https://www.linkedin.com/voyager/api/feed/notifications?count=3",
        "https://www.linkedin.com/voyager/api/messaging/conversations?count=1",
    ]
    url = random.choice(decoys)
    try:
        session.get(url, timeout=10)
        log.debug(f"  Decoy request: {url.split('/')[-1]}")
    except Exception:
        pass
    _human_delay(1.0, 2.5)


# ═══════════════════════════════════════════════
# STEP 1: LINKEDIN KEYWORD SEARCH
# ═══════════════════════════════════════════════

def _normalize_urns_to_activity(raw_urns: set) -> set:
    """Collapse activity/ugcPost/share variants to single activity URN per numeric ID."""
    id_to_urn = {}
    for urn in raw_urns:
        m = re.search(r"(\d{10,})", urn)
        if not m:
            continue
        numeric_id = m.group(1)
        existing = id_to_urn.get(numeric_id)
        if existing and existing.startswith("urn:li:activity:"):
            continue
        id_to_urn[numeric_id] = f"urn:li:activity:{numeric_id}"
    return set(id_to_urn.values())


def _normalize_seen_urns(seen_urns: set) -> set:
    """Extract bare numeric IDs from history URNs for cross-format dedup."""
    ids = set()
    for urn in seen_urns:
        m = re.search(r"(\d{10,})", urn)
        if m:
            ids.add(m.group(1))
    return ids


CAUGHT_UP_SHARE = 2 / 3  # a page this full of earlier-run posts means the rest is older and already seen
END_REASONS = {
    "caught_up": "caught up with earlier runs",
    "exhausted": "no more results in the past 24 h",
    "page_cap": "hit its page share before catching up, more posts likely unread",
    "post_share": "hit its new-post share before catching up, more posts likely unread",
    "error": "request failed",
    "auth": "LinkedIn auth failed",
}
TRUNCATED = {"page_cap", "post_share"}


def search_linkedin_posts(session, phrase: str, seen_ids: set, limit: int | None = None,
                          prior_ids: set | None = None, max_pages: int | None = None,
                          stats: dict | None = None) -> list[dict]:
    """
    Search LinkedIn content posts by keyword phrase, sorted by 'latest' (past 24 h).
    Pages until one of: `limit` NEW posts collected (already-seen posts don't count), `max_pages`
    pages read, or a page made mostly of posts from earlier runs (`prior_ids`) — newest-first, so
    everything after it was covered by the previous run. Pagination gaps (8-15s) and request jitter.
    `stats["pages"]` is incremented per page requested; `stats["end"]` says why the phrase stopped
    (see END_REASONS). "page_cap" / "post_share" mean newer-than-last-run posts may remain unread.
    """
    graphql_base = "https://www.linkedin.com/voyager/api/graphql"
    query_id = CONFIG["SEARCH_QUERYID"]

    max_posts_limit = CONFIG["MAX_POSTS_PER_RUN"] if limit is None else limit
    max_pages = CONFIG["SEARCH_MAX_PAGES_PER_PHRASE"] if max_pages is None else max_pages
    prior_ids = prior_ids or set()
    results = []
    pagination_token = None
    start_offset = 0
    pages = 0
    end = "post_share" if max_posts_limit <= 0 else "page_cap"

    def _done(reason):
        if stats is not None:
            stats["end"] = reason
        return results[:max_posts_limit]

    while len(results) < max_posts_limit and pages < max_pages:
        pages += 1
        if stats is not None:
            stats["pages"] = stats.get("pages", 0) + 1
        # REQUEST JITTER: Randomize count around 20 (Max results per page)
        current_batch_size = random.randint(18, 22)
        
        query_part = (
            f"keywords:{phrase},"
            f"flagshipSearchIntent:SEARCH_SRP,"
            f"queryParameters:List("
            f"(key:resultType,value:List(CONTENT)),"
            f"(key:sortBy,value:List(date_posted)),"
            f"(key:datePosted,value:List(past-24h))"
            f")"
        )

        if pagination_token:
            encoded_token = pagination_token.replace("=", "%3D")
            variables = f"(start:{start_offset},count:{current_batch_size},paginationToken:{encoded_token},query:({query_part}))"
        else:
            variables = f"(start:{start_offset},count:{current_batch_size},query:({query_part}))"

        variables_encoded = variables.replace(" ", "%20")
        url = f"{graphql_base}?variables={variables_encoded}&queryId={query_id}"

        try:
            resp = session.get(url, timeout=20)
            status = resp.status_code
            if status in (401, 403):
                log.error(f"  Auth error ({status}) — li_at + JSESSIONID likely expired.")
                session._auth_failed = True
                send_linkedin_auth_error_notification(status)
                return _done("auth")
            if status != 200:
                retry = (getattr(resp, "headers", None) or {}).get("Retry-After")
                detail = f"HTTP {status}" + (f", Retry-After {retry}" if retry else "")
                log.warning(f"  Search '{phrase}' page {pages}: request failed ({detail}).")
                if stats is not None:
                    stats["error"] = detail
                return _done("error")
            data = resp.json()
        except Exception as e:
            detail = f"{type(e).__name__}: {str(e)[:120]}"
            log.warning(f"  Search '{phrase}' page {pages}: request failed ({detail}).")
            if stats is not None:
                stats["error"] = detail
            return _done("error")

        # ── EXTRACT DATA DIRECTLY ──
        # Map URNs to their text content within the same response
        urn_to_content = {}
        
        # 1. Search for all 'Update' objects in 'included' which contain the text
        included = data.get("included", [])
        for item in included:
            if item.get("$type") == "com.linkedin.voyager.dash.feed.Update":
                # Find the activity URN
                urn = item.get("entityUrn", "")
                m = re.search(r"urn:li:activity:(\d+)", urn)
                if not m: continue
                act_id = m.group(1)
                
                # Extract text from commentary
                commentary = item.get("commentary") or {}
                text_obj = commentary.get("text", {})
                if isinstance(text_obj, dict) and "text" in text_obj:
                    urn_to_content[act_id] = text_obj["text"]

        # 2. Identify the actual search results (to avoid noise/ads)
        page_results = []
        def find_results(obj):
            if isinstance(obj, dict):
                update_val = obj.get("*update") or obj.get("update")
                if isinstance(update_val, str) and "urn:li:activity:" in update_val:
                    m = re.search(r"urn:li:activity:(\d+)", update_val)
                    if m:
                        act_id = m.group(1)
                        full_urn = f"urn:li:activity:{act_id}"
                        if act_id not in [r["id"] for r in page_results]:
                            page_results.append({"id": act_id, "urn": full_urn})
                for v in obj.values(): find_results(v)
            elif isinstance(obj, list):
                for i in obj: find_results(i)

        find_results(data)

        if not page_results: return _done("exhausted")

        new_on_page = 0
        for res in page_results:
            act_id = res["id"]
            if act_id not in seen_ids:
                content = urn_to_content.get(act_id, "")
                post_url = f"https://www.linkedin.com/feed/update/{res['urn']}"
                
                # TERMINAL LOGGING: Show snippet of what was found
                preview = (content[:100].replace('\n', ' ') + "...") if content else "[No Text]"
                log.info(f"    - Extracted: {preview}")
                
                results.append({
                    "entity_urn": res["urn"],
                    "post_urn": res["urn"],
                    "post_url": post_url,
                    "full_content": content,
                    "created_at": 0,
                    "source": "linkedin",
                })
                seen_ids.add(act_id)
                new_on_page += 1

        from_prior = sum(r["id"] in prior_ids for r in page_results)
        log.info(f"  Search '{phrase}' page {pages}: {len(page_results)} items "
                 f"({new_on_page} new, {from_prior} from earlier runs)")
        if from_prior >= CAUGHT_UP_SHARE * len(page_results):
            log.info("    Caught up with earlier runs; older posts were already seen.")
            return _done("caught_up")

        # ── FIND PAGINATION TOKEN ──
        next_token = None
        def find_token(obj):
            nonlocal next_token
            if next_token: return
            if isinstance(obj, dict):
                t = obj.get("paginationToken")
                if isinstance(t, str): next_token = t; return
                for v in obj.values(): find_token(v)
            elif isinstance(obj, list):
                for i in obj: find_token(i)
        find_token(data)

        if not next_token and len(page_results) < 5: return _done("exhausted")

        # ── PREPARE NEXT CALL ──
        pagination_token = next_token
        start_offset += len(page_results)

        if len(results) >= max_posts_limit: return _done("post_share")
        if pages >= max_pages: return _done("page_cap")

        # THE PAGINATION GAP: Simulate reading time (8-15s)
        gap = random.uniform(8.0, 15.0)
        log.info(f"    Simulating reading time... ({gap:.1f}s delay)")
        time.sleep(gap)

    return _done(end)

def fetch_all_search_results(session, history: dict, prior_ids: set | None = None,
                             catchup: bool = False) -> list[dict]:
    """
    Run all configured search phrases and collect unique new post URNs.
    Phrases share two budgets the same way — the MAX_POSTS_PER_RUN budget of NEW posts and the
    SEARCH_MAX_PAGES_PER_RUN page budget: each phrase gets ceil(left / phrases_left), so whatever a
    phrase doesn't use rolls forward to later ones. SEARCH_MAX_PAGES_PER_PHRASE caps any single
    phrase. `prior_ids` are posts fetched by earlier runs: skipped, and used to stop a phrase once it
    has caught up. A `catchup` run (first after a long gap) uses the larger *_CATCHUP_RUN budgets.
    Per-phrase outcomes are kept in LAST_SEARCH_STATS.
    """
    prior_ids = set(prior_ids or ())
    seen_ids = _normalize_seen_urns(set(history.get("contacted_urns", []))) | prior_ids
    all_results = []
    budget = CONFIG["MAX_POSTS_PER_RUN"]
    page_budget = CONFIG["SEARCH_MAX_PAGES_PER_RUN"]
    if catchup:
        budget = max(budget, CONFIG["MAX_POSTS_PER_CATCHUP_RUN"])
        page_budget = max(page_budget, CONFIG["SEARCH_MAX_PAGES_PER_CATCHUP_RUN"])
        log.info(f"  Catch-up run (last run over {CONFIG['CATCHUP_AFTER_HOURS']:g} h ago): "
                 f"budget {budget} posts, {page_budget} pages")
    stats = {"pages": 0}
    per_phrase = LAST_SEARCH_STATS
    per_phrase.clear()

    phrases = CONFIG["SEARCH_PHRASES"]
    for i, phrase in enumerate(phrases):
        remaining = budget - len(all_results)
        if remaining <= 0:
            log.info("  Post budget (MAX_POSTS_PER_RUN) used up; skipping remaining phrases.")
            break
        pages_left = page_budget - stats["pages"]
        if pages_left <= 0:
            log.info("  Page budget (SEARCH_MAX_PAGES_PER_RUN) used up; skipping remaining phrases.")
            break
        phrases_left = len(phrases) - i
        share = -(-remaining // phrases_left)  # ceil
        phrase_cap = PHRASE_PAGE_CAPS.get(phrase, CONFIG["SEARCH_MAX_PAGES_PER_PHRASE"])
        max_pages = min(phrase_cap, -(-pages_left // phrases_left))
        log.info(f"\n  Searching: \"{phrase}\" (sorted by latest, budget {share} of {remaining}, "
                 f"{max_pages} of {pages_left} pages)...")
        before = stats["pages"]
        stats.pop("end", None)
        stats.pop("error", None)
        phrase_results = search_linkedin_posts(session, phrase, seen_ids, limit=share,
                                               prior_ids=prior_ids, max_pages=max_pages, stats=stats)
        all_results.extend(phrase_results)
        end = stats.get("end", "exhausted")
        row = {"phrase": phrase, "pages": stats["pages"] - before, "page_share": max_pages,
               "new": len(phrase_results), "post_share": share, "end": end}
        if stats.get("error"):
            row["error"] = stats["error"]
        per_phrase.append(row)
        log.info(f"  \"{phrase}\": {len(phrase_results)} new posts — {END_REASONS.get(end, end)}"
                 + (f" ({row['error']})" if row.get("error") else ""))
        if getattr(session, "_auth_failed", False):
            log.error("  LinkedIn auth failed; skipping remaining phrases.")
            break
        if i < len(phrases) - 1:
            _human_delay(5.0, 10.0)

    unique = {}
    for r in all_results:
        m = re.search(r"(\d{10,})", r["post_urn"])
        if m: unique[m.group(1)] = r

    log.info(f"\n  Total unique new posts across all phrases: {len(unique)} ({stats['pages']} pages read)")
    searched = {p["phrase"] for p in per_phrase}
    for p in phrases:
        if p not in searched:
            per_phrase.append({"phrase": p, "pages": 0, "page_share": 0, "new": 0, "post_share": 0,
                               "end": "skipped"})
    log.info(phrase_coverage_text(per_phrase))
    return list(unique.values())


LAST_SEARCH_STATS: list[dict] = []
PHRASE_STATS_PATH = Path("v2/.cache/phrase_stats.jsonl")  # one line per real run, for tuning phrases


def phrase_coverage_text(rows: list[dict]) -> str:
    """Per-phrase table for the log; flags phrases that stopped with posts likely left unread."""
    lines = ["  Phrase coverage (pages used/share, new posts, why it stopped):"]
    for r in rows:
        flag = "  <- possibly truncated" if r["end"] in TRUNCATED else ""
        why = "skipped, run budget spent" if r["end"] == "skipped" else END_REASONS.get(r["end"], r["end"])
        if r.get("error"):
            why += f" ({r['error']})"
        lines.append(f"    {r['phrase']:<30} {r['pages']}/{r['page_share']} pages, {r['new']:>3} new — {why}{flag}")
    cut = [r["phrase"] for r in rows if r["end"] in TRUNCATED or r["end"] == "skipped"]
    if cut:
        lines.append(f"  {len(cut)} phrase(s) may have unread posts: {', '.join(cut)}")
    return "\n".join(lines)


def save_phrase_stats(rows: list[dict], now: datetime, path: Path = PHRASE_STATS_PATH,
                      catchup: bool = False) -> None:
    if not rows:
        return
    try:
        path.parent.mkdir(parents=True, exist_ok=True)
        with path.open("a", encoding="utf-8") as f:
            f.write(json.dumps({"ts": now.isoformat(), "catchup": catchup, "phrases": rows}) + "\n")
    except OSError as e:
        log.warning(f"  Could not write {path}: {e}")


def is_catchup_run(now: datetime, path: Path = PHRASE_STATS_PATH) -> bool:
    """True when the last real run (last line of the phrase-stats log) was over
    CATCHUP_AFTER_HOURS ago, or none is on record / the log can't be read."""
    try:
        lines = [l for l in path.read_text(encoding="utf-8").splitlines() if l.strip()]
        last = datetime.fromisoformat(json.loads(lines[-1])["ts"])
    except (OSError, IndexError, ValueError, KeyError, TypeError):
        return True
    return now - last > timedelta(hours=CONFIG["CATCHUP_AFTER_HOURS"])


# ═══════════════════════════════════════════════
# STEP 2: FETCH POST CONTENT (Verification only)
# ═══════════════════════════════════════════════

def fetch_post_content(session, post_urn: str) -> tuple[str, int]:
    """[LEGACY] No longer used by primary flow."""
    return "", 0


def fetch_all_post_contents(session, items: list[dict]) -> list[dict]:
    """
    In the GraphQL-direct version, content is already present.
    This function now just verifies and filters valid items.
    """
    log.info(f"Verifying content for {len(items)} posts...")
    valid = []
    for item in items:
        content = item.get("full_content", "")
        # Only accept posts that have readable text
        if content and len(content) > 20:
            valid.append(item)
    return valid

# ═══════════════════════════════════════════════
# STEP 3: STAGE I — KEYWORD FILTERING (No LLM)
# ═══════════════════════════════════════════════

def _has_contact_info(content: str) -> bool:
    """
    Carefully detect emails and phone numbers using a robust regex suite.
    Handles standard and obfuscated formats (e.g., name [at] domain.com).
    """
    if not content or len(content) < 50:
        return False
        
    # 1. EMAILS (Standard + Obfuscated)
    email_patterns = [
        r"[a-zA-Z0-9._%+\-]+@[a-zA-Z0-9.\-]+\.[a-zA-Z]{2,}",
        r"[a-zA-Z0-9._%+\-]+\s*[\[\(\{\s]*at[\]\)\}\s]*\s*[a-zA-Z0-9.\-]+\s*[\[\(\{\s]*dot[\]\)\}\s]*\s*[a-zA-Z]{2,}",
    ]
    
    for pattern in email_patterns:
        if re.search(pattern, content, re.IGNORECASE):
            return True

    # 2. PHONE NUMBERS (India, US, International)
    phone_patterns = [
        r"(?:\+91|91)?[-\s]?[6-9]\d{4}[-\s]?\d{5}", 
        r"(?:\+?1[-\s]?)?\(?\d{3}\)?[-\s]?\d{3}[-\s]?\d{4}",
        r"\+\d{1,3}[-\s]?\d{2,5}[-\s]?\d{4,10}",
    ]
    
    for pattern in phone_patterns:
        matches = re.finditer(pattern, content)
        for m in matches:
            digits = re.sub(r"\D", "", m.group())
            if len(digits) >= 10:
                return True

    return False


def _kw_re(words) -> re.Pattern:
    alts = sorted({re.escape(w.lower()) for w in words}, key=len, reverse=True)
    return re.compile(r"(?<![a-z0-9])(?:" + "|".join(alts) + r")(?![a-z0-9])")


_HARD_RE = _kw_re(HARD_BLOCK_KEYWORDS)
_COND_RE = _kw_re(CONDITIONAL_BLOCK_KEYWORDS)
_REMOTE_RE = _kw_re(REMOTE_CUES)
_MUST_RE = {g: _kw_re(kws) for g, kws in MUST_HAVE_KEYWORDS.items()}


# negation only when (no|not|non) directly precedes the match (at most 2 words between) or
# "not required/needed/necessary/mandatory" directly follows; "not required to be a US citizen" too.
_NEG_BEFORE = re.compile(r"(?:(?<![a-z])(?:no|not|non)[-\s]+(?:[a-z]+\s+){0,2}"
                         r"|not\s+(?:required|needed|necessary)\s+to\s+be\s+(?:an?\s+)?)$")
_NEG_AFTER = re.compile(r"^\s*(?:is\s+|are\s+)?not\s+(?:required|needed|necessary|mandatory)(?![a-z])")


def _negated(text: str, m) -> bool:
    """"no green card required", "non-US citizens welcome", "not required to be a US citizen"."""
    return bool(_NEG_BEFORE.search(text[max(0, m.start() - 40):m.start()])
                or _NEG_AFTER.search(text[m.end():m.end() + 30]))


# A REMOTE-WORK cue (not "remote transports/servers", "distributed systems", "global capability centre").
_REMOTE_WORK_RE = re.compile(
    r"(?<![a-z0-9])(?:remote(?![\s-]*(?:transports?|servers?|procedures?|repositor\w*|execution|sensing|desktops?"
    r"|access|control|apis?|mcp|tools?|calls?|endpoints?|resources?|state|branch(?:es)?|origin|attestation"
    r"|code|sites?|monitoring|patient|devices?|sensors?)\b)"
    r"|wfh|work[\s-]+from[\s-]+(?:home|anywhere)|from\s+anywhere|anywhere\s+in\s+(?:india|the\s+world)"
    r"|pan[\s-]*india|fully\s+distributed|distributed\s+team|remote-first|telecommut\w*)(?![a-z0-9])")
# "📍 Bangalore", "Location: Pune (Hybrid)", "Job location - Hyderabad": an explicit location line.
_LOC_LINE_RE = re.compile(r"(?im)^[^\w\n📍]*(?:📍|(?:job\s+|work\s+|base\s+)?location\b\s*[:\-–|]?)\s*([^\n]{2,80})")
_LOC_OK_RE = re.compile(r"(?i)pan[\s-]*india|^\W*india\W*$|anywhere|global|worldwide|not\s+specified|flexible")


def block_reason(content: str) -> str | None:
    """Shared Stage I block logic (all sources): hard block, or onsite/hybrid/city-only without a
    remote-work cue."""
    text = (content or "").lower()
    for m in _HARD_RE.finditer(text):
        if not _negated(text, m):
            return f"hard:{m.group(0)}"
    if _REMOTE_WORK_RE.search(text):
        return None
    m = _COND_RE.search(text)
    if m:
        return f"no_remote:{m.group(0)}"
    for lm in _LOC_LINE_RE.finditer(content or ""):
        val = lm.group(1).strip()
        if val and not _LOC_OK_RE.search(val):
            return f"no_remote:location {val[:40]}"
    return None


def stage_i_reason(item: dict) -> str | None:
    """None when the post passes Stage I, else why it was dropped."""
    content = (item.get("full_content") or "").lower()
    reason = block_reason(content)
    if reason:
        return reason
    # Non-LinkedIn sources (e.g. HN) rarely use LinkedIn's vocabulary: skip MUST_HAVE;
    # the merged classify still enforces contract/remote.
    if item.get("source", "linkedin") != "linkedin":
        return None
    for group, rx in _MUST_RE.items():
        if not rx.search(content):
            return f"missing:{group}"
    return None


def stage_i_filter(items: list[dict]) -> list[dict]:
    """
    Stage I (no LLM, spec 4.13): contract + domain words (LinkedIn only), hard blocks, and
    onsite/hybrid only when there is no remote cue (all sources). Contact is no longer required:
    relevant posts without one are listed for manual apply/DM.
    """
    if not items:
        return []
    passed, reasons = [], Counter()
    for item in items:
        reason = stage_i_reason(item)
        if reason:
            reasons[reason.split(":", 1)[0]] += 1
            continue
        log.info(f"    - Stage I Pass ({item.get('source', 'linkedin')}): {item.get('post_url')}")
        passed.append(item)
    with_contact = sum(1 for i in passed if _has_contact_info(i.get("full_content", "")))
    log.info(f"  Stage I Results: {len(passed)}/{len(items)} passed ({with_contact} with contact info); "
             f"dropped: {dict(reasons)}")
    return passed


# ═══════════════════════════════════════════════
# STEP 4: STAGE II — MERGED GEMINI CLASSIFY (relevance + contacts + skills)
# ═══════════════════════════════════════════════

# Global index tracker for API key rotation (reset per script run)
_EXTRACTION_KEY_INDEX = 0


_GEMINI_STATE = {"exhausted": False}  # run-level: set once every key has failed


def call_gemini(prompt: str, model: str | None = None, notify: bool = True, retry: bool = True,
                temperature: float = 0.1) -> str:
    """Call Gemini with the extraction API keys (same retry/rotation logic as v1).
    `retry=False`: one attempt per key. `notify=False`: never send the rate-limit alert."""
    global _EXTRACTION_KEY_INDEX
    import requests

    url = (
        f"https://generativelanguage.googleapis.com/v1beta/models/"
        f"{model or SETTINGS.bulk_model}:generateContent"
    )

    keys = [
        {"key": CONFIG["GEMINI_API_KEY_1"], "retries": 1, "name": "Extraction Key 1"},
        {"key": CONFIG["GEMINI_API_KEY_2"], "retries": 1, "name": "Extraction Key 2"},
        {"key": CONFIG["GEMINI_API_KEY_3"], "retries": 1, "name": "Extraction Key 3"},
        {"key": CONFIG["GEMINI_API_KEY_4"], "retries": 1, "name": "Extraction Key 4"},
        {"key": CONFIG["GEMINI_API_KEY_5"], "retries": 1, "name": "Extraction Key 5"},
        {"key": CONFIG["GEMINI_API_KEY_6"], "retries": 1, "name": "Extraction Key 6"},
        {"key": CONFIG["GEMINI_API_KEY_7"], "retries": 1, "name": "Extraction Key 7"},
    ]

    num_keys = len(keys)
    for _ in range(num_keys):
        k_info = keys[_EXTRACTION_KEY_INDEX]
        current_key = k_info["key"]
        if not current_key or current_key.startswith("YOUR_"):
            _EXTRACTION_KEY_INDEX = (_EXTRACTION_KEY_INDEX + 1) % num_keys
            continue

        max_attempts = k_info["retries"] + 1 if retry else 1
        for attempt in range(1, max_attempts + 1):
            try:
                resp = requests.post(
                    url,
                    headers={"Content-Type": "application/json", "x-goog-api-key": current_key},
                    json={
                        "contents": [{"parts": [{"text": prompt}]}],
                        "generationConfig": {
                            "temperature": temperature,
                            "maxOutputTokens": 64000,
                            "response_mime_type": "application/json"
                        }
                    },
                    timeout=90,
                )

                if resp.status_code == 429:
                    if attempt < max_attempts:
                        wait = 10 * attempt
                        log.warning(f"  {k_info['name']}: Rate limited. Retry {attempt}/{k_info['retries']} in {wait}s...")
                        time.sleep(wait)
                        continue
                    else:
                        log.warning(f"  {k_info['name']}: Exhausted retries. Rotating...")
                        break

                resp.raise_for_status()
                data = resp.json()
                text = data["candidates"][0]["content"]["parts"][0]["text"]
                _GEMINI_STATE["exhausted"] = False  # a transient all-keys outage must not disable later calls
                return text

            except Exception as e:
                log.error(f"  {k_info['name']} error: {e}")
                if attempt == max_attempts:
                    break
                time.sleep(2)
        
        # If we reach here, the current key failed all attempts. Advance to next key.
        _EXTRACTION_KEY_INDEX = (_EXTRACTION_KEY_INDEX + 1) % num_keys

    log.critical("All extraction Gemini keys failed.")
    _GEMINI_STATE["exhausted"] = True
    if notify:
        try:
            send_rate_limit_notification()
        except:
            pass
    return ""


def rewrite_llm():
    """Caller for the optional bullet rewrite: bulk model, no retries, never alerts, and returns ""
    at once after the run has exhausted the keys (the variant then stays keyword-only)."""
    def call(prompt: str) -> str:
        if _GEMINI_STATE["exhausted"]:
            return ""
        return call_gemini(prompt, model=SETTINGS.bulk_model, notify=False, retry=False)
    return call


_CLASSIFY_FIELDS = ("reason", "fit_score", "poster_name", "poster_email", "poster_phone", "company",
                    "role_title", "contract_type", "location", "rate", "duration", "core_skills")


def _as_int(v):
    if isinstance(v, bool):
        return None
    if isinstance(v, (int, float)):
        return int(v)
    try:
        return int(str(v).strip())
    except (TypeError, ValueError):
        return None


def classify_leads(items: list[dict], failed: list | None = None) -> tuple[list[dict], list[dict]]:
    """Merged Stage II: one Gemini call (temperature 0) per batch of 10 -> (relevant, with_valid_contact).
    Relevant leads come back contact-validated. Posts of a failed batch (no answer / unparsable /
    missing verdict) are appended to `failed` for the pending-retry store."""
    relevant, extracted = [], []
    items = [s for s in items if s.get("full_content")]
    total_batches = (len(items) + CLASSIFY_BATCH - 1) // CLASSIFY_BATCH
    for b, start in enumerate(range(0, len(items), CLASSIFY_BATCH), 1):
        batch = items[start:start + CLASSIFY_BATCH]
        log.info(f"  [Classify {b}/{total_batches}] {len(batch)} posts ({SETTINGS.bulk_model})...")
        raw = call_gemini(build_prompt([it["full_content"] for it in batch]), model=SETTINGS.bulk_model,
                          temperature=0)
        if not raw:
            log.error("  Classify failed (keys exhausted). Batch kept for retry next run.")
            if failed is not None:
                failed.extend(batch)
            continue
        verdicts = parse_response(raw, len(batch))
        if not verdicts:
            log.warning("  Classify parse error. Batch kept for retry next run.")
        for i, item in enumerate(batch):
            ev = verdicts.get(i)
            if ev is None:
                if failed is not None:
                    failed.append(item)
                continue
            if not ev.get("relevant"):
                log.info(f"    Post {i + 1}: ❌ {ev.get('reason')}")
                continue
            lead = {**item, **{k: ev.get(k) for k in _CLASSIFY_FIELDS}}
            lead["source"] = item.get("source") or "linkedin"
            lead["fit_score"] = _as_int(ev.get("fit_score"))
            lead["core_skills"] = [s for s in (ev.get("core_skills") or []) if isinstance(s, str)]
            v = validate_lead(lead)
            relevant.append(v)
            log.info(f"    Post {i + 1}: ✅ fit={v.get('fit_score')} {v.get('role_title')!r} "
                     f"email={'yes' if v.get('poster_email') else 'no'}"
                     f"{' (dropped: ' + v['email_dropped_reason'] + ')' if v.get('email_dropped_reason') else ''}"
                     f" phone={'yes' if v.get('poster_phone') else 'no'}")
            if v.get("poster_email") or v.get("poster_phone"):
                extracted.append(v)
        time.sleep(2)
    log.info(f"  Classify results: {len(relevant)} relevant, {len(extracted)} with a usable contact.")
    return relevant, extracted


# -- pending-retry store (failed classify batches; spec 4.13) --
def _read_pending(path) -> list:
    try:
        data = json.loads(Path(path).read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return []
    if not isinstance(data, list):
        return []
    return [d for d in data if isinstance(d, dict) and isinstance(d.get("item"), dict)]


def pending_ts(path) -> dict:
    """post id -> first-failure timestamp of the stored entries."""
    return {lead_id(d["item"]): d.get("ts") for d in _read_pending(path) if lead_id(d["item"])}


def load_pending(path, now) -> list[dict]:
    """Stored posts whose first failure is at most PENDING_MAX_AGE old."""
    out = []
    for d in _read_pending(path):
        ts = _parse_ts(d.get("ts"), now)
        if ts is not None and now - ts <= PENDING_MAX_AGE:
            out.append((ts, d["item"]))
    out.sort(key=lambda x: x[0])  # oldest failure first
    return [it for _, it in out]


def save_pending(path, items: list[dict], now, ts_by_id: dict | None = None) -> None:
    """Replace the store with `items` (an empty list clears it), keeping first-failure timestamps."""
    ts_by_id = ts_by_id or {}
    seen, rows = set(), []
    for it in items:
        lid = lead_id(it)
        if lid in seen:
            continue
        seen.add(lid)
        rows.append({"ts": ts_by_id.get(lid) or now.isoformat(),
                     "item": {k: v for k, v in it.items() if k != "raw_data"}})
    path = Path(path)
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(json.dumps(rows, indent=2, default=str), encoding="utf-8")


# ═══════════════════════════════════════════════
# NOTIFICATIONS TO SELF
# ═══════════════════════════════════════════════

def _notify_self(subject: str, body: str):
    if not _NOTIFY["enabled"]:
        log.info(f"  [DRY RUN] Would notify self: {subject}")
        return
    try:
        gmail = get_gmail_service()
        msg = MIMEMultipart()
        msg["From"] = f"{CONFIG['SENDER_NAME']} <{CONFIG['SENDER_EMAIL']}>"
        msg["To"] = CONFIG["SENDER_EMAIL"]
        msg["Subject"] = subject
        msg.attach(body_part(body))
        raw = base64.urlsafe_b64encode(msg.as_bytes()).decode()
        gmail.users().messages().send(userId="me", body={"raw": raw}).execute()
        log.info(f"Notification sent: {subject}")
    except Exception as e:
        log.error(f"Failed to send notification email: {e}")


def send_rate_limit_notification():
    """Send an email alert when all Gemini keys are rate limited."""
    _notify_self("⚠️ Gemini API Rate Limit Alert (Search Outreach v2)",
                 "All your Gemini API keys have hit their rate limits or failed during the v2 search run.")


def send_linkedin_auth_error_notification(status_code: int):
    """Send an email alert when LinkedIn session cookies expire."""
    _notify_self(f"⚠️ LinkedIn Auth Error ({status_code}) — Session Expired",
                 f"Your LinkedIn session cookies have expired (HTTP {status_code}). "
                 "Please refresh li_at and JSESSIONID.")


# ═══════════════════════════════════════════════
# HISTORY, GMAIL, AND OUTREACH (shared with saved_posts_outreach.py)
# ═══════════════════════════════════════════════

def load_history() -> dict:
    path = Path(CONFIG["HISTORY_FILE"])
    if path.exists():
        with open(path, encoding="utf-8") as f:
            h = json.load(f)
    else:
        h = {}
    for k in ("contacted_urns", "contacted_emails", "contacted_details"):
        h.setdefault(k, [])
    return h


def save_history(history: dict):
    path = Path(CONFIG["HISTORY_FILE"])
    tmp = path.with_suffix(path.suffix + ".tmp")
    with open(tmp, "w", encoding="utf-8") as f:
        json.dump(history, f, indent=2, default=str)
    os.replace(tmp, path)


def dedupe_against_history(results: list[dict], history: dict) -> list[dict]:
    """Drop posts already contacted or already listed for manual apply/DM."""
    listed = list(manual_ids(history))
    fresh = [r for r in results if not is_duplicate(r, history, listed)]
    if len(fresh) < len(results):
        log.info(f"  Dedup: skipped {len(results) - len(fresh)} already-contacted or listed posts")
    return fresh


def _now_iso() -> str:
    return datetime.now(timezone.utc).astimezone().isoformat(timespec="seconds")


def record_contact(history, urn, email=None, url=None, thread_id=None, message_id=None, **extra):
    """v1 fields plus whatever v2 passes (v2, kind, source, role_title, matched_skill,
    resume_file, tailor_action, subject, fit_score, followed_up)."""
    entry = {
        "urn": urn, "url": url, "email": email,
        "thread_id": thread_id, "message_id": message_id,
        "followed_up": False, "source": "search",
        "timestamp": _now_iso(),
    }
    entry.update(extra)
    if urn and urn not in history["contacted_urns"]:
        history["contacted_urns"].append(urn)
    history.setdefault("contacted_details", []).append(entry)
    if email and email not in history["contacted_emails"]:
        history["contacted_emails"].append(email)
    return entry


def _token_has_scopes(info: dict, scopes) -> bool:
    have = (info or {}).get("scopes") or []
    if isinstance(have, str):
        have = have.split()
    return set(scopes) <= set(have)


def get_gmail_service(interactive: bool = True, persist: bool = True):
    """Gmail client. Re-runs the local OAuth flow when the saved token lacks a scope
    (e.g. gmail.compose). With interactive=False returns None instead of opening a browser.
    With persist=False (dry run) nothing is written to disk (token.json / credentials.json)."""
    from google.oauth2.credentials import Credentials
    from google_auth_oauthlib.flow import InstalledAppFlow
    from google.auth.transport.requests import Request
    from googleapiclient.discovery import build

    if os.getenv("GITHUB_ACTIONS"):
        interactive = False  # no browser on a CI runner: never block on an OAuth login
    creds = None
    scopes = CONFIG["GMAIL_SCOPES"]
    token_path = Path(CONFIG["GMAIL_TOKEN_FILE"])
    creds_path = Path(CONFIG["GMAIL_CREDENTIALS_FILE"])

    token_env = os.getenv("GMAIL_TOKEN_JSON")
    if token_env and persist:
        token_path.write_text(token_env)

    creds_env = os.getenv("GMAIL_CREDENTIALS_JSON")
    if creds_env and not creds_path.exists() and persist:
        creds_path.write_text(creds_env)

    info = None
    try:
        if token_env:
            info = json.loads(token_env)
        elif token_path.exists():
            info = json.loads(token_path.read_text(encoding="utf-8"))
    except (OSError, ValueError):
        info = None
    if isinstance(info, dict):
        if _token_has_scopes(info, scopes):
            creds = Credentials.from_authorized_user_info(info, scopes)
        else:
            log.warning("  Gmail token lacks a required scope (gmail.compose); a one-time re-login is needed.")

    if not creds or not creds.valid:
        if creds and creds.expired and creds.refresh_token:
            creds.refresh(Request())
        else:
            if not interactive:
                return None
            if not creds_path.exists():
                log.error(f"Missing {creds_path}")
                sys.exit(1)
            flow = InstalledAppFlow.from_client_secrets_file(str(creds_path), scopes)
            creds = flow.run_local_server(port=0)
        if persist:
            token_path.write_text(creds.to_json())

    return build("gmail", "v1", credentials=creds)


def format_whatsapp_link(phone_str: str, text: str) -> str:
    """wa.me link with a pre-filled message (compose.whatsapp_text)."""
    digits = re.sub(r"\D", "", phone_str or "")
    if len(digits) == 10:
        digits = "91" + digits
    elif len(digits) < 10:
        return ""
    return f"https://wa.me/{digits}?text={quote(text or '')}"


_MIME = {".docx": ("application", "vnd.openxmlformats-officedocument.wordprocessingml.document"),
         ".pdf": ("application", "pdf")}


def _attach_file(msg, attach, attach_name):
    if not attach:
        return
    p = Path(attach)
    if not p.exists():
        log.warning(f"Resume not found at {p} — sending without attachment.")
        return
    main, sub = _MIME.get(p.suffix.lower(), ("application", "octet-stream"))
    part = MIMEBase(main, sub)
    part.set_payload(p.read_bytes())
    encoders.encode_base64(part)
    part.add_header("Content-Disposition", "attachment", filename=attach_name or p.name)
    msg.attach(part)


def send_one_email(service, to_email, subject, body, attach=None, attach_name=None):
    msg = MIMEMultipart()
    msg["From"] = f"{CONFIG['SENDER_NAME']} <{CONFIG['SENDER_EMAIL']}>"
    msg["To"] = to_email
    msg["Subject"] = subject
    msg.attach(body_part(body))
    _attach_file(msg, attach, attach_name)
    raw = base64.urlsafe_b64encode(msg.as_bytes()).decode()
    return service.users().messages().send(userId="me", body={"raw": raw}).execute()


def _msg_headers(msg: dict) -> dict:
    return {h.get("name", "").lower(): h.get("value", "")
            for h in (msg.get("payload") or {}).get("headers") or []}


def reply_in_thread(service, thread: dict, to_email, body, attach=None, attach_name=None):
    """Reply in an existing thread (threadId + In-Reply-To/References, subject 'Re: …').
    Returns (gmail response, subject used)."""
    msgs = (thread or {}).get("messages") or []
    first = _msg_headers(msgs[0]) if msgs else {}
    last = _msg_headers(msgs[-1]) if msgs else {}
    base = re.sub(r"^(?:\s*re\s*:\s*)+", "", first.get("subject", ""), flags=re.I).strip()
    subject = f"Re: {base}" if base else "Re: AI/ML contract role"
    msg = MIMEMultipart()
    msg["From"] = f"{CONFIG['SENDER_NAME']} <{CONFIG['SENDER_EMAIL']}>"
    msg["To"] = to_email
    msg["Subject"] = subject
    mid = last.get("message-id")
    if mid:
        msg["In-Reply-To"] = mid
        msg["References"] = f"{last.get('references', '')} {mid}".strip()
    msg.attach(body_part(body))
    _attach_file(msg, attach, attach_name)
    raw = base64.urlsafe_b64encode(msg.as_bytes()).decode()
    resp = service.users().messages().send(
        userId="me", body={"raw": raw, "threadId": thread.get("id")}).execute()
    return resp, subject


def _get_thread(service, thread_id):
    return service.users().threads().get(userId="me", id=thread_id, format="full").execute()


def _parse_ts(value, now):
    try:
        ts = datetime.fromisoformat(value)
    except (TypeError, ValueError):
        return None
    if ts.tzinfo is None:
        ts = ts.astimezone()  # naive v1 timestamps are local time
    return ts.astimezone(now.tzinfo or timezone.utc)


def _default_attach_name(entry: dict, attach: str) -> str:
    if attach.lower().endswith(".docx"):
        return attachment_name(role_family(entry.get("role_title")))
    return Path(attach).name


def _latest_url(entry=None) -> str:
    path = (entry or {}).get("resume_file") or SETTINGS.latest_resume
    return resume_url(path, SETTINGS.resume_url_prefix)


def execute_action(service, ad: dict, history: dict, save) -> dict:
    """Send one planned 'send' / 'reengage' action and record it (history saved immediately)."""
    lead = ad.get("lead") or {}
    if ad["kind"] == "send":
        resp = send_one_email(service, ad["to"], ad["subject"], ad["body"], ad.get("attach"),
                              ad.get("attach_name"))
        thread_id, subj = resp.get("threadId"), ad["subject"]
    elif ad["kind"] == "reengage":
        # known recruiter, new post: a fresh full email (own subject, Job ID if any), not an old-thread reply
        resp = send_one_email(service, ad["to"], ad["subject"], ad["body"], ad.get("attach"),
                              ad.get("attach_name"))
        thread_id, subj = resp.get("threadId"), ad["subject"]
        for e in history.get("contacted_details", []):
            if ad.get("thread_id") and e.get("thread_id") == ad["thread_id"]:
                e["followed_up"] = True  # the new email replaces the old thread's 24 h chaser
    else:
        raise ValueError(f"not a sendable action: {ad['kind']}")
    entry = record_contact(
        history, lead.get("post_urn"), ad["to"], lead.get("post_url"), thread_id, resp.get("id"),
        v2=True, kind="new" if ad["kind"] == "send" else "reengage",
        source=lead.get("source") or "linkedin", role_title=lead.get("role_title"),
        matched_skill=ad.get("matched_skill"), resume_file=ad.get("attach"),
        tailor_action=(ad.get("tailor") or {}).get("action"), subject=subj,
        attach_name=ad.get("attach_name"),
        fit_score=lead.get("fit_score"),
        followed_up=ad["kind"] == "reengage",  # no 24 h chaser after a re-engagement reply
        **({"origin": lead["origin"]} if lead.get("origin") else {}),  # e.g. "xray"
    )
    save()
    return entry


# ═══════════════════════════════════════════════
# SEND QUEUE (outside the IST send window)
# ═══════════════════════════════════════════════

def _queued_ids(items) -> set:
    return {(it.get("lead") or {}).get("post_urn") for it in items if (it.get("lead") or {}).get("post_urn")}


def enqueue(actions: list[dict], now) -> int:
    items = queue_load(CONFIG["QUEUE_FILE"])
    have = _queued_ids(items)
    added = 0
    for ad in actions:
        urn = (ad.get("lead") or {}).get("post_urn")
        if urn and urn in have:
            continue
        items.append({**ad, "queued_at": now.isoformat()})
        have.add(urn)
        added += 1
    queue_save(CONFIG["QUEUE_FILE"], items)
    return added


def flush_queue(service, history: dict, now, save) -> list[dict]:
    """Send queued actions, re-checking dedupe and the recipient throttle first."""
    items = queue_load(CONFIG["QUEUE_FILE"])
    if not items:
        return []
    log.info(f"  Flushing {len(items)} queued sends...")
    queue_save(CONFIG["QUEUE_FILE"], [])  # never resend an item twice, even after a crash
    sent = []
    for ad in items:
        lead = ad.get("lead") or {}
        queued_at = _parse_ts(ad.get("queued_at"), now)
        if queued_at is None or now - queued_at > QUEUE_MAX_AGE:
            log.info(f"    Dropped stale queued send to {ad.get('to')}")
            continue
        if is_duplicate(lead, history):
            log.info(f"    Dropped queued send (post already contacted): {lead.get('post_urn')}")
            continue
        rlog = recipient_log(history)
        verdict, prev = decide_recipient(ad.get("to"), rlog, now, SETTINGS.cooldown_days)
        want = "new" if ad["kind"] == "send" else "reengage"
        recent = rlog.get((ad.get("to") or "").strip().lower())
        if want == "reengage" and recent and now - recent[-1]["ts"] < RECENT_CONTACT:
            verdict = "recent_contact"
        if verdict != want or (want == "reengage" and (prev or {}).get("thread_id") != ad.get("thread_id")):
            log.info(f"    Dropped queued {ad['kind']} to {ad.get('to')} (throttle now says {verdict})")
            continue
        try:
            execute_action(service, ad, history, save)
            sent.append(ad)
            log.info(f"    Sent queued {ad['kind']} -> {ad.get('to')}")
            time.sleep(1)
        except Exception as e:
            log.error(f"    FAILED queued {ad['kind']} {ad.get('to')}: {e}")
    return sent


# ═══════════════════════════════════════════════
# FOLLOW-UPS AND REPLY CLASSIFICATION
# ═══════════════════════════════════════════════

def process_followups(service, history: dict, now, save) -> list[dict]:
    """v2 entries only: 24 h after the first email, follow up in-thread unless the recruiter replied."""
    log.info("\n[FOLLOW-UPS] Checking v2 threads older than 24 h...")
    followups_sent = []
    last_contact = {}
    for e in history.get("contacted_details", []):
        ts = _parse_ts(e.get("timestamp"), now)
        em = (e.get("email") or "").strip().lower()
        if em and ts is not None and (em not in last_contact or ts > last_contact[em]):
            last_contact[em] = ts
    for entry in history.get("contacted_details", []):
        if not entry.get("v2") or entry.get("followed_up") or (entry.get("kind") or "new") != "new":
            continue
        thread_id, email = entry.get("thread_id"), entry.get("email")
        sent_at = _parse_ts(entry.get("timestamp"), now)
        if not thread_id or not email or sent_at is None:
            continue
        age = now - sent_at
        if age < FOLLOWUP_AFTER or age > FOLLOWUP_MAX_AGE:
            continue
        if last_contact.get(email.strip().lower(), sent_at) > sent_at:
            continue  # we wrote to this recruiter again since; don't chase the older thread
        try:
            thread = _get_thread(service, thread_id)
            cls = classify_thread(thread, CONFIG["SENDER_EMAIL"])
            if cls:
                log.info(f"    {email}: recruiter replied ({cls}); no follow-up.")
                entry["reply_class"] = cls
                entry["followed_up"] = True
                save()
                continue
            body = followup_body(entry.get("role_title"), entry.get("matched_skill"), _latest_url(entry))
            attach = entry.get("resume_file") or SETTINGS.latest_resume
            resp, _ = reply_in_thread(service, thread, email, body, attach,
                                      entry.get("attach_name") or _default_attach_name(entry, attach))
            entry["followed_up"] = True
            entry["followup_timestamp"] = _now_iso()
            entry["followup_message_id"] = resp.get("id")
            save()
            followups_sent.append(entry)
            log.info(f"    Follow-up sent -> {email}")
            time.sleep(1)
        except Exception as e:
            log.error(f"    Error processing follow-up for {email}: {e}")
    return followups_sent


def update_reply_classes(service, history: dict, now) -> int:
    n = 0
    for entry in history.get("contacted_details", []):
        if not entry.get("v2") or entry.get("reply_class") or not entry.get("thread_id"):
            continue
        ts = _parse_ts(entry.get("timestamp"), now)
        if ts is None or now - ts > timedelta(days=REPLY_SCAN_DAYS):
            continue
        try:
            cls = classify_thread(_get_thread(service, entry["thread_id"]), CONFIG["SENDER_EMAIL"])
        except Exception as e:
            log.warning(f"  Reply scan failed for thread {entry['thread_id']}: {type(e).__name__}")
            continue
        if cls:
            entry["reply_class"] = cls
            n += 1
    if n:
        log.info(f"  Reply classes updated on {n} threads.")
    return n


# ═══════════════════════════════════════════════
# SUMMARY EMAIL + WHATSAPP QUEUE
# ═══════════════════════════════════════════════

def _lead_lines(ad: dict) -> list[str]:
    lead = ad.get("lead") or {}
    t = ad.get("tailor") or {}
    added, missing = t.get("added") or [], t.get("not_added") or []
    how = f"tailored, added {', '.join(added)}" if added else "as is"
    lines = [f"   Role:     {lead.get('role_title')}  (fit {lead.get('fit_score')})",
             f"   Post:     {lead.get('post_url')}",
             f"   Resume:   {Path(ad.get('attach') or '').name} ({how})"]
    if missing:
        lines.append(f"   Not on resume: {', '.join(missing)}")
    for r in ad.get("rewrites") or []:
        lines += [f"   Rewrote bullet ({r.get('project')}):",
                  f"      Before: {r.get('before')}",
                  f"      After:  {r.get('after')}"]
    if ad.get("subject"):
        lines.append(f"   Subject:  {ad['subject']}")
    return lines


def build_summary(sent, reengaged, queued, phone, followed_up, autoreplies, skipped, history, now,
                  dry_run=False, manual=()) -> str:
    verb = "WOULD SEND" if dry_run else "SENT"
    out = [f"Hi {CONFIG['SENDER_NAME']},\n", "Here is the summary from the latest v2 outreach run.\n"]

    def section(title, items, fmt):
        if not items:
            return
        out.append(title)
        out.append("-" * 30)
        for i, it in enumerate(items, 1):
            out.extend(fmt(i, it))
            out.append("")

    def lead_fmt(i, ad):
        lead = ad.get("lead") or {}
        return [f"{i}. {lead.get('poster_name') or '?'} ({lead.get('company') or '?'})",
                f"   Email:    {ad.get('to')}"] + _lead_lines(ad)

    def phone_fmt(i, ad):
        lead = ad.get("lead") or {}
        wa = format_whatsapp_link(lead.get("poster_phone") or "", ad.get("whatsapp") or "")
        rows = [f"{i}. {lead.get('poster_name') or '?'} ({lead.get('company') or '?'})",
                f"   Phone:    {lead.get('poster_phone')}"]
        if wa:
            rows.append(f"   WhatsApp: {wa}")
        return rows + _lead_lines(ad)

    section(f"✅ NEW OUTREACH EMAILS {verb}", sent, lead_fmt)
    section(f"↩️ RE-ENGAGEMENT REPLIES {verb} (recipient contacted within cooldown)", reengaged, lead_fmt)
    section("⏳ QUEUED (outside the send window; sent next in-window run)", queued, lead_fmt)
    section("🔄 FOLLOW-UP EMAILS SENT (no reply after 24h)", followed_up,
            lambda i, e: [f"{i}. Followed up with: {e.get('email')}",
                          f"   Role:     {e.get('role_title')}",
                          f"   Post:     {e.get('url')}"])
    section("📞 PHONE LEADS (manual WhatsApp)", phone, phone_fmt)
    section("✋ Apply or DM manually (no email/phone in the post, or the post asks for more than an email)",
            list(manual),
            lambda i, ad: [f"{i}. {(ad.get('lead') or {}).get('role_title') or '?'} "
                           f"({(ad.get('lead') or {}).get('company') or '?'})  fit {(ad.get('lead') or {}).get('fit_score')}",
                           f"   Post:     {(ad.get('lead') or {}).get('post_url')}"]
            + ([f"   Note:     {ad['note']}"] if ad.get("note") else []))

    ar_sent = [r for r in autoreplies if r.get("action") == "send"]
    ar_draft = [r for r in autoreplies if r.get("action") == "draft"]
    ar_other = [r for r in autoreplies if r.get("action") not in ("send", "draft")]
    section("🤖 Auto-replies sent", ar_sent,
            lambda i, r: [f"{i}. {r.get('email')} — answered: {', '.join(r.get('filled') or []) or '-'}"])
    section("📝 Drafts waiting for you", ar_draft,
            lambda i, r: [f"{i}. {r.get('email')} (fill in: {', '.join(r.get('missing') or []) or '-'})"
                          + (f" [{r['reason']}]" if r.get("reason") else "")])
    section("⏭️ Auto-reply skipped / failed", ar_other,
            lambda i, r: [f"{i}. {r.get('email')} — {r.get('action')}: {r.get('reason') or ''}"])

    if skipped:
        counts = Counter(a.get("skip_reason") for a in skipped)
        out.append("Skipped leads: " + ", ".join(f"{k} {v}" for k, v in sorted(counts.items())))
        out.append("")
    out.append(metrics_text(metrics(history, now)))
    out.append("\nBest regards,\nYour Outreach Agent")
    return "\n".join(out)


def send_run_summary_email(service, body: str):
    log.info(f"Sending run summary to {CONFIG['SENDER_EMAIL']}...")
    msg = MIMEMultipart()
    msg["From"] = f"{CONFIG['SENDER_NAME']} <{CONFIG['SENDER_EMAIL']}>"
    msg["To"] = CONFIG["SENDER_EMAIL"]
    msg["Subject"] = f"LinkedIn Outreach v2 Summary - {datetime.now().strftime('%Y-%m-%d %H:%M')}"
    msg.attach(body_part(body))
    raw = base64.urlsafe_b64encode(msg.as_bytes()).decode()
    service.users().messages().send(userId="me", body={"raw": raw}).execute()


def write_whatsapp_queue(phone: list[dict], path) -> None:
    rows = []
    for ad in phone:
        lead = ad.get("lead") or {}
        wa = format_whatsapp_link(lead.get("poster_phone") or "", ad.get("whatsapp") or "")
        if not wa:
            continue
        label = f"{lead.get('poster_name') or '?'} — {lead.get('role_title') or ''} ({lead.get('company') or '?'})"
        rows.append(f'<li><a href="{html.escape(wa)}">{html.escape(label)}</a></li>')
    page = ("<!doctype html><html><head><meta charset=\"utf-8\"><title>WhatsApp queue</title></head>"
            f"<body><h1>WhatsApp queue ({len(rows)})</h1><ul>\n" + "\n".join(rows) + "\n</ul></body></html>\n")
    Path(path).write_text(page, encoding="utf-8")


# ═══════════════════════════════════════════════
# AUTO-SEND (plan → execute)
# ═══════════════════════════════════════════════

def _load_approved() -> dict:
    try:
        return json.loads(APPROVED_PATH.read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return {}


def _log_action(a):
    urn = lead_id(a.lead)
    if a.kind == "skip":
        log.info(f"  [plan] skip ({a.skip_reason}) {urn}" + (f" | {a.route_reason}" if a.route_reason else ""))
        return
    if a.kind == "manual":
        lead = a.lead or {}
        log.info(f"  [plan] manual {urn} | {lead.get('role_title')!r} ({lead.get('company')}) fit {lead.get('fit_score')}")
        return
    t = a.tailor
    log.info(f"  [plan] {a.kind} {urn} -> {a.to or a.lead.get('poster_phone')}")
    log.info(f"         route: {a.route_reason}")
    log.info(f"         tailor: {t.action} added={t.added} not_added={t.not_added} attach={a.attach}")
    for r in a.rewrites:
        log.info(f"         rewrote ({r['project']}): {r['before']!r} -> {r['after']!r}")


def auto_send(leads: list[dict], history: dict, dry_run: bool = False, now=None,
              plan_history: dict | None = None, allow_publish: bool | None = None) -> dict:
    """Plan every lead, then send / queue / re-engage; follow-ups, reply classes, auto-replies, summary.
    `allow_publish` gates git pushes of new variants (default: not dry_run); False under --no-git-sync
    or after a failed pull."""
    if allow_publish is None:
        allow_publish = not dry_run
    now = now or datetime.now(timezone.utc)
    today = now.astimezone().date()
    in_window = in_send_window(now, SETTINGS.send_window_ist)
    save = (lambda: None) if dry_run else (lambda: save_history(history))

    gmail = None
    try:
        gmail = get_gmail_service(interactive=not dry_run, persist=not dry_run)
    except Exception as e:
        if not dry_run:
            raise
        log.warning(f"  Gmail unavailable in dry run ({type(e).__name__}).")

    # 0. Flush the queue first when inside the window
    flushed = []
    if gmail is not None and in_window and not dry_run:
        flushed = flush_queue(gmail, history, now, save)
    queued_ids = _queued_ids(queue_load(CONFIG["QUEUE_FILE"]))
    if queued_ids:
        before = len(leads)
        leads = [l for l in leads if lead_id(l) not in queued_ids]
        if len(leads) < before:
            log.info(f"  {before - len(leads)} leads already waiting in the send queue.")

    # 1. Plan
    real_gen = Path(SETTINGS.generated_dir)
    gen_dir = DRYRUN_DIR if dry_run else real_gen
    actions = plan_actions(
        leads, plan_history if plan_history is not None else history, relative_index(),
        _load_approved(), load_evidence(), load_variants(real_gen), created_today_count(real_gen, today),
        now, SETTINGS, publish=publish_variant if (allow_publish and not dry_run) else (lambda p: False),
        excluded_domains=CONFIG["EXCLUDED_DOMAINS"], generated_dir=gen_dir,
        call_llm=rewrite_llm())
    for a in actions:
        _log_action(a)
    ads = [action_dict(a) for a in actions]
    counts = Counter(ad["kind"] for ad in ads)
    log.info(f"  Plan: {dict(counts)}")

    # 2. Execute
    sent, reengaged, queued = [], [], []
    to_queue = []
    for ad in ads:
        if ad["kind"] not in ("send", "reengage"):
            continue
        bucket = sent if ad["kind"] == "send" else reengaged
        if dry_run:
            log.info(f"    [DRY RUN] Would {ad['kind']} -> {ad['to']} | {ad.get('subject') or 'Re: (thread)'}")
            bucket.append(ad)
            continue
        if not in_window:
            to_queue.append(ad)
            continue
        if gmail is None:
            log.error("  No Gmail client; cannot send.")
            break
        try:
            execute_action(gmail, ad, history, save)
            log.info(f"  Sent {ad['kind']} -> {ad['to']} | resume {ad.get('attach')}")
            bucket.append(ad)
            time.sleep(1)
        except Exception as e:
            log.error(f"  FAILED {ad['kind']} {ad.get('to')}: {e}")
    if to_queue:
        n = enqueue(to_queue, now)
        queued = to_queue
        log.info(f"  Outside the send window: queued {n} sends in {CONFIG['QUEUE_FILE']}.")
    sent_all = flushed + sent + reengaged

    # 3. Follow-ups, reply classes, auto-replies (need Gmail)
    followed_up, autoreplies = [], []
    if gmail is None:
        log.warning("  Gmail not available (dry run without a token that has all scopes): "
                    "skipping follow-ups, reply classification and auto-replies.")
    else:
        if dry_run:
            due = [e for e in history.get("contacted_details", []) if e.get("v2") and not e.get("followed_up")]
            log.info(f"  [DRY RUN] {len(due)} v2 entries not yet followed up; no follow-ups sent.")
        elif in_window:
            try:
                followed_up = process_followups(gmail, history, now, save)
            except Exception as e:
                log.error(f"  Failed follow-ups: {e}")
        try:
            update_reply_classes(gmail, history, now)
            save()
        except Exception as e:
            log.error(f"  Failed reply classification: {e}")
        if dry_run or in_window:
            try:
                autoreplies = run_autoreplies(history, gmail, now, resume_url_for=_latest_url,
                                              dry_run=dry_run, on_change=save)
            except Exception as e:
                log.error(f"  Failed auto-replies: {e}")

    # 4. Summary + WhatsApp queue
    phone = [ad for ad in ads if ad.get("whatsapp")]
    # top MANUAL_MAX by fit are shown (and recorded); the rest may come back in a later run
    manual = sorted((ad for ad in ads if ad["kind"] == "manual"),
                    key=lambda ad: -((ad.get("lead") or {}).get("fit_score") or 0))[:MANUAL_MAX]
    skipped = [ad for ad in ads if ad["kind"] == "skip"]
    body = build_summary(flushed + sent, reengaged, queued, phone, followed_up, autoreplies, skipped,
                         history, now, dry_run=dry_run, manual=manual)
    if phone:
        if dry_run:
            DRYRUN_OUT.mkdir(parents=True, exist_ok=True)
            write_whatsapp_queue(phone, DRYRUN_OUT / Path(CONFIG["WHATSAPP_QUEUE_FILE"]).name)
        else:
            write_whatsapp_queue(phone, CONFIG["WHATSAPP_QUEUE_FILE"])
    if dry_run:
        log.info("  [DRY RUN] Summary email (not sent):\n" + body)
    elif sent_all or queued or phone or followed_up or autoreplies or manual:
        try:
            send_run_summary_email(gmail, body)
            # phone-only leads were delivered in the summary: don't list them again next run
            for ad in phone:
                urn = (ad.get("lead") or {}).get("post_urn")
                if ad["kind"] == "phone_only" and urn and urn not in history["contacted_urns"]:
                    history["contacted_urns"].append(urn)
            # manual leads: listed once (not contacted, so not in contacted_urns)
            listed = history.setdefault("manual_listed", [])
            have = manual_ids(history)
            for ad in manual:
                mid = lead_id(ad.get("lead") or {})
                if mid and mid not in have:
                    listed.append({"id": mid, "ts": now.isoformat()})
                    have.add(mid)
        except Exception as e:
            log.error(f"  Failed summary email: {e}")
    else:
        log.info("No new activity to summarize. Skipping notification email.")
    save()
    log.info(f"\n  Summary: {len(sent_all)} {'would send (dry run)' if dry_run else 'sent'}, {len(queued)} queued, {len(followed_up)} follow-ups, "
             f"{len(autoreplies)} auto-reply records, {len(manual)} listed for manual apply/DM.")
    return {"actions": ads, "sent": sent_all, "queued": queued, "followed_up": followed_up,
            "autoreplies": autoreplies, "manual": manual}


# ═══════════════════════════════════════════════
# RUN START: LIVE EXPERIENCE FIGURES
# ═══════════════════════════════════════════════

def refresh_resumes(dry_run: bool, today, publish: bool = True) -> list[str]:
    """Refresh experience figures in every root-level docx (Latest, Conversational, ...) and the
    generated variants. Dry run refreshes copies under v2/.cache/dryrun_variants/ only. `publish=False`
    (--no-git-sync / failed pull) keeps the refresh local and never pushes."""
    files = []
    for p in root_docx_paths():
        try:
            files.append(p.relative_to(RESUME_ROOT))
        except ValueError:
            files.append(p)
    gen = Path(SETTINGS.generated_dir)
    if gen.is_dir():
        files += sorted(gen.glob("*.docx"))
    files = [f for f in files if f.exists()]
    changed = []
    for f in files:
        target = f
        if dry_run:
            DRYRUN_DIR.mkdir(parents=True, exist_ok=True)
            target = DRYRUN_DIR / f"refresh_{f.name}"
            shutil.copy2(f, target)
        try:
            if refresh_docx(target, today):
                changed.append(str(f))
        except Exception as e:
            log.warning(f"  Could not refresh {f}: {e}")
    if changed:
        log.info(f"  Experience figures {'would change' if dry_run else 'refreshed'} in: {changed}")
    else:
        log.info("  Experience figures already current.")
    if changed and not dry_run and not publish:
        log.info("  Git sync off: refreshed resumes kept local (not pushed).")
    if not dry_run and publish:
        for f in changed:
            if not publish_variant(Path(f)):
                log.warning(f"  Could not push refreshed {f} (branch differs from the link branch or "
                            "push failed); kept the local refresh.")
    return changed


# ═══════════════════════════════════════════════
# SOURCES
# ═══════════════════════════════════════════════

def fetch_linkedin(ctx: dict) -> list[dict]:
    session = create_linkedin_session(use_cffi=ctx.get("use_cffi", False))
    ctx["linkedin_session"] = session  # reused by the x-ray source
    # Decoy disabled — extra API calls trigger session invalidation
    now = datetime.now(timezone.utc)
    prior = set(load_seen(SEEN_PATH, now))
    catchup = is_catchup_run(now)
    results = fetch_all_search_results(session, ctx["history"], prior_ids=prior, catchup=catchup)
    if not ctx.get("dry_run"):
        save_phrase_stats(LAST_SEARCH_STATS, datetime.now(timezone.utc), catchup=catchup)
    return fetch_all_post_contents(session, results)


def remember_seen(posts: list[dict], now: datetime) -> None:
    """Record fetched LinkedIn posts so later runs skip them (real runs only)."""
    urns = [p.get("post_urn") for p in posts if p.get("source", "linkedin") == "linkedin"]
    if urns:
        try:
            remember(urns, now, SEEN_PATH)
        except OSError as e:
            log.warning(f"  Could not update {SEEN_PATH}: {e}")


def fetch_hn(ctx: dict) -> list[dict]:
    from v2.sources.hn import fetch_hn_leads
    seen = set(ctx["history"].get("contacted_urns", []))
    # a dry run / test must not advance the 20 h run gate
    return fetch_hn_leads(seen, update_gate=not ctx.get("dry_run"))


def fetch_xray(ctx: dict) -> list[dict]:
    from v2.sources import xray
    seen = set(ctx["history"].get("contacted_urns", []))
    session = ctx.get("linkedin_session") or create_linkedin_session(use_cffi=ctx.get("use_cffi", False))
    ctx["linkedin_session"] = session
    return xray.fetch_xray_leads(seen, session)


# name -> fetch(ctx) -> list of Lead dicts.
SOURCES = {"linkedin": fetch_linkedin, "hn": fetch_hn, "xray": fetch_xray}


def default_sources() -> list[str]:
    names = ["linkedin"]
    if SETTINGS.enable_hn:
        names.append("hn")
    if SETTINGS.enable_xray:
        names.append("xray")
    return names


def parse_sources(arg: str | None) -> list[str]:
    names = [s.strip().lower() for s in arg.split(",") if s.strip()] if arg else default_sources()
    out = []
    for n in names:
        if n not in KNOWN_SOURCES:
            log.warning(f"  Unknown source '{n}' ignored (supported: {', '.join(KNOWN_SOURCES)}).")
        elif n not in SOURCES:
            log.info(f"  Source '{n}' is not implemented yet; skipping.")
        elif n not in out:
            out.append(n)
    return out


def load_replay(path) -> list[dict]:
    data = json.loads(Path(path).read_text(encoding="utf-8"))
    items = data.get("stage2_passed_posts") or data.get("extracted") or []
    leads = []
    for it in items:
        content = it.get("content") or it.get("full_content")
        urn = it.get("urn") or it.get("post_urn")
        if content and urn:
            leads.append({"post_urn": urn, "entity_urn": urn,
                          "post_url": it.get("url") or it.get("post_url"),
                          "full_content": content, "source": it.get("source") or "linkedin"})
    return leads


# ═══════════════════════════════════════════════
# GIT AUTO-SYNC
# ═══════════════════════════════════════════════

def _git_branch(run=subprocess.run) -> str | None:
    try:
        r = run(["git", "rev-parse", "--abbrev-ref", "HEAD"], capture_output=True, text=True, timeout=15)
    except (FileNotFoundError, subprocess.SubprocessError, OSError):
        return None
    return (r.stdout or "").strip() if r.returncode == 0 else None


def git_sync_pull(run=subprocess.run) -> bool:
    """Fast-forward history from origin/main. Only on branch main; never rebases or stashes.
    Returns False (and the run skips its git push) when skipped or when the pull fails."""
    branch = _git_branch(run)
    if branch != "main":
        log.warning(f"  Git sync skipped: current branch is {branch!r}, not 'main'.")
        return False
    try:
        result = run(["git", "pull", "--ff-only", "origin", "main"], capture_output=True, text=True, timeout=60)
    except (FileNotFoundError, subprocess.SubprocessError, OSError) as e:
        log.warning(f"  Git pull error: {e}. Skipping git sync for this run.")
        return False
    if result.returncode != 0:
        log.warning(f"  Git pull --ff-only failed: {(result.stderr or '').strip()}. "
                    "Skipping git sync for this run.")
        return False
    log.info(f"  Git pull: {(result.stdout or '').strip()}")
    return True


def send_queue_only(no_git_sync: bool = False, now=None) -> list[dict]:
    """--send-queue: pull history, send the queued emails (dedupe + throttle re-checked), save, push."""
    now = now or datetime.now(timezone.utc)
    if not no_git_sync and not git_sync_pull():
        no_git_sync = True  # never push from a tree we could not fast-forward
    pending = queue_load(CONFIG["QUEUE_FILE"])
    if not pending:
        log.info("Send queue is empty; nothing to send.")
        return []
    gmail = get_gmail_service()
    if gmail is None:
        log.error("No Gmail client; queue left untouched.")
        return []
    history = load_history()
    sent = flush_queue(gmail, history, now, lambda: save_history(history))
    save_history(history)
    log.info(f"Sent {len(sent)} of {len(pending)} queued emails.")
    if sent and not no_git_sync:
        git_sync_push()
    return sent


def git_sync_push(run=subprocess.run):
    """Commit and push history/results to origin main. Only on branch main."""
    branch = _git_branch(run)
    if branch != "main":
        log.warning(f"  Git push skipped: current branch is {branch!r}, not 'main'.")
        return
    try:
        for f in (CONFIG["HISTORY_FILE"], CONFIG["PHONE_LEADS_FILE"], CONFIG["RESULTS_DIR"],
                  str(Path(SETTINGS.generated_dir) / "index.json")):
            if Path(f).exists():
                run(["git", "add", f], capture_output=True, timeout=10)
        ts = datetime.now().strftime("%Y%m%d_%H%M")
        result = run(["git", "commit", "-m", f"search run {ts}"], capture_output=True, text=True, timeout=15)
        if result.returncode != 0:
            out = f"{result.stdout or ''}{result.stderr or ''}"
            if "nothing to commit" in out or "nothing added to commit" in out:
                log.info("  Git push: nothing new to commit.")
            else:
                log.warning(f"  Git commit failed; not pushing: {out.strip()}")
            return
        result = run(["git", "push", "origin", "HEAD:main"], capture_output=True, text=True, timeout=60)
        if result.returncode == 0:
            log.info(f"  Git push: {(result.stdout or '').strip()}")
        else:
            log.warning(f"  Git push failed: {(result.stderr or '').strip()}")
    except (FileNotFoundError, subprocess.SubprocessError, OSError) as e:
        log.warning(f"  Git push error: {e}")


# ═══════════════════════════════════════════════
# SAVE RESULTS
# ═══════════════════════════════════════════════

def _post_view(items):
    return [{"urn": i.get("post_urn"), "url": i.get("post_url"), "source": i.get("source"),
             **({"origin": i["origin"]} if i.get("origin") else {}),
             "content": i.get("full_content")} for i in items]


def save_run(search_results, stage1_passed, relevant, extracted, outcome=None, sources=None, mode="full",
             dry_run=False):
    # dry / test runs never write results/ (it is committed and pushed by real runs)
    out_dir = DRYRUN_OUT if dry_run else Path(CONFIG["RESULTS_DIR"])
    out_dir.mkdir(parents=True, exist_ok=True)
    outcome = outcome or {}
    actions = outcome.get("actions") or []
    ts = datetime.now().strftime("%Y%m%d_%H%M%S")
    data = {
        "timestamp": datetime.now().isoformat(),
        "mode": f"search_v2:{mode}",
        "sources": sources,
        "search_phrases": CONFIG["SEARCH_PHRASES"],
        "stats": {
            "raw_search_results": len(search_results),
            "stage1_passed": len(stage1_passed),
            "stage2_passed": len(relevant),
            "contacts_extracted": len(extracted),
            "actions": dict(Counter(a["kind"] for a in actions)),
            "skip_reasons": dict(Counter(a["skip_reason"] for a in actions if a["kind"] == "skip")),
            "emailed": len(outcome.get("sent") or []),
            "queued": len(outcome.get("queued") or []),
            "followed_up": len(outcome.get("followed_up") or []),
            "manual_listed": len(outcome.get("manual") or []),  # shown (capped) entries only
        },
        "all_scraped_posts": _post_view(search_results),
        "stage1_passed_posts": _post_view(stage1_passed),
        "stage2_passed_posts": _post_view(relevant),
        "extracted": [{k: v for k, v in item.items() if k != "raw_data"} for item in extracted],
        "actions": actions,
        "autoreplies": outcome.get("autoreplies") or [],
    }
    path = out_dir / f"search_v2_run_{ts}.json"
    with open(path, "w", encoding="utf-8") as f:
        json.dump(data, f, indent=2, default=str)
    log.info(f"Results saved: {path}")
    return path


# ═══════════════════════════════════════════════
# MAIN
# ═══════════════════════════════════════════════

def main():
    parser = argparse.ArgumentParser(description="LinkedIn Keyword Search Outreach Agent v2")
    parser.add_argument("--dry-run", action="store_true", help="Plan everything, send nothing, write no history")
    parser.add_argument("--no-git-sync", action="store_true", help="Skip auto git pull/push")
    parser.add_argument("--send-queue", action="store_true",
                        help="Only send the emails waiting in the send queue (no search), then sync history")
    parser.add_argument("--test", action="store_true", help="Test mode: --dry-run + --no-git-sync")
    parser.add_argument("--use-cffi", action="store_true", help="Use curl_cffi for Chrome TLS fingerprint")
    parser.add_argument("--backtest-routing", type=int, metavar="N",
                        help="Replay the last N extracted leads through the router and exit")
    parser.add_argument("--sources", help="Comma list of sources (linkedin,hn,xray); default from settings")
    parser.add_argument("--replay-results", metavar="PATH",
                        help="Feed leads from a saved results/*.json through classify→plan (forces --test)")
    args = parser.parse_args()

    for stream in (sys.stdout, sys.stderr):  # emoji / em-dashes in logs on a cp1252 console
        try:
            stream.reconfigure(encoding="utf-8", errors="replace")
        except Exception:
            pass
    os.chdir(Path(__file__).resolve().parent)

    if args.backtest_routing is not None:
        from v2.backtest import main as backtest_main
        backtest_main(args.backtest_routing)
        return

    if args.send_queue:
        send_queue_only(no_git_sync=args.no_git_sync)
        return

    # --test is shorthand for --dry-run + --no-git-sync; replays never send;
    # a dry run never touches git either
    if args.test or args.replay_results:
        args.dry_run = True
    if args.dry_run:
        args.no_git_sync = True
    if args.dry_run:
        _NOTIFY["enabled"] = False

    sources = parse_sources(args.sources)
    extract_keys = [v for k, v in CONFIG.items() if k.startswith("GEMINI_API_KEY_") and v and not v.startswith("YOUR_")]
    mode = "replay" if args.replay_results else ("test" if args.test else ("dry-run" if args.dry_run else "full"))
    print(f"\n{'='*70}")
    print(f"  LinkedIn Keyword Search Outreach Agent v2")
    print(f"  Sources:      {args.replay_results or sources}")
    print(f"  Phrases:      {CONFIG['SEARCH_PHRASES']}")
    print(f"  Mode:         {mode}")
    print(f"  Bulk model:   {SETTINGS.bulk_model}")
    print(f"  Gemini Keys:  {len(extract_keys)} loaded")
    print(f"{'='*70}")

    if "linkedin" in sources and not args.replay_results:
        missing = [k for k in ("LINKEDIN_LI_AT", "LINKEDIN_JSESSIONID") if CONFIG[k].startswith("YOUR_")]
        if missing:
            log.error(f"Set these env vars: {', '.join(missing)}")
            sys.exit(1)

    # ── 0. Git sync (pull latest history) ──
    if not args.no_git_sync:
        log.info("\n[STEP 0] Syncing history from GitHub...")
        if not git_sync_pull():
            args.no_git_sync = True  # never push from a tree we could not fast-forward

    # ── 0b. Live experience figures ──
    log.info("\n[STEP 0b] Refreshing experience figures in resumes...")
    refresh_resumes(args.dry_run, datetime.now().astimezone().date(), publish=not args.no_git_sync)

    history = load_history()

    def maintenance():
        """Quiet run: still flush the queue, follow up, classify replies and auto-reply."""
        log.info("\n[STEP 4] No new leads; running queue flush / follow-ups / auto-replies...")
        return auto_send([], history, dry_run=args.dry_run, allow_publish=not args.no_git_sync)

    def finish(search_results, stage1=(), relevant=(), extracted=(), outcome=None):
        save_run(search_results, list(stage1), list(relevant), list(extracted), outcome, sources, mode,
                 dry_run=args.dry_run)
        if not args.no_git_sync:
            log.info("\nPushing updated history to GitHub...")
            git_sync_push()

    # ── 1. Sources ──
    if args.replay_results:
        log.info(f"\n[STEP 1] Replaying leads from {args.replay_results}...")
        search_results = load_replay(args.replay_results)
        fresh = search_results
    else:
        log.info(f"\n[STEP 1] Fetching posts from: {', '.join(sources)}...")
        search_results = []
        ctx = {"history": history, "use_cffi": args.use_cffi, "dry_run": args.dry_run}
        for name in sources:
            try:
                got = SOURCES[name](ctx)
                log.info(f"  {name}: {len(got)} posts")
                search_results.extend(got)
            except Exception as e:
                log.error(f"  Source {name} failed: {e}")
        fresh = dedupe_against_history(search_results, history)
    log.info(f"  {len(search_results)} posts fetched, {len(fresh)} new.")

    # ── 2. Stage I: keyword rules (contact no longer required) ──
    stage1_passed = []
    if fresh:
        log.info(f"\n[STEP 2] Stage I — keyword filter ({len(fresh)} posts)...")
        stage1_passed = stage_i_filter(fresh)

    # posts whose classify batch failed in an earlier run (max 48 h) are retried first
    now_run = datetime.now(timezone.utc)
    pending = [] if args.replay_results else dedupe_against_history(load_pending(PENDING_PATH, now_run), history)
    stage1_ids = {lead_id(i) for i in stage1_passed}
    pending = [i for i in pending if lead_id(i) not in stage1_ids]
    pending, pending_rest = pending[:PENDING_MAX_RETRY], pending[PENDING_MAX_RETRY:]
    if pending:
        log.info(f"  Retrying {len(pending)} posts from failed classify batches.")
    to_classify = pending + stage1_passed
    real = not args.replay_results and not args.dry_run
    if not to_classify:
        if real:
            remember_seen(search_results, now_run)
        log.info("No new posts found." if not fresh else "No posts passed Stage I filter.")
        finish(search_results, stage1_passed, outcome=maintenance())
        return

    # ── 3. Stage II: merged Gemini classify + contact validation ──
    log.info(f"\n[STEP 3] Stage II — merged classify ({len(to_classify)} posts)...")
    failed: list = []
    relevant, extracted = classify_leads(to_classify, failed=failed)
    if real:
        save_pending(PENDING_PATH, failed + pending_rest, now_run, ts_by_id=pending_ts(PENDING_PATH))
        remember_seen(search_results, now_run)  # failed batches stay retryable via the pending store
        if failed:
            log.warning(f"  {len(failed)} posts kept in {PENDING_PATH} for the next run.")
    elif failed:
        log.info(f"  [DRY RUN] {len(failed)} posts would be kept for retry (store not written).")
    manual = [l for l in relevant if not l.get("poster_email") and not l.get("poster_phone")]
    if not extracted and not manual:
        log.info("No relevant posts.")
        finish(search_results, stage1_passed, relevant, outcome=maintenance())
        return

    # ── 4. Plan + send / queue, follow-ups, reply classes, auto-replies, summary ──
    log.info(f"\n[STEP 4] Planning and sending ({len(extracted)} leads with contact, "
             f"{len(manual)} for manual apply/DM)...")
    plan_history = {**history, "contacted_urns": [], "manual_listed": []} if args.replay_results else None
    outcome = auto_send(extracted + manual, history, dry_run=args.dry_run, plan_history=plan_history,
                        allow_publish=not args.no_git_sync)

    # ── 5. Save results + git sync ──
    finish(search_results, stage1_passed, relevant, extracted, outcome)

    counts = Counter(a["kind"] for a in outcome["actions"])
    print(f"\n{'='*70}")
    print(f"  SEARCH RUN COMPLETE ({mode})")
    print(f"  Raw results:    {len(search_results)}")
    print(f"  New posts:      {len(fresh)}")
    print(f"  Stage I pass:   {len(stage1_passed)}")
    print(f"  Stage II pass:  {len(relevant)}")
    print(f"  With contact:   {len(extracted)}")
    print(f"  Manual list:    {counts.get('manual', 0)}")
    print(f"  Plan:           {dict(counts)}")
    print(f"  {'Would send:' if args.dry_run else 'Sent:      '}     {len(outcome['sent'])}  Queued: {len(outcome['queued'])}")
    print(f"{'='*70}\n")


if __name__ == "__main__":
    main()
