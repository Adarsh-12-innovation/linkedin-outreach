import base64
from datetime import datetime, timezone, timedelta

from v2.replies import (classify_message, classify_thread, message_text,
                        metrics, metrics_text)

UTC = timezone.utc
NOW = datetime(2026, 12, 10, 12, 0, tzinfo=UTC)
ME = "adarshbansal1995@gmail.com"


def _b64(s):
    return base64.urlsafe_b64encode(s.encode()).decode()


def _msg(frm, snippet="", headers=None, text=None):
    hs = [{"name": "From", "value": frm}] + [
        {"name": k, "value": v} for k, v in (headers or {}).items()]
    payload = {"headers": hs}
    if text is not None:
        payload["parts"] = [{"mimeType": "text/plain",
                             "body": {"data": _b64(text)}}]
    return {"id": "x", "snippet": snippet, "payload": payload}


def test_bounce():
    assert classify_message("Mail Delivery <MAILER-DAEMON@google.com>", {}, "x") == "bounce"
    assert classify_message("postmaster@x.com", {}, "x") == "bounce"


def test_auto_reply():
    assert classify_message("a@b.com", {"Auto-Submitted": "auto-replied"}, "hi") == "auto_reply"
    assert classify_message("a@b.com", {"auto-submitted": "no"}, "send cv") == "positive"
    assert classify_message("a@b.com", {}, "I am Out of Office till Monday") == "auto_reply"
    assert classify_message("a@b.com", {}, "I'm on leave") == "auto_reply"


def test_negative():
    for b in ["This is not a fit", "The position is closed", "position filled",
              "We are no longer considering you", "not moving forward",
              "We regret to inform you"]:
        assert classify_message("a@b.com", {}, b) == "negative", b
    assert classify_message("a@b.com", {}, "notice period no longer than 2 weeks") == "positive"


def test_positive():
    assert classify_message("a@b.com", {}, "Please share your CV") == "positive"


def test_thread_first_non_self():
    t = {"messages": [_msg(f"Me <{ME.upper()}>", "hello"),
                      _msg("hr@x.com", "we regret to inform you"),
                      _msg("hr@x.com", "ok")]}
    assert classify_thread(t, ME) == "negative"


def test_thread_no_reply():
    assert classify_thread({"messages": [_msg(ME, "hi")]}, ME) is None
    assert classify_thread({}, ME) is None


def test_thread_uses_full_text_and_headers():
    t = {"messages": [_msg("hr@x.com", "", {"Auto-Submitted": "auto-generated"})]}
    assert classify_thread(t, ME) == "auto_reply"


def test_message_text_strips_quotes():
    txt = "Sure, send it.\n> old\nOn Mon, X wrote:\nquoted stuff"
    assert message_text(_msg("a@b.com", "snip", text=txt)) == "Sure, send it."
    assert message_text(_msg("a@b.com", "snip")) == "snip"
    assert message_text(_msg("a@b.com", "snip", text="")) == "snip"


def test_message_text_nested_parts():
    m = {"snippet": "s", "payload": {"headers": [], "parts": [
        {"mimeType": "multipart/alternative", "parts": [
            {"mimeType": "text/plain", "body": {"data": _b64("deep")}}]}]}}
    assert message_text(m) == "deep"


def _e(days, source, resume, action, rc=None, v2=True):
    e = {"timestamp": (NOW - timedelta(days=days)).isoformat(), "source": source,
         "resume_file": resume, "tailor_action": action}
    if v2:
        e["v2"] = True
    if rc:
        e["reply_class"] = rc
    return e


def _hist():
    return {"contacted_details": [
        _e(1, "linkedin", "A.docx", "create", "positive"),
        _e(2, "linkedin", "L.docx", "none"),
        _e(3, "hn", "A.docx", "reuse", "bounce"),
        _e(10, "hn", "A.docx", "create", "positive"),
        _e(1, "hn", "A.docx", "create", "positive", v2=False),
    ]}


def test_metrics():
    m = metrics(_hist(), NOW)
    assert m["sent"] == 3 and m["replied"] == 1 and m["positive"] == 1
    assert m["bounced"] == 1 and m["auto"] == 0
    assert m["by_source"]["linkedin"] == {"sent": 2, "positive": 1}
    assert m["by_source"]["hn"] == {"sent": 1, "positive": 0}
    assert m["by_resume"]["A.docx"] == {"sent": 2, "positive": 1}
    assert m["by_tailored"]["tailored"] == {"sent": 2, "positive": 1}
    assert m["by_tailored"]["untailored"] == {"sent": 1, "positive": 0}


def test_metrics_empty_and_naive_ts():
    assert metrics({}, NOW)["sent"] == 0
    h = {"contacted_details": [{"v2": True, "timestamp": "2026-12-09T10:00:00"}]}
    assert metrics(h, NOW)["sent"] == 1


def test_metrics_text():
    t = metrics_text(metrics(_hist(), NOW))
    assert "Sent: 3" in t and "linkedin" in t and "tailored" in t


