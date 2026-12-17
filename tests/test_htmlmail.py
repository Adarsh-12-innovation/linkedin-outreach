from v2.htmlmail import body_part, text_to_html


def test_html_keeps_every_line_blank_lines_and_indent():
    h = text_to_html("Hello Priya,\n\nWhy I'm a fit:\n• RAG — built <x> & y\n   Email:    a@b.com")
    assert h.count("<div>") == 3 and "height:14px" in h and ">Why I'm a fit</div>" in h
    assert "&lt;x&gt; &amp; y" in h and "&nbsp;&nbsp;&nbsp;<b>Email:</b>" in h


def test_heading_rule_and_links():
    h = text_to_html("✅ SENT\n------------------------------\n1. https://x.com/a?b=1&c=2 done")
    assert "font-weight:bold" in h and "------" not in h
    assert '<a href="https://x.com/a?b=1&amp;c=2">' in h


def test_body_part_is_alternative_plain_then_html():
    p = body_part("a\nb")
    assert p.get_content_type() == "multipart/alternative"
    assert [x.get_content_type() for x in p.get_payload()] == ["text/plain", "text/html"]


def test_section_headings_and_labels_bold():
    h = text_to_html("Hello Priya,\n\nWhy I'm a fit:\n• RAG — built it\n\nQuick facts:\nTotal experience: 7 years\n"
                     "Resume: https://x/r.docx (also attached)\n   Email:    a@b.com")
    assert "font-weight:bold;font-size:15px" in h and ">Why I'm a fit</div>" in h and ">Quick facts</div>" in h
    assert "<b>Total experience:</b> 7 years" in h and '<b>Resume:</b> <a href="https://x/r.docx">' in h
    assert "<b>Email:</b>" in h and "Hello Priya," in h and "<b>Hello" not in h


def test_sentences_with_colons_are_not_bolded():
    h = text_to_html("Your post centres on two things from the description: agents and RAG.")
    assert "<b>" not in h


def test_to_fill_placeholders_are_highlighted():
    h = text_to_html("Passport Number: [TO FILL: passport number]\nPermanent Address: [TO FILL]\nNationality: Indian")
    assert h.count("<mark") == 2 and "[TO FILL: passport number]</mark>" in h
    assert "<mark" not in text_to_html("Nationality: Indian")
