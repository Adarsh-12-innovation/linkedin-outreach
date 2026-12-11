"""ATS keyword tailoring of a base .docx in resumes/ (routed docx, else Latest) with bounded variants (no LLM)."""
from __future__ import annotations

import hashlib
import json
import os
import re
from dataclasses import dataclass, field
from datetime import datetime, timezone
from pathlib import Path
from typing import Literal

from v2.config import SETTINGS
from v2.experience import EXP_PATTERN
from v2.router import RouteResult
from v2.skills import JDSkills, find_skills, load_taxonomy

MAX_EXTRA = 2
MAX_SUMMARY_SKILLS = 4
FALLBACK_LABEL = "Programming & Backend"
DEFAULT_ATTACHMENT = "Adarsh_Bansal_AI_ML_Resume.docx"
APPROVED_PATH = Path(__file__).parent / "data" / "approved_skills.json"


@dataclass
class TailorDecision:
    action: Literal["use", "reuse", "create"]
    file: str
    added: list = field(default_factory=list)
    not_added: list = field(default_factory=list)
    base: str = ""


def make_key(added, role_family, base) -> str:
    """Variant key "<base stem>|<sorted skills>#<role family>": variants of different bases never mix."""
    return f"{Path(base).stem}|" + "|".join(sorted(added)) + "#" + (role_family or "")


def _split_key(key: str):
    head, _, rf = key.partition("#")
    stem, _, skills = head.partition("|")
    return stem, {s for s in skills.split("|") if s}, rf


def tailor_base(routed_file: str, latest: str, resume_dir: str | None = None) -> str:
    """The routed file when it is a .docx resume directly in the resume folder (SETTINGS.resume_dir),
    else Latest (PDFs and generated variants are never bases)."""
    folder = (SETTINGS.resume_dir if resume_dir is None else resume_dir).replace("\\", "/").strip("/")
    f = str(routed_file or "").replace("\\", "/")
    parent, _, name = f.rpartition("/")
    if name.lower().endswith(".docx") and not name.startswith("~$") and parent == folder:
        return f
    return latest


def decide(route: RouteResult, jd: JDSkills, index: dict, approved: dict, variants: dict,
           created_today: int, latest: str, role_family: str | None = None,
           base: str | None = None, allow_tailor: bool = True) -> TailorDecision:
    base = base or tailor_base(route.file, latest)
    missing = list(route.missing_core)
    if not allow_tailor:  # role outside AI/ML engineering: never add skills to the resume
        return TailorDecision("use", route.file, [], missing, base)
    to_add = [s for s in missing if (approved.get(s) or {}).get("approved")]
    not_added = [s for s in missing if s not in to_add]
    if not to_add:
        return TailorDecision("use", route.file, [], not_added, base)

    # the variant is built from `base`: add what the base lacks, not what the routed file lacks
    have_base = set(index.get(base, set()))
    base_missing = sorted(jd.core - have_base)
    to_add = [s for s in base_missing if (approved.get(s) or {}).get("approved")]
    not_added = [s for s in base_missing if s not in to_add]
    projected = len(jd.core & (have_base | set(to_add))) / len(jd.core) if jd.core else 1.0
    if not to_add or not projected > route.core_cov + 1e-9:
        return TailorDecision("use", route.file, [], missing, base)

    need = set(to_add)
    stem = Path(base).stem
    for key, v in variants.items():
        vstem, have, rf = _split_key(key)
        if vstem != stem or rf != (role_family or ""):  # same base + same role family (R8)
            continue
        if have >= need and len(have - need) <= MAX_EXTRA:
            return TailorDecision("reuse", v["file"], sorted(have), not_added, base)

    if created_today >= SETTINGS.max_new_variants_per_day:
        return TailorDecision("use", route.file, [], missing, base)
    return TailorDecision("create", base, sorted(to_add), not_added, base)


# ---------------------------------------------------------------- role family
_ROLE_PATTERNS = [
    ("Agentic AI Engineer", r"agentic"),
    ("AI Architect", r"\b(ai|ml|genai|machine learning)\s+(solutions?\s+)?architect|architect.*\b(ai|genai|ml)\b"),
    ("GenAI Engineer", r"gen(erative)?\s*-?ai\b|\bllm\b"),
    ("Data Scientist", r"data scien"),
    ("ML Engineer", r"\bml\b|machine learning|\bmlops\b"),
    ("Data Engineer", r"data engineer"),
    ("AI Engineer", r"\bai\b|artificial intelligence"),
]


def role_family(title: str | None) -> str | None:
    if not title:
        return None
    t = title.lower()
    for name, pat in _ROLE_PATTERNS:
        if re.search(pat, t):
            return name
    return None


def attachment_name(role_family: str | None) -> str:
    if not role_family:
        return DEFAULT_ATTACHMENT
    return f"Adarsh_Bansal_{role_family.replace(' ', '')}_Resume.docx"


# ------------------------------------------------------------------ variants
def _index_path(out_dir) -> Path:
    return Path(out_dir) / "index.json"


