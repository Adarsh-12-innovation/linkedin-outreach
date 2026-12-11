"""Task 19: recall-oriented post filtering (spec 4.13). Fakes only: no real Gemini/Gmail/LinkedIn."""
import dataclasses
import json
from datetime import datetime, timedelta, timezone

import pytest

import search_outreach_v2 as so
from tests.test_orchestrator import IN_WINDOW, ME, _main_env, _raw, env, lead  # noqa: F401
from v2.classify import build_prompt
from v2.config import Settings
from v2.replies import metrics, metrics_text


def li(text, **kw):
    return {"source": "linkedin", "post_urn": "urn:li:activity:7200000000001", "post_url": "u",
            "full_content": text, **kw}


# ------------------------------------------------------------------ Stage I probes
PROBES = [
    ("Contract GenAI engineer, remote or hybrid. Python, LLM.", True),
    ("Contract GenAI engineer, hybrid, Bangalore. Python, LLM.", False),
    ("Contract ML engineer, location not specified. Python.", True),
    ("Contract AI engineer. US citizens only. Python.", False),
    ("AI engineer, contract or FTE, remote. Python, RAG.", True),
    ("Machine learning internship, contract, remote.", False),
    ("Freelance LLM developer needed, fully remote, DM me.", True),        # relevant, no contact
    ("Contract-to-hire data scientist, onsite but remote-first team.", True),
    ("Project-based AI developer, work from office in Pune.", False),
    ("Temporary machine learning engineer, remote. Security clearance required.", False),
    ("Remote AI engineer, full time permanent role.", False),             # no contract word
    ("Contract role for a sales executive, remote.", False),              # no domain word
    ("Contract AI engineer, green card holders, remote.", False),
    ("Apprenticeship for an ML engineer, contract, remote.", False),
    ("Contract GenAI engineer, direct hire possible, WFH.", True),
]


@pytest.mark.parametrize("text,passes", PROBES)
def test_stage_i_probe_posts(text, passes):
    assert bool(so.stage_i_filter([li(text)])) is passes


def test_stage_i_no_longer_requires_contact():
    out = so.stage_i_filter([li("Contract LLM engineer, remote, apply via the link")])
    assert len(out) == 1


def test_stage_i_hn_shares_block_logic_and_skips_must_have():
    hn = lambda t: {"source": "hn", "post_url": t[:8], "full_content": t}  # noqa: E731
    assert so.stage_i_filter([hn("Need a freelancer for a three month remote project")])
    assert not so.stage_i_filter([hn("Remote freelancer wanted. US citizens only.")])
    assert not so.stage_i_filter([hn("Freelancer wanted, onsite in NYC")])
    assert so.stage_i_filter([hn("Freelancer wanted, onsite in NYC or remote")])


def test_search_phrases_added():
    for p in ("freelance machine learning", "data scientist contract", "remote contract llm engineer",
              "ai consultant contract"):
        assert p in so.CONFIG["SEARCH_PHRASES"]


# ------------------------------------------------------------------ classifier
def test_fit_threshold_default_50(monkeypatch):
    monkeypatch.delenv("V2_FIT_THRESHOLD", raising=False)
    assert Settings().fit_threshold == 50


def test_prompt_location_rules_and_kept_rejections():
    p = build_prompt(["x"])
    assert "APAC" in p and "unspecified" in p.lower() and "excludes India" in p
    assert "work permit" in p.lower() and "onsite outside India" in p
    assert "micro1" in p and "Contract/Freelance" in p and "AI trainer" in p


class _Resp:
    status_code = 200

    def raise_for_status(self):
        pass

    def json(self):
        return {"candidates": [{"content": {"parts": [{"text": "[]"}]}}]}


def test_call_gemini_temperature_param(monkeypatch):
    import requests
    seen = []
    monkeypatch.setitem(so.CONFIG, "GEMINI_API_KEY_1", "fake")
    monkeypatch.setattr(requests, "post", lambda *a, **k: seen.append(k["json"]["generationConfig"]) or _Resp())
    so.call_gemini("p")
    so.call_gemini("p", temperature=0)
    assert seen[0]["temperature"] == 0.1 and seen[1]["temperature"] == 0


def _posts(n):
    return [li(f"post {i}", post_urn=f"urn:li:activity:72000000000{i:02d}") for i in range(n)]


def test_classify_batches_of_10_at_temperature_0(monkeypatch):
    calls = []
    monkeypatch.setattr(so.time, "sleep", lambda s: None)
    monkeypatch.setattr(so, "call_gemini", lambda prompt, **k: calls.append((prompt, k)) or "[]")
    so.classify_leads(_posts(12))
    assert len(calls) == 2
    assert calls[0][0].count("===== Post") == 10 and calls[1][0].count("===== Post") == 2
    assert all(k.get("temperature") == 0 for _, k in calls)


