"""Auto-reply to recruiter detail requests (no LLM).

A recruiter reply that asks for routine details (CTC, notice period, DOB, years
per skill...) is answered in-thread from a private knowledge base. Anything that
needs the user (sensitive IDs, unrecognised asks, missing KB values, or a rate
the recruiter proposed) becomes a Gmail draft with [FILL IN: ...] markers.

Personal values are never logged; only the recruiter's labels are.
"""
from __future__ import annotations

import base64
import json
import logging
import re
from dataclasses import dataclass, field
from datetime import date, datetime, timedelta, timezone
from email.mime.text import MIMEText
from email.utils import parseaddr
from pathlib import Path
from typing import Callable, Literal

from v2.config import SETTINGS
from v2.experience import fmt_total, total_months
from v2.replies import (_find_plain, _headers, _parse_ts, _strip_quoted, classify_message,
                        classify_thread, message_text)
from v2.skills import canonicalize, find_skill_spans, find_skills

log = logging.getLogger(__name__)

ROOT = Path(__file__).resolve().parent.parent
ALIASES_PATH = Path(__file__).parent / "data" / "field_aliases.json"
DEFAULT_KB = ROOT / "v2" / "private" / "personal_kb.json"
SELF_EMAIL = "adarshbansal1995@gmail.com"
SELF_NAME = "Adarsh Bansal"
SIGNATURE = "Best regards,\nAdarsh Bansal\n+91-8077593119"
COMPOSE_SCOPE = "https://www.googleapis.com/auth/gmail.compose"
AUTO_KEYS = ("total_experience", "relevant_experience")
MAX_ASK_LINE = 80


@dataclass
class Ask:
    label: str
    kind: Literal["kb", "skill_years", "sensitive", "unknown"]
    key: str | None
    free: bool = field(default=False, compare=False, repr=False)  # came from a prose sentence


@dataclass
class ReplyPlan:
    action: Literal["send", "draft", "skip"]
    body: str
    filled: list[str] = field(default_factory=list)
    missing: list[str] = field(default_factory=list)
    rate_snippet: str | None = None


# ---------------------------------------------------------------- KB

def load_kb(path: Path = DEFAULT_KB, today: date | None = None) -> dict:
    """Load the private KB; "auto" experience values become live figures."""
    path = Path(path)
    try:
        data = json.loads(path.read_text(encoding="utf-8"))
    except FileNotFoundError:
        log.warning("autoreply: personal KB not found at %s; all values will be FILL IN", path)
        return {}
    except (OSError, ValueError) as ex:
        log.warning("autoreply: personal KB unreadable (%s); ignoring it", type(ex).__name__)
        return {}
    if not isinstance(data, dict):
        log.warning("autoreply: personal KB is not a JSON object; ignoring it")
        return {}
    kb = {k: (v if isinstance(v, str) else str(v)) for k, v in data.items()
          if not str(k).startswith("_") and v is not None}
    today = today or date.today()
    live = fmt_total(total_months(today, SETTINGS.exp_anchor, SETTINGS.exp_anchor_months))
    for k in AUTO_KEYS:
        if kb.get(k, "").strip().lower() == "auto":
            kb[k] = live
    return kb


# ---------------------------------------------------------------- ask detection

_TOK = re.compile(r"[a-z0-9]+")
_BULLET = re.compile(r"^\s*(?:\(?\d{1,2}[.)]\s*|\(?[a-zA-Z][.)]\s+|[-*•●▪◦➢►→–—>]+\s*)")
_TRAIL = re.compile(r"[\s:\-–—?]+$")
_EMPTY_VALUE = re.compile(r"[\s_\-–.\[\]()]*")
_SENTENCE = re.compile(r"(?<=[.?!])\s+")
_FIELD_LINE = re.compile(r"^[A-Za-z][^:]{0,40}:\s*\S")
_CLOSING = re.compile(
    r"^(?:thanks|thank you|thx|regards|best|warm|kind regards|cheers|sincerely|looking forward"
    r"|awaiting|sent from|--)", re.I)
