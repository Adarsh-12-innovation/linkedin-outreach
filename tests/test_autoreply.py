import base64
import email
import json
import shutil
from datetime import date, datetime, timedelta, timezone
from pathlib import Path

import pytest

from v2 import autoreply as ar
from v2.autoreply import (Ask, build_reply, detect_asks, load_kb, pending_threads,
                          rate_proposed, run_autoreplies, send_in_thread, skill_years)
from v2.config import SETTINGS
from v2.experience import fmt_total, total_months
from v2.skills import find_skill_spans

ROOT = Path(__file__).resolve().parent.parent
REAL = ROOT / "resumes" / "Adarsh_Bansal_ML_GenAI_Agentic_AI_Latest.docx"
DATA = ROOT / "v2" / "data"
UTC = timezone.utc
NOW = datetime(2026, 12, 10, 12, 0, tzinfo=UTC)
TODAY = date(2026, 12, 10)
ME = "adarshbansal1995@gmail.com"
URL = "https://example.com/resume.docx"

FAKE_KB = {
    "full_name": "Test Person", "email": "test@example.com", "phone": "+91-0000000000",
    "date_of_birth": "01-01-1990", "current_ctc": "1.0 LPM", "expected_ctc": "1.5 LPM",
    "notice_period": "Immediate", "current_location": "Testville",
    "total_experience": "7 years", "relevant_experience": "7 years",
}


def kinds(asks):
    return [a.kind for a in asks]


def keys(asks):
    return [a.key for a in asks]


# ---------------- data files ----------------

def test_aliases_cover_example_keys():
    aliases = json.loads((DATA / "field_aliases.json").read_text(encoding="utf-8"))
    example = json.loads((DATA / "personal_kb.example.json").read_text(encoding="utf-8"))
    assert set(example) <= set(aliases)
    assert "_sensitive" in aliases
    for k, v in aliases.items():
        assert v and all(x == x.lower() for x in v), k
    for s in ["pan", "aadhaar", "bank name", "account number", "account holder", "ifsc",
              "upi", "nominee", "relation"]:
        assert any(s in x for x in aliases["_sensitive"]), s


def test_skill_spans():
    t = "Python and FastAPI"
    spans = find_skill_spans(t)
    assert [(t[a:b], c) for a, b, c in spans] == [("Python", "Python"), ("FastAPI", "FastAPI")]


# ---------------- detect_asks ----------------

def test_detect_structured():
    asks = detect_asks("Current CTC:\nNotice Period:\nPAN Number:\nYears of experience in LangGraph?")
    assert kinds(asks) == ["kb", "kb", "sensitive", "skill_years"]
    assert keys(asks) == ["current_ctc", "notice_period", None, "LangGraph"]
    assert [a.label for a in asks] == ["Current CTC", "Notice Period", "PAN Number",
                                       "Years of experience in LangGraph"]


def test_detect_short_forms():
    assert keys(detect_asks("CCTC -\nECTC -\nDOB:")) == ["current_ctc", "expected_ctc", "date_of_birth"]


def test_detect_free_form():
    asks = detect_asks("Could you share your notice period and current location?")
    assert keys(asks) == ["notice_period", "current_location"]
    assert kinds(asks) == ["kb", "kb"]


def test_detect_unknown():
    asks = detect_asks("Favourite cricket team:")
    assert kinds(asks) == ["unknown"]
    assert asks[0].label == "Favourite cricket team"


def test_detect_multi_sentence_header_line():
    asks = detect_asks("Thanks for your interest. Please share the below details to proceed further:\nDOB:")
    assert keys(asks) == ["date_of_birth"]


def test_detect_numbered_and_empty_value():
    text = "Hi Adarsh,\n\nPlease share the below details:\n1. Full Name:\n2) Notice period - \n" \
           "• Current CTC: ____\nLocation: Bangalore\n\nThanks & Regards,\nPriya"
    asks = detect_asks(text)
    assert keys(asks) == ["full_name", "notice_period", "current_ctc"]


