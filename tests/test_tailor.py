import re
import shutil
from pathlib import Path

import docx
import pytest

from v2.resume_index import build_index
from v2.router import RouteResult
from v2.skills import JDSkills
from v2.tailor import decide, create_variant, load_variants, save_variant, role_family, attachment_name, make_key

ROOT = Path(__file__).resolve().parent.parent
LATEST = ROOT / "resumes" / "Adarsh_Bansal_ML_GenAI_Agentic_AI_Latest.docx"
APPROVED = {"Kafka": {"approved": True, "phrase": None, "project": None},
            "Airflow": {"approved": True, "phrase": None, "project": None}}
LAT = "latest.docx"


def mk(missing, file=LAT, cov=0.5):
    return RouteResult(file=file, score=0.5, core_cov=cov, missing_core=list(missing))


def jd(core):
    return JDSkills(weights={c: 1.0 for c in core}, core=set(core))


IDX = {LAT: {"Python"}}


def test_use_when_nothing_approved():
    d = decide(mk(["Kafka"]), jd({"Python", "Kafka"}), IDX, {"Kafka": {"approved": False}}, {}, 0, LAT, None)
    assert d.action == "use" and d.not_added == ["Kafka"] and d.file == LAT


def test_create_when_core_missing_and_approved():
    d = decide(mk(["Kafka"]), jd({"Python", "Kafka"}), IDX, APPROVED, {}, 0, LAT, None)
    assert d.action == "create" and d.added == ["Kafka"]


def test_reuse_superset_variant():
    v = {make_key(["Kafka", "Airflow"], None, LAT): {"file": "g/x.docx"}}
    d = decide(mk(["Kafka"]), jd({"Python", "Kafka"}), IDX, APPROVED, v, 0, LAT, None)
    assert d.action == "reuse" and d.file == "g/x.docx"


def test_reuse_requires_same_role_family():
    v = {make_key(["Kafka"], "AI Engineer", LAT): {"file": "g/x.docx"}}
    d = decide(mk(["Kafka"]), jd({"Python", "Kafka"}), IDX, APPROVED, v, 0, LAT, "GenAI Engineer")
    assert d.action == "create"


def test_reuse_rejects_too_many_extras():
    v = {make_key(["Kafka", "A", "B", "C"], None, LAT): {"file": "g/x.docx"}}
    d = decide(mk(["Kafka"]), jd({"Python", "Kafka"}), IDX, APPROVED, v, 0, LAT, None)
    assert d.action == "create"


def test_cap_blocks_creation():
    d = decide(mk(["Kafka"]), jd({"Python", "Kafka"}), IDX, APPROVED, {}, 5, LAT, None)
    assert d.action == "use"


def test_specialist_pdf_kept_when_tie():
    idx = {LAT: {"Python"}, "REC.pdf": {"Python", "Kafka"}}
    d = decide(mk(["Kafka"], file="REC.pdf", cov=1.0), jd({"Python", "Kafka"}), idx, APPROVED, {}, 0, LAT, None)
    assert d.action == "use" and d.file == "REC.pdf"


@pytest.fixture
def base(tmp_path):
    p = tmp_path / "latest.docx"
    shutil.copy(LATEST, p)
    return p


def _line(d, prefix):
    return next(p for p in d.paragraphs if p.text.startswith(prefix))


def test_create_variant_adds_to_right_line(base, tmp_path):
    before = docx.Document(str(base))
    b_bold = _line(before, "Data Platforms & Architecture:").runs[0].bold
    out = create_variant(base, ["Kafka"], None, {}, tmp_path / "gen")
    d = docx.Document(str(out))
    line = _line(d, "Data Platforms & Architecture:")
    assert line.text.endswith(", Kafka")
    assert line.runs[0].bold == b_bold
    assert "Also hands-on with Kafka." in "\n".join(p.text for p in d.paragraphs)
    assert out.parent == tmp_path / "gen"


def test_summary_title_swap(base, tmp_path):
    out = create_variant(base, ["Kafka"], "GenAI Engineer", {}, tmp_path / "gen")
    d = docx.Document(str(out))
    i = next(i for i, p in enumerate(d.paragraphs) if p.text == "Professional Summary")
    assert re.match(r"GenAI Engineer with \d+\+? years", d.paragraphs[i + 1].text)  # live experience refresh


def test_alias_not_duplicated(base, tmp_path):
    b = _line(docx.Document(str(base)), "Agent Frameworks & Platforms:").text
    out = create_variant(base, ["Hugging Face"], None, {"Hugging Face": "Hugging Face"}, tmp_path / "gen")
    assert _line(docx.Document(str(out)), "Agent Frameworks & Platforms:").text == b