# "send" is only allowed when the recruiter actually asked for something.
# Anchored to request phrasing so JD boilerplate ("we provide", "sender", "confirmed") is not a cue.
_REQUEST_CUE = re.compile(
    r"\b(?:please|pls|plz|kindly|request you to|could you|can you|would you|will you)\b"
    r".{0,40}?\b(?:share|send|provide|fill|confirm|mention|revert|tell)\b"
    r"|\b(?:following|below|these|required|above|mentioned)\s+details\b"
    r"|\bshare\s+(?:your|the)\s+(?:details|following)\b"
    r"|\blet\s+(?:me|us)\s+know\b", re.I)
MAX_BARE_ALIAS = 40
_YEARS_FIGURE = re.compile(r"\d+\s*\+?\s*(?:years?|yrs?)\b", re.I)
_REQUEST = re.compile(
    r"^(?:please|kindly|pls|plz|request you|could you|can you|would you|will you|let me know"
    r"|let us know|share|send|provide|mention|what is your|what's your|whats your|may i know|need your)\b",
    re.I)

# Years-per-skill phrasings. _SK1 is the only one honoured on plain bullets.
_SK1 = re.compile(r"\b(?:years?|yrs?)\b.{0,20}?\b(?:experience|exp)\b.{0,15}?\b(?:in|with|on)\s+(.+)", re.I)
_SK2 = re.compile(r"^(.+?)\s*\b(?:experience|exp)\b\.?\s*(?:\(?in years\)?|\(years\)|\(yrs\)|yrs)?$", re.I)
_SK3 = re.compile(r"^(?:(?:relevant|total|hands[- ]on)\s+)?(?:experience|exp)\s+(?:in|with|on)\s+(.+)$", re.I)

# Leftover words that keep the full recruiter label (unit/qualifier words).
QUALIFIERS = {
    "in", "years", "year", "yrs", "yr", "lakhs", "lakh", "lacs", "lac", "per", "annum", "lpa",
    "lpm", "days", "day", "months", "month", "if", "applicable", "mandatory", "optional",
    "number", "no", "id", "current", "the", "of", "it", "approx", "approximately", "inr", "rs",
}
# Conversational filler: harmless around a field name, but use the field span as label.
CONVERSATIONAL = {
    "could", "can", "would", "will", "you", "please", "kindly", "pls", "plz", "share", "send",
    "provide", "mention", "specify", "confirm", "tell", "let", "me", "us", "know", "what",
    "whats", "s", "is", "are", "your", "a", "an", "and", "or", "also", "to", "for", "my", "i",
    "we", "need", "want", "do", "have", "be", "with", "below", "following", "required",
    "details", "detail", "updated", "latest", "resume", "cv", "at", "earliest", "asap", "on",
    "this", "revert", "back", "hi", "hello", "dear", "thanks", "thank", "regards", "may",
    "soon", "possible", "as", "same", "here", "these", "them", "all", "fill", "form",
    "format", "info", "information", "along", "so", "that", "proceed", "further", "process",
    "sir", "maam", "mam", "kind", "attached", "mentioned", "above", "yes",
}
BENIGN = QUALIFIERS | CONVERSATIONAL
SKILL_FILLER = {"and", "or", "any", "the", "in", "of", "with", "on", "years", "yrs", "experience",
                "exp", "hands", "using", "it"}
# Section headers in a JD or signature: never an ask, even when they end with ":".
IGNORE_LINES = {
    "job description", "jd", "jd details", "job details", "responsibilities", "key responsibilities",
    "roles and responsibilities", "roles responsibilities", "requirements", "job requirements",
    "about the role", "about us", "about the company", "about company", "role", "position",
    "job title", "company", "client", "duration", "budget", "shift timings", "shift timing",
    "interview process", "interview mode", "note", "regards", "thanks", "thanks regards",
    "thanks and regards", "best regards", "warm regards", "kind regards", "hi", "hello", "dear",
    "description", "must have", "good to have", "nice to have", "mandatory skills",
    "required skills", "job location", "job type", "openings", "no of positions",
    "number of positions", "salary", "package", "work location", "contract duration",
}

