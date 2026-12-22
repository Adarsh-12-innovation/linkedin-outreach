import dataclasses
from datetime import datetime, timedelta, timezone
from pathlib import Path

import pytest

from v2.config import SETTINGS
from v2.plan import Action, plan_actions, created_today_count, is_duplicate, normalize_domains
from v2.publish import resume_url

ROOT = Path(__file__).resolve().parent.parent
LATEST = "resumes/Adarsh_Bansal_ML_GenAI_Agentic_AI_Latest.docx"
S = dataclasses.replace(SETTINGS, latest_resume=LATEST, fit_threshold=60)
NOW = datetime(2026, 12, 11, 6, 0, tzinfo=timezone.utc)
IDX = {LATEST: {"Python", "RAG"}, "spec.pdf": {"Python"}}
APPROVED = {"Kafka": {"approved": True, "phrase": None, "project": None}}
EVID = {"RAG": "Built hybrid RAG", "Python": "Python everywhere"}
URL_LATEST = resume_url(LATEST, S.resume_url_prefix)


def lead(**kw):
    base = {"post_urn": "urn:li:activity:7100000000001",
            "post_url": "https://www.linkedin.com/feed/update/urn:li:activity:7100000000001",
            "full_content": "Contract remote GenAI engineer.\nMust have: Python, RAG\nMail jane@acme.com",
            "poster_name": "Jane Doe", "poster_email": "jane@acme.com", "poster_phone": None,
            "role_title": "GenAI Engineer", "contract_type": "Contract", "location": "Remote",
            "fit_score": 80, "core_skills": ["Python", "RAG"], "source": "linkedin"}
    base.update(kw)
    return base


def empty_history():
    return {"contacted_urns": [], "contacted_emails": [], "contacted_details": []}


def run(leads, tmp_path, history=None, publish=lambda p: False, excluded=(), variants=None):
    return plan_actions(leads, history or empty_history(), IDX, APPROVED, EVID, variants or {}, 0,
                        NOW, S, publish=publish, excluded_domains=list(excluded),
                        generated_dir=tmp_path / "dry")


def test_happy_path_send(tmp_path):
    [a] = run([lead()], tmp_path)
    assert isinstance(a, Action)
    assert a.kind == "send" and a.to == "jane@acme.com"
    assert a.attach == LATEST and a.resume_url == URL_LATEST
    assert URL_LATEST in a.body and a.subject.startswith("GenAI Engineer")
    assert a.route_reason and a.tailor.action == "use"


def test_low_fit_skipped(tmp_path):
    [a] = run([lead(fit_score=55)], tmp_path)
    assert a.kind == "skip" and a.skip_reason == "low_fit"


def test_recent_recipient_reengages_in_thread(tmp_path):
    h = empty_history()
    h["contacted_details"].append({"email": "Jane@acme.com", "thread_id": "t1", "message_id": "m1",
                                   "timestamp": (NOW - timedelta(days=2)).isoformat()})
    [a] = run([lead()], tmp_path, history=h)
    assert a.kind == "reengage" and a.thread_id == "t1"
    assert URL_LATEST in a.body


def test_phone_only_lead(tmp_path):
    [a] = run([lead(poster_email=None, poster_phone="+919876543210")], tmp_path)
    assert a.kind == "phone_only" and a.to is None
    assert URL_LATEST in a.whatsapp


def test_no_contact_is_listed_for_manual_apply(tmp_path):
    [a] = run([lead(poster_email=None, poster_phone=None)], tmp_path)
    assert a.kind == "manual" and a.to is None


def test_create_with_failed_publish_falls_back_to_latest(tmp_path):
    content = "Contract remote GenAI engineer.\nMust have: Python, RAG, Kafka\nMail jane@acme.com"
    gen = ROOT / "resumes" / "generated"
    before = set(gen.glob("*")) if gen.exists() else set()
    [a] = run([lead(full_content=content, core_skills=["Python", "RAG", "Kafka"])], tmp_path)
    assert a.tailor.action == "create"
    assert a.attach == LATEST and a.resume_url == URL_LATEST
    assert list((tmp_path / "dry").glob("*.docx"))  # variant built in the dry-run dir only
    after = set(gen.glob("*")) if gen.exists() else set()
    assert after == before


