"""Live experience figures: total experience and current-role tenure, refreshed in the docx."""
from __future__ import annotations

import re
from datetime import date
from pathlib import Path

from v2.config import SETTINGS

EXP_PATTERN = re.compile(r"\d+\+? years?(?: \d+ months?)?")
# the total-experience figure is the one in the summary's " with <N years ...>" clause
_WITH_EXP = re.compile(r" with (" + EXP_PATTERN.pattern + ")")
# only a tenure-shaped parenthetical, e.g. "(1 yr 2 mos)", is ours to replace
_PAREN = re.compile(r"\s*\((?:\d+ yrs?)?\s*(?:\d+ mos?)?\)\s*$")
# the paragraph after the company heading must be its date line, e.g. "Oct 2025 - Present"
_DATE_LINE = re.compile(r"^[A-Z][a-z]{2} \d{4}")


def _ym(s: str) -> int:
    y, m = s.split("-")
    return int(y) * 12 + int(m) - 1


def _elapsed(today: date, start: str) -> int:
    return max(0, today.year * 12 + today.month - 1 - _ym(start))


def total_months(today: date, anchor: str, anchor_months: int) -> int:
    return anchor_months + _elapsed(today, anchor)


def _plural(n: int, one: str, many: str) -> str:
    return f"{n} {one if n == 1 else many}"


def fmt_total(months: int) -> str:
    y, m = divmod(months, 12)
    out = _plural(y, "year", "years")
    return out + (" " + _plural(m, "month", "months") if m else "")


def fmt_resume(months: int) -> str:
    """Resume summary figure: whole years with a '+' (user preference), e.g. '7+ years'."""
    return f"{months // 12}+ years"


def fmt_total_short(months: int) -> str:
    y, m = divmod(months, 12)
    out = f"{y} yrs"
    return out + (" " + _plural(m, "mo", "mos") if m else "")


def tenure(today: date, start: str) -> str:
    y, m = divmod(_elapsed(today, start), 12)
    parts = []
    if y:
        parts.append(_plural(y, "yr", "yrs"))
    if m or not y:
        parts.append(_plural(m, "mo", "mos"))
    return " ".join(parts)


def _replace_span(par, start: int, end: int, new: str) -> bool:
    """Replace chars [start,end) of the joined run text; formatting of the first overlapping run wins."""
    runs = par.runs
    off, first = 0, True
    for r in runs:
        t = r.text
        lo, hi = off, off + len(t)
        off = hi
        if hi <= start or lo >= end:
            continue
        a, b = max(start, lo) - lo, min(end, hi) - lo
        r.text = t[:a] + (new if first else "") + t[b:]
        first = False
    return not first


def refresh_docx(path: Path, today: date, settings=SETTINGS) -> bool:
    import docx

    path = Path(path)
    d = docx.Document(str(path))
    paras = d.paragraphs
    changed = False

    figure = fmt_resume(total_months(today, settings.exp_anchor, settings.exp_anchor_months))
    for i, p in enumerate(paras):
        if p.text.strip() == "Professional Summary" and i + 1 < len(paras):
            summ = paras[i + 1]
            m = _WITH_EXP.search(summ.text)
            if m and m.group(1) != figure:
                changed |= _replace_span(summ, m.start(1), m.end(1), figure)
            break

    ten = tenure(today, settings.current_role_start)
    for i, p in enumerate(paras):
        if p.text.strip() == settings.current_role_company and i + 1 < len(paras):
            dp = paras[i + 1]
            if not _DATE_LINE.match(dp.text.strip()):
                break  # not a date line: never append tenure to a title or bullet
            base = _PAREN.sub("", dp.text)
            want = f"{base} ({ten})"
            if dp.text != want and dp.runs:
                m = _PAREN.search(dp.text)
                if m:
                    changed |= _replace_span(dp, m.start(), len(dp.text), f" ({ten})")
                else:
                    dp.runs[-1].text += f" ({ten})"
                    changed = True
            break

    if changed:
        d.save(str(path))
    return changed
