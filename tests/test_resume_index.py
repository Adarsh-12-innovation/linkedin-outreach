import os
from pathlib import Path

import docx
import pytest

from v2 import resume_index
from v2.resume_index import build_index

ROOT = Path(__file__).resolve().parent.parent


def _mini(tmp_path):
    p = tmp_path / "mini.docx"
    d = docx.Document()
    d.add_paragraph("Skills: LangGraph, Kafka")
    d.save(p)
    return p


def test_build_index_docx(tmp_path):
    p = _mini(tmp_path)
    assert build_index([p], tmp_path / "c.json")[str(p)] == {"LangGraph", "Kafka"}


def test_cache_hit_and_invalidation(tmp_path, monkeypatch):
    p = _mini(tmp_path)
    c = tmp_path / "c.json"
    calls = []
    real = resume_index.extract_text
    monkeypatch.setattr(resume_index, "extract_text", lambda x: calls.append(x) or real(x))
    build_index([p], c)
    build_index([p], c)
    assert len(calls) == 1
    st = p.stat()
    os.utime(p, (st.st_atime, st.st_mtime + 10))
    build_index([p], c)
    assert len(calls) == 2


def test_real_resumes(tmp_path):
    latest = ROOT / "Adarsh_Bansal_ML_GenAI_Agentic_AI_Latest.docx"
    rec = ROOT / "Adarsh_Bansal_CV_2026_CTM_REC.pdf"
    idx = build_index([latest, rec], tmp_path / "c.json")
    assert "LangGraph" in idx[str(latest)]
    assert "LightFM" in idx[str(rec)]


def test_default_paths_include_latest():
    names = [p.name for p in resume_index.default_resume_paths()]
    assert "Adarsh_Bansal_ML_GenAI_Agentic_AI_Latest.docx" in names
    assert any(n.endswith(".pdf") for n in names)


def test_relative_index_keys_match_latest_setting(tmp_path):
    from v2.config import SETTINGS
    idx = resume_index.relative_index([ROOT / SETTINGS.latest_resume], cache_path=tmp_path / "c.json")
    assert list(idx) == [SETTINGS.latest_resume]


def test_taxonomy_edit_invalidates_cache(tmp_path, monkeypatch):
    p = _mini(tmp_path)
    c = tmp_path / "c.json"
    tax = tmp_path / "tax.json"
    tax.write_text('{"a": 1}', encoding="utf-8")
    monkeypatch.setattr(resume_index, "TAXONOMY_PATH", tax)
    calls = []
    real = resume_index.extract_text
    monkeypatch.setattr(resume_index, "extract_text", lambda x: calls.append(x) or real(x))
    build_index([p], c)
    build_index([p], c)
    assert len(calls) == 1
    tax.write_text('{"a": 2}', encoding="utf-8")
    build_index([p], c)
    assert len(calls) == 2


def test_corrupt_resume_skipped_not_fatal(tmp_path, caplog):
    good = _mini(tmp_path)
    bad = tmp_path / "bad.docx"
    bad.write_bytes(b"not a zip")
    missing = tmp_path / "gone.pdf"
    idx = build_index([bad, good, missing], tmp_path / "c.json")
    assert list(idx) == [str(good)]
    assert "bad.docx" in caplog.text
