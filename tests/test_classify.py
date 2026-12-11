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