def test_detect_qualifier_keeps_label_and_bad_residue_is_unknown():
    asks = detect_asks("Current CTC in lakhs per annum:\nVariable CTC:\nCompany name:\nLinkedIn profile created date:")
    assert [(a.label, a.kind, a.key) for a in asks] == [
        ("Current CTC in lakhs per annum", "kb", "current_ctc"),
        ("Variable CTC", "unknown", None),
        ("Company name", "kb", "current_company"),
        ("LinkedIn profile created date", "unknown", None),
    ]


def test_detect_combined_label_splits():
    asks = detect_asks("Notice period / Last working day:")
    assert keys(asks) == ["notice_period", "last_working_day"]


def test_detect_dedup_and_order():
    asks = detect_asks("DOB:\nNotice period:\nDate of birth:\nFoo bar:\nfoo bar?")
    assert keys(asks) == ["date_of_birth", "notice_period", None]


def test_detect_skill_variants():
    asks = detect_asks("Python and FastAPI experience:\nYrs of exp in Snowflake:\nYears of exp in any cloud:")
    assert [(a.kind, a.key) for a in asks] == [
        ("skill_years", "Python"), ("skill_years", "FastAPI"), ("skill_years", "Snowflake"),
        ("unknown", None)]


def test_detect_relevant_experience_not_skill():
    asks = detect_asks("Relevant experience in years:\nTotal experience:")
    assert keys(asks) == ["relevant_experience", "total_experience"]


def test_detect_sensitive_in_prose_request():
    asks = detect_asks("Please share your PAN card number and Aadhaar.")
    assert kinds(asks) == ["sensitive", "sensitive"]


def test_detect_ignores_prose_and_generic_requests():
    text = ("Hi Adarsh,\nHope you are doing well.\nWe have a contract role with our client.\n"
            "Job Description:\nMust have 5+ years experience in Python.\n"
            "- Strong knowledge of databases.\nPlease share your updated resume and details.\n"
            "Regards,\nRecruiter")
    assert detect_asks(text) == []


def test_detect_bulleted_jd_requirement_not_skill_ask():
    assert detect_asks("- 5 years of experience in Python\n- Experience with Docker") == []


def test_detect_availability_for_call_is_unknown():
    asks = detect_asks("Please share your availability for a call")
    assert kinds(asks) == ["unknown"]


# ---------------- rate_proposed ----------------

def test_rate_proposed():
    assert "1.2 LPM" in rate_proposed("We can offer 1.2 LPM for this role")
    assert rate_proposed("₹900/hr")
    assert rate_proposed("Budget is Rs. 1,20,000 per month")
    assert rate_proposed("we can do $40/hour")
    assert rate_proposed("5 years experience") is None
    assert rate_proposed("Please call me at 5 pm today") is None
    assert rate_proposed("Expected CTC (in LPA):") is None
    assert rate_proposed("yrs 5 in python") is None


# ---------------- skill_years ----------------

@pytest.fixture
def docx_copy(tmp_path):
    p = tmp_path / "latest.docx"
    shutil.copy(REAL, p)
    return p


def test_skill_years(docx_copy):
    assert skill_years("XGBoost", TODAY, docx_copy) == "4+ years"
    assert skill_years("LangGraph", TODAY, docx_copy) == "3+ years"
    assert skill_years("Java", TODAY, docx_copy) == "2+ years"


def test_skill_years_ignores_technical_skills_section(docx_copy):
    import docx
    d = docx.Document(str(docx_copy))
    text = "\n".join(p.text for p in d.paragraphs)
    # sanity: there is a skills section before work experience
    assert text.index("Technical Skills") < text.index("Work Experience")
    jobs = ar._jobs(docx_copy)
    assert [j[0] for j in jobs][:2] == ["Docusign", "Ernst & Young LLP"]
    assert all("Technical Skills" not in j[2] for j in jobs)


def test_skill_years_tolerates_tenure_suffix(docx_copy):
    import docx
    d = docx.Document(str(docx_copy))
    for i, p in enumerate(d.paragraphs):
        if p.text.strip() == "JP Morgan Chase & Co.":
            nxt = d.paragraphs[i + 1]
            nxt.runs[-1].text += " (1 yr 4 mos)"
    d.save(str(docx_copy))
    ar._jobs_cache.clear()
    assert skill_years("XGBoost", TODAY, docx_copy) == "4+ years"


