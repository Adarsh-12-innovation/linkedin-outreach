import json
import shutil
from pathlib import Path

import docx
import pytest

from v2 import rewrite as rw
from v2.tailor import create_variant

ROOT = Path(__file__).resolve().parent.parent
LATEST = ROOT / "resumes" / "Adarsh_Bansal_ML_GenAI_Agentic_AI_Latest.docx"
CONV = ROOT / "resumes" / "Adarsh_Bansal_GenAI_Conversational_AI_Engineer.docx"
APPROVED = {"Kafka": {"approved": True, "phrase": None, "project": None},
            "Kubernetes": {"approved": True, "phrase": None, "project": None}}

ETL = ("Built Spark-based ETL pipelines on Databricks for ingesting and transforming large-scale test "
       "banking documents")


@pytest.fixture
def latest(tmp_path):
    p = tmp_path / "latest.docx"
    shutil.copy(LATEST, p)
    return p


def _bullet(path, prefix):
    return next(b for b in rw.bullets_by_project(path) if b["text"].startswith(prefix))


def _kafka_version(text):
    """A plausible rewrite of `text` that mentions Kafka and keeps every number."""
    return text.replace("Built Spark-based ETL pipelines", "Built Spark and Kafka streaming ETL pipelines", 1)


# ------------------------------------------------------------ bullets_by_project
def test_bullets_by_project_latest():
    bs = rw.bullets_by_project(LATEST)
    texts = [b["text"] for b in bs]
    assert any(t.startswith("Architected a multi-agent RAG framework") for t in texts)
    assert not any(t.startswith(("Project Name:", "Responsibilities", "GenAI & Agentic AI:")) for t in texts)
    assert not any(t in ("Data Scientist", "Docusign", "Education") for t in texts)
    etl = next(b for b in bs if b["text"].startswith("Built Spark-based ETL"))
    assert etl["project"] == "Banking Document Lakehouse & Retrieval Pipeline"
    assert etl["company"] == "Ernst & Young LLP"
    d = docx.Document(str(LATEST))
    assert d.paragraphs[etl["index"]].text.strip() == etl["text"]
    assert bs[-1]["text"].startswith("Reduced technical debt by 35%")  # Education is not a job


def test_bullets_by_project_conversational_blank_lines_between_bullets():
    bs = rw.bullets_by_project(CONV)
    fare = [b for b in bs if b["project"].startswith("Airline Fare Reasoning LLM")]
    assert len(fare) == 2 and fare[0]["company"] == "Ernst & Young LLP"
    assert all(b["text"] for b in bs)


# ------------------------------------------------------------------ prompt/parse
def test_build_prompt_contains_bullets_skills_and_rules():
    bs = rw.bullets_by_project(LATEST)
    p = rw.build_prompt(bs, ["Kafka"], ["Python", "Kafka"], "Data Engineer")
    assert "Kafka" in p and ETL in p and "Data Engineer" in p
    assert "JSON" in p and "2" in p


def test_build_prompt_asks_for_skill_usage_not_bare_list():
    bs = rw.bullets_by_project(LATEST)
    p = rw.build_prompt(bs, ["Kafka", "Kubernetes"], ["Kafka"], None)
    low = p.lower()
    assert "how it was used" in low
    assert "consuming kafka streams" in low and "deployed on kubernetes" in low
    assert "not as a bare" in low or "not a bare" in low
    assert "british spelling" in low and "structure" in low


def test_parse_response_tolerant():
    raw = '```json\n[{"original": "a", "rewritten": "b", "skills": ["Kafka"]}]\n```'
    assert rw.parse_response(raw) == [{"original": "a", "rewritten": "b", "skills": ["Kafka"]}]
    assert rw.parse_response('{"rewrites": [{"original": "a", "rewritten": "b"}]}') == \
        [{"original": "a", "rewritten": "b", "skills": []}]


@pytest.mark.parametrize("raw", ["", "nope", "[1, 2", "[{\"original\": 3}]", "{\"x\": 1}", None])
def test_parse_response_garbage(raw):
    assert rw.parse_response(raw) == []


# ---------------------------------------------------------------------- validate
ORIG = "Reduced technical debt by 35% for energy systems through risk identification using Tableau and Power BI."


def test_validate_accepts_good_rewrite():
    good = ("Reduced technical debt by 35% for energy systems through risk identification using Tableau, "
            "Power BI and Kafka event feeds.")
    assert rw.validate(ORIG, good, ["Kafka"]) is None