def test_evidence_phrase(base, tmp_path):
    ap = {"Kafka": {"approved": True, "phrase": "built Kafka ingestion", "project": "Banking Document Lakehouse"}}
    out = create_variant(base, ["Kafka"], None, {}, tmp_path / "gen", approved=ap)
    d = docx.Document(str(out))
    hits = [p for p in d.paragraphs if "; built Kafka ingestion" in p.text]
    assert len(hits) == 1 and "; built Kafka ingestion" in hits[0].text[-40:] and ".;" not in hits[0].text


def test_variant_reindexed(base, tmp_path):
    out = create_variant(base, ["Kafka"], None, {}, tmp_path / "gen")
    assert "Kafka" in build_index([out], cache_path=tmp_path / "c.json")[str(out)]


def test_variants_roundtrip(tmp_path):
    assert load_variants(tmp_path / "g") == {}
    save_variant(tmp_path / "g", "Kafka#", Path("a.docx"))
    v = load_variants(tmp_path / "g")
    assert v["Kafka#"]["file"] == "a.docx" and v["Kafka#"]["uses"] == 0


def test_role_family_and_attachment():
    assert role_family("Senior GenAI Engineer") == "GenAI Engineer"
    assert role_family("Data Scientist - NLP") == "Data Scientist"
    assert role_family("Agentic AI Engineer") == "Agentic AI Engineer"
    assert role_family("Machine Learning Engineer") == "ML Engineer"
    assert role_family("AI Engineer") == "AI Engineer"
    assert role_family("Data Engineer") == "Data Engineer"
    assert role_family("Accountant") is None and role_family(None) is None
    assert attachment_name("GenAI Engineer") == "Adarsh_Bansal_GenAIEngineer_Resume.docx"
    assert attachment_name(None) == "Adarsh_Bansal_AI_ML_Resume.docx"


def _mem_doc(texts, tmp_path):
    d = docx.Document()
    d.add_paragraph("Data Platforms & Architecture: Spark")
    d.add_paragraph("Professional Summary")
    p = d.add_paragraph()
    for t in texts:
        p.add_run(t)
    path = tmp_path / "mem.docx"
    d.save(str(path))
    return path


def _summary(path):
    d = docx.Document(str(path))
    return d.paragraphs[2].text


def test_swap_single_run_keeps_tail(tmp_path):
    src = _mem_doc(["ML Engineer with 7+ years of experience."], tmp_path)
    out = create_variant(src, ["Kafka"], "GenAI Engineer", {}, tmp_path / "gen")
    assert _summary(out).startswith("GenAI Engineer with 7+ years of experience.")


def test_swap_cuts_at_marker_not_earlier_with(tmp_path):
    src = _mem_doc(["Engineer with passion", " with 7+ years of work."], tmp_path)
    out = create_variant(src, ["Kafka"], "AI Engineer", {}, tmp_path / "gen")
    assert _summary(out).startswith("AI Engineer with 7+ years of work.")
    src = _mem_doc(["Engineer with passion with 7+ years of work."], tmp_path)
    out = create_variant(src, ["Kafka"], "AI Engineer", {}, tmp_path / "gen2")
    assert _summary(out).startswith("AI Engineer with 7+ years of work.")


def test_swap_skipped_without_marker_but_sentence_appended(tmp_path):
    src = _mem_doc(["Seasoned ML person."], tmp_path)
    out = create_variant(src, ["Kafka"], "AI Engineer", {}, tmp_path / "gen")
    assert _summary(out) == "Seasoned ML person. Also hands-on with Kafka."


def test_evidence_no_double_punctuation(tmp_path):
    d = docx.Document()
    d.add_paragraph("Data Platforms & Architecture: Spark")
    d.add_paragraph("Project Name: Foo Platform")
    d.add_paragraph("Responsibilities:")
    d.add_paragraph("Built a long enough bullet describing the pipeline work done for the client here.")
    path = tmp_path / "e.docx"
    d.save(str(path))
    ap = {"Kafka": {"approved": True, "phrase": "used Kafka", "project": "Foo Platform"}}
    out = create_variant(path, ["Kafka"], None, {}, tmp_path / "gen", approved=ap)
    t = docx.Document(str(out)).paragraphs[3].text
    assert t.endswith("here; used Kafka.") and ".;" not in t


def test_create_from_latest_adds_latest_gaps_not_routed_gaps():
    # routed REC.pdf has Kafka; Latest lacks both Kafka and Airflow -> the Latest-based variant needs both
    idx = {LAT: {"Python"}, "REC.pdf": {"Python", "Kafka"}}
    core = {"Python", "Kafka", "Airflow"}
    d = decide(mk(["Airflow"], file="REC.pdf", cov=2 / 3), jd(core), idx, APPROVED, {}, 0, LAT, None)
    assert d.action == "create" and d.added == ["Airflow", "Kafka"]