def test_classify_collects_failed_batches(monkeypatch):
    monkeypatch.setattr(so.time, "sleep", lambda s: None)
    answers = iter(["", json.dumps([{"index": 1, "relevant": False, "reason": "no"}, {"index": 2, "relevant": False}])])
    monkeypatch.setattr(so, "call_gemini", lambda prompt, **k: next(answers))
    failed = []
    so.classify_leads(_posts(12), failed=failed)
    assert [f["post_urn"] for f in failed] == [p["post_urn"] for p in _posts(10)]


def test_classify_relevant_without_contact_is_returned_validated(monkeypatch):
    monkeypatch.setattr(so.time, "sleep", lambda s: None)
    monkeypatch.setattr(so, "call_gemini", lambda prompt, **k: json.dumps(
        [{"index": 1, "relevant": True, "fit_score": 70, "poster_email": "made@up.com", "role_title": "ML"}]))
    relevant, extracted = so.classify_leads([li("Contract ML engineer, remote")])
    assert extracted == [] and len(relevant) == 1
    assert relevant[0]["poster_email"] is None  # validated: invented email dropped


# ------------------------------------------------------------------ pending retry store
def test_pending_store_roundtrip_and_max_age(tmp_path):
    path = tmp_path / "pending.json"
    now = datetime(2026, 12, 11, 6, 0, tzinfo=timezone.utc)
    old, new = _posts(2)
    so.save_pending(path, [old, new], now, ts_by_id={old["post_urn"]: (now - timedelta(hours=49)).isoformat()})
    got = so.load_pending(path, now)
    assert [g["post_urn"] for g in got] == [new["post_urn"]]
    so.save_pending(path, [], now)
    assert so.load_pending(path, now) == []
    path.write_text("garbage", encoding="utf-8")
    assert so.load_pending(path, now) == []


def test_pending_keeps_original_timestamp(tmp_path):
    path = tmp_path / "pending.json"
    now = datetime(2026, 12, 11, 6, 0, tzinfo=timezone.utc)
    [p] = _posts(1)
    so.save_pending(path, [p], now - timedelta(hours=47))
    items = so.load_pending(path, now)
    so.save_pending(path, items, now, ts_by_id=so.pending_ts(path))
    assert so.load_pending(path, now + timedelta(hours=2)) == []  # 49 h after first failure


def test_main_saves_failed_batch_and_retries_first(monkeypatch, tmp_path):
    post = {"post_urn": "hn:2", "full_content": "y", "source": "hn"}
    pend = tmp_path / "pending.json"
    monkeypatch.setattr(so, "PENDING_PATH", pend)
    seen = []

    def failing(items, failed=None):
        seen.append([i["post_urn"] for i in items])
        if failed is not None:
            failed.extend(items)
        return [], []

    _main_env(monkeypatch, tmp_path, ["--no-git-sync", "--sources", "hn"], fresh=(post,), stage1=(post,),
              classify=failing)
    assert [p["item"]["post_urn"] for p in json.loads(pend.read_text(encoding="utf-8"))] == ["hn:2"]

    other = {"post_urn": "hn:3", "full_content": "z", "source": "hn"}

    def ok(items, failed=None):
        seen.append([i["post_urn"] for i in items])
        return [], []

    _main_env(monkeypatch, tmp_path, ["--no-git-sync", "--sources", "hn"], fresh=(other,), stage1=(other,),
              classify=ok)
    assert seen[1] == ["hn:2", "hn:3"]  # pending retried first
    assert json.loads(pend.read_text(encoding="utf-8")) == []  # cleared on success


def test_main_retries_pending_even_without_new_posts(monkeypatch, tmp_path):
    pend = tmp_path / "pending.json"
    monkeypatch.setattr(so, "PENDING_PATH", pend)
    so.save_pending(pend, [{"post_urn": "hn:9", "full_content": "q", "source": "hn"}], datetime.now(timezone.utc))
    seen = []
    _main_env(monkeypatch, tmp_path, ["--no-git-sync", "--sources", "hn"],
              classify=lambda items, failed=None: seen.append([i["post_urn"] for i in items]) or ([], []))
    assert seen == [["hn:9"]]


def test_dry_run_reads_but_never_writes_pending(monkeypatch, tmp_path):
    pend = tmp_path / "pending.json"
    monkeypatch.setattr(so, "PENDING_PATH", pend)
    post = {"post_urn": "hn:2", "full_content": "y", "source": "hn"}

    def failing(items, failed=None):
        failed.extend(items)
        return [], []

    _main_env(monkeypatch, tmp_path, ["--test", "--sources", "hn"], fresh=(post,), stage1=(post,), classify=failing)
    assert not pend.exists()
    so.save_pending(pend, [post], datetime.now(timezone.utc))
    before = pend.read_text(encoding="utf-8")
    seen = []
    _main_env(monkeypatch, tmp_path, ["--test", "--sources", "hn"],
              classify=lambda items, failed=None: seen.append(len(items)) or ([], []))
    assert seen == [1] and pend.read_text(encoding="utf-8") == before