def test_create_with_successful_publish_links_variant(tmp_path):
    content = "Contract remote GenAI engineer.\nMust have: Python, RAG, Kafka\nMail jane@acme.com"
    pushed = []
    [a] = run([lead(full_content=content)], tmp_path, publish=lambda p: pushed.append(p) or True)
    assert a.tailor.action == "create" and pushed
    assert a.attach.endswith(".docx") and a.attach != LATEST
    assert Path(a.attach).name in a.resume_url
    assert a.attach_name == "Adarsh_Bansal_GenAIEngineer_Resume.docx"


def test_hn_duplicate_exact_string(tmp_path):
    h = empty_history()
    h["contacted_urns"].append("hn:123")
    [a] = run([lead(post_urn="hn:123", source="hn")], tmp_path, history=h)
    assert a.kind == "skip" and a.skip_reason == "duplicate"


def test_hn_id_not_matched_by_numeric_regex():
    h = {"contacted_urns": ["urn:li:activity:7000000000001"]}
    assert not is_duplicate({"post_urn": "hn:7000000000001", "source": "hn"}, h)


def test_linkedin_duplicate_across_urn_formats(tmp_path):
    h = empty_history()
    h["contacted_urns"].append("urn:li:ugcPost:7100000000001")
    [a] = run([lead()], tmp_path, history=h)
    assert a.kind == "skip" and a.skip_reason == "duplicate"


def test_same_post_twice_in_one_run(tmp_path):
    a, b = run([lead(), lead()], tmp_path)
    assert a.kind == "send" and b.kind == "skip" and b.skip_reason == "duplicate"


def test_same_recipient_twice_in_one_run(tmp_path):
    a, b = run([lead(), lead(post_urn="urn:li:activity:7100000000002")], tmp_path)
    assert a.kind == "send" and b.kind == "skip" and b.skip_reason == "recipient_in_run"


def test_excluded_domain(tmp_path):
    [a] = run([lead()], tmp_path, excluded=["acme.com"])
    assert a.kind == "skip" and a.skip_reason == "excluded_domain"


@pytest.mark.parametrize("raw", [
    "acme.com", "@acme.com", "x.com, @acme.com", "['@x.com','@acme.com']", '["acme.com"]', " 'ACME.com' ",
])
def test_excluded_domain_accepts_common_formats(tmp_path, raw):
    [a] = run([lead()], tmp_path, excluded=normalize_domains(raw))
    assert a.kind == "skip" and a.skip_reason == "excluded_domain"


def test_normalize_domains():
    assert normalize_domains("['@a.com','@b.com']") == ["a.com", "b.com"]
    assert normalize_domains("") == [] and normalize_domains(None) == []
    assert normalize_domains(["@A.com", "a.com"]) == ["a.com"]


@pytest.mark.parametrize("kw", [
    {"poster_email": "jane@talent.mercor.com",
     "full_content": "Contract remote GenAI engineer. Mail jane@talent.mercor.com"},
    {"full_content": "Contract remote GenAI engineer via Turing. Mail jane@acme.com"},
    {"full_content": "micro1 is hiring a contract GenAI engineer. jane@acme.com"},
])
def test_marketplace_skipped(tmp_path, kw):
    [a] = run([lead(**kw)], tmp_path)
    assert a.kind == "skip" and a.skip_reason == "marketplace"


def test_outlier_detection_is_not_marketplace(tmp_path):
    [a] = run([lead(full_content="Contract remote ML engineer for outlier detection. jane@acme.com")],
              tmp_path)
    assert a.kind == "send"


def test_created_today_count(tmp_path):
    today = datetime.now().astimezone()
    old = (today - timedelta(days=3)).isoformat()
    (tmp_path / "index.json").write_text(
        '{"a": {"file": "x", "created": "%s"}, "b": {"file": "y", "created": "%s"}}'
        % (today.isoformat(), old), encoding="utf-8")
    assert created_today_count(tmp_path, today.date()) == 1


def test_reengage_skipped_when_contacted_within_an_hour(tmp_path):
    h = empty_history()
    h["contacted_details"].append({"email": "jane@acme.com", "thread_id": "t1", "message_id": "m1",
                                   "timestamp": (NOW - timedelta(minutes=20)).isoformat()})
    [a] = run([lead()], tmp_path, history=h)
    assert a.kind == "skip" and a.skip_reason == "recent_contact"


