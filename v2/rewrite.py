"""LLM rewrite of up to 2 existing project bullets so newly added approved skills read as project work.

Every rewrite is validated (skills, numbers, length, no new skills) before it touches the docx;
any LLM failure leaves the keyword-only variant as is."""
from __future__ import annotations

import json
import logging
import re
import unicodedata
from collections import Counter
from pathlib import Path
from typing import Callable

from v2.resume_sections import job_sections
from v2.skills import canonicalize, find_skills, load_taxonomy

log = logging.getLogger(__name__)

MAX_REWRITES = 2
MAX_LEN = 320
MIN_RATIO, MAX_RATIO = 0.8, 1.4
_NUM = re.compile(r"\d+(?:\.\d+)?%?")
_PROJECT = "Project Name:"
_NUM_WORD = re.compile(
    r"(?<![A-Za-z])(?:one|two|three|four|five|six|seven|eight|nine|ten|eleven|twelve|thirteen|fourteen"
    r"|fifteen|sixteen|seventeen|eighteen|nineteen|twenty|hundreds?|thousands?|millions?|billions?"
    r"|dozens?|double|doubling|doubled|doubles|triple|tripled|tripling|twice|half|halved|\w+-fold)(?![A-Za-z])",
    re.I)
_CAP_TOKEN = re.compile(r"(?<![A-Za-z0-9-])[A-Z][A-Za-z0-9+#./&]*")
_WORDS = re.compile(r"[a-z0-9+#]+")
_ISE = re.compile(r"(?<![A-Za-z])([A-Za-z]+)is(e|ed|es|ing|ation|ations)(?![A-Za-z])")
_TAG = re.compile(r"^\s*\[[^\]|]*\|[^\]]*\]\s*")  # "[company | project] " prompt tag echoed back
_NEW_SENTENCE = re.compile(r"[.!?]\s+[A-Z]")


# ------------------------------------------------------------------ bullets
def _bullets(paras: list[str]) -> list[dict]:
    out = []
    for job in job_sections(paras):
        project, in_resp = None, False
        for i in range(job["body"], job["end"]):
            t = paras[i]
            if not t:
                continue
            if t.startswith(_PROJECT):
                project, in_resp = t[len(_PROJECT):].strip(), False
            elif t.rstrip(":").strip() == "Responsibilities":
                in_resp = project is not None
            elif in_resp:
                out.append({"project": project, "company": job["company"], "index": i, "text": t})
    return out


def bullets_by_project(docx: Path) -> list[dict]:
    """{project, company, index (into Document.paragraphs), text} for each responsibility bullet."""
    import docx as _docx

    paras = [p.text.strip() for p in _docx.Document(str(docx)).paragraphs]
    return _bullets(paras)


# ------------------------------------------------------------------- prompt
def build_prompt(bullets: list[dict], skills: list[str], jd_core: list[str], role_title: str | None) -> str:
    lines = [f'{n}. [{b["company"]} | {b["project"]}] {b["text"]}' for n, b in enumerate(bullets, 1)]
    return f"""You are editing a candidate's resume for a job application{f' ({role_title})' if role_title else ''}.
The candidate has confirmed hands-on experience with these skills, which are listed in the resume's
Technical Skills but do not yet appear in any project: {", ".join(skills)}.
Key skills of the job: {", ".join(jd_core) or "-"}.

Rewrite AT MOST {MAX_REWRITES} of the existing project bullets below so that these skills appear as genuine
work done in that project, phrased impactfully. Pick the bullets where each skill fits most naturally
(prefer recent projects). Rules - a rewrite that breaks any rule is discarded:
- Use only skills from this list as new skills: {", ".join(skills)}. Do not name any other new tool,
  technology, company, client or project.
- Keep the project's context and every existing number/metric exactly as written (e.g. "35%", "30B");
  never add, remove or change a number.
- Similar length: between 0.8x and 1.4x the original length and at most {MAX_LEN} characters.
- Integrate each skill with how it was used in that project, not as a bare list item:
  e.g. "consuming Kafka streams", "deployed on Kubernetes", "orchestrated with Airflow" rather than
  "using Kafka, Kubernetes" (these are style examples only - name only skills from the list above).
- Keep the original sentence structure, wording and its British spelling (e.g. "organised",
  "optimisation"); change only what is needed to work the skill in naturally.
- One single-sentence bullet, past tense, no line breaks, no bullet symbol, no placeholders.
- "original" must be copied exactly, character for character, from the list below, WITHOUT the
  leading [company | project] tag; "rewritten" must not contain that tag either.

Bullets:
{chr(10).join(lines)}

Respond with ONLY a JSON array (at most {MAX_REWRITES} items, [] if no bullet fits):
[{{"original": "<exact original bullet text>", "rewritten": "<new bullet text>", "skills": ["<skill used>"]}}]
"""


