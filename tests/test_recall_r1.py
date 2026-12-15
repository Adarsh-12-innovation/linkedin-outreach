"""Task 19 fix round 1: country-restriction guard, negations, caps, marketplaces. Fakes only."""
import json
from datetime import datetime, timedelta, timezone

import pytest

import search_outreach_v2 as so
from tests.test_orchestrator import IN_WINDOW, _main_env, _raw, env, lead  # noqa: F401
from tests.test_plan import lead as plead, run as prun
from v2.classify import build_prompt, country_restriction

# ------------------------------------------------------------------ C1(b) deterministic guard
BLOCK = [
    "Contract GenAI engineer. Location: Remote-USA. C2C/W2",
    "Location: USA | W2 | C2C | H1B transfer welcome",
    "AI Engineer - REMOTE – USA - 6 month contract",
    "ML engineer, Remote (US), contract",
    "LLM engineer, contract, US only",
    "Contract AI engineer (USA based)",
    "Location: United States, remote, contract",
    "Pay: $60/hr on 1099",
    "Visa: OPT/EAD candidates welcome, contract",
    "Candidates must reside in the US. Contract, remote.",
    "Must be located in Canada. Remote contract AI role.",
    "Contract remote; must be based in the UK",
    "Remote contract, candidates must be located in EST time zone",
    "Remote, U.S. only, contract data scientist",
    "Contract ML Engineer, remote US",
]
PASS = [
    "Contract GenAI engineer, Remote (India), Python",
    "Contract AI engineer, Remote – anywhere",
    "Contract LLM engineer, US shift, remote from India",
    "C2C, remote, India - ML engineer",
    "Contract AI engineer, remote, US timings, Bangalore team",
    "Remote contract for a US based client, India candidates",
    "Freelance ML engineer, remote. Contact us only by email",
    "Contract data scientist, remote - US hours overlap preferred",
    "Remote contract, work EST hours from India",
    "Join us based on your skills: contract remote AI role",
    "We opt for agile delivery. Contract remote GenAI role.",
]


@pytest.mark.parametrize("text", BLOCK)
def test_guard_blocks_country_restricted(text):
    assert country_restriction(text), text


@pytest.mark.parametrize("text", PASS)
def test_guard_allows_india_friendly(text):
    assert country_restriction(text) is None, (text, country_restriction(text))


def test_plan_skips_country_restricted(tmp_path):
    [a] = prun([plead(full_content="Contract GenAI engineer. Location: Remote-USA. W2. jane@acme.com")], tmp_path)
    assert a.kind == "skip" and a.skip_reason == "country_restricted"
    [m] = prun([plead(poster_email=None, full_content="Contract GenAI engineer, Remote (US)")], tmp_path)
    assert m.kind == "skip" and m.skip_reason == "country_restricted"


# ------------------------------------------------------------------ C1(a) prompt
def test_prompt_country_qualifier_rules():
    p = build_prompt(["x"])
    assert "Remote-USA" in p and "W2" in p and "1099" in p and "H1B" in p
    assert "must reside" in p.lower() and "time zone" in p.lower()
    assert "working hours" in p.lower()
    assert "formateur" in p.lower() and "instructor" in p.lower()


# ------------------------------------------------------------------ M1 negation / M2 spaced variants
@pytest.mark.parametrize("text", [
    "Contract AI engineer, remote. No green card required.",
    "Contract ML engineer, remote, non-US citizens welcome",
    "Contract LLM engineer, remote; you are not required to be a US citizen",
])
def test_hard_block_negations_pass(text):
    assert so.block_reason(text) is None


def test_hard_block_still_blocks_plain():
    assert so.block_reason("Contract AI engineer, remote, US citizens only")


@pytest.mark.parametrize("text", ["Contract AI engineer, in office in Pune", "Contract AI engineer, on site, Pune"])
def test_spaced_conditional_variants(text):
    assert so.block_reason(text)
    assert so.block_reason(text + " or remote") is None


