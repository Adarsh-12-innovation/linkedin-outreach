"""LLM-written, post-specific opening paragraph for outreach emails (spec: email personalisation).

One Gemini call per email. The paragraph must be grounded in the attached resume: every skill, number
and proper noun it mentions has to appear in the resume (or, for nouns, the post). On any failure the
caller keeps the plain template email."""
from __future__ import annotations

import json
import logging
import re
from typing import Callable

from v2.skills import find_skill_spans

log = logging.getLogger(__name__)

MAX_POST = 2500
MAX_RESUME = 14000  # whole resume: the oldest roles sit at the end and can be the best match
MIN_LEN, MAX_LEN = 80, 520
_NUM = re.compile(r"\d+(?:\.\d+)?")
_BANNED = re.compile(r"(?i)\b(?:i came across|dear|hello|hi |best regards|regards,|thank you|years? of experience"
                     r"|\d+\s*\+?\s*years?|eager|excited|passionate|thrilled|extensive|i am (?:very )?interested"
                     r"|i would love)\b|^\s*as an? ")
_WORD = re.compile(r"[A-Za-z][A-Za-z0-9&.+#/-]*")


def build_prompt(post: str, role_title: str | None, resume: str, skills: list[str], retry_note: str = "") -> str:
    return f"""You write the opening paragraph of a short job-application email from Adarsh Bansal to a recruiter.

Write EXACTLY 2 sentences, first person, at most 350 characters in total.
Sentence 1: name the role's 1-2 central requirements from the post and the single most relevant thing Adarsh
built (company + what it did), e.g. "Your post centres on multi-agent orchestration with LangGraph; at Brane
Enterprises I built a LangGraph ReAct agent over PostgreSQL and RAG that cut manual lookup time by 40%."
Sentence 2: one more concrete, relevant project or capability from the resume.
Prefer these skills when they fit: {", ".join(skills[:6]) or "(any relevant)"}.
Search the WHOLE resume, including older roles: a project in the same domain as the post (e.g. demand
forecasting, recommendation, conversational AI, fine-tuning) beats a more recent but unrelated one.
Style: direct and specific. Do NOT start with "As a/an". No filler words (eager, excited, passionate,
extensive, "I am interested"). Use company names exactly as written in the resume.{retry_note}

Rules:
- Use ONLY facts in the resume. Never invent skills, tools, numbers, clients, domains or results.
- Do not claim experience the resume does not show (e.g. a business domain like insurance or a tool not listed).
- Numbers only if they appear in the resume. Do not mention total years of experience.
- No greeting, no sign-off, no "I came across your post" (those are added separately). Plain text, no lists.

Role: {role_title or "(not stated)"}

JOB POST:
{(post or "")[:MAX_POST]}

RESUME:
{(resume or "")[:MAX_RESUME]}

Respond with ONLY JSON: {{"opener": "..."}}"""


def parse_response(raw: str) -> str | None:
    if not raw:
        return None
    t = raw.strip()
    t = re.sub(r"^```(?:json)?\s*|\s*```$", "", t)
    try:
        obj = json.loads(t)
    except ValueError:
        m = re.search(r"\{.*\}", t, re.S)
        if not m:
            return None
        try:
            obj = json.loads(m.group(0))
        except ValueError:
            return None
    val = obj.get("opener") if isinstance(obj, dict) else None
    return re.sub(r"\s+", " ", val).strip() if isinstance(val, str) else None


def validate(text: str, resume: str, post: str) -> str | None:
    """None if the paragraph is usable, else the reason it was rejected."""
    if not (MIN_LEN <= len(text) <= MAX_LEN):
        return f"length {len(text)}"
    if len(re.findall(r"[.!?](?:\s|$)", text)) > 3:
        return "more than 3 sentences"
    if "\n" in text or text.lstrip().startswith(("-", "•", "*")):
        return "not a single paragraph"
    if _BANNED.search(text):
        return f"banned phrase {_BANNED.search(text).group(0)!r}"
    res_nums = set(_NUM.findall(resume))
    bad_nums = [n for n in _NUM.findall(text) if n not in res_nums]
    if bad_nums:
        return f"numbers not in resume {bad_nums}"
    res_skills = {c for _, _, c in find_skill_spans(resume)}
    bad_skills = sorted({c for _, _, c in find_skill_spans(text)} - res_skills)
    if bad_skills:
        return f"skills not in resume {bad_skills}"
    known = (resume + " " + post).lower()
    sentences_starts = {m.end() for m in re.finditer(r"(?:^|[.!?]\s+)", text)}
    for m in _WORD.finditer(text):
        w = m.group(0).rstrip(".")
        if m.start() in sentences_starts or not w[:1].isupper() or w in ("I", "AI", "ML", "GenAI"):
            continue
        if w.lower() not in known:
            return f"unknown name {w!r}"
    return None


def write_opener(post: str, role_title: str | None, resume: str, skills: list[str],
                 call_llm: Callable[[str], str] | None) -> str | None:
    """Validated opening paragraph, or None (template email is used)."""
    if call_llm is None or not post or not resume:
        return None
    note = ""
    for attempt in (1, 2):  # one retry that tells the model why the first draft was rejected
        try:
            text = parse_response(call_llm(build_prompt(post, role_title, resume, skills, note)))
        except Exception as e:  # never let personalisation break a send
            log.warning("opener: LLM call failed (%s); using template", type(e).__name__)
            return None
        if not text:
            log.info("opener: no usable LLM response; using template")
            return None
        why = validate(text, resume, post)
        if not why:
            return text
        log.info("opener rejected (%s)%s", why, "; retrying" if attempt == 1 else "; using template")
        note = f"\nYour previous draft was rejected because of: {why}. Fix that."
    return None