def _load_json(raw):
    if not isinstance(raw, str) or not raw.strip():
        return None
    s = re.sub(r"```(?:json)?", "", raw.strip(), flags=re.I)
    for a, b in (("[", "]"), ("{", "}")):
        start, end = s.find(a), s.rfind(b)
        if start != -1 and end > start:
            try:
                return json.loads(s[start:end + 1])
            except (ValueError, TypeError):
                continue
    return None


def parse_response(raw: str) -> list[dict]:
    data = _load_json(raw)
    if isinstance(data, dict):
        data = data.get("rewrites")
    if not isinstance(data, list):
        return []
    out = []
    for obj in data:
        if not isinstance(obj, dict):
            continue
        orig, new = obj.get("original"), obj.get("rewritten")
        if not isinstance(orig, str) or not isinstance(new, str) or not orig.strip() or not new.strip():
            continue
        orig, new = _TAG.sub("", orig), _TAG.sub("", new)
        if not orig.strip() or not new.strip():
            continue
        sk = obj.get("skills")
        sk = [s for s in sk if isinstance(s, str)] if isinstance(sk, list) else []
        out.append({"original": orig, "rewritten": new, "skills": sk})
    return out


# ----------------------------------------------------------------- validate
def _canon(s: str) -> str:
    return canonicalize(s) or s


def _mentions(text: str, skill: str) -> bool:
    c = canonicalize(skill)
    if c is not None and c in find_skills(text):
        return True
    return re.search(r"(?<![A-Za-z0-9])" + re.escape(skill) + r"(?![A-Za-z0-9])", text, re.I) is not None


def _skill_words(skills) -> set:
    """Lower-case words of the canonical names and aliases of `skills` (allowed capitalised tokens)."""
    tax = load_taxonomy()
    out = set()
    for s in skills:
        c = canonicalize(s) or s
        names = [s, c] + list((tax.get(c) or {}).get("aliases", [])) + list(
            (tax.get(c) or {}).get("case_sensitive_aliases", []))
        for n in names:
            out.update(_WORDS.findall(n.lower()))
    return out


def _first_word(text: str) -> str:
    m = re.match(r"\s*([A-Za-z]+)", text)
    return m.group(1).lower() if m else ""


def _style_reason(original: str, rewritten: str) -> str | None:
    """Sentence count, tense and British spelling."""
    if len(_NEW_SENTENCE.findall(rewritten)) > len(_NEW_SENTENCE.findall(original)):
        return "more than one sentence"
    fo, fr = _first_word(original), _first_word(rewritten)
    if fo.endswith("ed") and fr.endswith(("s", "ing")):
        return f"tense changed ({fo} -> {fr})"
    for m in _ISE.finditer(original):
        z = m.group(1) + "iz" + m.group(2)
        if re.search(r"(?<![A-Za-z])" + re.escape(z) + r"(?![A-Za-z])", rewritten, re.I):
            return f"spelling changed to -ize ({z})"
    return None


def _proper_noun_reason(rewritten: str, known: set) -> str | None:
    for m in _CAP_TOKEN.finditer(rewritten):
        if m.start() == len(rewritten) - len(rewritten.lstrip()):
            continue  # sentence-initial
        words = _WORDS.findall(m.group(0).lower())
        if words and not all(w in known for w in words):
            return f"new proper noun {m.group(0).rstrip('.,;:')}"
    return None


def validate(original: str, rewritten: str, skills: list[str], allowed: list[str] | None = None,
             doc_text: str = "") -> str | None:
    """Reason string when `rewritten` must not replace `original`, else None.

    `skills` must all appear in the rewrite; new skills may only come from `allowed` (default
    `skills`) or already be in the original bullet / the docx (`doc_text`). Also rejected: new
    number words, more sentences, a tense change, -ise -> -ize, dropped skills and new proper
    nouns (capitalised words absent from the original, the docx and the allowed skill names)."""
    if not isinstance(rewritten, str) or not rewritten.strip():
        return "empty rewrite"
    if "\n" in rewritten or "\r" in rewritten:
        return "newline in rewrite"
    if "[FILL" in rewritten.upper():
        return "placeholder in rewrite"
    if rewritten.strip() == original.strip():
        return "unchanged"
    n, o = len(rewritten.strip()), max(1, len(original.strip()))
    if n > MAX_LEN:
        return f"length {n} > {MAX_LEN} chars"
    if not MIN_RATIO <= n / o <= MAX_RATIO:
        return f"length ratio {n / o:.2f} outside {MIN_RATIO}-{MAX_RATIO}"
    if Counter(_NUM.findall(original)) != Counter(_NUM.findall(rewritten)):
        return "numbers changed/added/removed"
    orig_nw = {w.lower() for w in _NUM_WORD.findall(original)}
    new_nw = sorted({w.lower() for w in _NUM_WORD.findall(rewritten)} - orig_nw)
    if new_nw:
        return f"new number word {', '.join(new_nw)}"
    ok_list = list(skills) + list(allowed or [])
    known = set(_WORDS.findall(original.lower())) | set(_WORDS.findall(doc_text.lower())) | _skill_words(ok_list)
    why = _style_reason(original, rewritten)
    if why:
        return why
    missing = [s for s in skills if not _mentions(rewritten, s)]
    if missing:
        return f"missing skill {', '.join(missing)}"
    dropped = find_skills(original) - find_skills(rewritten)
    if dropped:
        return f"dropped existing skill {', '.join(sorted(dropped))}"
    ok = {_canon(s) for s in ok_list}
    new = find_skills(rewritten) - find_skills(original) - find_skills(doc_text) - ok
    if new:
        return f"unapproved skill {', '.join(sorted(new))}"
    return _proper_noun_reason(rewritten, known)


