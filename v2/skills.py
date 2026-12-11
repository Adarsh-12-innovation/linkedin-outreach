"""Skills taxonomy + JD skill extraction (no LLM)."""
import json
import re
from dataclasses import dataclass, field
from pathlib import Path

DEFAULT = Path(__file__).parent / "data" / "skills_taxonomy.json"

_MUST_KW = r"(?:must have|must-have|required|mandatory|key skills|requirements)"
_NICE_KW = r"(?:good to have|nice to have|preferred|plus)"
# A header is a short line that starts with the keyword, or ends with ":",
# so prose such as "Python plus Docker experience" is not a header.
_MUST = re.compile(r"^\W*(?:(?:key|minimum|basic|core|technical|mandatory) )?" + _MUST_KW + r"(?![a-z0-9])")
_NICE = re.compile(r"^\W*(?:(?:key|minimum|basic|core|technical|mandatory) )?" + _NICE_KW + r"(?![a-z0-9])")

_cache: dict = {}


def load_taxonomy(path: Path = DEFAULT) -> dict:
    with open(path, encoding="utf-8") as f:
        return json.load(f)


def _index():
    if not _cache:
        tax = load_taxonomy()
        amap = {}  # alias -> canonical (drives text matching)
        for canon, v in tax.items():
            for a in v["aliases"]:
                amap.setdefault(a.lower(), canon)
        # canonical names resolve in canonicalize() even when the bare form is
        # too ambiguous to match in prose (e.g. "R", "Ray")
        cs = {}  # exact-case alias -> canonical
        for canon, v in tax.items():
            for a in v.get("case_sensitive_aliases", []):
                cs[a] = canon
        cs_rx = re.compile(r"(?<![A-Za-z0-9])(?:" + "|".join(
            re.escape(a) for a in sorted(cs, key=len, reverse=True)) + r")(?![A-Za-z0-9])") if cs else None
        full = {c.lower(): c for c in tax}
        for a, c in cs.items():
            full.setdefault(a.lower(), c)
        for a, c in amap.items():
            full.setdefault(a, c)
        # longest alias first so "azure ai search" wins over "azure"
        alts = sorted(amap, key=len, reverse=True)
        rx = re.compile(r"(?<![a-z0-9])(?:" + "|".join(re.escape(a) for a in alts) + r")(?![a-z0-9])")
        _cache["amap"], _cache["rx"], _cache["full"], _cache["cs"], _cache["cs_rx"] = amap, rx, full, cs, cs_rx
    return _cache["amap"], _cache["rx"]


def canonicalize(name: str) -> str | None:
    _index()
    return _cache["full"].get((name or "").strip().lower())


def _matches(text: str):
    amap, rx = _index()
    out = [(m.start(), amap[m.group(0)]) for m in rx.finditer(text.lower())]
    if _cache["cs_rx"]:
        out += [(m.start(), _cache["cs"][m.group(0)]) for m in _cache["cs_rx"].finditer(text)]
        out.sort()
    return out


def find_skill_spans(text: str) -> list[tuple[int, int, str]]:
    """(start, end, canonical) for every skill mention, in text order."""
    amap, rx = _index()
    out = [(m.start(), m.end(), amap[m.group(0)]) for m in rx.finditer(text.lower())]
    if _cache["cs_rx"]:
        out += [(m.start(), m.end(), _cache["cs"][m.group(0)]) for m in _cache["cs_rx"].finditer(text)]
    return sorted(out)


def find_skills(text: str) -> set[str]:
    return {c for _, c in _matches(text)}


@dataclass
class JDSkills:
    weights: dict[str, float] = field(default_factory=dict)
    core: set[str] = field(default_factory=set)


def extract_jd_skills(text: str, title: str | None = None, llm_core: list[str] | None = None) -> JDSkills:
    weights: dict[str, float] = {}
    first: dict[str, int] = {}
    order = 0

    def bump(skill, w):
        nonlocal order
        if skill not in first:
            first[skill] = order
            order += 1
        weights[skill] = max(weights.get(skill, 0), w)

    if title:
        for _, c in _matches(title):
            bump(c, 3)

    mult = 1.0
    for line in (text or "").splitlines():
        low = line.lower()
        if not line.strip():
            mult = 1.0
            continue
        head = low.strip()
        is_header = ":" in head or len(head.split()) <= 4
        if is_header and _MUST.search(head.split(":")[0]):
            mult = 3.0
        elif is_header and _NICE.search(head.split(":")[0]):
            mult = 0.5
        elif head.endswith(":") and len(head.split()) <= 6:
            mult = 1.0  # non-keyword header (e.g. "Responsibilities:") ends the section
        for _, c in _matches(line):
            bump(c, mult)

    core = {s for s, w in weights.items() if w >= 3}
    for n in llm_core or []:
        c = canonicalize(n)
        if c:
            core.add(c)
            bump(c, 3)
    if not core:
        ranked = sorted(weights, key=lambda s: (-weights[s], first[s]))
        core = set(ranked[:5])
    return JDSkills(weights=weights, core=core)
