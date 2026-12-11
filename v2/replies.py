"""Reply classification (no LLM) and 7-day outreach metrics."""
import base64
import re
from datetime import datetime, timedelta

BOUNCE_RE = re.compile(r"mailer-daemon|postmaster", re.I)
AUTO_RE = re.compile(r"out of office|automatic reply|auto-reply|on leave", re.I)
# "no longer" is anchored to hiring phrases so "no longer than 2 weeks" is not negative.
NEG_RE = re.compile(
    r"not a fit|position (?:is )?(?:closed|filled)"
    r"|no longer (?:considering|available|open|hiring|required|needed)"
    r"|not moving forward|regret to inform|we regret that"
    r"|not (?:currently )?hiring|(?<!\w)no (?:open )?(?:openings?|vacanc(?:y|ies))\b(?! preference)"
    r"|not interested(?: in (?:your|this|the) (?:profile|application|candidature|role|position|opportunity))?"
    r"(?: (?:now|right now|anymore|at this time))?(?=\s*(?:[.!,]|$))(?!, but)"
    r"|decided to (?:go|move|proceed) (?:forward )?with (?:other|another)"
    r"|unfortunately[^.\n]{0,60}?(?:position|role|opening|requirement|profile|candidat|filled|closed"
    r"|not (?:be )?(?:moving|proceed|shortlist|select)|(?:cannot|can't|unable to) proceed)"
    r"|remove me from (?:your|this|the) (?:list|mailing)|remove me\b(?! from)|unsubscribe me|please unsubscribe"
    r"|(?:decided|decision) not to (?:proceed|move forward|go ahead)"
    r"|stop (?:emailing|contacting|messaging)|do not contact|don't contact",
    re.I)
AUTO_SCAN_CHARS = 300
# "can't proceed" is a rejection unless it is conditional/logistical, e.g.
# "can't proceed without your CV", "if you can't proceed with the call today",
# "send CV, otherwise we cannot proceed".
CANT_PROCEED_RE = re.compile(
    r"(?:won't|will not|unable to|not be able to|cannot|can't)(?: be able to)? "
    r"(?:proceed|move forward|go ahead|take (?:this|your|the) (?:profile|application|candidature) forward)",
    re.I)
COND_BEFORE_RE = re.compile(r"\b(?:if|unless|otherwise)\b", re.I)
COND_AFTER_RE = re.compile(r"\b(?:without|unless|until|with the call|today|tomorrow)\b", re.I)
COND_WINDOW = 40


def _is_rejection(body: str) -> bool:
    if NEG_RE.search(body):
        return True
    for m in CANT_PROCEED_RE.finditer(body):
        before = body[max(0, m.start() - COND_WINDOW):m.start()]
        after = body[m.end():m.end() + COND_WINDOW]
        if not (COND_BEFORE_RE.search(before) or COND_AFTER_RE.search(after)):
            return True
    return False


# Cut points for quoted history (earliest match wins).
QUOTE_CUT_RE = re.compile(
    r"^On\b[^\n]*(?:\n[^\n]*){0,2}?wrote:[ \t]*$"
    r"|^-{2,}\s*Original Message\s*-{2,}"
    r"|^From:[^\n]*\n(?:[^\n]*\n){0,3}?(?:Sent|Date):",
    re.I | re.M)


def _headers(msg: dict) -> dict:
    hs = (msg.get("payload") or {}).get("headers") or []
    return {h.get("name", "").lower(): h.get("value", "") for h in hs}


def _decode(data: str) -> str:
    try:
        return base64.urlsafe_b64decode(data + "=" * (-len(data) % 4)).decode(
            "utf-8", errors="replace")
    except Exception:
        return ""


def _find_plain(part: dict) -> str:
    if part.get("mimeType", "text/plain") == "text/plain":
        data = (part.get("body") or {}).get("data")
        if data and (part.get("mimeType") or part.get("parts") is None):
            txt = _decode(data)
            if txt.strip():
                return txt
    for sub in part.get("parts") or []:
        txt = _find_plain(sub)
        if txt:
            return txt
    return ""


def _strip_quoted(text: str) -> str:
    text = text.replace("\r\n", "\n")
    m = QUOTE_CUT_RE.search(text)
    if m:
        text = text[:m.start()]
    out = []
    for line in text.splitlines():
        if line.lstrip().startswith(">"):
            continue
        out.append(line)
    return "\n".join(out).strip()


