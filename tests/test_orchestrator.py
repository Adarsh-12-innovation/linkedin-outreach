"""search_outreach_v2 wiring with a fake Gmail client (the real API is never called)."""
import base64
import email
import email.policy
import json
from datetime import datetime, timedelta, timezone
from pathlib import Path

import pytest

import search_outreach_v2 as so
from tests.test_autoreply import FakeGmail, _msg

ROOT = Path(__file__).resolve().parent.parent
LATEST = so.SETTINGS.latest_resume
IN_WINDOW = datetime(2026, 12, 11, 6, 0, tzinfo=timezone.utc)    # 11:30 IST
OUT_WINDOW = datetime(2026, 12, 11, 18, 0, tzinfo=timezone.utc)  # 23:30 IST
ME = so.CONFIG["SENDER_EMAIL"]


def lead(**kw):
    base = {"post_urn": "urn:li:activity:7100000000001",
            "post_url": "https://www.linkedin.com/feed/update/urn:li:activity:7100000000001",
            "full_content": "Contract remote GenAI engineer.\nMust have: Python, RAG\nMail jane@acme.com",
            "poster_name": "Jane Doe", "poster_email": "jane@acme.com", "poster_phone": None,
            "role_title": "GenAI Engineer", "contract_type": "Contract", "location": "Remote",
            "fit_score": 80, "core_skills": ["Python", "RAG"], "source": "linkedin"}
    base.update(kw)
    return base


@pytest.fixture
def env(tmp_path, monkeypatch):
    monkeypatch.chdir(ROOT)
    monkeypatch.setitem(so.CONFIG, "HISTORY_FILE", str(tmp_path / "history.json"))
    monkeypatch.setitem(so.CONFIG, "QUEUE_FILE", str(tmp_path / "queue.json"))
    monkeypatch.setitem(so.CONFIG, "WHATSAPP_QUEUE_FILE", str(tmp_path / "wa.html"))
    monkeypatch.setitem(so.CONFIG, "EXCLUDED_DOMAINS", [])
    monkeypatch.setattr(so, "DRYRUN_DIR", tmp_path / "dry")
    monkeypatch.setattr(so, "DRYRUN_OUT", tmp_path / "dryout")
    monkeypatch.setattr(so, "relative_index", lambda: {LATEST: {"Python", "RAG"}})
    monkeypatch.setattr(so, "publish_variant", lambda p: pytest.fail("must not publish in tests"))
    monkeypatch.setattr(so.time, "sleep", lambda s: None)
    monkeypatch.setattr(so, "call_gemini", lambda *a, **k: "")  # never a real LLM call in tests
    g = FakeGmail()
    monkeypatch.setattr(so, "get_gmail_service", lambda interactive=True, persist=True: g)
    return tmp_path, g


def _raw(body):
    return email.message_from_bytes(base64.urlsafe_b64decode(body["raw"] + "=" * (-len(body["raw"]) % 4)),
                                    policy=email.policy.default)


def test_dry_run_sends_nothing_and_writes_no_history(env, monkeypatch):
    tmp, g = env
    monkeypatch.setattr(so, "get_gmail_service", lambda interactive=True, persist=True: None)
    h = so.load_history()
    out = so.auto_send([lead()], h, dry_run=True, now=IN_WINDOW)
    assert [a["kind"] for a in out["actions"]] == ["send"]
    assert g.sent == []
    assert not (tmp / "history.json").exists()
    assert h["contacted_urns"] == []


def test_real_send_records_v2_entry_and_saves_immediately(env):
    tmp, g = env
    h = so.load_history()
    out = so.auto_send([lead()], h, dry_run=False, now=IN_WINDOW)
    assert len(out["sent"]) == 1
    first = _raw(g.sent[0])
    assert first["To"] == "jane@acme.com" and first["Subject"].startswith("GenAI Engineer")
    names = [p.get_filename() for p in first.walk() if p.get_filename()]
    assert names == ["Adarsh_Bansal_GenAIEngineer_Resume.docx"]
    saved = json.loads((tmp / "history.json").read_text(encoding="utf-8"))
    e = saved["contacted_details"][-1]
    assert e["v2"] is True and e["kind"] == "new" and e["source"] == "linkedin"
    assert e["resume_file"] == LATEST and e["tailor_action"] == "use"
    assert e["matched_skill"] and e["fit_score"] == 80 and e["subject"] == first["Subject"]
    assert "urn:li:activity:7100000000001" in saved["contacted_urns"]
    # summary email to self is the second message
    assert _raw(g.sent[1])["To"] == ME


def test_outside_window_queues_then_flushes(env, monkeypatch):
    import dataclasses
    monkeypatch.setattr(so, "SETTINGS", dataclasses.replace(so.SETTINGS, send_window_ist=(9, 20)))
    tmp, g = env
    h = so.load_history()
    out = so.auto_send([lead()], h, dry_run=False, now=OUT_WINDOW)
    assert out["sent"] == [] and len(out["queued"]) == 1
    assert all(_raw(b)["To"] == ME for b in g.sent)  # only the summary
    assert len(json.loads((tmp / "queue.json").read_text(encoding="utf-8"))) == 1
    # same post found again out of window: not queued twice
    so.auto_send([lead()], h, dry_run=False, now=OUT_WINDOW + timedelta(minutes=30))
    assert len(json.loads((tmp / "queue.json").read_text(encoding="utf-8"))) == 1
    g.sent.clear()
    out = so.auto_send([], h, dry_run=False, now=OUT_WINDOW + timedelta(hours=12))  # 11:30 IST
    assert len(out["sent"]) == 1 and _raw(g.sent[0])["To"] == "jane@acme.com"
    assert json.loads((tmp / "queue.json").read_text(encoding="utf-8")) == []