# ------------------------------------------------------------------ M3 caps
def test_manual_list_capped_to_top_20_by_fit(env):
    tmp, g = env
    h = so.load_history()
    leads = [lead(post_urn=f"urn:li:activity:73000000000{i:02d}", post_url=f"https://x/{i}",
                  poster_email=None, poster_phone=None, fit_score=75 + i,
                  full_content="Contract ML engineer, remote.") for i in range(25)]
    so.auto_send(leads, h, dry_run=False, now=IN_WINDOW)
    saved = json.loads((tmp / "history.json").read_text(encoding="utf-8"))
    ids = [m["id"] for m in saved["manual_listed"]]
    assert len(ids) == 20
    assert set(ids) == {f"urn:li:activity:73000000000{i:02d}" for i in range(5, 25)}
    part = next(p for p in _raw(g.sent[-1]).walk() if p.get_content_type() == "text/plain")
    assert "https://x/24" in part.get_content() and "https://x/0\n" not in part.get_content()


def test_pending_retries_capped_at_50_and_rest_kept(monkeypatch, tmp_path):
    pend = tmp_path / "pending.json"
    monkeypatch.setattr(so, "PENDING_PATH", pend)
    now = datetime.now(timezone.utc)
    items = [{"post_urn": f"hn:{i}", "full_content": "q", "source": "hn"} for i in range(60)]
    ts = {f"hn:{i}": (now - timedelta(hours=10, minutes=i)).isoformat() for i in range(60)}  # hn:59 oldest
    so.save_pending(pend, items, now, ts_by_id=ts)
    seen = []
    _main_env(monkeypatch, tmp_path, ["--no-git-sync", "--sources", "hn"],
              classify=lambda its, failed=None: seen.append([i["post_urn"] for i in its]) or ([], []))
    assert len(seen[0]) == 50 and seen[0][0] == "hn:59"  # oldest first
    left = [r["item"]["post_urn"] for r in json.loads(pend.read_text(encoding="utf-8"))]
    assert sorted(left) == sorted(f"hn:{i}" for i in range(10))


# ------------------------------------------------------------------ M4 / M6
def test_dedupe_log_wording(caplog):
    import logging
    caplog.set_level(logging.INFO)
    so.dedupe_against_history([{"post_urn": "hn:5"}], {"contacted_urns": ["hn:5"]})
    assert "already-contacted or listed posts" in caplog.text


@pytest.mark.parametrize("text,email", [
    ("Alignerr is hiring contract AI engineers", "a@b.com"),
    ("Join DataAnnotation as a contract coder", "a@b.com"),
    ("SuperAnnotate contract ML role", "a@b.com"),
    ("Deccan AI hiring freelance engineers", "a@b.com"),
    ("Toloka freelance AI tasks", "a@b.com"),
    ("Mindrift contract AI tutor", "a@b.com"),
    ("Contract AI engineer", "jobs@alignerr.com"),
    ("Contract AI engineer", "x@dataannotation.tech"),
    ("Contract AI engineer", "x@superannotate.com"),
    ("Contract AI engineer", "x@deccan.ai"),
    ("Contract AI engineer", "x@toloka.ai"),
    ("Contract AI engineer", "x@mindrift.ai"),
])
def test_new_marketplaces_skipped(tmp_path, text, email):
    [a] = prun([plead(full_content=f"{text}. Remote. {email}", poster_email=email)], tmp_path)
    assert a.kind == "skip" and a.skip_reason == "marketplace"


def test_prompt_lists_new_marketplaces():
    p = build_prompt(["x"])
    for n in ("Alignerr", "DataAnnotation", "SuperAnnotate", "Deccan AI", "Toloka", "Mindrift"):
        assert n in p


# ================================================================== fix round 2 probe tables
R2_GUARD_PASS = [
    # I1: India-compatible "Remote ... US ..." wording
    "Remote - US Process", "Remote – US Night Shift", "Remote (US-based client)", "Remote US-shift contract, India",
    "Remote (US/UK Shift)", "Remote US/UK shifts", "Remote - US Timezone", "Remote, US EST overlap",
    "Remote US Healthcare client, India", "Remote - US & Canada clients", "Remote, US-based company, India contract",
    "Remote - USA based startup, hiring India", "Remote US or India", "Remote - US/India", "Remote, US & India",
    "Location: US client (remote, India)", "Location - USA client, Remote India",
    # M1: subject matter, mixed residence, negated OPT
    "Build OCR for W-2 and 1099 tax forms", "H1B data analytics project",
    "Must be based in the US or India", "Must be based in Europe or India", "OPT not needed",
]
R2_GUARD_BLOCK = [
    # I1
    "Remote-USA", "Remote (USA)", "Remote – US only", "REMOTE – USA", "REMOTE – USA\nContract GenAI role",
    "Location: USA", "Location: USA | Contract", "Location: United States",
    # M1: employment-term W2/1099 and visa-context H1B
    "W2 only", "Contract on W2", "W2 contract, GenAI engineer", "W-2 employees only", "1099 contract",
    "C2C/W2", "H1B transfer welcome", "H1B candidates can apply", "No H1B", "Visa: H1B",
]


