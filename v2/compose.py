"""Per-post message composition: email subject/body, follow-up, re-engagement, WhatsApp."""
from __future__ import annotations

import json
import re
from datetime import date
from pathlib import Path

from v2.config import SETTINGS
from v2.experience import fmt_total, fmt_total_short, total_months

DEFAULT_EVIDENCE = Path(__file__).parent / "data" / "evidence_bank.json"
LINKEDIN_PROFILE = "https://www.linkedin.com/in/adarsh-bansal-31490a124/"
SIGN_OFF = "Best regards,\nAdarsh Bansal\n+91-8077593119"
MAX_SUBJECT = 78
MIN_ROLE = 15


def load_evidence(path=DEFAULT_EVIDENCE) -> dict:
    return json.loads(Path(path).read_text(encoding="utf-8"))


def extract_first_name(full_name):
    if not full_name or full_name == "?":
        return None
    clean_name = re.sub(r"^(Mr\.|Ms\.|Mrs\.|Dr\.)\s+", "", full_name, flags=re.I)
    parts = clean_name.split()
    if not parts:
        return None
    first_name = parts[0].strip()
    if len(first_name) <= 1 or not first_name.isalpha():
        return None
    return first_name.capitalize()


def _months(today: date) -> int:
    return total_months(today, SETTINGS.exp_anchor, SETTINGS.exp_anchor_months)


def _short_ctype(contract_type) -> str:
    """Map a post's free-text engagement type to a short subject label."""
    t = (contract_type or "").lower()
    if "c2h" in t or "contract to hire" in t or "contract-to-hire" in t:
        return "C2H"
    if "freelanc" in t:
        return "Freelance" if "contract" not in t or "freelance contract" in t else "Contract"
    return "Contract"


def _cut_role(role: str, room: int) -> str:
    """Shorten role to fit `room` chars, cutting at a word boundary and adding '…'."""
    if len(role) <= room:
        return role
    head = role[:max(room - 1, 1)]
    if " " in head.strip():
        head = head[:head.rstrip().rfind(" ")]
    head = head.rstrip(" ([{,-–—&/:;|")
    return (head or role[:max(room - 1, 1)]) + "…"


_JOB_ID = re.compile(r"(?i)\bjob\s*(?:id|code|ref(?:erence)?)\b\s*[:#\-]?\s*\**\s*([A-Z0-9][A-Z0-9/_.\-]{0,20}[A-Z0-9])")


def job_id(text: str | None) -> str | None:
    """A job reference the post asks applicants to quote (e.g. 'Job ID: 11/16')."""
    m = _JOB_ID.search(text or "")
    return m.group(1) if m else None


def subject(role_title, contract_type, location, today: date, job_ref: str | None = None) -> str:
    role = (role_title or "").strip() or "AI/ML Engineer"
    if job_ref:
        role = f"Job ID {job_ref} | {role}"
    ctype = _short_ctype(contract_type)
    loc = (location or "").strip()
    remote = "Remote" if not loc or "remote" in loc.lower() else loc
    suffix = f" — {fmt_total_short(_months(today))} | Immediate joiner"
    for c, r in ((ctype, remote), (ctype, "Remote"), ("Contract", "Remote")):
        tail = f" ({c}, {r}){suffix}"
        if MAX_SUBJECT - len(tail) >= MIN_ROLE or len(role) <= MAX_SUBJECT - len(tail):
            break
    room = MAX_SUBJECT - len(tail)
    role = _cut_role(role, room)
    return (role + tail)[:MAX_SUBJECT].rstrip()


# Ubiquitous skills: still shown, but only after the post's more distinctive skills.
GENERIC_SKILLS = {"Python", "AWS", "Azure", "GCP", "Docker", "SQL", "Git", "Linux", "FastAPI", "Flask",
                  "REST APIs", "Machine Learning", "Pandas", "NumPy", "Kubernetes", "CI/CD", "JavaScript"}


_TOKEN = re.compile(r"[A-Za-z][A-Za-z0-9+#.-]{2,}")
_STOP = {"the", "and", "for", "with", "from", "built", "using", "into", "over", "across", "that", "this"}