def _synthetic_docx(path, jobs):
    import docx
    d = docx.Document()
    d.add_paragraph("Technical Skills")
    d.add_paragraph("XGBoost, LangGraph, Kafka")
    d.add_paragraph("Work Experience")
    for company, dates, bullet in jobs:
        d.add_paragraph(company)
        d.add_paragraph(dates)
        d.add_paragraph("Engineer")
        d.add_paragraph(bullet)
    d.add_paragraph("Education")
    d.add_paragraph("Used Kafka in college")
    d.save(str(path))
    return path


def test_skill_years_clamped_to_total(tmp_path):
    p = _synthetic_docx(tmp_path / "s.docx", [
        ("NewCo", "Jan 2025 – Present", "Built agents with LangGraph"),
        ("OldCo", "Jan 2010 - Dec 2012", "Trained XGBoost models"),
    ])
    assert skill_years("XGBoost", TODAY, p) == "7+ years"      # 16 yrs clamped to total 7
    assert skill_years("LangGraph", TODAY, p) == "3+ years"    # 1 yr clamped up to 3
    assert skill_years("Kafka", TODAY, p) == "2+ years"        # only in skills/education


# ---------------- load_kb ----------------

def test_load_kb_auto(tmp_path):
    p = tmp_path / "kb.json"
    p.write_text(json.dumps({"total_experience": "auto", "relevant_experience": "auto",
                             "notice_period": "Immediate"}), encoding="utf-8")
    kb = load_kb(p, today=TODAY)
    want = fmt_total(total_months(TODAY, SETTINGS.exp_anchor, SETTINGS.exp_anchor_months))
    assert kb["total_experience"] == kb["relevant_experience"] == want
    assert kb["notice_period"] == "Immediate"


def test_load_kb_missing(tmp_path, caplog):
    assert load_kb(tmp_path / "nope.json") == {}
    assert any("not found" in r.message.lower() for r in caplog.records)


# ---------------- build_reply ----------------

def test_build_reply_all_known():
    asks = detect_asks("Current CTC:\nNotice Period:\nDOB:")
    plan = build_reply(asks, FAKE_KB, "Priya", URL, TODAY, None)
    assert plan.action == "send"
    assert "[FILL IN" not in plan.body
    assert plan.body.startswith("Hello Priya,\n\nPlease find my details below:\n\n")
    assert "Current CTC: 1.0 LPM\nNotice Period: Immediate\nDOB: 01-01-1990" in plan.body
    assert f"Resume: {URL}" in plan.body
    assert plan.body.endswith("Best regards,\nAdarsh Bansal\n+91-8077593119")
    assert plan.filled == ["Current CTC", "Notice Period", "DOB"]
    assert plan.missing == []


def test_build_reply_sensitive_drafts():
    asks = detect_asks("Current CTC:\nPAN Number:")
    plan = build_reply(asks, FAKE_KB, None, URL, TODAY, None)
    assert plan.action == "draft"
    assert plan.body.startswith("Hello there,")
    assert "PAN Number: [FILL IN: PAN Number]" in plan.body
    assert plan.missing == ["PAN Number"]


def test_build_reply_rate_drafts():
    asks = detect_asks("Notice Period:")
    plan = build_reply(asks, FAKE_KB, "Priya", URL, TODAY, "1.2 LPM")
    assert plan.action == "draft"
    assert "Proposed rate (1.2 LPM): [FILL IN: your response]" in plan.body
    assert plan.rate_snippet == "1.2 LPM"


def test_build_reply_missing_kb_value_drafts():
    asks = detect_asks("Expected rate:")
    plan = build_reply(asks, FAKE_KB, "Priya", URL, TODAY, None)
    assert plan.action == "draft"
    assert "Expected rate: [FILL IN: Expected rate]" in plan.body


def test_build_reply_skill_years():
    asks = detect_asks("Years of experience in LangGraph?")
    plan = build_reply(asks, FAKE_KB, "Priya", URL, TODAY, None, docx=REAL)
    assert "Years of experience in LangGraph: 3+ years" in plan.body
    assert plan.action == "send"


