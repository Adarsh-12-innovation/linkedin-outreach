from v2.classify import build_prompt, parse_response


def test_parse_tolerates_fences_and_missing_items():
    raw = '```json\n[{"index":1,"relevant":true,"fit_score":80},{"index":9,"relevant":true}]\n```'
    assert list(parse_response(raw, 3).keys()) == [0]


def test_parse_garbage_returns_empty():
    assert parse_response("sorry, rate limited", 2) == {}


def test_parse_surrounding_text():
    raw = 'Here you go: [{"index":2,"relevant":false}] hope that helps'
    assert list(parse_response(raw, 3).keys()) == [1]


def test_prompt_contains_rejections():
    p = build_prompt(["x"])
    assert "ai trainer" in p.lower()
    assert "core_skills" in p
    assert "STRICT REJECTION CRITERIA" in p


def test_prompt_truncates_and_numbers():
    p = build_prompt(["a" * 5000, "b"])
    assert "Post 1" in p and "Post 2" in p
    assert "a" * 3000 in p and "a" * 3001 not in p


def test_prompt_rejects_ai_training_marketplaces():
    p = build_prompt(["x"]).lower()
    for name in ("micro1", "turing", "mercor", "outlier", "braintrust"):
        assert name in p


def test_prompt_eval_junk_classes():
    p = build_prompt(["x"])
    low = p.lower()
    # 1. remote only: India onsite/hybrid/WFO rejected
    assert "remote work only" in low and "including indian cities" in low and "wfo" in low
    # 2. AI not the core work
    for w in ("crm developers", "abap", "data analyst", "full-stack", "ai security"):
        assert w in low
    assert "Data Scientist and ML/LLM/GenAI engineering roles are NOT in this group" in p
    # 3. per-task gigs
    assert "paid per approved task" in low and "own schedule" in low
    # 4. implicit US/UK restrictions
    assert "Tri-State" in p and "IR35" in p and "US state" in p


def test_prompt_accepts_ai_integration_into_crm_sap():
    p = build_prompt(["x"])
    assert "ACCEPT roles that build AI INTO such systems" in p
    assert "Salesforce/Dynamics" in p and "SAP/ERP" in p and "side mention" in p


def test_guard_ir35_and_city_rule():
    from v2.classify import country_restriction
    assert country_restriction("AI Engineer £550/day Outside IR35, fully remote") == "ir35"
    assert country_restriction("Inside ir-35 contract") == "ir35"
    assert country_restriction("Remote GenAI contract, PAN India, IST hours") is None
    assert country_restriction("FIR350 sensor data project") is None
    p = build_prompt(["x"])
    assert "PAN India" in p and "treat it as onsite" in p


def test_prompt_review_fixes():
    p = build_prompt(["x"])
    assert "years of platform-specific expertise" in p and "Apex/LWC" in p
    assert "Data Architect" in p and "dbt" in p and "on the bench" in p
    assert "language other than English" in p
    assert "NEVER reject or lower fit_score because the post asks for more years" in p


def test_bench_only():
    from v2.classify import bench_only
    assert bench_only("**Mandatory Requirement:** Candidates must currently be **on the bench**.")
    assert bench_only("Candidates must be currently on the bench.")
    assert bench_only("Bench profiles only, C2C")
    assert bench_only("share bench resources")
    assert not bench_only("Remote GenAI contract. Strong bench strength in RAG.")
    assert not bench_only("Benchmark and evaluate LLMs")


def test_local_language():
    from v2.classify import local_language
    fr = ("Pour un éditeur de logiciels de cybersécurité, je recherche un AI Engineer pour renforcer son équipe. "
          "Vous allez fine-tuner des modèles sur des données cyber et les intégrer dans des chaînes RAG avec "
          "une évaluation. Le poste est en freelance, la mission est longue et nous sommes dans une forte croissance.")
    assert local_language(fr)
    assert not local_language(fr + " Remote worldwide.")
    en = ("We are hiring a GenAI engineer for a remote contract. You will build RAG and agents with LangGraph; "
          "the role is open to India. Le Mans office not required.")
    assert not local_language(en)
    assert not local_language("")


def test_special_application():
    from v2.classify import special_application
    afg = ("To apply, email roman@x.com with your resume, 2 or 3 links to things you built, and a link or short "
           "screen recording of something you built with AI tools.")
    got = special_application(afg)
    assert "screen recording" in got and "links to things you built" in got
    assert special_application("Complete our coding challenge after the first call") == "a take-home / coding test"
    assert special_application("Please fill out this Google form: forms.gle/abc") == "an application form"
    assert special_application("Share your resume at hr@x.com. Remote contract, LangGraph, RAG.") is None
    assert special_application("Build video analytics models with computer vision") is None


def test_open_to_work():
    from v2.classify import open_to_work
    pascal = ("🚀 Open to Work | Senior AI Engineer | Game Developer | 100% Remote\n\nI'm currently exploring new "
              "fully remote opportunities where I can contribute. #OpenToWork #Hiring\n📩 Email: x@icloud.com")
    assert open_to_work(pascal)
    assert open_to_work("Building a SaaS product? I'm available for freelance projects in GenAI. Hire me.")
    assert not open_to_work("I'm currently looking for talented professionals to join Convo for the following "
                            "opportunities: Lead GenAI Engineer (contract, remote).")
    assert not open_to_work("We're hiring a contract GenAI engineer. #OpenToWork #hiring Share your resume at a@b.com")
    assert not open_to_work("Remote contract ML engineer needed. Interested candidates send your CV to a@b.com")


def test_prompt_rejects_self_promotion():
    p = build_prompt(["x"])
    assert "Not A Job Post" in p and "#OpenToWork" in p and "HIRING for a role" in p


def test_prompt_platform_and_domain_expert_examples():
    p = build_prompt(["x"])
    assert "SAP AI Core / Joule agents" in p and "Oracle Fusion AI Studio" in p
    assert "onboarding\" domain experts" in p