_alias_cache: dict = {}


def _toks(s: str) -> list[tuple[str, int, int]]:
    return [(m.group(), m.start(), m.end()) for m in _TOK.finditer(s.lower())]


def _norm(s: str) -> str:
    return " ".join(t for t, _, _ in _toks(s))


def _aliases():
    if not _alias_cache:
        raw = json.loads(ALIASES_PATH.read_text(encoding="utf-8"))
        exact, seq = {}, []
        for key, labels in raw.items():
            kind, k = ("sensitive", None) if key == "_sensitive" else ("kb", key)
            for lab in labels:
                n = _norm(lab)
                if not n:
                    continue
                exact.setdefault(n, (kind, k))
                seq.append((tuple(n.split()), kind, k))
        # longest first; sensitive before kb at equal length
        seq.sort(key=lambda x: (-len(x[0]), x[1] != "sensitive"))
        _alias_cache["exact"], _alias_cache["seq"] = exact, seq
    return _alias_cache["exact"], _alias_cache["seq"]


def _hits(toks):
    """Non-overlapping alias occurrences: (i, j, kind, key) over token indexes [i, j)."""
    _, seq = _aliases()
    words = [t for t, _, _ in toks]
    used = [False] * len(words)
    cands = []
    for rank, (atoks, kind, key) in enumerate(seq):
        n = len(atoks)
        for i in range(len(words) - n + 1):
            if tuple(words[i:i + n]) == atoks:
                cands.append((-n, i, rank, kind, key))
    # longest first; at equal length the leftmost wins ("expected ctc | lpm", not "ctc lpm")
    out = []
    for negn, i, _, kind, key in sorted(cands):
        n = -negn
        if not any(used[i:i + n]):
            out.append((i, i + n, kind, key))
            for x in range(i, i + n):
                used[x] = True
    out.sort()
    return out, [w for w, u in zip(words, used) if not u]


def _cap(s: str) -> str:
    return s[:1].upper() + s[1:]


def _skill_asks(label: str, mode: str):
    """Ask list for a years-per-skill question, or None when it is not one."""
    patterns = (_SK1,) if mode == "bullet" else (_SK1, _SK3, _SK2)
    for rx in patterns:
        m = rx.search(label) if rx is _SK1 else rx.match(label)
        if not m:
            continue
        cap = _TRAIL.sub("", m.group(1)).strip()
        spans = find_skill_spans(cap)
        if not spans:
            continue
        rest = cap
        for a, b, _ in reversed(spans):
            rest = rest[:a] + " " + rest[b:]
        if any(t not in SKILL_FILLER for t, _, _ in _toks(rest)):
            return [] if mode == "bullet" else [Ask(label, "unknown", None)]
        canon = list(dict.fromkeys(c for _, _, c in spans))
        if len(canon) == 1 and mode != "free":
            return [Ask(label, "skill_years", canon[0])]
        return [Ask(f"Years of experience in {c}", "skill_years", c) for c in canon]
    return None


def _analyze(label: str, mode: str, question: bool = False) -> list[Ask]:
    """mode: "struct" (ask-shaped line), "bullet" (plain list item), "free" (prose sentence)."""
    norm = _norm(label)
    if not norm or norm in IGNORE_LINES:
        return []
    exact, _ = _aliases()
    if norm in exact and mode != "free":
        kind, key = exact[norm]
        return [Ask(label, kind, key)]
    if mode == "bullet" and _YEARS_FIGURE.search(label):
        return []  # "5+ years of Python" is a requirement, not a question
    sk = _skill_asks(label, mode)
    if sk is not None:
        return sk
    toks = _toks(label)
    hits, residue = _hits(toks)
    bad = [t for t in residue if t not in BENIGN]
    if hits:
        if bad:
            if mode == "bullet":
                return []
            kind = "sensitive" if any(h[2] == "sensitive" for h in hits) else "unknown"
            return [Ask(label, kind, None)]
        if len(hits) == 1 and all(t in QUALIFIERS for t in residue) and mode != "free":
            _, _, kind, key = hits[0]
            return [Ask(label, kind, key)]
        return [Ask(_cap(label[toks[i][1]:toks[j - 1][2]]), kind, key) for i, j, kind, key in hits]
    if not bad or mode == "bullet":
        return []
    if mode == "struct" or question:
        return [Ask(label, "unknown", None)]
    return []


