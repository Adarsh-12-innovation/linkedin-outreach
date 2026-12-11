import shutil
from datetime import date
from pathlib import Path

import docx

from v2.experience import (EXP_PATTERN, fmt_total, fmt_total_short, refresh_docx,
                           tenure, total_months)
from v2.tailor import create_variant

REAL = Path(__file__).resolve().parent.parent / "resumes" / "Adarsh_Bansal_ML_GenAI_Agentic_AI_Latest.docx"
DASH = "\u2013"


def test_total_months():
    assert total_months(date(2026, 12, 10), "2026-12", 84) == 84
    assert total_months(date(2027, 1, 1), "2026-12", 84) == 85
    assert total_months(date(2027, 12, 31), "2026-12", 84) == 96
    assert total_months(date(2026, 1, 1), "2026-12", 84) == 84


def test_fmt_total():
    assert fmt_total(84) == "7 years"
    assert fmt_total(85) == "7 years 1 month"
    assert fmt_total(86) == "7 years 2 months"
    assert fmt_total_short(84) == "7 yrs"
    assert fmt_total_short(85) == "7 yrs 1 mo"
    assert fmt_total_short(87) == "7 yrs 3 mos"


def test_tenure():
    assert tenure(date(2026, 12, 10), "2025-10") == "1 yr 2 mos"
    assert tenure(date(2025, 12, 1), "2025-10") == "2 mos"
    assert tenure(date(2026, 10, 1), "2025-10") == "1 yr"
    assert tenure(date(2025, 11, 1), "2025-10") == "1 mo"
    assert tenure(date(2028, 11, 1), "2025-10") == "3 yrs 1 mo"


def test_pattern():
    assert EXP_PATTERN.search("with 7+ years of").group() == "7+ years"
    assert EXP_PATTERN.search("with 7 years 1 month of").group() == "7 years 1 month"


def _texts(path):
    P = docx.Document(str(path)).paragraphs
    summ = dom = None
    for i, p in enumerate(P):
        if p.text.strip() == "Professional Summary":
            summ = P[i + 1].text
        if p.text.strip() == "Docusign":
            dom = P[i + 1].text
    return summ, dom


def test_refresh_real_copy(tmp_path):
    f = tmp_path / "latest.docx"
    shutil.copy(REAL, f)
    assert refresh_docx(f, date(2027, 1, 5)) is True
    s, dt = _texts(f)
    assert "with 7+ years of experience" in s
    assert dt == f"Oct 2025 {DASH} Present (1 yr 3 mos)"
    assert refresh_docx(f, date(2027, 1, 5)) is False
    assert refresh_docx(f, date(2027, 2, 5)) is True
    s, dt = _texts(f)
    assert "with 7+ years of experience" in s
    assert dt == f"Oct 2025 {DASH} Present (1 yr 4 mos)"
    assert dt.count("(") == 1


def test_tailor_after_refresh(tmp_path):
    f = tmp_path / "latest.docx"
    shutil.copy(REAL, f)
    refresh_docx(f, date(2027, 1, 5))
    out = create_variant(f, [], "Data Engineer", {}, tmp_path / "out", approved={})
    s, _ = _texts(out)
    assert s.startswith("Data Engineer with 7+ years of experience")


def _synthetic(tmp_path, summary, date_line):
    f = tmp_path / "syn.docx"
    d = docx.Document()
    d.add_paragraph("Professional Summary")
    d.add_paragraph(summary)
    d.add_paragraph("Docusign")
    d.add_paragraph(date_line)
    d.save(str(f))
    return f


def test_summary_replacement_anchored_to_with_clause(tmp_path):
    f = _synthetic(tmp_path, "Led a team for 3 years at Acme. Engineer with 7+ years of experience.",
                   f"Oct 2025 {DASH} Present")
    refresh_docx(f, date(2027, 1, 5))
    s, _ = _texts(f)
    assert s == "Led a team for 3 years at Acme. Engineer with 7+ years of experience."


def test_summary_without_with_clause_untouched(tmp_path):
    f = _synthetic(tmp_path, "Led a team for 3 years at Acme.", f"Oct 2025 {DASH} Present")
    refresh_docx(f, date(2027, 1, 5))
    s, _ = _texts(f)
    assert s == "Led a team for 3 years at Acme."


def test_tenure_only_appended_to_date_line(tmp_path):
    f = _synthetic(tmp_path, "Engineer with 7+ years of experience.", "Senior Software Engineer")
    refresh_docx(f, date(2027, 1, 5))
    _, dt = _texts(f)
    assert dt == "Senior Software Engineer"


def test_non_tenure_parenthetical_kept(tmp_path):
    f = _synthetic(tmp_path, "Engineer with 7+ years of experience.", f"Oct 2025 {DASH} Present (Remote)")
    refresh_docx(f, date(2027, 1, 5))
    _, dt = _texts(f)
    assert dt == f"Oct 2025 {DASH} Present (Remote) (1 yr 3 mos)"
    refresh_docx(f, date(2027, 2, 5))
    _, dt = _texts(f)
    assert dt == f"Oct 2025 {DASH} Present (Remote) (1 yr 4 mos)"


def test_fmt_resume_keeps_plus():
    from v2.experience import fmt_resume
    assert fmt_resume(84) == "7+ years" and fmt_resume(95) == "7+ years" and fmt_resume(96) == "8+ years"
