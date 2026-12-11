from v2.htmlmail import body_part, text_to_html


def test_html_keeps_every_line_blank_lines_and_indent():
    h = text_to_html("Hello Priya,\n\nWhy I'm a fit:\n• RAG — built <x> & y\n   Email:    a@b.com")
    assert h.count("<div>") == 4 and 'height:10px' in h
    assert "&lt;x&gt; &amp; y" in h and "&nbsp;&nbsp;&nbsp;Email:" in h


def test_heading_rule_and_links():
    h = text_to_html("✅ SENT\n------------------------------\n1. https://x.com/a?b=1&c=2 done")
    assert "font-weight:bold" in h and "------" not in h
    assert '<a href="https://x.com/a?b=1&amp;c=2">' in h


def test_body_part_is_alternative_plain_then_html():
    p = body_part("a\nb")
    assert p.get_content_type() == "multipart/alternative"
    assert [x.get_content_type() for x in p.get_payload()] == ["text/plain", "text/html"]
