from v2.contacts import deobfuscate, email_in_text, validate_lead


def test_obfuscated_email_accepted():
    assert email_in_text("priya@acme.com", "mail priya [at] acme dot com")


def test_plain_text_not_corrupted():
    assert deobfuscate("data at scale, look at the docs") == "data at scale, look at the docs"
    assert not email_in_text("data@scale.com", "we work with data at scale")


def test_hallucinated_email_dropped(monkeypatch):
    monkeypatch.setattr("v2.contacts.has_mx", lambda d: True)
    out = validate_lead({"poster_email": "hr@ghost.com", "poster_phone": "+91 98765 43210", "full_content": "call 9876543210"})
    assert out["poster_email"] is None and out["poster_phone"] == "+919876543210"
    assert out["email_dropped_reason"] == "not_in_text"


def test_no_mx_dropped(monkeypatch):
    monkeypatch.setattr("v2.contacts.has_mx", lambda d: False)
    out = validate_lead({"poster_email": "hr@ghost.com", "full_content": "mail hr@ghost.com"})
    assert out["poster_email"] is None and out["email_dropped_reason"] == "no_mx"


def test_valid_email_kept_and_none_ok(monkeypatch):
    monkeypatch.setattr("v2.contacts.has_mx", lambda d: True)
    out = validate_lead({"poster_email": "Hr@Acme.com", "poster_phone": "bad", "full_content": "mail hr@acme.com"})
    assert out["poster_email"] == "Hr@Acme.com" and out["poster_phone"] is None
    out = validate_lead({"poster_email": None, "poster_phone": None, "full_content": None})
    assert out["poster_email"] is None and out["poster_phone"] is None


def test_has_mx_error_returns_true(monkeypatch):
    import dns.resolver
    from v2 import contacts
    contacts.has_mx.cache_clear()
    def boom(*a, **k): raise OSError("net down")
    monkeypatch.setattr(dns.resolver, "resolve", boom)
    assert contacts.has_mx("x.example") is True
    contacts.has_mx.cache_clear()
    def nx(*a, **k): raise dns.resolver.NXDOMAIN()
    monkeypatch.setattr(dns.resolver, "resolve", nx)
    assert contacts.has_mx("y.example") is False
    contacts.has_mx.cache_clear()


def test_email_must_match_whole_address_not_substring():
    assert not email_in_text("doe@acme.co", "mail john.doe@acme.co.in")
    assert not email_in_text("hr@acme.com", "write to thr@acme.com.au")
    assert not email_in_text("hr@acme.co", "write to hr@acme.com")
    assert email_in_text("hr@acme.com", "write to HR@acme.com.")
    assert email_in_text("hr@acme.com", "(hr@acme.com), thanks")
    assert email_in_text("hr@acme.com", "hr@acme.com")


def test_word_at_rewrite_still_bounded():
    # "meet me at example.com" is rewritten to "meet me@example.com"
    assert email_in_text("me@example.com", "meet me at example.com")
    assert not email_in_text("t@example.com", "meet at example.com")
    assert not email_in_text("e@example.com", "meet me at example.com")