def test_negative_broadened():
    for b in ["we are not hiring", "no openings right now", "no vacancy", "not interested",
              "we decided to go with other candidates", "Unfortunately we cannot proceed",
              "please remove me from your list", "stop emailing me", "please unsubscribe",
              "do not contact me"]:
        assert classify_message("a@b.com", {}, b) == "negative", b
    assert classify_message("a@b.com", {}, "Unfortunately I missed your call. Please share CV") == "positive"


def test_thread_ooo_then_real_reply():
    t = {"messages": [_msg("hr@x.com", "I am out of office"),
                      _msg("hr@x.com", "Please send your CV")]}
    assert classify_thread(t, ME) == "positive"
    t2 = {"messages": [_msg("hr@x.com", "Please send CV"), _msg("hr@x.com", "not interested now")]}
    assert classify_thread(t2, ME) == "negative"
    t3 = {"messages": [_msg("a@b.com", "I am out of office")]}
    assert classify_thread(t3, ME) == "auto_reply"


def test_empty_sender_email():
    assert classify_thread({"messages": [_msg("hr@x.com", "send cv")]}, "") == "positive"


def test_quote_cuts():
    for tail in ["On Mon, Dec 1, 2026 at 10:00 AM Adarsh <a@b.com>\nwrote:\nold",
                 "-----Original Message-----\nold",
                 "From: Adarsh <a@b.com>\nSent: Monday\nTo: x\nold"]:
        assert message_text(_msg("a@b.com", "s", text="Sure.\n" + tail)) == "Sure.", tail


def test_auto_scan_limited_and_days_header():
    body = "Please share CV. " + "x " * 200 + "I'm on leave"
    assert classify_message("a@b.com", {}, body) == "positive"
    assert "last 14 days" in metrics_text(metrics({}, NOW, days=14))


def test_round2_false_negative_probes():
    for b in ["Please send your CV. To unsubscribe click here",
              "Please send your CV. I regret the delay",
              "Please send your CV. I am not interested in relocation, but remote is ok",
              "Unfortunately I was not able to attend, please share CV",
              "Unfortunately I am unable to talk today, call tomorrow",
              "Please send CV. We have no openings preference for location"]:
        assert classify_message("a@b.com", {}, b) == "positive", b
    for b in ["I am not interested in this role.", "Unfortunately the position has been filled",
              "please unsubscribe me", "We regret that we cannot proceed", "We have no openings."]:
        assert classify_message("a@b.com", {}, b) == "negative", b


def test_round3_standalone_rejections():
    for b in ["Unfortunately we have decided not to proceed",
              "Unfortunately, we won't be able to move forward",
              "we are unable to move forward"]:
        assert classify_message("a@b.com", {}, b) == "negative", b
    for b in ["Unfortunately I am unable to talk today, call tomorrow",
              "Unfortunately I was not able to attend, please share CV"]:
        assert classify_message("a@b.com", {}, b) == "positive", b


ROUND4_TABLE = [
    # conditional / logistical "can't proceed" -> still a live lead
    ("If you can't proceed with the call today, let me know a slot", "positive"),
    ("We cannot move forward without your updated CV, please share", "positive"),
    ("Please send CV. I cannot go ahead with the call today, share slots", "positive"),
    ("I am unable to move forward with the call today, can we reschedule", "positive"),
    ("Please send your CV. I won't be able to proceed without it", "positive"),
    ("Please send CV, otherwise we cannot proceed", "positive"),
    ("Unfortunately I am unable to talk today, call tomorrow", "positive"),
    ("Unfortunately I was not able to attend, please share CV", "positive"),
    ("Please send your CV. I regret the delay", "positive"),
    ("To unsubscribe click here", "positive"),
    ("Please send your CV. I am not interested in relocation, but remote is ok", "positive"),
    ("Can we move forward with the interview? Please share CV", "positive"),
    ("Please share your updated CV and current CTC", "positive"),
    ("Thanks, can we connect for a call tomorrow?", "positive"),
    # rejections / opt-outs
    ("Unfortunately we have decided not to proceed", "negative"),
    ("Unfortunately, we won't be able to move forward", "negative"),
    ("we are unable to move forward", "negative"),
    ("We regret to inform you the position is filled", "negative"),
    ("Unfortunately we will not be moving forward with your profile", "negative"),
    ("Please remove me from your mailing list", "negative"),
    ("We are not interested.", "negative"),
    ("Not interested in your profile", "negative"),
    ("We are no longer hiring", "negative"),
    ("No openings at the moment", "negative"),
    ("please unsubscribe", "negative"),
]


def test_round4_table():
    wrong = [(b, exp) for b, exp in ROUND4_TABLE
             if classify_message("a@b.com", {}, b) != exp]
    assert wrong == []


def test_metrics_by_source_uses_origin_when_present():
    h = {"contacted_details": [dict(_e(1, "linkedin", "A.docx", "use", "positive"), origin="xray"),
                               _e(2, "linkedin", "A.docx", "use", None)]}
    m = metrics(h, NOW)
    assert m["by_source"] == {"xray": {"sent": 1, "positive": 1}, "linkedin": {"sent": 1, "positive": 0}}