def _entry(age_hours, tid="t1", **kw):
    e = {"urn": "urn:li:activity:7100000000009", "url": "u", "email": "jane@acme.com", "thread_id": tid,
         "message_id": "m0", "v2": True, "kind": "new", "followed_up": False,
         "role_title": "GenAI Engineer", "matched_skill": "RAG", "resume_file": LATEST,
         "timestamp": (IN_WINDOW - timedelta(hours=age_hours)).isoformat()}
    e.update(kw)
    return e


def test_followup_sent_in_thread_after_24h(env):
    tmp, g = env
    g.threads_by_id["t1"] = {"id": "t1", "messages": [
        _msg("m0", f"Adarsh Bansal <{ME}>", "intro", subject="GenAI Engineer (Contract, Remote)", msgid="<a@x>")]}
    h = {"contacted_urns": [], "contacted_emails": [], "contacted_details": [_entry(25)]}
    sent = so.process_followups(g, h, IN_WINDOW, lambda: None)
    assert len(sent) == 1 and h["contacted_details"][0]["followed_up"] is True
    m = _raw(g.sent[0])
    assert g.sent[0]["threadId"] == "t1"
    assert m["Subject"] == "Re: GenAI Engineer (Contract, Remote)" and m["In-Reply-To"] == "<a@x>"
    assert so.resume_url(LATEST, so.SETTINGS.resume_url_prefix) in next(x for x in m.walk() if x.get_content_type() == "text/plain").get_payload(decode=True).decode()


def test_followup_skipped_when_recruiter_replied_or_not_v2(env):
    tmp, g = env
    g.threads_by_id["t1"] = {"id": "t1", "messages": [
        _msg("m0", f"Adarsh Bansal <{ME}>", "intro", ts=1),
        _msg("r1", "Priya <priya@x.com>", "Thanks, please share your notice period.", ts=2)]}
    h = {"contacted_details": [_entry(25), _entry(25, tid="t2", v2=False, email="b@y.com"),
                               _entry(10, tid="t3", email="c@z.com")]}
    assert so.process_followups(g, h, IN_WINDOW, lambda: None) == []
    assert h["contacted_details"][0]["reply_class"] == "positive"
    assert h["contacted_details"][0]["followed_up"] is True
    assert g.sent == []


def test_notifications_suppressed_when_disabled(monkeypatch):
    monkeypatch.setitem(so._NOTIFY, "enabled", False)
    monkeypatch.setattr(so, "get_gmail_service", lambda interactive=True, persist=True: pytest.fail("no gmail in dry run"))
    so.send_linkedin_auth_error_notification(401)
    so.send_rate_limit_notification()


def test_whatsapp_link_and_queue_file(tmp_path):
    assert so.format_whatsapp_link("98765 43210", "hi there").startswith("https://wa.me/919876543210?text=hi%20there")
    assert so.format_whatsapp_link("123", "x") == ""
    ad = {"lead": {"poster_phone": "+919876543210", "poster_name": "A", "role_title": "R", "company": "C"},
          "whatsapp": "Hello"}
    so.write_whatsapp_queue([ad], tmp_path / "wa.html")
    assert 'href="https://wa.me/919876543210?text=Hello"' in (tmp_path / "wa.html").read_text(encoding="utf-8")


def test_parse_sources_only_known_and_implemented():
    assert so.parse_sources("linkedin,reddit,hn") == ["linkedin", "hn"]


def test_load_replay_reads_stage2_posts(tmp_path):
    p = tmp_path / "r.json"
    p.write_text(json.dumps({"stage2_passed_posts": [{"urn": "urn:li:activity:1", "url": "u", "content": "c"}]}),
                 encoding="utf-8")
    assert so.load_replay(p) == [{"post_urn": "urn:li:activity:1", "entity_urn": "urn:li:activity:1",
                                  "post_url": "u", "full_content": "c", "source": "linkedin"}]


# ---------------- review round 1 ----------------

class FakeRun:
    """Records git invocations; answers rev-parse with the given branch."""
    def __init__(self, branch="main", fail=()):
        self.branch, self.fail, self.calls = branch, set(fail), []

    def __call__(self, cmd, **kw):
        self.calls.append(cmd)
        sub = cmd[1]
        out = self.branch + "\n" if cmd[1:3] == ["rev-parse", "--abbrev-ref"] else ""
        rc = 1 if sub in self.fail else 0
        return type("R", (), {"returncode": rc, "stdout": out, "stderr": ""})()


def test_git_sync_skips_off_main():
    r = FakeRun(branch="feature/outreach-v2")
    assert so.git_sync_pull(run=r) is False
    so.git_sync_push(run=r)
    assert all(c[1] == "rev-parse" for c in r.calls)


def test_git_sync_on_main_ff_only_and_push_head():
    r = FakeRun()
    assert so.git_sync_pull(run=r) is True
    assert ["git", "pull", "--ff-only", "origin", "main"] in r.calls
    assert not any(c[1] in ("stash", "rebase") or "--rebase" in c for c in r.calls)
    so.git_sync_push(run=r)
    assert ["git", "push", "origin", "HEAD:main"] in r.calls