def test_validate_rejects_missing_skill():
    same_len = ORIG.replace("risk identification", "risk identifications")
    assert "missing" in rw.validate(ORIG, same_len, ["Kafka"])


@pytest.mark.parametrize("bad", [
    ORIG.replace("35%", "40%") + " Kafka",                 # changed number
    ORIG.replace("Power BI.", "Power BI and Kafka across 3 plants."),  # added number
    ORIG.replace("by 35% ", "") + " with Kafka",           # removed number
])
def test_validate_rejects_number_changes(bad):
    assert "number" in rw.validate(ORIG, bad, ["Kafka"])


def test_validate_rejects_length():
    assert "length" in rw.validate(ORIG, "Reduced technical debt by 35% with Kafka.", ["Kafka"])
    long = ORIG[:-1] + ", " + "streaming Kafka telemetry and alerts " * 3 + "."
    assert "length" in rw.validate(ORIG, long, ["Kafka"])
    huge_orig = "x" * 300 + " 35%"
    assert "length" in rw.validate(huge_orig, huge_orig + " via Kafka" + "y" * 20, ["Kafka"])


def test_validate_rejects_newline_and_placeholder():
    assert "newline" in rw.validate(ORIG, ORIG[:-1] + "\nwith Kafka.", ["Kafka"])
    assert "placeholder" in rw.validate(ORIG, ORIG[:-1] + " with Kafka [FILL].", ["Kafka"])


def test_validate_rejects_unapproved_new_skill():
    bad = ORIG.replace("Power BI.", "Power BI, Kafka and Snowflake.")
    assert "unapproved" in rw.validate(ORIG, bad, ["Kafka"])


def test_validate_allows_skill_already_in_docx():
    ok = ORIG.replace("Power BI.", "Power BI, Kafka and Python.")
    assert rw.validate(ORIG, ok, ["Kafka"], doc_text="Python developer") is None


# ------------------------------------------------------------------ apply_rewrites
def _xml(p):
    return p._p.pPr.xml if p._p.pPr is not None else ""


def test_apply_rewrites_keeps_formatting_and_replaces_text(latest):
    b = _bullet(latest, "Built Spark-based ETL")
    new = _kafka_version(b["text"])
    before = docx.Document(str(latest)).paragraphs[b["index"]]
    style, ppr = before.style.name, _xml(before)
    applied = rw.apply_rewrites(latest, [{"original": b["text"], "rewritten": new, "skills": ["Kafka"]}],
                                ["Kafka"])
    assert applied == [{"project": b["project"], "before": b["text"], "after": new}]
    after = docx.Document(str(latest)).paragraphs[b["index"]]
    assert after.text == new
    assert after.style.name == style and _xml(after) == ppr


def test_apply_rewrites_max_two(latest):
    bs = rw.bullets_by_project(latest)
    items = []
    for b in bs:
        if "ETL" in b["text"] or len(items) >= 3:
            continue
        t = b["text"]
        new = (t[:-1] if t.endswith(".") else t) + ", feeding Kafka topics."
        if rw.validate(t, new, ["Kafka"]) is None:
            items.append({"original": t, "rewritten": new, "skills": ["Kafka"]})
    assert len(items) == 3
    applied = rw.apply_rewrites(latest, items, ["Kafka"])
    assert len(applied) == 2
    text = "\n".join(p.text for p in docx.Document(str(latest)).paragraphs)
    assert items[2]["original"] in text


def test_apply_rewrites_skips_invalid_and_unknown(latest):
    b = _bullet(latest, "Built Spark-based ETL")
    items = [{"original": "not a bullet in this resume at all", "rewritten": "x Kafka", "skills": ["Kafka"]},
             {"original": b["text"], "rewritten": b["text"] + " " + "Kafka " * 40, "skills": ["Kafka"]},
             {"original": "Kafka, Python", "rewritten": "Kafka, Python, Kubernetes", "skills": ["Kubernetes"]}]
    before = latest.read_bytes()
    assert rw.apply_rewrites(latest, items, ["Kafka", "Kubernetes"]) == []
    assert latest.read_bytes() == before  # untouched: not even re-saved


def test_apply_rewrites_rejects_skill_not_in_added(latest):
    b = _bullet(latest, "Built Spark-based ETL")
    item = {"original": b["text"], "rewritten": _kafka_version(b["text"]), "skills": ["Kafka"]}
    assert rw.apply_rewrites(latest, [item], ["Kubernetes"]) == []


# ------------------------------------------------------------------ rewrite_variant
def _variant(tmp_path, base=LATEST):
    p = tmp_path / "base.docx"
    shutil.copy(base, p)
    return create_variant(p, ["Kafka"], None, {}, tmp_path / "gen", approved=APPROVED)


