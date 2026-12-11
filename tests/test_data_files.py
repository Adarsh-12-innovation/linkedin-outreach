import json
from pathlib import Path

from v2.skills import canonicalize

DATA = Path(__file__).parent.parent / "v2" / "data"


def _load(name):
    return json.loads((DATA / name).read_text(encoding="utf-8"))


def test_approved_skills_schema():
    d = _load("approved_skills.json")
    assert d
    for k, v in d.items():
        assert canonicalize(k) == k, k
        assert {"approved", "phrase", "project"} <= set(v), k
        assert isinstance(v["approved"], bool), k
        assert isinstance(v["on_resume"], list), k


def test_evidence_bank():
    d = _load("evidence_bank.json")
    assert len(d) >= 25
    for k, line in d.items():
        assert canonicalize(k) == k, k
        assert 0 < len(line) <= 140, k


def test_no_approved_skill_already_in_latest_docx():
    from v2.resume_index import extract_text
    from v2.skills import find_skills
    text = extract_text(Path(__file__).parent.parent / "resumes" / "Adarsh_Bansal_ML_GenAI_Agentic_AI_Latest.docx")
    present = find_skills(text)
    assert not [k for k in _load("approved_skills.json") if k in present]