def test_git_sync_pull_failure_reported():
    assert so.git_sync_pull(run=FakeRun(fail={"pull"})) is False


def test_reengage_marks_original_thread_followed_up(env):
    tmp, g = env
    g.threads_by_id["t1"] = {"id": "t1", "messages": [
        _msg("m0", f"Adarsh Bansal <{ME}>", "intro", subject="GenAI Engineer", msgid="<a@x>")]}
    h = {"contacted_urns": [], "contacted_emails": [], "contacted_details": [_entry(30)]}
    ad = {"kind": "reengage", "to": "jane@acme.com", "thread_id": "t1", "body": "b", "subject": None,
          "attach": None, "attach_name": None, "matched_skill": None, "tailor": None,
          "lead": {"post_urn": "urn:li:activity:7100000000005", "role_title": "X"}}
    so.execute_action(g, ad, h, lambda: None)
    assert h["contacted_details"][0]["followed_up"] is True
    assert so.process_followups(g, h, IN_WINDOW, lambda: None) == []


def test_followup_skipped_when_later_contact_to_same_email(env):
    tmp, g = env
    g.threads_by_id["t1"] = {"id": "t1", "messages": [_msg("m0", f"Adarsh Bansal <{ME}>", "intro")]}
    later = _entry(2, tid="t9", kind="reengage", followed_up=True)
    h = {"contacted_details": [_entry(30), later]}
    assert so.process_followups(g, h, IN_WINDOW, lambda: None) == []
    assert g.sent == []


def test_followup_attaches_resume(env):
    tmp, g = env
    g.threads_by_id["t1"] = {"id": "t1", "messages": [_msg("m0", f"Adarsh Bansal <{ME}>", "intro")]}
    h = {"contacted_details": [_entry(25, attach_name="Adarsh_Bansal_GenAIEngineer_Resume.docx")]}
    assert len(so.process_followups(g, h, IN_WINDOW, lambda: None)) == 1
    names = [p.get_filename() for p in _raw(g.sent[0]).walk() if p.get_filename()]
    assert names == ["Adarsh_Bansal_GenAIEngineer_Resume.docx"]


def test_phrase_budget_is_split_and_rolls_forward(monkeypatch):
    monkeypatch.setitem(so.CONFIG, "MAX_POSTS_PER_RUN", 100)
    monkeypatch.setitem(so.CONFIG, "SEARCH_PHRASES", ["a", "b", "c", "d", "e"])
    monkeypatch.setattr(so, "_human_delay", lambda *a: None)
    limits, n = [], iter(range(10**12, 10**13))

    def fake_search(session, phrase, seen_ids, limit=None, **kw):
        limits.append(limit)
        got = 5 if phrase == "a" else limit  # "a" under-uses its share
        return [{"post_urn": f"urn:li:activity:{next(n)}"} for _ in range(got)]

    monkeypatch.setattr(so, "search_linkedin_posts", fake_search)
    so.fetch_all_search_results(object(), {"contacted_urns": []})
    assert limits == [20, 24, 24, 24, 23]


# ── per-phrase paging ──

class _SearchResp:
    def __init__(self, data):
        self.status_code, self._data = 200, data

    def json(self):
        return self._data


def _page(ids, token="tok"):
    return {"included": [{"$type": "com.linkedin.voyager.dash.feed.Update",
                          "entityUrn": f"urn:li:fsd_update:(urn:li:activity:{i},X)",
                          "commentary": {"text": {"text": f"post {i}"}}} for i in ids],
            "data": {"elements": [{"*update": f"urn:li:fsd_update:(urn:li:activity:{i},X)"} for i in ids],
                     "paginationToken": token}}


class _Session:
    def __init__(self, pages):
        self.pages, self.calls = list(pages), 0

    def get(self, url, timeout=20):
        self.calls += 1
        return _SearchResp(self.pages.pop(0) if self.pages else {"included": [], "data": {}})


def _ids(start, n):
    return [str(10**12 + start + k) for k in range(n)]


@pytest.fixture
def no_sleep(monkeypatch):
    monkeypatch.setattr(so.time, "sleep", lambda s: None)


def test_seen_posts_do_not_use_up_the_phrase_budget(no_sleep):
    s = _Session([_page(_ids(0, 20)), _page(_ids(20, 20))])
    seen = set(_ids(0, 20))  # page 1 already found by an earlier phrase in this run
    got = so.search_linkedin_posts(s, "x", seen, limit=15, max_pages=5)
    assert len(got) == 15 and s.calls == 2


def test_phrase_stops_when_caught_up_with_earlier_runs(no_sleep):
    prior = set(_ids(5, 15))  # 15 of page 1's 20 were fetched by the previous run
    s = _Session([_page(_ids(0, 20)), _page(_ids(20, 20))])
    got = so.search_linkedin_posts(s, "x", set(prior), limit=100, prior_ids=prior, max_pages=5)
    assert len(got) == 5 and s.calls == 1


def test_phrase_respects_page_cap_and_counts_pages(no_sleep):
    s = _Session([_page(_ids(k * 20, 20)) for k in range(6)])
    stats = {"pages": 0}
    got = so.search_linkedin_posts(s, "x", set(), limit=1000, max_pages=3, stats=stats)
    assert len(got) == 60 and s.calls == 3 and stats["pages"] == 3


