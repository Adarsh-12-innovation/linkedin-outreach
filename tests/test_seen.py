from datetime import datetime, timedelta, timezone

from v2.seen import load_seen, post_id, remember

NOW = datetime(2026, 12, 21, 12, 0, tzinfo=timezone.utc)


def test_post_id_reads_numeric_id():
    assert post_id("urn:li:activity:7400000000001") == "7400000000001"
    assert post_id("hn:123") is None and post_id(None) is None


def test_remember_then_load(tmp_path):
    p = tmp_path / "seen.json"
    assert remember(["urn:li:activity:7400000000001", "urn:li:activity:7400000000002"], NOW, p) == 2
    assert set(load_seen(p, NOW)) == {"7400000000001", "7400000000002"}


def test_first_seen_time_is_kept(tmp_path):
    p = tmp_path / "seen.json"
    remember(["urn:li:activity:7400000000001"], NOW, p)
    remember(["urn:li:activity:7400000000001"], NOW + timedelta(hours=5), p)
    assert load_seen(p, NOW)["7400000000001"] == NOW.isoformat()


def test_old_entries_are_pruned(tmp_path):
    p = tmp_path / "seen.json"
    remember(["urn:li:activity:7400000000001"], NOW, p)
    remember(["urn:li:activity:7400000000002"], NOW + timedelta(days=4), p)
    assert set(load_seen(p, NOW + timedelta(days=4))) == {"7400000000002"}


def test_missing_or_corrupt_file_is_empty(tmp_path):
    assert load_seen(tmp_path / "nope.json", NOW) == {}
    bad = tmp_path / "bad.json"
    bad.write_text("{not json", encoding="utf-8")
    assert load_seen(bad, NOW) == {}