def _texts(path):
    return [p.text for p in docx.Document(str(path)).paragraphs]


def test_rewrite_variant_llm_failure_keeps_keyword_only(tmp_path):
    out = _variant(tmp_path)
    keyword_only = _texts(out)
    prompts = []
    assert rw.rewrite_variant(out, ["Kafka"], ["Kafka"], "Data Engineer",
                              call_llm=lambda p: prompts.append(p) or "") == []
    assert prompts and _texts(out) == keyword_only


def test_rewrite_variant_garbage_and_exception(tmp_path):
    out = _variant(tmp_path)
    keyword_only = _texts(out)
    assert rw.rewrite_variant(out, ["Kafka"], [], None, call_llm=lambda p: "I cannot do that") == []

    def boom(p):
        raise RuntimeError("quota")
    assert rw.rewrite_variant(out, ["Kafka"], [], None, call_llm=boom) == []
    assert _texts(out) == keyword_only


def test_rewrite_variant_applies_valid(tmp_path):
    out = _variant(tmp_path)
    b = _bullet(out, "Built Spark-based ETL")
    resp = json.dumps([{"original": b["text"], "rewritten": _kafka_version(b["text"]), "skills": ["Kafka"]}])
    applied = rw.rewrite_variant(out, ["Kafka"], ["Kafka"], "Data Engineer", call_llm=lambda p: resp)
    assert len(applied) == 1 and "Kafka streaming ETL" in applied[0]["after"]
    assert _kafka_version(b["text"]) in _texts(out)


def test_rewrite_variant_no_skills_no_call(tmp_path):
    out = _variant(tmp_path)
    assert rw.rewrite_variant(out, [], [], None, call_llm=lambda p: pytest.fail("no call")) == []


# ----------------------------------------------------------- review round 1 probes
BRANE = ("Established ETL and CI/CD pipelines for model retraining and data validation (GitHub Actions, Docker) "
         "and automated data ingestion from client systems via RESTful APIs, reducing cycle time by 10%.")
LAKE = ("Built Spark-based ETL pipelines on Databricks for ingesting and transforming large-scale test banking "
        "documents, organised into Bronze/Silver/Gold Medallion layers on Delta Lake for versioned, "
        "ACID-compliant storage.")
LIVE_KAFKA = ("Built Spark-based ETL pipelines on Databricks for ingesting and transforming large-scale test "
              "banking documents, utilizing Kafka for real-time streaming and organised into Bronze/Silver/Gold "
              "Medallion layers on Delta Lake for versioned, ACID-compliant storage.")
LIVE_K8S = ("Established ETL and CI/CD pipelines for model retraining and data validation using Kubernetes, "
            "GitHub Actions, and Docker while automating data ingestion from client systems via RESTful APIs, "
            "reducing cycle time by 10%.")


@pytest.fixture(scope="module")
def latest_text():
    return "\n".join(p.text for p in docx.Document(str(LATEST)).paragraphs)


def test_live_check_rewrites_still_pass(latest_text):
    assert rw.validate(LAKE, LIVE_KAFKA, ["Kafka"], ["Kafka", "Kubernetes"], latest_text) is None
    assert rw.validate(BRANE, LIVE_K8S, ["Kubernetes"], ["Kafka", "Kubernetes"], latest_text) is None


def test_live_check_american_spelling_now_rejected(latest_text):
    verbatim = LIVE_KAFKA.replace("organised", "organized")  # what the model actually returned
    assert "spelling" in rw.validate(LAKE, verbatim, ["Kafka"], doc_text=latest_text)


@pytest.mark.parametrize("bad", [
    BRANE.replace("pipelines for", "pipelines on Kubernetes across five teams for"),
    BRANE.replace("APIs, reducing", "APIs on Kubernetes, doubling throughput and reducing"),
    BRANE.replace("pipelines for", "pipelines on Kubernetes with twice the throughput for"),
    BRANE.replace("pipelines for", "pipelines on Kubernetes, a many-fold speedup, for"),
])
def test_validate_rejects_number_words(bad, latest_text):
    assert "number word" in rw.validate(BRANE, bad, ["Kubernetes"], doc_text=latest_text)


@pytest.mark.parametrize("bad", [
    BRANE.replace("for model retraining", "on Kubernetes for Goldman Sachs model retraining"),
    BRANE.replace("(GitHub Actions, Docker)", "(GitHub Actions, Docker) on Kubernetes with Argo Workflows and Backstage"),
])
def test_validate_rejects_new_proper_nouns(bad, latest_text):
    assert rw.validate(BRANE, bad, ["Kubernetes"], doc_text=latest_text) is not None