def _page_budget_run(monkeypatch, phrases, per_phrase, per_run, used):
    """Run fetch_all_search_results with a fake search that uses `used(phrase, share)` pages."""
    monkeypatch.setitem(so.CONFIG, "MAX_POSTS_PER_RUN", 1000)
    monkeypatch.setitem(so.CONFIG, "SEARCH_PHRASES", phrases)
    monkeypatch.setitem(so.CONFIG, "SEARCH_MAX_PAGES_PER_PHRASE", per_phrase)
    monkeypatch.setitem(so.CONFIG, "SEARCH_MAX_PAGES_PER_RUN", per_run)
    monkeypatch.setattr(so, "_human_delay", lambda *a: None)
    caps, n = [], iter(range(10**12, 10**13))

    def fake_search(session, phrase, seen_ids, limit=None, prior_ids=None, max_pages=None, stats=None):
        caps.append(max_pages)
        k = used(phrase, max_pages)
        stats["pages"] += k
        stats["end"] = "page_cap" if k == max_pages else "caught_up"
        return [{"post_urn": f"urn:li:activity:{next(n)}"}]

    monkeypatch.setattr(so, "search_linkedin_posts", fake_search)
    so.fetch_all_search_results(object(), {"contacted_urns": []})
    return caps


def test_page_budget_is_shared_fairly_and_rolls_forward(monkeypatch):
    # 8 pages over 4 phrases = 2 each; "a" stops after 1 page, so its spare page rolls forward
    caps = _page_budget_run(monkeypatch, ["a", "b", "c", "d"], 4, 8,
                            lambda p, share: 1 if p == "a" else share)
    assert caps == [2, 3, 2, 2]


def test_every_phrase_gets_pages_even_when_early_ones_use_their_cap(monkeypatch):
    caps = _page_budget_run(monkeypatch, ["a", "b", "c"], 5, 6, lambda p, share: share)
    assert caps == [2, 2, 2]  # first-come would have been [5, 1] and skipped "c"


def test_per_phrase_cap_still_applies(monkeypatch):
    caps = _page_budget_run(monkeypatch, ["a", "b"], 3, 25, lambda p, share: share)
    assert caps == [3, 3]


def test_phrase_specific_cap_overrides_default(monkeypatch):
    monkeypatch.setattr(so, "PHRASE_PAGE_CAPS", {"b": 7})
    caps = _page_budget_run(monkeypatch, ["a", "b"], 3, 25, lambda p, share: 1)
    assert caps == [3, 7]  # "b" gets its own cap; "a" keeps the default


def test_phrase_specific_cap_still_limited_by_page_budget(monkeypatch):
    monkeypatch.setattr(so, "PHRASE_PAGE_CAPS", {"b": 7})
    caps = _page_budget_run(monkeypatch, ["a", "b"], 3, 4, lambda p, share: 1)
    assert caps == [2, 3]  # 4 pages total: "b" can't exceed what is left


def test_ai_contract_hiring_has_a_cap_of_7():
    assert so.PHRASE_PAGE_CAPS["ai contract hiring"] == 7


def test_phrase_coverage_is_recorded_and_truncation_flagged(monkeypatch):
    _page_budget_run(monkeypatch, ["a", "b"], 4, 8, lambda p, share: share if p == "a" else 1)
    rows = {r["phrase"]: r for r in so.LAST_SEARCH_STATS}
    assert rows["a"]["end"] == "page_cap" and rows["a"]["pages"] == 4
    assert rows["b"]["end"] == "caught_up"
    text = so.phrase_coverage_text(so.LAST_SEARCH_STATS)
    assert "possibly truncated" in text and "1 phrase(s) may have unread posts: a" in text


def test_phrases_skipped_by_post_budget_are_reported(monkeypatch):
    monkeypatch.setitem(so.CONFIG, "MAX_POSTS_PER_RUN", 1)
    monkeypatch.setitem(so.CONFIG, "SEARCH_PHRASES", ["a", "b"])
    monkeypatch.setattr(so, "_human_delay", lambda *a: None)
    monkeypatch.setattr(so, "search_linkedin_posts",
                        lambda s, p, seen, limit=None, stats=None, **kw:
                        stats.update(end="post_share") or [{"post_urn": "urn:li:activity:1000000000001"}])
    so.fetch_all_search_results(object(), {"contacted_urns": []})
    assert [r["end"] for r in so.LAST_SEARCH_STATS] == ["post_share", "skipped"]


@pytest.mark.parametrize("pages, limit, max_pages, prior, end", [
    ([_page(_ids(0, 20)), _page(_ids(20, 20))], 100, 2, set(), "page_cap"),
    ([_page(_ids(0, 20)), _page(_ids(20, 20))], 10, 5, set(), "post_share"),
    ([_page(_ids(0, 20)), _page(_ids(20, 3), token=None)], 100, 5, set(), "exhausted"),
    ([_page(_ids(0, 20))], 100, 5, set(_ids(0, 20)), "caught_up"),
    ([], 100, 5, set(), "exhausted"),
])
def test_search_reports_why_a_phrase_stopped(no_sleep, pages, limit, max_pages, prior, end):
    stats = {"pages": 0}
    so.search_linkedin_posts(_Session(pages), "x", set(prior), limit=limit, prior_ids=prior,
                             max_pages=max_pages, stats=stats)
    assert stats["end"] == end