# -------------------------------------------------------------------- apply
def _color(r):
    try:
        return r.font.color.rgb
    except Exception:  # theme colours etc.
        return "?"


def _same_look(runs) -> bool:
    looks = {(r.bold, r.italic, r.underline, r.font.size, r.font.name, _color(r)) for r in runs if r.text}
    return len(looks) <= 1


_DASHES = str.maketrans({"–": "-", "—": "-", "‒": "-", "‑": "-", "‐": "-",
                         "‘": "'", "’": "'", "“": '"', "”": '"', " ": " "})


def _norm(text: str) -> str:
    t = unicodedata.normalize("NFKC", text or "").translate(_DASHES)
    return re.sub(r"\s+", " ", t).strip()


def apply_rewrites(docx: Path, rewrites: list[dict], skills: list[str]) -> list[dict]:
    """Apply at most 2 validated rewrites to `docx` in place; returns [{project, before, after}]."""
    import docx as _docx

    d = _docx.Document(str(docx))
    paras = d.paragraphs
    texts = [p.text.strip() for p in paras]
    by_text = {}
    for b in _bullets(texts):
        by_text.setdefault(_norm(b["text"]), b)
    doc_text = "\n".join(texts)
    allowed = {_canon(s) for s in skills}
    applied, used = [], set()
    for item in rewrites:
        if len(applied) >= MAX_REWRITES:
            break
        new = (item.get("rewritten") or "").strip()
        b = by_text.get(_norm(item.get("original") or ""))
        if b is None or b["index"] in used:
            log.info("rewrite skipped: original bullet not found")
            continue
        orig = b["text"]  # validate against the real bullet, not the model's copy
        need = [s for s in (item.get("skills") or []) if _canon(s) in allowed]
        if not need:
            need = sorted((find_skills(new) & allowed) - find_skills(orig))
        if not need:
            log.info("rewrite skipped (%s): no added skill used", b["project"])
            continue
        why = validate(orig, new, need, allowed=sorted(allowed), doc_text=doc_text)
        if why:
            log.info("rewrite skipped (%s): %s", b["project"], why)
            continue
        p = paras[b["index"]]
        runs = p.runs
        if not runs or not _same_look(runs):
            log.info("rewrite skipped (%s): mixed run formatting", b["project"])
            continue
        saved = [r.text for r in runs]
        runs[0].text = new
        for r in runs[1:]:
            r.text = ""
        if p.text.strip() != new:  # text outside plain runs (e.g. hyperlinks): undo
            for r, t in zip(runs, saved):
                r.text = t
            log.info("rewrite skipped (%s): paragraph has text outside runs", b["project"])
            continue
        used.add(b["index"])
        applied.append({"project": b["project"], "before": orig, "after": new})
    if applied:
        d.save(str(docx))
    return applied


def rewrite_variant(docx: Path, skills: list[str], jd_core: list[str], role_title: str | None,
                    call_llm: Callable[[str], str]) -> list[dict]:
    """One LLM call; applied rewrites or [] (keyword-only variant kept) on any failure."""
    if not skills or call_llm is None:
        return []
    try:
        bullets = bullets_by_project(docx)
        if not bullets:
            return []
        raw = call_llm(build_prompt(bullets, list(skills), list(jd_core or []), role_title))
        items = parse_response(raw)
        if not items:
            log.info("rewrite: no usable LLM response; keeping keyword-only variant")
            return []
        return apply_rewrites(docx, items, list(skills))
    except Exception as e:  # never let the rewrite break a send
        log.warning("rewrite failed (%s: %s); keeping keyword-only variant", type(e).__name__, e)
        return []