@pytest.mark.parametrize("text", ["passes the Turing test", "Turing Award winner", "Turing complete DSL",
                                  "like a Turing machine", "inspired by Alan Turing"])
def test_turing_phrases_are_not_marketplace(tmp_path, text):
    [a] = run([lead(full_content=f"Contract remote GenAI engineer, {text}. jane@acme.com")], tmp_path)
    assert a.kind == "send"


def test_generated_variant_of_other_role_family_not_routed(tmp_path):
    ds = "resumes/generated/Adarsh_Bansal_DataScientist_abc123.docx"
    idx = {LATEST: {"Python"}, ds: {"Python", "Kafka"}}
    variants = {"Kafka#Data Scientist": {"file": ds}}
    content = "Contract remote role.\nMust have: Python, Kafka\nMail jane@acme.com"
    [a] = plan_actions([lead(full_content=content, role_title="Senior GenAI Engineer",
                             core_skills=["Python", "Kafka"])],
                       empty_history(), idx, APPROVED, EVID, variants, 0, NOW, S,
                       publish=lambda p: False, generated_dir=tmp_path / "dry",
                       create=lambda *a, **k: tmp_path / "dry" / "x.docx")
    assert a.kind == "send"
    assert a.attach != ds and ds not in a.route_reason
    assert a.attach == LATEST


def test_generated_variant_of_same_role_family_still_routed(tmp_path):
    gv = "resumes/generated/Adarsh_Bansal_GenAIEngineer_abc123.docx"
    idx = {LATEST: {"Python"}, gv: {"Python", "Kafka"}}
    variants = {"Kafka#GenAI Engineer": {"file": gv}}
    content = "Contract remote role.\nMust have: Python, Kafka\nMail jane@acme.com"
    [a] = plan_actions([lead(full_content=content, role_title="Senior GenAI Engineer",
                             core_skills=["Python", "Kafka"])],
                       empty_history(), idx, APPROVED, EVID, variants, 0, NOW, S,
                       publish=lambda p: False, generated_dir=tmp_path / "dry")
    assert a.attach == gv


# --------------------------------------------------- multi-docx base + LLM rewrite (Task 18)
CONV = "resumes/Adarsh_Bansal_GenAI_Conversational_AI_Engineer.docx"
KAFKA_JD = "Contract remote GenAI engineer.\nMust have: Python, RAG, Kafka\nMail jane@acme.com"


def _etl_rewrite_response(prompt):
    import json
    from v2.rewrite import bullets_by_project
    b = next(x for x in bullets_by_project(ROOT / LATEST) if x["text"].startswith("Built Spark-based ETL"))
    assert b["text"] in prompt
    new = b["text"].replace("Built Spark-based ETL pipelines", "Built Spark and Kafka streaming ETL pipelines", 1)
    return json.dumps([{"original": b["text"], "rewritten": new, "skills": ["Kafka"]}])


def test_routed_root_docx_is_tailoring_base(tmp_path):
    idx = {LATEST: {"Python"}, CONV: {"Python", "RAG"}}
    seen = {}

    def fake_create(base, added, rf, spelling, out_dir, approved):
        seen["base"] = Path(base).name
        out = Path(out_dir) / "v.docx"
        out.parent.mkdir(parents=True, exist_ok=True)
        out.write_bytes(b"x")
        return out

    [a] = plan_actions([lead(full_content=KAFKA_JD)], empty_history(), idx, APPROVED, EVID, {}, 0, NOW, S,
                       publish=lambda p: False, generated_dir=tmp_path / "dry", create=fake_create)
    assert a.tailor.action == "create" and a.tailor.base == CONV and seen["base"] == Path(CONV).name
    assert a.attach == CONV  # unpublished variant falls back to the routed base, not Latest
    from v2.tailor import load_variants
    assert load_variants(tmp_path / "dry") == {}