def _split_label(raw: str):
    """(body, bulleted, label, is_question) for one stripped line; label None if not ask-shaped."""
    body = _BULLET.sub("", raw, count=1)
    bulleted = body != raw
    body = body.strip()
    label = None
    if ":" in body:
        head, val = body.split(":", 1)
        if _EMPTY_VALUE.fullmatch(val):
            label = head
    if label is None and re.search(r"[-–—?]\s*$", body):
        label = body
    return body, bulleted, label, body.rstrip().endswith("?")


def _is_value_line(nxt: str | None) -> bool:
    """True when the next non-empty line looks like the value of a header (JD block)."""
    if nxt is None:
        return False
    s = nxt.strip()
    if _CLOSING.match(s) or _REQUEST.match(s) or _FIELD_LINE.match(s) or _bare_alias(s):
        return False  # signature, request, or another field label of the same form
    return _split_label(s)[2] is None


def _bare_alias(s: str) -> bool:
    """A colon-less line that is exactly a known field label ("Notice Period")."""
    body = _TRAIL.sub("", _BULLET.sub("", s.strip(), count=1)).strip()
    if not body or len(body) > MAX_BARE_ALIAS or ":" in body:
        return False
    return _norm(body) in _aliases()[0]


def _line_asks(line: str, nxt: str | None = None, prev_field: bool = False):
    """(asks, is_field, suppressed): is_field marks a form-field line; suppressed marks an
    empty-value label dropped because a value followed it (JD header)."""
    raw = line.strip()
    if not raw:
        return [], False, False
    body, bulleted, label, is_question = _split_label(raw)
    if label is None and prev_field and _bare_alias(raw):
        label = body  # "Current CTC:\nNotice Period" - last field typed without a colon
    if label is not None:
        if not is_question and _is_value_line(nxt):
            return [], False, True  # "Skills required:" followed by bullets/value
        label = _TRAIL.sub("", label).strip()
        if len(raw) <= MAX_ASK_LINE:
            # "Thanks for applying. Please share:" -> only the last sentence is the label
            parts = _SENTENCE.split(label)
            asks = _analyze(parts[-1], "struct")
            if is_question:  # a question, not a form field: same skip rule as prose
                for a in asks:
                    a.free = True
            return _free_asks(" ".join(parts[:-1])) + asks, not is_question, False
    elif bulleted and len(raw) <= MAX_ASK_LINE and ":" not in body:
        return _analyze(_TRAIL.sub("", body).strip(), "bullet"), False, False
    return _free_asks(body), False, False


def _free_asks(text: str) -> list[Ask]:
    out = []
    for sent in _SENTENCE.split(text):
        s = sent.strip()
        question = s.endswith("?")
        if question or _REQUEST.match(s):
            for a in _analyze(_TRAIL.sub("", s.rstrip(".!")).strip(), "free", question):
                a.free = True
                out.append(a)
    return out


def _dedupe_key(a: Ask):
    return (a.kind, a.key) if a.kind in ("kb", "skill_years") else (a.kind, _norm(a.label))


def detect_asks_with_gaps(text: str) -> tuple[list[Ask], bool]:
    """Asks plus whether a field may have been missed: an empty-value label was dropped as a
    JD header inside a block (blank-line separated) that also produced asks."""
    seen, out = set(), []
    ask_blocks, gap_blocks = set(), set()
    lines = (text or "").replace("\r\n", "\n").split("\n")
    block, prev_field = 0, False
    for i, line in enumerate(lines):
        if not line.strip():
            block += 1
            prev_field = False
            continue
        # look ahead within the block only: a blank line ends the form/header
        nxt = lines[i + 1] if i + 1 < len(lines) and lines[i + 1].strip() else None
        asks, prev_field, suppressed = _line_asks(line, nxt, prev_field)
        if suppressed:
            gap_blocks.add(block)
        if asks:
            ask_blocks.add(block)
        for a in asks:
            k = _dedupe_key(a)
            if k not in seen:
                seen.add(k)
                out.append(a)
    return out, bool(ask_blocks & gap_blocks)