def test_search_reports_request_errors(no_sleep, caplog):
    class Bad:
        def get(self, url, timeout=20):
            raise ConnectionError("down")
    stats = {"pages": 0}
    assert so.search_linkedin_posts(Bad(), "x", set(), limit=10, max_pages=3, stats=stats) == []
    assert stats["end"] == "error" and stats["error"] == "ConnectionError: down"


def test_http_error_status_and_retry_after_are_logged(no_sleep, caplog):
    class Throttled:
        status_code, headers = 429, {"Retry-After": "120"}

    class Sess:
        def get(self, url, timeout=20):
            return Throttled()
    stats = {"pages": 0}
    with caplog.at_level("WARNING"):
        assert so.search_linkedin_posts(Sess(), "genai", set(), limit=10, max_pages=3, stats=stats) == []
    assert stats["end"] == "error" and stats["error"] == "HTTP 429, Retry-After 120"
    assert "HTTP 429, Retry-After 120" in caplog.text


def test_request_error_detail_reaches_phrase_stats(monkeypatch):
    monkeypatch.setitem(so.CONFIG, "SEARCH_PHRASES", ["a"])
    monkeypatch.setattr(so, "search_linkedin_posts",
                        lambda s, p, seen, limit=None, stats=None, **kw: stats.update(end="error", error="HTTP 999") or [])
    so.fetch_all_search_results(object(), {"contacted_urns": []})
    assert so.LAST_SEARCH_STATS[0]["error"] == "HTTP 999"
    assert "HTTP 999" in so.phrase_coverage_text(so.LAST_SEARCH_STATS)


def test_phrase_stats_are_appended(tmp_path):
    p = tmp_path / "stats.jsonl"
    row = {"phrase": "a", "pages": 1, "page_share": 3, "new": 4, "post_share": 34, "end": "caught_up"}
    so.save_phrase_stats([row], datetime(2026, 12, 21, tzinfo=timezone.utc), p)
    so.save_phrase_stats([row], datetime(2026, 12, 22, tzinfo=timezone.utc), p)
    lines = [json.loads(x) for x in p.read_text(encoding="utf-8").splitlines()]
    assert len(lines) == 2 and lines[0]["phrases"] == [row]


def test_catchup_detected_from_last_run_gap(tmp_path):
    p = tmp_path / "stats.jsonl"
    now = datetime(2026, 12, 28, 6, tzinfo=timezone.utc)
    assert so.is_catchup_run(now, p)  # no earlier run on record
    so.save_phrase_stats([{"phrase": "a"}], now - timedelta(days=2), p)
    so.save_phrase_stats([{"phrase": "a"}], now - timedelta(hours=3), p)  # the LAST line counts
    assert not so.is_catchup_run(now, p)
    assert not so.is_catchup_run(now + timedelta(hours=4, minutes=59), p)  # 7h59m gap
    assert so.is_catchup_run(now + timedelta(hours=9), p)  # 12 h gap, e.g. overnight


def test_catchup_tolerates_a_corrupt_stats_file(tmp_path):
    p = tmp_path / "stats.jsonl"
    p.write_text("not json\n", encoding="utf-8")
    assert so.is_catchup_run(datetime(2026, 12, 28, tzinfo=timezone.utc), p)


def test_catchup_run_uses_the_larger_budgets(monkeypatch):
    monkeypatch.setitem(so.CONFIG, "SEARCH_PHRASES", ["a", "b"])
    monkeypatch.setitem(so.CONFIG, "MAX_POSTS_PER_RUN", 300)
    monkeypatch.setitem(so.CONFIG, "MAX_POSTS_PER_CATCHUP_RUN", 500)
    monkeypatch.setitem(so.CONFIG, "SEARCH_MAX_PAGES_PER_RUN", 25)
    monkeypatch.setitem(so.CONFIG, "SEARCH_MAX_PAGES_PER_CATCHUP_RUN", 40)
    monkeypatch.setitem(so.CONFIG, "SEARCH_MAX_PAGES_PER_PHRASE", 100)
    monkeypatch.setattr(so, "_human_delay", lambda *a: None)
    seen = []

    def fake_search(session, phrase, seen_ids, limit=None, prior_ids=None, max_pages=None, stats=None):
        seen.append((limit, max_pages))
        return []

    monkeypatch.setattr(so, "search_linkedin_posts", fake_search)
    so.fetch_all_search_results(object(), {"contacted_urns": []})
    so.fetch_all_search_results(object(), {"contacted_urns": []}, catchup=True)
    assert seen == [(150, 13), (300, 25), (250, 20), (500, 40)]


def test_catchup_never_lowers_the_normal_budget(monkeypatch):
    monkeypatch.setitem(so.CONFIG, "SEARCH_PHRASES", ["a"])
    monkeypatch.setitem(so.CONFIG, "MAX_POSTS_PER_RUN", 600)
    monkeypatch.setitem(so.CONFIG, "MAX_POSTS_PER_CATCHUP_RUN", 500)
    monkeypatch.setitem(so.CONFIG, "SEARCH_MAX_PAGES_PER_PHRASE", 100)
    got = []
    monkeypatch.setattr(so, "search_linkedin_posts",
                        lambda *a, limit=None, **k: got.append(limit) or [])
    so.fetch_all_search_results(object(), {"contacted_urns": []}, catchup=True)
    assert got == [600]