def test_plan_records_rewrites_and_rewrites_before_publish(tmp_path):
    import docx
    published = []

    def publish(p):
        published.append("\n".join(x.text for x in docx.Document(str(p)).paragraphs))
        return False  # dry run: nothing pushed

    [a] = plan_actions([lead(full_content=KAFKA_JD)], empty_history(), IDX, APPROVED, EVID, {}, 0, NOW, S,
                       publish=publish, generated_dir=tmp_path / "dry", call_llm=_etl_rewrite_response)
    assert a.tailor.action == "create" and len(a.rewrites) == 1
    after = a.rewrites[0]["after"]
    assert "Kafka streaming ETL" in after and a.rewrites[0]["project"].startswith("Banking Document Lakehouse")
    assert after in published[0]
    [v] = list((tmp_path / "dry").glob("*.docx"))  # dry run still rewrites into the dry-run dir
    assert after in [p.text for p in docx.Document(str(v)).paragraphs]
    from v2.plan import action_dict
    assert action_dict(a)["rewrites"] == a.rewrites


def test_plan_without_llm_keeps_keyword_only(tmp_path):
    [a] = plan_actions([lead(full_content=KAFKA_JD)], empty_history(), IDX, APPROVED, EVID, {}, 0, NOW, S,
                       publish=lambda p: False, generated_dir=tmp_path / "dry",
                       call_llm=lambda p: "")
    assert a.tailor.action == "create" and a.rewrites == []


def test_same_phone_twice_in_run_queued_once(tmp_path):
    a, b = run([lead(post_urn="urn:li:activity:7100000000001", poster_email=None, poster_phone="+91 91135 73214"),
                lead(post_urn="urn:li:activity:7100000000002", poster_email=None, poster_phone="9113573214")],
               tmp_path)
    assert a.kind == "phone_only"
    assert b.kind == "skip" and b.skip_reason == "phone_in_run"


def test_fit_just_below_threshold_skipped(tmp_path):  # S uses fit_threshold=60
    [a] = run([lead(fit_score=59)], tmp_path)
    assert a.kind == "skip" and a.skip_reason == "low_fit"
    [b] = run([lead(fit_score=60)], tmp_path)
    assert b.kind == "send"


def test_tailor_blocked_for_non_ai_titles():
    from v2.plan import tailor_allowed
    assert not tailor_allowed("Principal Data Architect – GCP | Agentic AI")
    assert not tailor_allowed("Salesforce Solution Architect / Consultant")
    assert not tailor_allowed("Java Full Stack Developer (AI-powered platform)")
    assert tailor_allowed("AI & Full Stack Engineer") and tailor_allowed("Senior GenAI Engineer")
    assert tailor_allowed("Data Scientist (Demand Forecasting)")


def test_bench_only_post_skipped(tmp_path):
    [a] = run([lead(full_content="Contract ML engineer, remote. Candidates must be currently on the bench.")],
              tmp_path)
    assert a.kind == "skip" and a.skip_reason == "bench_only"


def test_special_application_post_goes_to_manual(tmp_path):
    [a] = run([lead(full_content="Contract GenAI engineer, remote. Email jane@acme.com with a screen recording "
                                 "of something you built.")], tmp_path)
    assert a.kind == "manual" and "screen recording" in a.note and "jane@acme.com" in a.note


def test_llm_opener_goes_into_body_and_template_without_it(tmp_path):
    import json
    para = ("At Docusign I architected a multi-agent RAG framework with CrewAI, FastAPI and LiteLLM, and at "
            "Brane Enterprises I built a LangGraph ReAct agent over PostgreSQL and RAG for real-time querying.")
    [a] = plan_actions([lead()], empty_history(), IDX, APPROVED, EVID, {}, 0, NOW, S, publish=lambda p: False,
                       generated_dir=tmp_path / "dry", call_llm=lambda p: json.dumps({"opener": para}))
    assert a.kind == "send" and a.opener == para and para in a.body
    assert a.body.index(para) < a.body.index("Why I'm a fit:")
    [b] = plan_actions([lead()], empty_history(), IDX, APPROVED, EVID, {}, 0, NOW, S, publish=lambda p: False,
                       generated_dir=tmp_path / "dry2",
                       call_llm=lambda p: json.dumps({"opener": para + " Also ran Kafka clusters."}))
    assert b.opener is None and "Kafka clusters" not in b.body


def test_open_to_work_post_skipped(tmp_path):
    [a] = run([lead(full_content="Open to Work | Senior AI Engineer | 100% Remote\nI'm currently exploring new "
                                 "remote opportunities. Email: jane@acme.com")], tmp_path)
    assert a.kind == "skip" and a.skip_reason == "open_to_work"
