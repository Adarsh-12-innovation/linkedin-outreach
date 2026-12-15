from datetime import date

from v2 import compose

TODAY = date(2027, 1, 5)
EV = {"RAG": "Built hybrid RAG on Azure AI Search", "LangGraph": "Built a LangGraph ReAct agent"}
FACTS = {"total_exp": "auto", "relevant_exp": "4 years", "location": "India (open to remote)",
         "availability": "Immediate", "contract_pref": "Contract / C2H", "rate": ""}
LEAD = {"poster_name": "Priya Sharma", "role_title": "Senior GenAI Engineer",
        "post_url": "https://linkedin.com/posts/x", "source": "linkedin",
        "contract_type": "Contract", "location": "Remote"}
URL = "https://example/r.docx"


def test_subject_live_experience():
    s = compose.subject("Senior GenAI Engineer", "Contract", None, TODAY)
    assert "7 yrs 1 mo" in s
    assert s == "Senior GenAI Engineer (Contract, Remote) — 7 yrs 1 mo | Immediate joiner"


def test_subject_defaults_and_location():
    s = compose.subject(None, None, "Pune", TODAY)
    assert s.startswith("AI/ML Engineer (Contract, Pune)")


def test_subject_truncates_long_role():
    s = compose.subject("Principal Staff Machine Learning Platform Engineer " * 3, "Contract", "Remote", TODAY)
    assert len(s) <= 78 and s.endswith("Immediate joiner")
    assert "  " not in s and " (Contract" in s


def test_match_lines_order_and_limit():
    assert compose.match_lines(["Kafka", "LangGraph", "RAG"], EV) == [
        "• LangGraph — Built a LangGraph ReAct agent", "• RAG — Built hybrid RAG on Azure AI Search"]
    assert len(compose.match_lines(["RAG", "LangGraph"], EV, limit=1)) == 1


def test_body_core():
    b = compose.email_body(LEAD, ["RAG", "Kafka"], URL, EV, FACTS, TODAY)
    assert b.startswith("Hello Priya,\n")
    assert "Total experience: 7 years 1 month" in b
    assert URL in b and "Why I'm a fit:" in b
    assert "Expected rate" not in b
    assert "Relevant AI/ML experience: 4 years" in b
    assert b.endswith("Best regards,\nAdarsh Bansal\n+91-8077593119")


def test_body_no_evidence_omits_section_and_defaults_greeting():
    lead = dict(LEAD, poster_name=None)
    b = compose.email_body(lead, ["Kafka"], URL, EV, FACTS, TODAY)
    assert "Why I'm a fit:" not in b and b.startswith("Hello Team,")


def test_body_explicit_total_and_rate():
    b = compose.email_body(LEAD, [], URL, EV, dict(FACTS, total_exp="9 years", rate="$50/hr"), TODAY)
    assert "Total experience: 9 years" in b and "Expected rate: $50/hr" in b


def test_openers():
    hn = compose.email_body(dict(LEAD, source="hn"), [], URL, EV, FACTS, TODAY)
    assert "Hacker News" in hn
    li = compose.email_body(LEAD, [], URL, EV, FACTS, TODAY)
    assert "LinkedIn post" in li


def test_whatsapp():
    t = compose.whatsapp_text(LEAD, ["RAG"], URL, EV)
    lines = [l for l in t.split("\n") if l.strip()]
    assert len(lines) <= 7 and URL in t and "\n\n" in t
    t2 = compose.whatsapp_text(dict(LEAD, poster_name=None), [], URL, {})
    assert len([l for l in t2.split("\n") if l.strip()]) <= 7 and URL in t2


def test_followup_and_reengage():
    f = compose.followup_body("Senior GenAI Engineer", "RAG", URL)
    assert "Senior GenAI Engineer" in f and URL in f and "RAG" in f
    assert 4 <= len(f.split("\n")) <= 5 + 3
    g = compose.followup_body(None, None, URL)
    assert URL in g and "None" not in g
    r = compose.reengage_body("ML Engineer", "https://p/1", URL)
    assert "ML Engineer" in r and "https://p/1" in r and URL in r


def test_subject_long_location_and_ctype():
    s = compose.subject("Senior GenAI Engineer", "Contract-to-Hire (6 months)",
                        "Bengaluru, Karnataka, India (Hybrid)", TODAY)
    assert len(s) <= 78 and s.endswith("Immediate joiner")
    assert s.startswith("Senior GenAI Engineer (")