def test_phrase_stats_record_catchup_flag(tmp_path):
    p = tmp_path / "stats.jsonl"
    so.save_phrase_stats([{"phrase": "a"}], datetime(2026, 12, 28, tzinfo=timezone.utc), p, catchup=True)
    assert json.loads(p.read_text(encoding="utf-8"))["catchup"] is True


def test_prior_run_posts_are_skipped(monkeypatch):
    monkeypatch.setitem(so.CONFIG, "SEARCH_PHRASES", ["a"])
    got = {}

    def fake_search(session, phrase, seen_ids, limit=None, prior_ids=None, **kw):
        got["seen"], got["prior"] = set(seen_ids), prior_ids
        return []

    monkeypatch.setattr(so, "search_linkedin_posts", fake_search)
    so.fetch_all_search_results(object(), {"contacted_urns": ["urn:li:activity:1111111111111"]},
                                prior_ids={"2222222222222"})
    assert got["seen"] == {"1111111111111", "2222222222222"} and got["prior"] == {"2222222222222"}


def test_dry_run_flag_implies_no_git_sync(monkeypatch):
    calls = []
    monkeypatch.setattr(so, "git_sync_pull", lambda *a, **k: calls.append("pull") or True)
    monkeypatch.setattr(so, "git_sync_push", lambda *a, **k: calls.append("push"))
    monkeypatch.setattr(so, "refresh_resumes", lambda *a, **k: [])
    monkeypatch.setattr(so, "SOURCES", {"linkedin": lambda ctx: []})
    monkeypatch.setattr(so, "save_run", lambda *a, **k: None)
    monkeypatch.setattr(so, "auto_send", lambda *a, **k: {"actions": []})
    monkeypatch.setattr(so.sys, "argv", ["x", "--dry-run", "--sources", "linkedin"])
    so.main()
    assert calls == []


def test_dry_run_gmail_does_not_write_token(tmp_path, monkeypatch):
    tok = tmp_path / "token.json"
    tok.write_text(json.dumps({"scopes": so.CONFIG["GMAIL_SCOPES"], "token": "t", "refresh_token": "r",
                               "client_id": "c", "client_secret": "s",
                               "expiry": "2000-01-01T00:00:00Z"}), encoding="utf-8")
    before = tok.read_text(encoding="utf-8")
    monkeypatch.setitem(so.CONFIG, "GMAIL_TOKEN_FILE", str(tok))
    monkeypatch.delenv("GMAIL_TOKEN_JSON", raising=False)
    import google.oauth2.credentials as gc
    monkeypatch.setattr(gc.Credentials, "refresh", lambda self, req: setattr(self, "token", "new"))
    import googleapiclient.discovery as gd
    monkeypatch.setattr(gd, "build", lambda *a, **k: "svc")
    assert so.get_gmail_service(interactive=False, persist=False) == "svc"
    assert tok.read_text(encoding="utf-8") == before


# ---------------- final review ----------------

def _main_env(monkeypatch, tmp_path, argv, pull_ok=True, fresh=(), stage1=(), extracted=(), classify=None):
    """Run main() with every side effect faked; returns the recorded calls."""
    rec = {"auto_send": [], "refresh": [], "push": 0, "save_run": []}
    monkeypatch.chdir(ROOT)
    monkeypatch.setattr(so.os, "chdir", lambda p: None)
    monkeypatch.setattr(so, "load_history", lambda: {"contacted_urns": [], "contacted_details": []})
    monkeypatch.setattr(so, "git_sync_pull", lambda *a, **k: pull_ok)
    monkeypatch.setattr(so, "git_sync_push", lambda *a, **k: rec.__setitem__("push", rec["push"] + 1))
    monkeypatch.setattr(so, "refresh_resumes", lambda dry, today, publish=True: rec["refresh"].append(publish) or [])
    monkeypatch.setattr(so, "SOURCES", {"hn": lambda ctx: list(fresh)})
    monkeypatch.setattr(so, "stage_i_filter", lambda items: list(stage1))
    monkeypatch.setattr(so, "classify_leads",
                        classify or (lambda items, failed=None: (list(extracted), list(extracted))))
    if so.PENDING_PATH.resolve().is_relative_to(ROOT.resolve()):
        monkeypatch.setattr(so, "PENDING_PATH", tmp_path / "pending_classify.json")
    monkeypatch.setattr(so, "save_run", lambda *a, **k: rec["save_run"].append((a, k)))

    def fake_auto_send(leads, history, dry_run=False, now=None, plan_history=None, allow_publish=None):
        rec["auto_send"].append({"leads": leads, "dry_run": dry_run, "allow_publish": allow_publish})
        return {"actions": [], "sent": [], "queued": [], "followed_up": [], "autoreplies": []}

    monkeypatch.setattr(so, "auto_send", fake_auto_send)
    monkeypatch.setattr(so.sys, "argv", ["x", *argv])
    so.main()
    return rec


POST = {"post_urn": "hn:1", "full_content": "x", "source": "hn"}


@pytest.mark.parametrize("fresh,stage1,extracted", [
    ((), (), ()),                      # no new posts
    ((POST,), (), ()),                 # Stage I empty
    ((POST,), (POST,), ()),            # Stage II empty
])
def test_quiet_run_still_runs_maintenance(monkeypatch, tmp_path, fresh, stage1, extracted):
    rec = _main_env(monkeypatch, tmp_path, ["--test", "--sources", "hn"],
                    fresh=fresh, stage1=stage1, extracted=extracted)
    assert len(rec["auto_send"]) == 1
    call = rec["auto_send"][0]
    assert call["leads"] == [] and call["dry_run"] is True and call["allow_publish"] is False
    assert rec["save_run"] and rec["save_run"][0][1]["dry_run"] is True