@pytest.mark.parametrize("text", R2_GUARD_PASS)
def test_r2_guard_passes(text):
    assert country_restriction(text) is None, (text, country_restriction(text))


@pytest.mark.parametrize("text", R2_GUARD_BLOCK)
def test_r2_guard_blocks(text):
    assert country_restriction(text), text


R2_STAGE1_BLOCK = [
    "No C2C, US citizens only", "No visa sponsorship - US citizens only",
    "No sponsorship available, green card holders only", "Remote, no relocation, US citizens only",
    "No third parties, citizenship required", "GC holders welcome to apply",
]
R2_STAGE1_PASS = ["no green card required", "non-US citizens welcome", "not required to be a US citizen"]


@pytest.mark.parametrize("text", R2_STAGE1_BLOCK)
def test_r2_negation_does_not_unblock(text):
    assert so.block_reason("Contract remote GenAI engineer. " + text), text


@pytest.mark.parametrize("text", R2_STAGE1_PASS)
def test_r2_true_negations_pass(text):
    assert so.block_reason("Contract remote GenAI engineer. " + text) is None, text


def test_r2_prompt_says_tn_visa():
    p = build_prompt(["x"])
    assert "TN visa" in p and ", TN," not in p and " TN)" not in p


def test_r2_stats_count_only_shown_manual(tmp_path, monkeypatch):
    monkeypatch.setattr(so, "DRYRUN_OUT", tmp_path)
    acts = [{"kind": "manual", "skip_reason": None}] * 25
    path = so.save_run([], [], [], [], {"actions": acts, "manual": acts[:20]}, dry_run=True)
    assert json.loads(path.read_text(encoding="utf-8"))["stats"]["manual_listed"] == 20


def test_r2_auto_send_returns_shown_manual(env):
    tmp, g = env
    leads = [lead(post_urn=f"urn:li:activity:74000000000{i:02d}", poster_email=None, poster_phone=None,
                  fit_score=75 + i, full_content="Contract ML engineer, remote.") for i in range(22)]
    out = so.auto_send(leads, so.load_history(), dry_run=True, now=IN_WINDOW)
    assert len(out["manual"]) == 20


# ------------------------------------------------------------------ 2026-12-15 onsite leaks
@pytest.mark.parametrize("text", [
    "🚀 Hiring AI, Java & Python Engineer\n📍 Bangalore | 4+ Years | 6–9 Months Contract\nMail a@b.com",
    "Lead Engineer, Agentic Backend (contract)\nJob location: Bangalore\nMCP (MCP Servers, Remote Transports, OAuth)",
    "Senior MCP Integration Engineer, contract\n📍 Location: Pune\nBuild distributed systems with LLM agents.",
    "We're Hiring | Canada-Based Technology Professionals\nLocation: Canada\nContract roles. Global clients.",
])
def test_city_only_or_technical_remote_is_blocked(text):
    assert so.block_reason(text)


@pytest.mark.parametrize("text", [
    "GenAI contract\nLocation: Bangalore (Remote)\nLangGraph, RAG",
    "GenAI contract\n📍 PAN India\nLangGraph, RAG",
    "GenAI contract\nLocation: India\nLangGraph, RAG",
    "GenAI contract, work from home, Hyderabad office optional",
    "GenAI contract role. Fully remote. Location: Pune preferred for occasional meetups? no, Pune or remote",
    "GenAI freelance contract, LangGraph, RAG. Share resume at a@b.com",   # no location at all
])
def test_remote_or_unspecified_still_passes(text):
    assert so.block_reason(text) is None