# ------------------------------------------------------------------ manual list
def test_main_passes_relevant_no_contact_leads_to_auto_send(monkeypatch, tmp_path):
    monkeypatch.setattr(so, "PENDING_PATH", tmp_path / "p.json")
    post = {"post_urn": "hn:2", "full_content": "y", "source": "hn"}
    manual = {**post, "poster_email": None, "poster_phone": None, "fit_score": 70}
    rec = _main_env(monkeypatch, tmp_path, ["--test", "--sources", "hn"], fresh=(post,), stage1=(post,),
                    classify=lambda items, failed=None: ([manual], []))
    assert rec["auto_send"][0]["leads"] == [manual]


def _plan(leads, tmp_path, history=None):
    from tests.test_plan import run
    return run(leads, tmp_path, history=history)


def test_plan_no_contact_relevant_is_manual(tmp_path):
    from tests.test_plan import lead as plead
    [a] = _plan([plead(poster_email=None, poster_phone=None)], tmp_path)
    assert a.kind == "manual" and a.to is None and a.subject is None


def test_plan_manual_listed_once(tmp_path):
    from tests.test_plan import empty_history, lead as plead
    h = empty_history()
    h["manual_listed"] = [{"id": "urn:li:activity:7100000000001", "ts": "2026-12-10T10:00:00+00:00"}]
    [a] = _plan([plead(poster_email=None, poster_phone=None)], tmp_path, history=h)
    assert a.kind == "skip" and a.skip_reason == "manual_listed"


def test_plan_manual_still_needs_fit(tmp_path):
    from tests.test_plan import lead as plead
    [a] = _plan([plead(poster_email=None, poster_phone=None, fit_score=10)], tmp_path)
    assert a.kind == "skip" and a.skip_reason == "low_fit"


def _summary_text(body):
    msg = _raw(body)
    part = next(p for p in msg.walk() if p.get_content_type() == "text/plain")
    return part.get_content()


MANUAL = dict(poster_email=None, poster_phone=None, company="Acme", role_title="ML Engineer", fit_score=72,
              full_content="Contract ML engineer, remote. Apply on our site.")


def test_auto_send_lists_manual_once_and_records_history(env):
    tmp, g = env
    h = so.load_history()
    out = so.auto_send([lead(**MANUAL)], h, dry_run=False, now=IN_WINDOW)
    assert [a["kind"] for a in out["actions"]] == ["manual"]
    [summary] = g.sent
    text = _summary_text(summary)
    assert "Apply or DM manually" in text and "ML Engineer" in text and "Acme" in text and "72" in text
    assert lead()["post_url"] in text
    saved = json.loads((tmp / "history.json").read_text(encoding="utf-8"))
    assert [m["id"] for m in saved["manual_listed"]] == [lead()["post_urn"]]
    assert lead()["post_urn"] not in saved["contacted_urns"]
    g.sent.clear()
    out = so.auto_send([lead(**MANUAL)], h, dry_run=False, now=IN_WINDOW)
    assert out["actions"][0]["skip_reason"] == "manual_listed"


def test_dry_run_does_not_record_manual(env):
    tmp, g = env
    h = so.load_history()
    out = so.auto_send([lead(**MANUAL)], h, dry_run=True, now=IN_WINDOW)
    assert [a["kind"] for a in out["actions"]] == ["manual"]
    assert "manual_listed" not in h and not (tmp / "history.json").exists()


def test_dedupe_skips_manual_listed():
    h = {"contacted_urns": [], "manual_listed": [{"id": "hn:5", "ts": "2026-12-10T10:00:00+00:00"}]}
    assert so.dedupe_against_history([{"post_urn": "hn:5"}, {"post_urn": "hn:6"}], h) == [{"post_urn": "hn:6"}]


def test_metrics_count_manual_list():
    now = datetime(2026, 12, 11, 6, 0, tzinfo=timezone.utc)
    h = {"contacted_details": [], "manual_listed": [
        {"id": "a", "ts": (now - timedelta(days=1)).isoformat()},
        {"id": "b", "ts": (now - timedelta(days=9)).isoformat()}]}
    m = metrics(h, now)
    assert m["manual_listed"] == 1
    assert "Listed for manual apply/DM: 1" in metrics_text(m)


def test_save_run_counts_manual(tmp_path, monkeypatch):
    monkeypatch.setattr(so, "DRYRUN_OUT", tmp_path)
    out = {"actions": [{"kind": "manual", "skip_reason": None}, {"kind": "send", "skip_reason": None}],
           "manual": [{"kind": "manual"}]}
    path = so.save_run([], [], [], [], out, dry_run=True)
    assert json.loads(path.read_text(encoding="utf-8"))["stats"]["manual_listed"] == 1
