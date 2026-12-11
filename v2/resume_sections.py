"""Job sections of a resume docx: company paragraph, then a "Mon YYYY – Mon YYYY|Present" date line.

Shared by autoreply.skill_years (per-job skills) and rewrite (project bullets)."""
from __future__ import annotations

import re

DATE_RX = re.compile(r"^([A-Z][a-z]{2}) (\d{4})\s*[–-]\s*(?:[A-Z][a-z]{2} \d{4}|Present)")
MONTHS = {m: i for i, m in enumerate(
    ["Jan", "Feb", "Mar", "Apr", "May", "Jun", "Jul", "Aug", "Sep", "Oct", "Nov", "Dec"])}


def job_sections(paras: list[str]) -> list[dict]:
    """Jobs in the Work Experience section of `paras` (stripped paragraph texts).

    Each job: {"company", "start_month" (year*12 + month index), "head" (index of the company
    paragraph), "body" (index of the first paragraph after the date line), "end" (exclusive)}.
    All indices refer to `paras`. The section ends at "Education"."""
    if "Work Experience" not in paras:
        return []
    start = paras.index("Work Experience") + 1
    end = next((i for i in range(start, len(paras)) if paras[i] == "Education"), len(paras))
    heads = [i for i in range(start, end - 1)
             if paras[i] and DATE_RX.match(paras[i + 1]) and paras[i + 1][:3] in MONTHS]
    jobs = []
    for n, i in enumerate(heads):
        stop = heads[n + 1] if n + 1 < len(heads) else end
        m = DATE_RX.match(paras[i + 1])
        jobs.append({"company": paras[i], "start_month": int(m.group(2)) * 12 + MONTHS[m.group(1)],
                     "head": i, "body": i + 2, "end": stop})
    return jobs