def detect_asks(text: str) -> list[Ask]:
    return detect_asks_with_gaps(text)[0]


def _has_request_cue(text: str) -> bool:
    return bool(_REQUEST_CUE.search(text or ""))


# ---------------------------------------------------------------- rate detection

_NUM = r"\d[\d,]*(?:\.\d+)?"
_UNIT = (r"k|l|lakhs?|lacs?|lpa|lpm|per\s+(?:hour|hr|month|day|annum)"
         r"|/\s*(?:hr|hour|month|day|annum)|pm|ph")
_RATE_CUR = re.compile(
    rf"(?:₹|(?<![a-z])rs\.?|(?<![a-z])inr|\$|(?<![a-z])usd)\s*{_NUM}(?:\s*(?:{_UNIT})(?![a-z]))?", re.I)
# Number first: optional currency word after it, then a unit; or number + currency word alone.
_POST_UNIT = (r"k|lpa|lpm|lakhs?|lacs?|per\s+(?:hour|hr|month|day|annum)"
              r"|/\s*(?:hr|hour|month|day|annum)|an\s+hour|hourly|monthly|p\.\s?m\.|pm|ph")
_POST_CUR = r"(?:inr|usd|rupees|rs\.?)"
_RATE_UNIT = re.compile(
    rf"(?<![\w.,]){_NUM}"
    rf"(?:\s*{_POST_CUR}(?:\s*(?:{_POST_UNIT}))?(?![a-z])"
    rf"|\s*(?:{_POST_UNIT})(?![a-z])"
    rf"|l(?![a-z]))", re.I)
# Units that also read as clock times or counts ("5 pm", "5 p.m.", "2 monthly reports").
_AMBIGUOUS_UNIT = re.compile(r"(?<![a-z])(?:pm|ph|p\.\s?m\.|monthly|hourly|an\s+hour)$", re.I)
_HAS_POST_CUR = re.compile(rf"\d\s*{_POST_CUR}", re.I)
MIN_AMBIGUOUS_RATE = 100


def rate_proposed(text: str) -> str | None:
    """The first money figure the recruiter states, else None."""
    text = text or ""
    m = _RATE_CUR.search(text)
    if m:
        return m.group().strip()
    for m in _RATE_UNIT.finditer(text):
        snip = m.group().strip()
        if _AMBIGUOUS_UNIT.search(snip) and not _HAS_POST_CUR.search(snip):
            # a bare "5 pm" is a time; rates quoted this way are >= 100
            num = float(re.match(_NUM, snip).group().replace(",", ""))
            if num < MIN_AMBIGUOUS_RATE:
                continue
        return snip
    return None


# ---------------------------------------------------------------- skill years

_DATE_RX = re.compile(r"^([A-Z][a-z]{2}) (\d{4})\s*[–-]\s*(?:[A-Z][a-z]{2} \d{4}|Present)")
_MONTHS = {m: i for i, m in enumerate(
    ["Jan", "Feb", "Mar", "Apr", "May", "Jun", "Jul", "Aug", "Sep", "Oct", "Nov", "Dec"])}
_jobs_cache: dict = {}


def _jobs(docx_path: Path) -> list[tuple[str, int, str]]:
    """(company, start month index, job text) per job in the Work Experience section."""
    import docx

    p = Path(docx_path)
    key = (str(p.resolve()), p.stat().st_mtime)
    if key in _jobs_cache:
        return _jobs_cache[key]
    paras = [x.text.strip() for x in docx.Document(str(p)).paragraphs]
    jobs = []
    if "Work Experience" in paras:
        start = paras.index("Work Experience") + 1
        end = next((i for i in range(start, len(paras)) if paras[i] == "Education"), len(paras))
        sec = paras[start:end]
        heads = [i for i in range(len(sec) - 1)
                 if sec[i] and _DATE_RX.match(sec[i + 1]) and sec[i + 1][:3] in _MONTHS]
        for n, i in enumerate(heads):
            stop = heads[n + 1] if n + 1 < len(heads) else len(sec)
            m = _DATE_RX.match(sec[i + 1])
            month0 = int(m.group(2)) * 12 + _MONTHS[m.group(1)]
            jobs.append((sec[i], month0, "\n".join(sec[i + 2:stop])))
    _jobs_cache[key] = jobs
    return jobs