def _repeats(proof: str, avoid: str) -> bool:
    """True when most of the proof's content words already appear in `avoid` (the email opener)."""
    words = {w.lower().rstrip(".") for w in _TOKEN.findall(proof)} - _STOP
    if not words or not avoid:
        return False
    seen = avoid.lower()
    return sum(w in seen for w in words) / len(words) >= 0.5


def match_lines(core, evidence: dict, limit=3, avoid: str = "") -> list:
    out, used = [], set()
    ordered = sorted(core or [], key=lambda s: s in GENERIC_SKILLS)  # stable: keeps JD weight order
    for skill in ordered:
        proof = evidence.get(skill)
        if proof and proof not in used and not _repeats(proof, avoid):
            out.append(f"• {skill} — {proof}")
            used.add(proof)
        if len(out) >= limit:
            break
    return out


def _opener(lead: dict) -> str:
    role = (lead.get("role_title") or "").strip() or "AI/ML"
    src = lead.get("source") or "linkedin"
    if src == "hn":
        return f"I came across your post on Hacker News about the {role} role."
    return f"I came across your recent LinkedIn post about the {role} role."


def email_body(lead: dict, core, resume_url: str, evidence: dict, facts: dict, today: date,
               prior: bool = False, opener: str | None = None) -> str:
    first = extract_first_name(lead.get("poster_name"))
    lines = [f"Hello {first or 'Team'},", "", _opener(lead)]
    if prior:
        lines.append("We've been in touch before about another role. I'm still available, "
                     "and this one fits my background closely.")
    if lead.get("post_url"):
        lines.append(f"Post link: {lead['post_url']}")
    if opener:  # post-specific paragraph written by the LLM and validated against the resume
        lines += ["", opener.strip()]
    matches = match_lines(core, evidence, avoid=opener or "")  # don't repeat what the opener said
    if matches:
        lines += ["", "Why I'm a fit:"] + matches
    total = (facts.get("total_exp") or "").strip()
    if not total or total.lower() == "auto":
        total = fmt_total(_months(today))
    rows = [("Total experience", total), ("Relevant AI/ML experience", facts.get("relevant_exp")),
            ("Location", facts.get("location")), ("Availability", facts.get("availability")),
            ("Contract preference", facts.get("contract_pref")), ("Expected rate", facts.get("rate"))]
    rows = [f"{k}: {v.strip()}" for k, v in rows if v and v.strip()]
    if rows:
        lines += ["", "Quick facts:"] + rows
    lines += ["", f"Resume: {resume_url} (also attached)", f"LinkedIn: {LINKEDIN_PROFILE}", "", SIGN_OFF]
    return "\n".join(lines)


def followup_body(role_title, matched_skill, resume_url: str) -> str:
    role = (role_title or "").strip()
    lines = [f"Hello, following up on my earlier note about the {role} role." if role
             else "Hello, following up on my earlier note."]
    if matched_skill:
        lines.append(f"My recent work in {matched_skill} lines up closely with what you described.")
    lines += ["I'm available immediately for a contract engagement.",
              f"Resume: {resume_url}", "Adarsh Bansal, +91-8077593119"]
    return "\n".join(lines)


def reengage_body(role_title, post_url: str, resume_url: str) -> str:
    role = (role_title or "").strip() or "AI/ML"
    ref = f" ({post_url})" if post_url else ""
    return (f"Hello,\nSaw your new {role} requirement{ref} — still available for "
            f"contract roles, resume: {resume_url}\nAdarsh Bansal, +91-8077593119")


def whatsapp_text(lead: dict, core, resume_url: str, evidence: dict) -> str:
    first = extract_first_name(lead.get("poster_name"))
    role = (lead.get("role_title") or "").strip() or "AI/ML"
    post = f" ({lead['post_url']})" if lead.get("post_url") else ""
    blocks = [f"Hello {first or 'Team'},",
              f"I came across your {role} requirement{post} and I'm interested. "
              "I'm available immediately for contract work."]
    matches = match_lines(core, evidence, limit=1)
    if matches:
        blocks.append(matches[0])
    blocks += [f"Resume: {resume_url}", "Thanks,\nAdarsh Bansal\n+91-8077593119"]
    return "\n\n".join(blocks)
