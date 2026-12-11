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
    latest = ROOT / "resumes" / "Adarsh_Bansal_ML_GenAI_Agentic_AI_Latest.docx"
    rec = ROOT / "resumes" / "Adarsh_Bansal_CV_2026_CTM_REC.pdf"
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


def test_default_paths_include_every_root_docx_and_skip_temp(tmp_path, monkeypatch):
    (tmp_path / "resumes").mkdir()
    for n in ("A.pdf", "Adarsh_Bansal_Latest.docx", "Adarsh_Bansal_Conv.docx", "~$Adarsh_Bansal_Latest.docx",
              "Cover_Letter.docx"):
        (tmp_path / "resumes" / n).write_bytes(b"x")
    monkeypatch.setattr(resume_index, "ROOT", tmp_path)
    import dataclasses
    monkeypatch.setattr(resume_index, "SETTINGS", dataclasses.replace(
        resume_index.SETTINGS, resume_dir="resumes", latest_resume="resumes/Adarsh_Bansal_Latest.docx"))
    names = [p.name for p in resume_index.default_resume_paths()]
    assert names.count("Adarsh_Bansal_Latest.docx") == 1 and "Adarsh_Bansal_Conv.docx" in names and "A.pdf" in names
    assert not any(n.startswith("~$") for n in names)
    assert [p.name for p in resume_index.root_docx_paths()] == ["Adarsh_Bansal_Conv.docx", "Adarsh_Bansal_Latest.docx"]


def test_root_docx_glob_is_configurable(tmp_path, monkeypatch):
    (tmp_path / "resumes").mkdir()
    for n in ("Adarsh_Bansal_A.docx", "Other_B.docx", "~$Other_C.docx"):
        (tmp_path / "resumes" / n).write_bytes(b"x")
    monkeypatch.setattr(resume_index, "ROOT", tmp_path)
    import dataclasses
    monkeypatch.setattr(resume_index, "SETTINGS", dataclasses.replace(
        resume_index.SETTINGS, resume_dir="resumes", latest_resume="missing.docx", resume_docx_glob="Other_*.docx"))
    assert [p.name for p in resume_index.root_docx_paths()] == ["Other_B.docx"]


def test_resume_docx_glob_env(monkeypatch):
    monkeypatch.setenv("V2_RESUME_DOCX_GLOB", "CV_*.docx")
    from v2.config import Settings
    assert Settings().resume_docx_glob == "CV_*.docx"
    monkeypatch.delenv("V2_RESUME_DOCX_GLOB")
    assert Settings().resume_docx_glob == "Adarsh_Bansal_*.docx"


def test_default_paths_include_conversational_docx():
    names = [p.name for p in resume_index.default_resume_paths()]
    assert "Adarsh_Bansal_GenAI_Conversational_AI_Engineer.docx" in names


# ------------------------------------------------------------- Task 20: resumes/ folder
def test_pool_globs_resume_dir_not_root(tmp_path, monkeypatch):
    rd = tmp_path / "resumes"
    (rd / "generated").mkdir(parents=True)
    for n in ("resumes/A B.pdf", "resumes/Adarsh_Bansal_Latest.docx", "resumes/Adarsh_Bansal_Conv.docx",
              "resumes/~$Adarsh_Bansal_Conv.docx", "resumes/generated/Adarsh_Bansal_X_abcdef.docx",
              "stray.pdf", "Adarsh_Bansal_Root.docx"):
        (tmp_path / n).write_bytes(b"x")
    monkeypatch.setattr(resume_index, "ROOT", tmp_path)
    import dataclasses
    monkeypatch.setattr(resume_index, "SETTINGS", dataclasses.replace(
        resume_index.SETTINGS, resume_dir="resumes", latest_resume="resumes/Adarsh_Bansal_Latest.docx"))
    rel = [p.relative_to(tmp_path).as_posix() for p in resume_index.default_resume_paths()]
    assert rel == ["resumes/A B.pdf", "resumes/Adarsh_Bansal_Conv.docx", "resumes/Adarsh_Bansal_Latest.docx",
                   "resumes/generated/Adarsh_Bansal_X_abcdef.docx"]


def test_resume_dir_settings(monkeypatch):
    from v2.config import Settings
    s = Settings()
    assert s.resume_dir == "resumes"
    assert s.latest_resume == "resumes/Adarsh_Bansal_ML_GenAI_Agentic_AI_Latest.docx"
    monkeypatch.setenv("V2_RESUME_DIR", "cv")
    assert Settings().resume_dir == "cv"


def test_real_pool_lives_in_resumes():
    rel = [p.relative_to(ROOT).as_posix() for p in resume_index.default_resume_paths()]
    assert "resumes/Adarsh_Bansal_ML_GenAI_Agentic_AI_Latest.docx" in rel
    assert "resumes/Adarsh_Bansal_GenAI_Conversational_AI_Engineer.docx" in rel
    assert "resumes/Adarsh Bansal_CV_2026.pdf" in rel
    assert all(r.startswith("resumes/") for r in rel)
    assert len(rel) == len(set(rel))