def skill_years(skill: str, today: date, docx: Path | None = None) -> str:
    docx = Path(docx) if docx else ROOT / SETTINGS.latest_resume
    canon = canonicalize(skill) or skill
    starts = [m0 for _, m0, txt in _jobs(docx) if canon in find_skills(txt)]
    if not starts:
        return "2+ years"
    months = today.year * 12 + today.month - 1 - min(starts)
    total_years = total_months(today, SETTINGS.exp_anchor, SETTINGS.exp_anchor_months) // 12
    n = max(3, min(months // 12, total_years))
    return f"{n}+ years"


# ---------------------------------------------------------------- reply body

_PAY_UNITS = {
    "annual": re.compile(r"\blpa\b|per\s+annum|\bp\.?\s?a\b|\bannum\b|\bannual\b|\byearly\b|per\s+year", re.I),
    "monthly": re.compile(r"\blpm\b|per\s+month|/\s*month|\bmonthly\b|\bp\.?\s?m\b", re.I),
    "hourly": re.compile(r"per\s+(?:hour|hr)\b|/\s*(?:hr|hour)\b|\bhourly\b|\bph\b", re.I),
}
_UNIT_PHRASE = {"annual": "per annum", "monthly": "per month", "hourly": "per hour"}


def _pay_unit(s: str) -> str | None:
    """The single pay period named in s, or None if none or several."""
    found = [u for u, rx in _PAY_UNITS.items() if rx.search(s or "")]
    return found[0] if len(found) == 1 else None


def build_reply(asks: list[Ask], kb: dict, recruiter_first_name: str | None, resume_url: str,
                today: date, rate_snippet: str | None, docx: Path | None = None) -> ReplyPlan:
    if not asks:
        return ReplyPlan("skip", "", [], [], rate_snippet)
    lines, filled, missing = [], [], []
    for a in asks:
        val = None
        if a.kind == "kb":
            v = (kb or {}).get(a.key)
            val = v.strip() if isinstance(v, str) and v.strip() else None
        elif a.kind == "skill_years":
            try:
                val = skill_years(a.key, today, docx)
            except Exception as ex:  # unreadable resume: let the user fill it in
                log.warning("autoreply: skill_years failed for %s (%s)", a.key, type(ex).__name__)
        asked, have = _pay_unit(a.label), _pay_unit(val or "")
        if val and a.kind == "kb" and asked and have and asked != have:
            # e.g. asked "in lakhs per annum" but the KB holds a monthly figure
            lines.append(f"{a.label}: {val} [FILL IN: confirm unit (asked {_UNIT_PHRASE[asked]})]")
            missing.append(a.label)
        elif val:
            lines.append(f"{a.label}: {val}")
            filled.append(a.label)
        else:
            lines.append(f"{a.label}: [FILL IN: {a.label}]")
            missing.append(a.label)
    if rate_snippet:
        lines.append(f"Proposed rate ({rate_snippet}): [FILL IN: your response]")
    body = (f"Hello {recruiter_first_name or 'there'},\n\nPlease find my details below:\n\n"
            + "\n".join(lines)
            + f"\n\nResume: {resume_url}\n\n{SIGNATURE}")
    action = "draft" if "[FILL IN" in body else "send"
    return ReplyPlan(action, body, filled, missing, rate_snippet)


_HONORIFICS = {"mr", "mrs", "ms", "miss", "dr", "er", "shri", "smt", "sri"}
_NOT_PERSON = {
    "hr", "team", "talent", "acquisition", "recruitment", "recruiting", "recruiter", "recruiters",
    "careers", "career", "jobs", "job", "hiring", "info", "admin", "support", "noreply", "reply",
    "notifications", "notification", "staffing", "services", "solutions", "consulting",
    "technologies", "technology", "tech", "pvt", "ltd", "llp", "llc", "inc", "group", "global",
    "india", "desk", "mail", "office", "the", "via", "linkedin", "naukri", "alerts", "people",
    "human", "resources", "ta", "operations", "sales", "corp", "private", "limited",
}


def first_name(from_header: str) -> str | None:
    """Recruiter first name from the From display name, if it plausibly is one."""
    name, addr = parseaddr(from_header or "")
    if not name or "," in name or "@" in name:
        return None
    name = re.split(r"[|(\[]", name)[0]
    tokens = re.findall(r"[A-Za-z][A-Za-z'.-]*", name)
    tokens = [t for t in tokens if t.lower().strip(".") not in _HONORIFICS]
    if not tokens or any(t.lower().strip(".'") in _NOT_PERSON for t in tokens):
        return None
    first = tokens[0].strip(".'")
    if not first.isalpha() or not 2 <= len(first) <= 20:
        return None
    local = addr.split("@")[0].lower()
    if len(tokens) < 2 and first.lower() not in local:
        return None
    return first.capitalize()


# ---------------------------------------------------------------- gmail

def _newest(msgs: list[dict]) -> dict:
    return max(enumerate(msgs), key=lambda im: (int(im[1].get("internalDate") or 0), im[0]))[1]


def _msg_time(msg: dict) -> datetime | None:
    try:
        return datetime.fromtimestamp(int(msg.get("internalDate")) / 1000, tz=timezone.utc)
    except (TypeError, ValueError):
        return None


def pending_threads(history: dict, gmail, now: datetime, days: int = 30,
                    max_age_days: int | None = None) -> list[dict]:
    cutoff = now - timedelta(days=days)
    if max_age_days is None:
        max_age_days = SETTINGS.autoreply_max_age_days
    msg_cutoff = now - timedelta(days=max_age_days)
    out, seen = [], set()
    entries = (history or {}).get("contacted_details", []) or []
    done_by_thread: dict = {}
    for x in entries:
        if x.get("thread_id"):
            done_by_thread.setdefault(x["thread_id"], set()).update(x.get("autoreplied_ids") or [])
    for e in entries:
        tid = e.get("thread_id")
        if not tid or tid in seen:
            continue
        ts = _parse_ts(e.get("timestamp"), now)
        if ts is None or ts < cutoff:
            continue
        seen.add(tid)
        try:
            thread = gmail.users().threads().get(userId="me", id=tid, format="full").execute()
        except Exception as ex:
            log.warning("autoreply: could not fetch thread %s (%s)", tid, type(ex).__name__)
            continue
        msgs = (thread or {}).get("messages") or []
        if not msgs:
            continue
        msg = _newest(msgs)
        hs = _headers(msg)
        frm = hs.get("from", "")
        if SELF_EMAIL in frm.lower():
            continue
        if msg.get("id") in done_by_thread.get(tid, ()):
            continue
        sent_at = _msg_time(msg)
        if sent_at is None or sent_at < msg_cutoff:
            continue  # unknown or too old: the user has likely handled it elsewhere
        if classify_message(frm, hs, message_text(msg)) != "positive":
            continue
        if classify_thread(thread, SELF_EMAIL) != "positive":
            continue
        out.append({"entry": e, "thread": thread, "message": msg})
    return out


def _reply_subject(subject: str) -> str:
    base = re.sub(r"^(?:\s*re\s*:\s*)+", "", subject or "", flags=re.I).strip()
    return f"Re: {base}"


def send_in_thread(gmail, thread: dict, message: dict, body: str, as_draft: bool) -> str:
    hs = _headers(message)
    mime = MIMEText(body, "plain", "utf-8")
    mime["To"] = hs.get("reply-to") or hs.get("from", "")
    mime["From"] = f"{SELF_NAME} <{SELF_EMAIL}>"
    mime["Subject"] = _reply_subject(hs.get("subject", ""))
    mid = hs.get("message-id")
    if mid:
        mime["In-Reply-To"] = mid
        mime["References"] = f"{hs.get('references', '')} {mid}".strip()
    raw = base64.urlsafe_b64encode(mime.as_bytes()).decode()
    payload = {"raw": raw, "threadId": thread.get("id") or message.get("threadId")}
    users = gmail.users()
    if as_draft:
        res = users.drafts().create(userId="me", body={"message": payload}).execute()
    else:
        res = users.messages().send(userId="me", body=payload).execute()
    return (res or {}).get("id", "")


def _from_snippet(msg: dict) -> bool:
    """message_text fell back to the snippet (HTML-only mail): we only saw a fragment."""
    return not _strip_quoted(_find_plain(msg.get("payload") or {}))


def run_autoreplies(history: dict, gmail, now: datetime, resume_url_for: Callable[[dict], str],
                    dry_run: bool, cap: int = 20, kb: dict | None = None,
                    docx: Path | None = None,
                    on_change: Callable[[], None] | None = None) -> list[dict]:
    """on_change runs after each real send/draft so the caller can persist history at once."""
    today = now.date()
    if kb is None:
        kb = load_kb(today=today)
    records, handled = [], 0
    for p in pending_threads(history, gmail, now):
        if handled >= cap:
            log.info("autoreply: cap of %d reached", cap)
            break
        e, thread, msg = p["entry"], p["thread"], p["message"]
        tid = thread.get("id") or e.get("thread_id")
        text = message_text(msg)
        asks, incomplete = detect_asks_with_gaps(text)
        rate = rate_proposed(text)
        if not asks:
            continue
        if all(a.kind == "unknown" and a.free for a in asks) and not rate:
            log.info("autoreply: thread %s has only unrecognised prose questions; leaving it", tid)
            records.append({"email": e.get("email"), "thread_id": tid, "action": "skip",
                            "filled": [], "missing": [], "reason": "unrecognised question"})
            continue
        try:
            url = resume_url_for(e)
        except Exception as ex:
            log.warning("autoreply: no resume url for thread %s (%s); skipping", tid, type(ex).__name__)
            continue
        plan = build_reply(asks, kb, first_name(_headers(msg).get("from", "")), url, today, rate,
                           docx=docx)
        if plan.action == "skip":
            continue
        reason = None
        if plan.action == "send" and _from_snippet(msg):
            plan.action, reason = "draft", "html-only message"
        elif plan.action == "send" and incomplete:
            plan.action, reason = "draft", "possible missed field"
        elif plan.action == "send" and not (_has_request_cue(text) or any(a.free for a in asks)):
            # a question/request sentence that itself produced an ask is a cue too
            plan.action, reason = "draft", "no request cue"
        handled += 1
        rec = {"email": e.get("email"), "thread_id": tid, "action": plan.action,
               "filled": plan.filled, "missing": plan.missing, "reason": reason}
        if dry_run:
            log.info("autoreply [dry-run] %s thread=%s filled=%s missing=%s rate=%s",
                     plan.action, tid, plan.filled, plan.missing, bool(rate))
            records.append(rec)
            continue
        try:
            send_in_thread(gmail, thread, msg, plan.body, as_draft=plan.action == "draft")
        except Exception as ex:
            log.warning("autoreply: %s failed for thread %s (%s)", plan.action, tid, type(ex).__name__)
            rec["action"] = "error"
            records.append(rec)
            continue
        # every entry of this thread (first send + re-engagements) learns it was answered
        for x in history.get("contacted_details", []) or []:
            if x is e or (x.get("thread_id") and x.get("thread_id") in (tid, e.get("thread_id"))):
                ids = x.setdefault("autoreplied_ids", [])
                if msg.get("id") not in ids:
                    ids.append(msg.get("id"))
        if on_change is not None:
            on_change()
        log.info("autoreply: %s thread=%s filled=%s missing=%s", plan.action, tid,
                 plan.filled, plan.missing)
        records.append(rec)
    return records