def load_variants(out_dir) -> dict:
    try:
        data = json.loads(_index_path(out_dir).read_text(encoding="utf-8"))
        return data if isinstance(data, dict) else {}
    except (OSError, ValueError):
        return {}


def save_variant(out_dir, key: str, path: Path) -> None:
    out_dir = Path(out_dir)
    out_dir.mkdir(parents=True, exist_ok=True)
    data = load_variants(out_dir)
    prev = data.get(key, {})
    data[key] = {
        "file": str(path).replace("\\", "/"),
        "created": prev.get("created") or datetime.now(timezone.utc).isoformat(timespec="seconds"),
        "uses": prev.get("uses", 0),
    }
    tmp = _index_path(out_dir).with_suffix(".json.tmp")
    tmp.write_text(json.dumps(data, indent=2), encoding="utf-8")
    os.replace(tmp, _index_path(out_dir))


# ---------------------------------------------------------------- docx edits
def _append(par, text: str) -> None:
    if par.runs:
        par.runs[-1].text += text
    else:
        par.add_run(text)


def _skill_text(skill: str, spelling: str | None, tax: dict) -> str:
    sp = spelling or skill
    full = (tax.get(skill) or {}).get("full_form")
    if full and sp.isupper() and len(sp) <= 6:
        return f"{full} ({sp})"
    return sp


def _find_para(paras, prefix: str):
    for p in paras:
        if p.text.startswith(prefix):
            return p
    return None


_TITLE_MARKER = re.compile(" with " + EXP_PATTERN.pattern)


def _swap_title(par, role: str) -> None:
    """R6: first run becomes the role, runs before the one holding ' with 7+ years' are cleared."""
    runs = par.runs
    m = _TITLE_MARKER.search("".join(r.text for r in runs))
    if m is None:
        return
    start = m.start()
    off = 0
    for i, r in enumerate(runs):
        if start < off + len(r.text):
            tail = r.text[start - off:]
            if i == 0:
                r.text = role + tail
            else:
                runs[0].text = role
                for x in runs[1:i]:
                    x.text = ""
                r.text = tail
            return
        off += len(r.text)


def _join(names: list) -> str:
    if len(names) == 1:
        return names[0]
    return ", ".join(names[:-1]) + " and " + names[-1]


def _add_evidence(paras, project: str, phrase: str) -> None:
    start = next((i for i, p in enumerate(paras) if p.text.startswith(f"Project Name: {project}")), None)
    if start is None:
        return
    last, seen_resp = None, False
    for p in paras[start + 1:]:
        t = p.text.strip()
        if not t or t.startswith("Project Name:"):
            break
        if t.startswith("Responsibilities"):
            seen_resp = True
            continue
        if seen_resp:
            if len(t) < 60 and not t.endswith("."):
                break  # company / role / date heading
            last = p
    if last is not None:
        if last.runs and last.runs[-1].text.rstrip().endswith("."):
            last.runs[-1].text = last.runs[-1].text.rstrip()[:-1]
            _append(last, f"; {phrase}.")
        else:
            _append(last, f"; {phrase}")


def create_variant(base_docx: Path, added: list, role_family: str | None, jd_spelling: dict,
                   out_dir: Path, approved: dict | None = None) -> Path:
    import docx

    tax = load_taxonomy()
    if approved is None:
        try:
            approved = json.loads(APPROVED_PATH.read_text(encoding="utf-8"))
        except (OSError, ValueError):
            approved = {}
    d = docx.Document(str(base_docx))
    paras = d.paragraphs
    whole = find_skills("\n".join(p.text for p in paras))

    inserted = []
    for skill in added:
        if skill in whole:  # R5
            continue
        label = (tax.get(skill) or {}).get("docx_label") or FALLBACK_LABEL
        line = _find_para(paras, f"{label}:") or _find_para(paras, f"{FALLBACK_LABEL}:")
        if line is None:
            continue
        _append(line, ", " + _skill_text(skill, (jd_spelling or {}).get(skill), tax))
        inserted.append(skill)
        ev = approved.get(skill) or {}
        if ev.get("phrase") and ev.get("project"):
            _add_evidence(paras, ev["project"], ev["phrase"])

    for i, p in enumerate(paras):
        if p.text.strip() == "Professional Summary" and i + 1 < len(paras):
            summ = paras[i + 1]
            if role_family:
                _swap_title(summ, role_family)
            if inserted:
                _append(summ, f" Also hands-on with {_join(inserted[:MAX_SUMMARY_SKILLS])}.")
            break

    h = hashlib.sha1(make_key(added, role_family, base_docx).encode("utf-8")).hexdigest()[:6]
    rf = (role_family or "AI_ML").replace(" ", "")
    out_dir = Path(out_dir)
    out_dir.mkdir(parents=True, exist_ok=True)
    out = out_dir / f"Adarsh_Bansal_{rf}_{h}.docx"
    d.save(str(out))
    return out