def test_build_reply_no_asks():
    assert build_reply([], FAKE_KB, "Priya", URL, TODAY, None).action == "skip"


def test_first_name():
    assert ar.first_name("Priya Sharma <priya@x.com>") == "Priya"
    assert ar.first_name("Mr. Rahul Verma <r@x.com>") == "Rahul"
    assert ar.first_name("Talent Acquisition <ta@x.com>") is None
    assert ar.first_name("HR Team <hr@x.com>") is None
    assert ar.first_name("Infosys <jobs@infosys.com>") is None
    assert ar.first_name("Neha <neha.k@x.com>") == "Neha"
    assert ar.first_name("priya@x.com") is None
    assert ar.first_name("ANKIT KUMAR <a@x.com>") == "Ankit"


# ---------------- gmail fakes ----------------

def _b64(s):
    return base64.urlsafe_b64encode(s.encode()).decode()


def _msg(mid, frm, text, subject="Contract role", msgid=None, reply_to=None, ts=0, age_days=0,
         html_only=False):
    hs = [{"name": "From", "value": frm}, {"name": "Subject", "value": subject},
          {"name": "Message-ID", "value": msgid or f"<{mid}@mail>"}]
    if reply_to:
        hs.append({"name": "Reply-To", "value": reply_to})
    internal = int((NOW - timedelta(hours=1, days=age_days)).timestamp() * 1000) + ts
    if html_only:
        payload = {"mimeType": "text/html", "headers": hs, "body": {"data": _b64(f"<p>{text}</p>")}}
    else:
        payload = {"mimeType": "text/plain", "headers": hs, "body": {"data": _b64(text)}}
    return {"id": mid, "threadId": "t1", "internalDate": str(internal), "payload": payload,
            "snippet": text}


class _Exec:
    def __init__(self, fn):
        self.fn = fn

    def execute(self):
        return self.fn()


class FakeGmail:
    def __init__(self, threads=None):
        self.threads_by_id = threads or {}
        self.sent, self.draft_bodies = [], []

    def users(self):
        return self

    def threads(self):
        return self

    def messages(self):
        return self

    def get(self, userId, id, format="full"):
        return _Exec(lambda: self.threads_by_id[id])

    def send(self, userId, body):
        self.sent.append(body)
        return _Exec(lambda: {"id": f"sent{len(self.sent)}"})

    def create(self, userId, body):
        self.draft_bodies.append(body)
        return _Exec(lambda: {"id": f"draft{len(self.draft_bodies)}"})

    def drafts(self):
        return self


def _decode_raw(raw):
    return email.message_from_bytes(base64.urlsafe_b64decode(raw + "=" * (-len(raw) % 4)))


def test_send_in_thread_send_path():
    g = FakeGmail()
    thread = {"id": "t1", "messages": [_msg("m1", "Priya <priya@x.com>", "hi", subject="Re: Contract role",
                                            msgid="<abc@x.com>")]}
    rid = send_in_thread(g, thread, thread["messages"][0], "Body text", as_draft=False)
    assert rid == "sent1"
    body = g.sent[0]
    assert body["threadId"] == "t1"
    m = _decode_raw(body["raw"])
    assert m["In-Reply-To"] == "<abc@x.com>"
    assert "<abc@x.com>" in m["References"]
    assert m["Subject"] == "Re: Contract role"
    assert "priya@x.com" in m["To"]
    assert "Body text" in next(x for x in m.walk() if x.get_content_type() == "text/plain").get_payload(decode=True).decode()
    assert g.draft_bodies == []


def test_send_in_thread_draft_path_and_reply_to():
    g = FakeGmail()
    msg = _msg("m1", "Priya <priya@x.com>", "hi", subject="RE: Re: Contract role",
               reply_to="jobs@x.com")
    rid = send_in_thread(g, {"id": "t1", "messages": [msg]}, msg, "B", as_draft=True)
    assert rid == "draft1"
    assert g.sent == []
    inner = g.draft_bodies[0]["message"]
    assert inner["threadId"] == "t1"
    m = _decode_raw(inner["raw"])
    assert m["Subject"] == "Re: Contract role"
    assert m["To"] == "jobs@x.com"


# ---------------- pending_threads / run_autoreplies ----------------