def test_validate_proper_noun_reason():
    bad = BRANE.replace("for model retraining", "on Kubernetes for Goldman Sachs model retraining")
    assert "proper noun" in rw.validate(BRANE, bad, ["Kubernetes"])


def test_validate_rejects_dropped_skill():
    bad = BRANE.replace("(GitHub Actions, Docker)", "(GitHub Actions, Kubernetes)")
    assert "dropped" in rw.validate(BRANE, bad, ["Kubernetes"])


def test_validate_rejects_two_sentences():
    bad = BRANE.replace("APIs, reducing", "APIs on Kubernetes. Reduced") .replace("Reduced cycle", "Reduced cycle")
    assert "sentence" in rw.validate(BRANE, bad, ["Kubernetes"])


def test_validate_rejects_tense_change():
    bad = "Establishing" + BRANE[len("Established"):].replace("pipelines for", "pipelines on Kubernetes for")
    assert "tense" in rw.validate(BRANE, bad, ["Kubernetes"])
    bad2 = "Establishes" + BRANE[len("Established"):].replace("pipelines for", "pipelines on Kubernetes for")
    assert "tense" in rw.validate(BRANE, bad2, ["Kubernetes"])


def test_validate_rejects_ize_for_ise():
    orig = "Optimised retrieval latency for the search service by 20% through careful caching layers."
    bad = "Optimized retrieval latency for the Kafka-backed search service by 20% through caching layers."
    assert "spelling" in rw.validate(orig, bad, ["Kafka"])


def test_apply_rewrites_matches_normalised_original(latest):
    b = _bullet(latest, "Built Spark-based ETL")
    messy = b["text"].replace("Spark-based", "Spark\u2013based").replace(" on ", "\u00a0 on ")
    new = _kafka_version(b["text"])
    applied = rw.apply_rewrites(latest, [{"original": messy, "rewritten": new, "skills": ["Kafka"]}], ["Kafka"])
    assert applied == [{"project": b["project"], "before": b["text"], "after": new}]
    assert docx.Document(str(latest)).paragraphs[b["index"]].text == new


def test_same_look_compares_font_size_name_color(latest):
    from docx.shared import Pt, RGBColor
    d = docx.Document(str(latest))
    b = _bullet(latest, "Built Spark-based ETL")
    runs = d.paragraphs[b["index"]].runs
    assert rw._same_look(runs)
    runs[1].font.size = Pt(14)
    assert not rw._same_look(runs)
    runs[1].font.size = runs[0].font.size
    runs[1].font.name = "Courier New"
    assert not rw._same_look(runs)
    runs[1].font.name = runs[0].font.name
    runs[1].font.color.rgb = RGBColor(0xFF, 0, 0)
    assert not rw._same_look(runs)


def test_tagged_original_from_live_response_is_stripped_and_applied(tmp_path):
    # shape of the real Gemini reply in the round-1 live check: the "[company | project]" prompt tag copied
    out = _variant(tmp_path)
    tag = "[Ernst & Young LLP | Banking Document Lakehouse & Retrieval Pipeline] "
    new = LAKE.replace("on Delta Lake for", "on Delta Lake and orchestrated via Kubernetes for")
    resp = json.dumps([{"original": tag + LAKE, "rewritten": tag + new, "skills": ["Kubernetes"]}])
    assert rw.parse_response(resp) == [{"original": LAKE, "rewritten": new, "skills": ["Kubernetes"]}]
    applied = rw.rewrite_variant(out, ["Kafka", "Kubernetes"], [], None, call_llm=lambda p: resp)
    assert [a["after"] for a in applied] == [new]


def test_round1_live_rewrites_pass(latest_text):
    jpm = ("Engineered an Automated Trading System on AWS utilizing Deep Reinforcement Learning (DRL) for Asset "
           "Wealth Management; built data pipelines for real-time market data ingestion and model retraining, "
           "boosting portfolio returns by 15%.")
    jpm_new = jpm.replace("built data pipelines for real-time market", "built real-time Kafka data pipelines for market")
    lake_new = LAKE.replace("on Delta Lake for", "on Delta Lake and orchestrated via Kubernetes for")
    assert rw.validate(jpm, jpm_new, ["Kafka"], ["Kafka", "Kubernetes"], latest_text) is None
    assert rw.validate(LAKE, lake_new, ["Kubernetes"], ["Kafka", "Kubernetes"], latest_text) is None
