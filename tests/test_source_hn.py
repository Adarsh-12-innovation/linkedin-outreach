import json
import tempfile
from datetime import datetime, timezone
from pathlib import Path

from v2.sources import hn

FIX = Path(__file__).parent / "fixtures"
NOW = datetime(2026, 12, 11, 12, 0, tzinfo=timezone.utc)


def _load(name):
    return json.loads((FIX / name).read_text(encoding="utf-8"))


HIRING_ITEM = {"id": 1001, "children": [
    {"id": 3001, "created_at_i": 1796200000, "text": "Acme | ML Engineer | Remote | Contract<p>Apply: hr@acme.example"},
    {"id": 3002, "created_at_i": 1796200000, "text": "Beta | Backend | Onsite | Full-time<p>jobs@beta.example"},
    {"id": 3003, "created_at_i": 1796200000, "text": "Gamma | Freelance data eng<p>g@gamma.example"},
    {"id": 3004, "created_at_i": 1796200000, "text": "Delta | Contractor role<p>d@delta.example"},
]}


class Resp:
    def __init__(self, data):
        self._d = data

    def raise_for_status(self):
        pass

    def json(self):
        return self._d


class FakeHttp:
    def __init__(self, items=None, fail=False):
        self.calls = []
        self.items = items or {"1001": {"children": []}, "1002": _load("hn_item.json")}
        self.fail = fail

    def get(self, url, **kw):
        self.calls.append((url, kw))
        if self.fail:
            raise OSError("boom")
        if "search_by_date" in url:
            return Resp(_load("hn_search.json"))
        return Resp(self.items[url.rsplit("/", 1)[1]])


def run(seen=None, http=None, gate_path=None, **kw):
    # never touch the real v2/.cache/hn_last_run: default to a fresh per-call temp gate
    gate_path = gate_path or Path(tempfile.mkdtemp()) / "hn_last_run"
    return hn.fetch_hn_leads(seen or set(), http=http or FakeHttp(), now=NOW, gate_path=gate_path, **kw)


def test_freelancer_only_seeking_freelancer():
    ids = {l["post_urn"] for l in run()}
    assert ids == {"hn:2001", "hn:2003"}  # no SEEKING WORK, no nested, no null, no lowercase


def test_seen_excluded():
    ids = {l["post_urn"] for l in run(seen={"hn:2003"})}
    assert ids == {"hn:2001"}


def test_lead_shape_and_html_stripped():
    lead = [l for l in run() if l["post_urn"] == "hn:2001"][0]
    assert lead["post_url"] == "https://news.ycombinator.com/item?id=2001"
    assert lead["source"] == "hn"
    assert lead["created_at"] == 1796200000 * 1000
    assert "<p>" not in lead["full_content"] and "&amp;" not in lead["full_content"]
    assert "3 month project & RAG pipeline" in lead["full_content"]
    assert "jobs@example.com" in lead["full_content"]


def test_who_is_hiring_contract_filter_and_current_month_only():
    http = FakeHttp(items={"1001": HIRING_ITEM, "1002": _load("hn_item.json")})
    ids = {l["post_urn"] for l in run(http=http)}
    assert {"hn:3001", "hn:3003", "hn:3004"} <= ids and "hn:3002" not in ids
    fetched = [c[0] for c in http.calls]
    assert not any(u.endswith("/900") or u.endswith("/901") for u in fetched)


def test_timeout_and_user_agent():
    http = FakeHttp()
    run(http=http)
    for _, kw in http.calls:
        assert kw["timeout"] == 15
        assert "User-Agent" in kw["headers"]


def test_network_error_returns_empty():
    assert run(http=FakeHttp(fail=True)) == []


def test_gate_skips_within_20h_and_updates(tmp_path):
    gate = tmp_path / "hn_last_run"
    assert run(gate_path=gate)  # first run writes the gate
    assert gate.exists()
    http = FakeHttp()
    assert run(http=http, gate_path=gate) == []
    assert http.calls == []
    gate.write_text(str(NOW.timestamp() - 21 * 3600))
    assert run(gate_path=gate)


def test_dry_run_does_not_write_gate(tmp_path):
    gate = tmp_path / "hn_last_run"
    assert run(gate_path=gate, update_gate=False)
    assert not gate.exists()


def test_stage_i_skips_must_have_for_hn_and_no_longer_needs_contact():
    import search_outreach_v2 as so
    ok = {"source": "hn", "post_url": "u1", "full_content": "Need an ML freelancer for a three month remote project. Email a@b.com"}
    no_contact = {"source": "hn", "post_url": "u2", "full_content": "Need an ML freelancer for a three month remote project, apply soon please"}
    li = {"source": "linkedin", "post_url": "u3", "full_content": "Hiring a backend engineer at our startup in the city centre. Email a@b.com"}
    out = so.stage_i_filter([ok, no_contact, li])
    assert [i["post_url"] for i in out] == ["u1", "u2"]  # LinkedIn lead still needs MUST_HAVE


def test_hn_registered_and_default_source():
    import search_outreach_v2 as so
    assert "hn" in so.SOURCES
    assert "hn" in so.parse_sources("linkedin,hn")


def test_fetch_hn_wrapper_passes_history_and_dry_run(monkeypatch):
    import search_outreach_v2 as so
    got = {}

    def fake(seen, update_gate=True, **kw):
        got.update(seen=seen, update_gate=update_gate)
        return []
    monkeypatch.setattr(hn, "fetch_hn_leads", fake)
    so.fetch_hn({"history": {"contacted_urns": ["hn:1"]}, "dry_run": True})
    assert got == {"seen": {"hn:1"}, "update_gate": False}
