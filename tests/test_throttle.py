from datetime import datetime, timezone, timedelta

from v2.throttle import (decide_recipient, in_send_window, queue_load,
                         queue_save, recipient_log)

UTC = timezone.utc
NOW = datetime(2026, 12, 10, 12, 0, tzinfo=UTC)


def _entry(email, days_ago, kind=None, thread="t1"):
    e = {"email": email, "message_id": "m",
         "timestamp": (NOW - timedelta(days=days_ago)).isoformat()}
    if thread:
        e["thread_id"] = thread
    if kind:
        e["kind"] = kind
    return e


def _log(*entries):
    return recipient_log({"contacted_details": list(entries)})


def test_new_recipient():
    assert decide_recipient("a@x.com", {}, NOW, 7) == ("new", None)


def test_reengage_within_cooldown():
    d, last = decide_recipient("a@x.com", _log(_entry("a@x.com", 3)), NOW, 7)
    assert d == "reengage" and last["thread_id"] == "t1"


def test_skip_when_reengaged():
    log = _log(_entry("a@x.com", 3), _entry("a@x.com", 1, "reengage"))
    assert decide_recipient("a@x.com", log, NOW, 7) == ("skip", None)


def test_old_contact_is_new():
    assert decide_recipient("a@x.com", _log(_entry("a@x.com", 8)), NOW, 7) == ("new", None)


def test_case_insensitive():
    log = _log(_entry("hr@x.com", 3))
    assert decide_recipient("HR@X.com", log, NOW, 7)[0] == "reengage"
    assert "hr@x.com" in _log(_entry("HR@X.com", 3))


def test_no_thread_skips():
    assert decide_recipient("a@x.com", _log(_entry("a@x.com", 3, thread=None)), NOW, 7) == ("skip", None)


def test_bad_entries_ignored():
    log = _log({"email": None, "timestamp": "2026-01-01T00:00:00"},
               {"email": "a@x.com", "timestamp": "garbage"},
               {"email": "a@x.com"})
    assert log == {}


def test_naive_timestamp_is_ist():
    log = _log({"email": "a@x.com", "timestamp": "2026-12-10T10:00:00", "thread_id": "t"})
    assert log["a@x.com"][0]["ts"] == datetime(2026, 12, 10, 4, 30, tzinfo=UTC)
    assert log["a@x.com"][0]["kind"] == "new"


def test_send_window():
    assert in_send_window(datetime(2026, 12, 10, 4, 30, tzinfo=UTC))
    assert not in_send_window(datetime(2026, 12, 10, 15, 0, tzinfo=UTC))


def test_queue_roundtrip(tmp_path):
    p = tmp_path / "q.json"
    assert queue_load(p) == []
    queue_save(p, [{"a": 1}])
    assert queue_load(p) == [{"a": 1}]
    p.write_text("{bad")
    assert queue_load(p) == []