def test_no_git_sync_never_publishes(monkeypatch, tmp_path):
    rec = _main_env(monkeypatch, tmp_path, ["--no-git-sync", "--sources", "hn"])
    assert rec["refresh"] == [False]
    assert rec["auto_send"][0]["allow_publish"] is False and rec["auto_send"][0]["dry_run"] is False
    assert rec["push"] == 0


def test_failed_pull_never_publishes(monkeypatch, tmp_path):
    rec = _main_env(monkeypatch, tmp_path, ["--sources", "hn"], pull_ok=False)
    assert rec["refresh"] == [False]
    assert rec["auto_send"][0]["allow_publish"] is False
    assert rec["push"] == 0


def test_successful_pull_allows_publish(monkeypatch, tmp_path):
    rec = _main_env(monkeypatch, tmp_path, ["--sources", "hn"], pull_ok=True)
    assert rec["refresh"] == [True] and rec["auto_send"][0]["allow_publish"] is True
    assert rec["push"] == 1


def test_auto_send_allow_publish_false_passes_noop_publish(env, monkeypatch):
    seen = {}

    def fake_plan(*a, **k):
        seen["publish"] = k["publish"]
        return []

    monkeypatch.setattr(so, "plan_actions", fake_plan)
    so.auto_send([], so.load_history(), dry_run=False, now=IN_WINDOW, allow_publish=False)
    assert seen["publish"] is not so.publish_variant and seen["publish"]("x") is False


def test_refresh_resumes_no_publish_keeps_local(monkeypatch):
    monkeypatch.chdir(ROOT)
    monkeypatch.setattr(so, "refresh_docx", lambda path, today: True)
    monkeypatch.setattr(so, "publish_variant", lambda p: pytest.fail("must not push"))
    changed = so.refresh_resumes(False, datetime(2026, 12, 11).date(), publish=False)
    assert changed  # Latest exists in the repo


def test_dry_run_writes_run_log_and_whatsapp_queue_under_cache(env, monkeypatch):
    tmp, g = env
    monkeypatch.setitem(so.CONFIG, "RESULTS_DIR", str(tmp / "results"))
    path = so.save_run([], [], [], [], None, ["hn"], "test", dry_run=True)
    assert Path(path).parent == tmp / "dryout" and not (tmp / "results").exists()
    monkeypatch.setattr(so, "get_gmail_service", lambda interactive=True, persist=True: None)
    so.auto_send([lead(poster_email=None, poster_phone="+919876543210")], so.load_history(),
                 dry_run=True, now=IN_WINDOW)
    assert not (tmp / "wa.html").exists()
    assert (tmp / "dryout" / "wa.html").exists()


def test_git_sync_push_stages_variant_index_and_checks_commit(tmp_path, monkeypatch):
    monkeypatch.chdir(tmp_path)
    (tmp_path / "resumes" / "generated").mkdir(parents=True)
    (tmp_path / "resumes" / "generated" / "index.json").write_text("{}")
    r = FakeRun()
    so.git_sync_push(run=r)
    assert ["git", "add", str(Path("resumes/generated") / "index.json")] in r.calls
    r = FakeRun(fail={"commit"})
    so.git_sync_push(run=r)
    assert not any(c[1] == "push" for c in r.calls)


def test_xray_origin_recorded_on_history_entry(env):
    tmp, g = env
    h = so.load_history()
    so.auto_send([lead(origin="xray")], h, dry_run=False, now=IN_WINDOW)
    e = h["contacted_details"][-1]
    assert e["source"] == "linkedin" and e["origin"] == "xray"
    so.auto_send([lead(post_urn="urn:li:activity:7100000000002", poster_email="bob@beta.com",
                       full_content="Contract remote GenAI engineer.\nMust have: Python, RAG\nMail bob@beta.com")],
                 h, dry_run=False, now=IN_WINDOW)
    assert "origin" not in h["contacted_details"][-1]


# ------------------------------------------------------------- Task 18: pool + rewrite wiring
def test_refresh_resumes_covers_every_root_docx(monkeypatch):
    monkeypatch.chdir(ROOT)
    seen = []
    monkeypatch.setattr(so, "refresh_docx", lambda path, today: seen.append(Path(path).name) or False)
    so.refresh_resumes(False, datetime(2026, 12, 11).date(), publish=False)
    assert "Adarsh_Bansal_GenAI_Conversational_AI_Engineer.docx" in seen
    assert seen.count("Adarsh_Bansal_ML_GenAI_Agentic_AI_Latest.docx") == 1


def test_auto_send_passes_gemini_bulk_caller(env, monkeypatch):
    seen, calls = {}, []

    def fake_plan(*a, **k):
        seen["call_llm"] = k["call_llm"]
        return []

    monkeypatch.setattr(so, "plan_actions", fake_plan)
    monkeypatch.setitem(so._GEMINI_STATE, "exhausted", False)
    monkeypatch.setattr(so, "call_gemini", lambda prompt, model=None, **k: calls.append((prompt, model, k)) or "[]")
    so.auto_send([], so.load_history(), dry_run=True, now=IN_WINDOW)
    assert seen["call_llm"]("p") == "[]"
    assert calls == [("p", so.SETTINGS.bulk_model, {"notify": False, "retry": False})]