ASK_TEXT = "Hi Adarsh,\nPlease share:\nCurrent CTC:\nNotice Period:\n\nThanks,\nPriya"


def _history(*entries):
    return {"contacted_details": list(entries)}


def _entry(tid, **kw):
    e = {"urn": "u", "url": "x", "email": "priya@x.com", "thread_id": tid,
         "message_id": "m0", "timestamp": (NOW - timedelta(days=1)).isoformat()}
    e.update(kw)
    return e


def _thread(tid, *msgs):
    return {"id": tid, "messages": list(msgs)}


def _fixture():
    me0 = _msg("m0", f"Adarsh Bansal <{ME}>", "My intro", ts=1)
    threads = {
        "t_ok": _thread("t_ok", me0, _msg("r1", "Priya Sharma <priya@x.com>", ASK_TEXT, ts=2)),
        "t_self": _thread("t_self", me0, _msg("r2", "Priya <priya@x.com>", ASK_TEXT, ts=2),
                          _msg("m3", f"Adarsh Bansal <{ME}>", "answered", ts=3)),
        "t_neg": _thread("t_neg", me0, _msg("r4", "Ravi <ravi@x.com>",
                                            "We regret to inform you the position is closed.\nCurrent CTC:", ts=2)),
        "t_done": _thread("t_done", me0, _msg("r5", "Neha <neha@x.com>", ASK_TEXT, ts=2)),
        "t_old": _thread("t_old", me0, _msg("r6", "Old <old@x.com>", ASK_TEXT, ts=2)),
        "t_none": _thread("t_none", me0, _msg("r7", "Amit <amit@x.com>", "Please share your updated resume.", ts=2)),
    }
    hist = _history(
        _entry("t_ok"), _entry("t_self"), _entry("t_neg"),
        _entry("t_done", autoreplied_ids=["r5"]),
        _entry("t_old", timestamp=(NOW - timedelta(days=40)).isoformat()),
        _entry("t_none"), {"urn": "no-thread", "timestamp": NOW.isoformat()},
    )
    return hist, FakeGmail(threads)


def test_pending_threads_filters():
    hist, g = _fixture()
    got = pending_threads(hist, g, NOW)
    assert [p["thread"]["id"] for p in got] == ["t_ok", "t_none"]
    assert got[0]["message"]["id"] == "r1"


def test_run_autoreplies_sends_and_records(monkeypatch):
    hist, g = _fixture()
    recs = run_autoreplies(hist, g, NOW, lambda e: URL, dry_run=False, kb=FAKE_KB)
    assert [r["thread_id"] for r in recs] == ["t_ok"]
    assert recs[0]["action"] == "send"
    assert recs[0]["filled"] == ["Current CTC", "Notice Period"]
    assert len(g.sent) == 1 and g.draft_bodies == []
    ok = [e for e in hist["contacted_details"] if e.get("thread_id") == "t_ok"][0]
    assert ok["autoreplied_ids"] == ["r1"]
    m = _decode_raw(g.sent[0]["raw"])
    assert "Hello Priya," in next(x for x in m.walk() if x.get_content_type() == "text/plain").get_payload(decode=True).decode()
    # second run does not double-answer
    assert run_autoreplies(hist, g, NOW, lambda e: URL, dry_run=False, kb=FAKE_KB) == []
    assert len(g.sent) == 1


def test_run_autoreplies_dry_run():
    hist, g = _fixture()
    recs = run_autoreplies(hist, g, NOW, lambda e: URL, dry_run=True, kb=FAKE_KB)
    assert [r["action"] for r in recs] == ["send"]
    assert g.sent == [] and g.draft_bodies == []
    ok = [e for e in hist["contacted_details"] if e.get("thread_id") == "t_ok"][0]
    assert "autoreplied_ids" not in ok