def message_text(msg: dict) -> str:
    """Decoded text/plain body without quoted history; falls back to snippet."""
    payload = msg.get("payload") or {}
    txt = _strip_quoted(_find_plain(payload)) if payload else ""
    return txt or msg.get("snippet", "") or ""


def classify_message(from_header: str, headers: dict, body: str) -> str:
    if BOUNCE_RE.search(from_header or ""):
        return "bounce"
    hl = {k.lower(): v for k, v in (headers or {}).items()}
    auto = (hl.get("auto-submitted") or "").strip().lower()
    if (auto and auto != "no") or AUTO_RE.search((body or "")[:AUTO_SCAN_CHARS]):
        return "auto_reply"
    if _is_rejection(body or ""):
        return "negative"
    return "positive"


def classify_thread(thread: dict, sender_email: str):
    """negative if any non-self message is negative, else positive if any is,
    else the latest non-self class (bounce/auto_reply); None if no reply."""
    me = (sender_email or "").strip().lower()
    classes = []
    for msg in (thread or {}).get("messages") or []:
        hs = _headers(msg)
        frm = hs.get("from", "")
        if me and me in frm.lower():
            continue
        body = message_text(msg) or msg.get("snippet", "")
        classes.append(classify_message(frm, hs, body))
    # Safety: any rejection/opt-out in the thread wins over a positive.
    if "negative" in classes:
        return "negative"
    if "positive" in classes:
        return "positive"
    return classes[-1] if classes else None


def _parse_ts(s, now):
    try:
        ts = datetime.fromisoformat(s)
    except (TypeError, ValueError):
        return None
    if ts.tzinfo is None:
        ts = ts.replace(tzinfo=now.tzinfo)
    return ts


def _bump(d, key, positive):
    b = d.setdefault(key, {"sent": 0, "positive": 0})
    b["sent"] += 1
    b["positive"] += 1 if positive else 0


def metrics(history: dict, now: datetime, days: int = 7) -> dict:
    m = {"days": days, "sent": 0, "replied": 0, "positive": 0, "bounced": 0, "auto": 0,
         "by_source": {}, "by_resume": {},
         "by_tailored": {"tailored": {"sent": 0, "positive": 0},
                         "untailored": {"sent": 0, "positive": 0}}}
    cutoff = now - timedelta(days=days)
    m["manual_listed"] = sum(
        1 for x in (history or {}).get("manual_listed", []) or []
        if isinstance(x, dict) and (lambda t: t is not None and cutoff <= t <= now)(_parse_ts(x.get("ts"), now)))
    for e in (history or {}).get("contacted_details", []) or []:
        if not e.get("v2"):
            continue
        ts = _parse_ts(e.get("timestamp"), now)
        if ts is None or ts < cutoff or ts > now:
            continue
        rc = e.get("reply_class")
        pos = rc == "positive"
        m["sent"] += 1
        m["replied"] += rc in ("positive", "negative")
        m["positive"] += pos
        m["bounced"] += rc == "bounce"
        m["auto"] += rc == "auto_reply"
        _bump(m["by_source"], e.get("origin") or e.get("source") or "unknown", pos)
        _bump(m["by_resume"], e.get("resume_file") or "unknown", pos)
        t = "tailored" if e.get("tailor_action") in ("create", "reuse") else "untailored"
        m["by_tailored"][t]["sent"] += 1
        m["by_tailored"][t]["positive"] += pos
    return m


def metrics_text(m: dict) -> str:
    lines = [f"Outreach metrics (last {m.get('days', 7)} days)",
             f"Sent: {m['sent']}  Replied: {m['replied']}  Positive: {m['positive']}  "
             f"Bounced: {m['bounced']}  Auto-replies: {m['auto']}",
             f"Listed for manual apply/DM: {m.get('manual_listed', 0)}"]

    def block(title, d):
        lines.append(f"{title}:")
        for k, v in sorted(d.items()):
            lines.append(f"  {k}: sent {v['sent']}, positive {v['positive']}")
    block("By source", m["by_source"])
    block("By resume", m["by_resume"])
    block("By tailored", m["by_tailored"])
    return "\n".join(lines)