def test_create_from_latest_skips_unapproved_latest_gaps():
    idx = {LAT: {"Python"}, "REC.pdf": {"Python", "Spark"}}
    core = {"Python", "Spark", "Kafka"}
    d = decide(mk(["Kafka"], file="REC.pdf", cov=2 / 3), jd(core), idx, APPROVED, {}, 0, LAT, None)
    # Latest + Kafka = 2/3, not better than REC.pdf -> keep the routed file
    assert d.action == "use" and d.file == "REC.pdf"


# ------------------------------------------------------------ multi-docx bases (Task 18)
CONV = "conv.docx"


def test_base_routed_root_docx_is_the_base():
    idx = {LAT: {"Python"}, CONV: {"Python", "Lex"}}
    d = decide(mk(["Kafka"], file=CONV, cov=0.5), jd({"Python", "Kafka"}), idx, APPROVED, {}, 0, LAT, None,
               base=CONV)
    assert d.action == "create" and d.file == CONV and d.base == CONV and d.added == ["Kafka"]


def test_base_defaults_from_routed_file():
    from v2.tailor import tailor_base
    assert tailor_base(CONV, LAT, resume_dir="") == CONV
    assert tailor_base("resumes/" + CONV, LAT) == "resumes/" + CONV
    assert tailor_base("REC.pdf", LAT) == LAT
    assert tailor_base("resumes/generated/Adarsh_Bansal_X_abcdef.docx", LAT) == LAT
    d = decide(mk(["Kafka"], file="REC.pdf", cov=0.5), jd({"Python", "Kafka"}),
               {LAT: {"Python"}, "REC.pdf": {"Python"}}, APPROVED, {}, 0, LAT, None)
    assert d.base == LAT and d.file == LAT


def test_projected_coverage_uses_base_index():
    # Conversational base already has Kafka; only Airflow needs adding
    idx = {LAT: {"Python"}, CONV: {"Python", "Kafka"}}
    core = {"Python", "Kafka", "Airflow"}
    d = decide(mk(["Airflow"], file=CONV, cov=2 / 3), jd(core), idx, APPROVED, {}, 0, LAT, None, base=CONV)
    assert d.action == "create" and d.added == ["Airflow"]


def test_variant_key_includes_base_and_reuse_requires_same_base():
    k = make_key(["Kafka"], "GenAI Engineer", LAT)
    assert k == "latest|Kafka#GenAI Engineer"
    v = {make_key(["Kafka"], None, CONV): {"file": "g/conv_kafka.docx"}}
    d = decide(mk(["Kafka"]), jd({"Python", "Kafka"}), IDX, APPROVED, v, 0, LAT, None, base=LAT)
    assert d.action == "create"
    d2 = decide(mk(["Kafka"], file=CONV), jd({"Python", "Kafka"}), {**IDX, CONV: {"Python"}}, APPROVED, v, 0,
                LAT, None, base=CONV)
    assert d2.action == "reuse" and d2.file == "g/conv_kafka.docx"


def test_variant_filename_differs_per_base(tmp_path):
    a, b = tmp_path / "a.docx", tmp_path / "b.docx"
    shutil.copy(LATEST, a)
    shutil.copy(LATEST, b)
    out_a = create_variant(a, ["Kafka"], None, {}, tmp_path / "gen")
    out_b = create_variant(b, ["Kafka"], None, {}, tmp_path / "gen")
    assert out_a != out_b


# ------------------------------------------------------------- Task 20: resumes/ folder
def test_tailor_base_files_directly_in_resume_dir():
    from v2.tailor import tailor_base
    lat = "resumes/Adarsh_Bansal_ML_GenAI_Agentic_AI_Latest.docx"
    assert tailor_base("resumes/Conv.docx", lat) == "resumes/Conv.docx"
    assert tailor_base(r"resumes\Conv.docx", lat) == "resumes/Conv.docx"
    assert tailor_base("resumes/generated/Adarsh_Bansal_X_abcdef.docx", lat) == lat
    assert tailor_base("resumes/A.pdf", lat) == lat
    assert tailor_base("resumes/~$Conv.docx", lat) == lat
    assert tailor_base("Conv.docx", lat) == lat  # root files are no longer bases


def test_variant_key_uses_base_stem_from_resumes_dir():
    k = make_key(["Kafka"], "GenAI Engineer", "resumes/Adarsh_Bansal_GenAI_Conversational_AI_Engineer.docx")
    assert k.startswith("Adarsh_Bansal_GenAI_Conversational_AI_Engineer|Kafka")