def test_run_autoreplies_drafts_on_sensitive_and_cap():
    me0 = _msg("m0", ME, "intro", ts=1)
    threads = {f"t{i}": _thread(f"t{i}", me0, _msg(f"r{i}", "Priya <priya@x.com>",
                                                   "PAN Number:\nNotice period:", ts=2)) for i in range(3)}
    hist = _history(*[_entry(f"t{i}") for i in range(3)])
    g = FakeGmail(threads)
    recs = run_autoreplies(hist, g, NOW, lambda e: URL, dry_run=False, cap=2, kb=FAKE_KB)
    assert [r["action"] for r in recs] == ["draft", "draft"]
    assert recs[0]["missing"] == ["PAN Number"]
    assert len(g.draft_bodies) == 2 and g.sent == []


def test_run_autoreplies_skips_free_form_unknown_question_with_record():
    me0 = _msg("m0", ME, "intro", ts=1)
    g = FakeGmail({"t1": _thread("t1", me0, _msg("r1", "Priya <priya@x.com>", "Are you interested?", ts=2))})
    hist = _history(_entry("t1"))
    recs = run_autoreplies(hist, g, NOW, lambda e: URL, dry_run=False, kb=FAKE_KB)
    assert recs == [{"email": "priya@x.com", "thread_id": "t1", "action": "skip", "filled": [],
                     "missing": [], "reason": "unrecognised question"}]
    assert g.sent == [] and g.draft_bodies == []
    assert "autoreplied_ids" not in hist["contacted_details"][0]


def test_run_autoreplies_single_structured_unknown_drafts():
    me0 = _msg("m0", ME, "intro", ts=1)
    g = FakeGmail({"t1": _thread("t1", me0, _msg("r1", "Priya <priya@x.com>",
                                                 "Please share:\nCurrent address:", ts=2))})
    recs = run_autoreplies(_history(_entry("t1")), g, NOW, lambda e: URL, dry_run=False, kb=FAKE_KB)
    assert [r["action"] for r in recs] == ["draft"]
    assert recs[0]["missing"] == ["Current address"]
    assert len(g.draft_bodies) == 1 and g.sent == []


# ---------------- review round 1 ----------------

JD_BLOCK = """Hi Adarsh,

Please find the JD below.

Role: GenAI Engineer
Skills required:
- Python
- LangGraph
Experience Required:
5+ years
Location:
Remote
Key Skills:
Python, AWS
Qualification:
B.Tech
Work Mode:
Remote
Rate:
Negotiable

Regards,
Ravi"""


def test_jd_headers_with_value_on_next_line_are_not_asks():
    assert detect_asks(JD_BLOCK) == []


def test_form_fields_before_signature_still_asks():
    asks = detect_asks("Please share:\nCurrent CTC:\nNotice period:\n\nThanks,\nPriya")
    assert keys(asks) == ["current_ctc", "notice_period"]
    assert keys(detect_asks("CCTC -\nECTC -")) == ["current_ctc", "expected_ctc"]
    assert keys(detect_asks("DOB:")) == ["date_of_birth"]


def test_jd_block_never_sends():
    me0 = _msg("m0", ME, "intro", ts=1)
    g = FakeGmail({"t1": _thread("t1", me0, _msg("r1", "Ravi Kumar <ravi@x.com>", JD_BLOCK, ts=2))})
    recs = run_autoreplies(_history(_entry("t1")), g, NOW, lambda e: URL, dry_run=False, kb=FAKE_KB)
    assert g.sent == []
    assert all(r["action"] != "send" for r in recs)


def test_no_request_cue_downgrades_send_to_draft():
    me0 = _msg("m0", ME, "intro", ts=1)
    g = FakeGmail({"t1": _thread("t1", me0, _msg("r1", "Ravi Kumar <ravi@x.com>",
                                                 "Current CTC:\nNotice period:", ts=2))})
    recs = run_autoreplies(_history(_entry("t1")), g, NOW, lambda e: URL, dry_run=False, kb=FAKE_KB)
    assert recs[0]["action"] == "draft"
    assert recs[0]["reason"] == "no request cue"
    assert g.sent == [] and len(g.draft_bodies) == 1


@pytest.mark.parametrize("text,snip", [
    ("Budget is 950 INR/hr", "950 INR/hr"),
    ("we pay 40 USD per hour", "40 USD per hour"),
    ("1,50,000 INR per month is the max", "1,50,000 INR per month"),
    ("budget 1,20,000 monthly", "1,20,000 monthly"),
    ("budget 1,20,000 p.m.", "1,20,000 p.m."),
    ("can do 800 an hour", "800 an hour"),
    ("50 USD hourly", "50 USD hourly"),
    ("offer is 90000 INR", "90000 INR"),
])
def test_rate_proposed_more_forms(text, snip):
    assert rate_proposed(text) == snip