def test_subject_contract_type_normalized():
    assert compose.subject("AI & Full Stack Engineer", "Freelancing / Contract", "Remote", TODAY).startswith(
        "AI & Full Stack Engineer (Contract, Remote)")
    assert " (C2H, Remote)" in compose.subject("ML Engineer", "contract/C2H", None, TODAY)
    assert " (C2H, Remote)" in compose.subject("ML Engineer", "Contract-to-Hire (6 months)", None, TODAY)
    assert " (Freelance, Remote)" in compose.subject("Python Dev", "freelance contracts", None, TODAY)
    assert " (Contract, Remote)" in compose.subject("ML Engineer", "Long Term Contract", None, TODAY)
    assert " (Contract, Remote)" in compose.subject("Dev", "Full-time (Contractor)", None, TODAY)


def test_subject_role_cut_at_word_boundary():
    s = compose.subject("Senior AI Engineer (AI Pipelines, Agents and Evaluation Platforms)",
                        "Contract", "Remote", TODAY)
    assert len(s) <= 78 and s.endswith("Immediate joiner")
    role = s.split(" (Contract")[0]
    assert role.endswith("…")
    assert "Senior AI Engineer (AI Pipelines, Agents and Evaluation Platforms)".startswith(role[:-1].rstrip())
    assert not role[:-1].endswith(("(", ",", "-", "–", "&"))
    s2 = compose.subject("Principal Data Architect – GCP | Vertex AI | BigQuery", "C2H", None, TODAY)
    assert "|…" not in s2 and len(s2) <= 78


def test_subject_never_exceeds_with_huge_inputs():
    s = compose.subject("X" * 200, "C" * 100, "L" * 100, TODAY)
    assert len(s) <= 78


def test_dropped_sources_and_unknown_source_get_linkedin_opener():
    for src in ("reddit", "telegram", "weird"):
        b = compose.email_body(dict(LEAD, source=src), [], URL, EV, FACTS, TODAY)
        assert "LinkedIn post" in b and "Reddit" not in b


def test_missing_post_url_and_fields():
    lead = dict(LEAD, post_url=None, role_title=None)
    b = compose.email_body(lead, [], URL, EV, FACTS, TODAY)
    assert "Post link" not in b and "None" not in b and URL in b
    r = compose.reengage_body(None, None, URL)
    assert "None" not in r and "()" not in r and URL in r
    w = compose.whatsapp_text(lead, [], URL, EV)
    assert "None" not in w and "()" not in w and URL in w


def test_fact_total_exp_env_override(monkeypatch):
    from v2 import config
    monkeypatch.setenv("V2_FACT_TOTAL_EXP", "9 years")
    facts = config._facts()
    assert "Total experience: 9 years" in compose.email_body(LEAD, [], URL, EV, facts, TODAY)
    monkeypatch.delenv("V2_FACT_TOTAL_EXP")
    assert config._facts()["total_exp"] == "auto"


def test_job_id_and_subject_prefix():
    assert compose.job_id("Please mention **Job ID:** 11/16 – Senior ML") == "11/16"
    assert compose.job_id("Job Code: JD-2041.") == "JD-2041"
    assert compose.job_id("benchmark jobs") is None
    s = compose.subject("Senior / Staff Machine Learning Engineer – Recommendation Systems", "Contract",
                        "Remote", TODAY, "11/16")
    assert s.startswith("Job ID 11/16 | ") and len(s) <= 78


def test_fit_lines_put_generic_skills_last():
    ev = {"AWS": "aws proof", "Python": "py proof", "LangGraph": "lg proof", "RAG": "rag proof"}
    lines = compose.match_lines(["AWS", "Python", "LangGraph", "RAG"], ev)
    assert [l.split(" — ")[0] for l in lines] == ["• LangGraph", "• RAG", "• AWS"]


def test_prior_contact_line():
    b = compose.email_body(LEAD, [], URL, EV, FACTS, TODAY, prior=True)
    assert "We've been in touch before" in b and URL in b and "Quick facts:" in b


def test_fit_lines_skip_what_the_opener_already_says():
    ev = {"Agentic AI": "Architected a multi-agent RAG framework with CrewAI, FastAPI and LiteLLM at Docusign",
          "LangGraph": "Built a LangGraph ReAct agent over PostgreSQL + RAG at Brane Enterprises",
          "SQL": "Advanced SQL on Snowflake and PostgreSQL"}
    op = "At Docusign I architected a multi-agent RAG framework using CrewAI, FastAPI and LiteLLM API."
    lines = compose.match_lines(["Agentic AI", "LangGraph", "SQL"], ev, avoid=op)
    assert [l.split(" — ")[0] for l in lines] == ["• LangGraph", "• SQL"]
    assert len(compose.match_lines(["Agentic AI", "LangGraph"], ev)) == 2