def test_summary_lists_rewritten_bullets():
    ad = {"kind": "send", "to": "a@b.com", "lead": {"poster_name": "A", "company": "B"},
          "tailor": {"action": "create", "added": ["Kafka"], "not_added": []},
          "rewrites": [{"project": "Lakehouse", "before": "Built ETL.", "after": "Built Kafka ETL."}]}
    body = so.build_summary([ad], [], [], [], [], [], [], {"contacted_details": []},
                            datetime(2026, 12, 11, tzinfo=timezone.utc))
    assert "Lakehouse" in body and "Built ETL." in body and "Built Kafka ETL." in body


# ------------------------------------------------- Task 18 r1: rewrite caller never cascades
class _Resp:
    status_code = 429

    def raise_for_status(self):
        raise RuntimeError("429")


@pytest.fixture
def gemini_429(monkeypatch):
    import requests
    posts, alerts = [], []
    for i in range(1, 8):
        monkeypatch.setitem(so.CONFIG, f"GEMINI_API_KEY_{i}", f"fake-{i}")
    monkeypatch.setattr(requests, "post", lambda *a, **k: posts.append(1) or _Resp())
    monkeypatch.setattr(so.time, "sleep", lambda s: None)
    monkeypatch.setattr(so, "send_rate_limit_notification", lambda: alerts.append(1))
    monkeypatch.setitem(so._GEMINI_STATE, "exhausted", False)
    return posts, alerts


def test_rewrite_llm_exhaustion_no_alert_no_retry_cascade(gemini_429):
    posts, alerts = gemini_429
    call = so.rewrite_llm()
    assert call("prompt") == ""
    assert len(posts) == 7  # one attempt per key, no per-key retries
    assert alerts == [] and so._GEMINI_STATE["exhausted"] is True
    assert call("again") == "" and len(posts) == 7  # short-circuits once exhausted


def test_rewrite_llm_short_circuits_after_run_level_exhaustion(gemini_429):
    posts, alerts = gemini_429
    assert so.call_gemini("classify") == ""  # classify path: retries + alert as before
    assert len(posts) == 14 and alerts == [1] and so._GEMINI_STATE["exhausted"] is True
    assert so.rewrite_llm()("rewrite") == "" and len(posts) == 14 and alerts == [1]


def test_auto_send_uses_rewrite_llm(env, monkeypatch):
    seen = {}
    monkeypatch.setattr(so, "plan_actions", lambda *a, **k: seen.update(k) or [])
    monkeypatch.setitem(so._GEMINI_STATE, "exhausted", True)
    monkeypatch.setattr(so, "call_gemini", lambda *a, **k: pytest.fail("must short-circuit"))
    so.auto_send([], so.load_history(), dry_run=True, now=IN_WINDOW)
    assert seen["call_llm"]("p") == ""


def test_successful_call_clears_transient_exhaustion(monkeypatch):
    import requests

    class _Ok:
        status_code = 200
        def raise_for_status(self): pass
        def json(self): return {"candidates": [{"content": {"parts": [{"text": "[1]"}]}}]}

    for i in range(1, 8):
        monkeypatch.setitem(so.CONFIG, f"GEMINI_API_KEY_{i}", f"fake-{i}")
    monkeypatch.setitem(so._GEMINI_STATE, "exhausted", True)  # an earlier batch hit an all-keys outage
    monkeypatch.setattr(requests, "post", lambda *a, **k: _Ok())
    assert so.call_gemini("classify", notify=False) == "[1]"
    assert so._GEMINI_STATE["exhausted"] is False


def test_gmail_never_opens_browser_on_github_actions(monkeypatch, tmp_path):
    monkeypatch.setenv("GITHUB_ACTIONS", "true")
    monkeypatch.delenv("GMAIL_TOKEN_JSON", raising=False)
    monkeypatch.setitem(so.CONFIG, "GMAIL_TOKEN_FILE", str(tmp_path / "token.json"))
    monkeypatch.setitem(so.CONFIG, "GMAIL_CREDENTIALS_FILE", str(tmp_path / "credentials.json"))
    assert so.get_gmail_service(interactive=True) is None


def test_default_sends_at_any_hour(env):
    tmp, g = env
    assert so.SETTINGS.send_window_ist == (0, 24)
    out = so.auto_send([lead()], so.load_history(), dry_run=False, now=OUT_WINDOW)  # 23:30 IST
    assert len(out["sent"]) == 1 and out["queued"] == []


def test_send_queue_only_sends_and_empties_queue(env, monkeypatch):
    import dataclasses
    tmp, g = env
    monkeypatch.setattr(so, "SETTINGS", dataclasses.replace(so.SETTINGS, send_window_ist=(9, 20)))
    so.auto_send([lead()], so.load_history(), dry_run=False, now=OUT_WINDOW)  # 23:30 IST -> queued
    g.sent.clear()
    monkeypatch.setattr(so, "get_gmail_service", lambda *a, **k: g)
    sent = so.send_queue_only(no_git_sync=True, now=OUT_WINDOW + timedelta(minutes=5))
    assert len(sent) == 1 and _raw(g.sent[0])["To"] == "jane@acme.com" and len(g.sent) == 1  # no summary
    assert json.loads((tmp / "queue.json").read_text(encoding="utf-8")) == []
    assert so.send_queue_only(no_git_sync=True) == []