def test_rate_proposed_negatives():
    for t in ["5 years experience", "call at 5 p.m. today", "meet at 6 pm", "2 monthly reports",
              "7 years 2 months", "Expected rate:"]:
        assert rate_proposed(t) is None, t


def test_old_recruiter_message_ignored():
    me0 = _msg("m0", ME, "intro", ts=1, age_days=6)
    g = FakeGmail({"t1": _thread("t1", me0, _msg("r1", "Priya <priya@x.com>", ASK_TEXT, ts=2, age_days=4))})
    assert pending_threads(_history(_entry("t1")), g, NOW) == []
    g2 = FakeGmail({"t1": _thread("t1", me0, _msg("r1", "Priya <priya@x.com>", ASK_TEXT, ts=2, age_days=2))})
    assert len(pending_threads(_history(_entry("t1")), g2, NOW)) == 1
    assert pending_threads(_history(_entry("t1")), g2, NOW, max_age_days=1) == []


def test_max_age_setting_from_env(monkeypatch):
    monkeypatch.setenv("V2_AUTOREPLY_MAX_AGE_DAYS", "5")
    from v2.config import Settings
    assert Settings().autoreply_max_age_days == 5
    monkeypatch.delenv("V2_AUTOREPLY_MAX_AGE_DAYS")
    assert Settings().autoreply_max_age_days == 3


def test_snippet_fallback_forces_draft():
    me0 = _msg("m0", ME, "intro", ts=1)
    g = FakeGmail({"t1": _thread("t1", me0, _msg("r1", "Priya <priya@x.com>",
                                                 "Please share your notice period?", ts=2, html_only=True))})
    recs = run_autoreplies(_history(_entry("t1")), g, NOW, lambda e: URL, dry_run=False, kb=FAKE_KB)
    assert recs[0]["action"] == "draft"
    assert recs[0]["reason"] == "html-only message"
    assert g.sent == []


def test_unit_mismatch_prefills_and_drafts():
    asks = detect_asks("Current CTC in lakhs per annum:\nExpected CTC (LPM):\nNotice period:")
    kb = dict(FAKE_KB, current_ctc="2 LPM", expected_ctc="2.5 LPM")
    plan = build_reply(asks, kb, "Priya", URL, TODAY, None)
    assert plan.action == "draft"
    assert "Current CTC in lakhs per annum: 2 LPM [FILL IN: confirm unit (asked per annum)]" in plan.body
    assert "Expected CTC (LPM): 2.5 LPM\n" in plan.body
    assert plan.missing == ["Current CTC in lakhs per annum"]
    assert plan.filled == ["Expected CTC (LPM)", "Notice period"]



def test_run_autoreplies_draft_on_proposed_rate():
    me0 = _msg("m0", ME, "intro", ts=1)
    g = FakeGmail({"t1": _thread("t1", me0, _msg("r1", "Priya <priya@x.com>",
                                                 "We can offer 1.2 LPM.\nNotice period:", ts=2))})
    recs = run_autoreplies(_history(_entry("t1")), g, NOW, lambda e: URL, dry_run=False, kb=FAKE_KB)
    assert recs[0]["action"] == "draft"
    body = next(x for x in _decode_raw(g.draft_bodies[0]["message"]["raw"]).walk() if x.get_content_type() == "text/plain").get_payload(decode=True).decode()
    assert "Proposed rate (1.2 LPM)" in body


# ---------------- review round 2 ----------------

def _run_one(text, kb=FAKE_KB):
    me0 = _msg("m0", ME, "intro", ts=1)
    g = FakeGmail({"t1": _thread("t1", me0, _msg("r1", "Priya Sharma <priya@x.com>", text, ts=2))})
    recs = run_autoreplies(_history(_entry("t1")), g, NOW, lambda e: URL, dry_run=False, kb=kb)
    return recs, g


