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