JD_PROBE = ("Hi Adarsh,\nSkills required:\nExperience Required:\nLocation:\nRemote\n"
            "We are a fast-growing startup. We provide great benefits.\nThe sender confirmed the budget.")


def test_request_cue_ignores_boilerplate_words():
    recs, g = _run_one(JD_PROBE, kb=dict(FAKE_KB, tech_stack="Python, AWS"))
    assert g.sent == []
    assert all(r["action"] != "send" for r in recs)


def test_request_cue_still_allows_real_requests():
    for text in ["Please share:\nCurrent CTC:\nNotice period:",
                 "Kindly share the following:\nCurrent CTC:\nNotice period:",
                 "Hi,\nCould you share your notice period and current location?"]:
        recs, g = _run_one(text)
        assert [r["action"] for r in recs] == ["send"], text
        assert len(g.sent) == 1


def test_request_cue_regex():
    cue = ar._has_request_cue
    assert cue("Please share the details")
    assert cue("Kindly fill the below details")
    assert cue("Request you to send your CV")
    assert cue("Can you confirm your availability")
    assert cue("share the following")
    assert not cue("We provide great benefits.")
    assert not cue("The sender confirmed the budget.")
    assert not cue("Our clients share a vision.")


def test_bare_alias_next_line_is_a_field_not_a_value():
    text = "Please share:\nCurrent CTC:\nExpected CTC:\nNotice Period"
    asks = detect_asks(text)
    assert keys(asks) == ["current_ctc", "expected_ctc", "notice_period"]
    recs, g = _run_one(text)
    assert recs[0]["action"] == "send"
    assert recs[0]["filled"] == ["Current CTC", "Expected CTC", "Notice Period"]


def test_suppressed_field_in_ask_block_forces_draft():
    text = "Please share:\nCurrent CTC:\nNotice period:\nOffers in hand\nLocation"
    asks, incomplete = ar.detect_asks_with_gaps(text)
    assert "current_ctc" in keys(asks)
    assert incomplete
    recs, g = _run_one(text)
    assert g.sent == []
    assert recs[0]["action"] == "draft"
    assert recs[0]["reason"] == "possible missed field"


def test_jd_header_in_separate_block_does_not_force_draft():
    text = ("Please share:\nCurrent CTC:\nNotice period:\n\n"
            "Job Details\nSkills required:\n- Python\n- AWS")
    asks, incomplete = ar.detect_asks_with_gaps(text)
    assert keys(asks) == ["current_ctc", "notice_period"]
    assert not incomplete


def test_run_autoreplies_calls_on_change_after_each_send():
    hist, g = _fixture()
    seen = []
    run_autoreplies(hist, g, NOW, lambda e: URL, dry_run=False, kb=FAKE_KB,
                    on_change=lambda: seen.append(len(g.sent)))
    assert seen == [1]
    seen.clear()
    hist2, g2 = _fixture()
    run_autoreplies(hist2, g2, NOW, lambda e: URL, dry_run=True, kb=FAKE_KB,
                    on_change=lambda: seen.append(1))
    assert seen == []


def test_autoreplied_ids_recorded_on_every_entry_of_the_thread():
    hist, g = _fixture()
    hist["contacted_details"].append(_entry("t_ok", kind="reengage"))  # second entry, same thread
    run_autoreplies(hist, g, NOW, lambda e: URL, dry_run=False, kb=FAKE_KB)
    oks = [e for e in hist["contacted_details"] if e.get("thread_id") == "t_ok"]
    assert len(oks) == 2 and all(e["autoreplied_ids"] == ["r1"] for e in oks)
    hist["contacted_details"].reverse()  # whichever entry is seen first, no double answer
    assert run_autoreplies(hist, g, NOW, lambda e: URL, dry_run=False, kb=FAKE_KB) == []
    assert len(g.sent) == 1


def test_pending_threads_honours_ids_recorded_on_any_entry_of_the_thread():
    hist, g = _fixture()
    hist["contacted_details"].append(_entry("t_ok", autoreplied_ids=["r1"]))  # legacy: only on a later entry
    assert [p["thread"]["id"] for p in pending_threads(hist, g, NOW)] == ["t_none"]
