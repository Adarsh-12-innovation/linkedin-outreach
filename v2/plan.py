"""Turn classified leads into outreach actions (route, tailor, throttle, compose). No sending here."""
from __future__ import annotations

import json
import os
import re
from dataclasses import dataclass, field
from datetime import date, datetime, timedelta
from pathlib import Path
from typing import Callable, Literal

from v2.classify import country_restriction
from v2.classify import bench_only, local_language, open_to_work, special_application
from v2.compose import email_body, job_id, subject, whatsapp_text
from v2.opener import write_opener
from v2.publish import link_for, publish_variant, resume_url
from v2.rewrite import rewrite_variant
from v2.resume_index import extract_text
from v2.router import route
from v2.skills import extract_jd_skills, find_skill_spans
from v2.tailor import (TailorDecision, attachment_name, create_variant, decide, load_variants,
                       make_key, role_family, save_variant)
from v2.throttle import decide_recipient, recipient_log

REPO_ROOT = Path(__file__).resolve().parent.parent

# AI-training / vetting marketplaces the user does not want to contact.
MARKETPLACE_NAME_RE = re.compile(
    r"(?<![a-z0-9])(?:micro1|mercor|braintrust"
    r"|(?<!alan )turing(?![\s-]+(?:test|award|complete|machine))"
    r"|outlier(?!\s+(?:detection|analysis|removal|handling|treatment))"
    r"|alignerr|dataannotation|data\s+annotation\s+tech|superannotate|deccan\s*ai|toloka|mindrift)(?![a-z0-9])", re.I)
MARKETPLACE_DOMAINS = ("micro1.ai", "turing.com", "mercor.com", "outlier.ai", "braintrust.dev",
                       "alignerr.com", "dataannotation.tech", "superannotate.com", "deccan.ai", "toloka.ai",
                       "mindrift.ai")
_LINKEDIN_ID = re.compile(r"(\d{10,})")
RECENT_CONTACT = timedelta(hours=1)


@dataclass
class Action:
    kind: Literal["send", "reengage", "skip", "phone_only", "manual"]
    lead: dict
    to: str | None = None
    thread_id: str | None = None
    subject: str | None = None
    body: str | None = None
    attach: str | None = None
    resume_url: str = ""
    route_reason: str = ""
    tailor: TailorDecision | None = None
    whatsapp: str | None = None
    skip_reason: str | None = None
    attach_name: str | None = None
    matched_skill: str | None = None
    reply_message_id: str | None = None
    core: list = field(default_factory=list)
    rewrites: list = field(default_factory=list)
    note: str | None = None
    opener: str | None = None


# ------------------------------------------------------------------ helpers
def lead_id(lead: dict) -> str:
    return lead.get("post_urn") or lead.get("entity_urn") or ""


def _is_linkedin(lead: dict) -> bool:
    return (lead.get("source") or "linkedin") == "linkedin" and lead_id(lead).startswith("urn:li:")


def _linkedin_ids(urns) -> set:
    out = set()
    for u in urns:
        if isinstance(u, str) and u.startswith("urn:li:"):
            m = _LINKEDIN_ID.search(u)
            if m:
                out.add(m.group(1))
    return out


def is_duplicate(lead: dict, history: dict, extra_ids=()) -> bool:
    """Source-aware: LinkedIn matches on the numeric id across urn formats; others exact-string."""
    lid = lead_id(lead)
    if not lid:
        return False
    urns = set((history or {}).get("contacted_urns", []) or []) | set(extra_ids)
    if lid in urns:
        return True
    if _is_linkedin(lead):
        m = _LINKEDIN_ID.search(lid)
        return bool(m and m.group(1) in _linkedin_ids(urns))
    return False


def manual_ids(history: dict) -> set:
    """Post ids already listed in the "Apply or DM manually" section (history `manual_listed`)."""
    out = set()
    for m in (history or {}).get("manual_listed", []) or []:
        mid = m.get("id") if isinstance(m, dict) else m
        if isinstance(mid, str) and mid:
            out.add(mid)
    return out


def _domain(email: str | None) -> str:
    return email.rsplit("@", 1)[1].strip().lower() if email and "@" in email else ""


def is_marketplace(lead: dict) -> bool:
    dom = _domain(lead.get("poster_email"))
    if any(dom == d or dom.endswith("." + d) for d in MARKETPLACE_DOMAINS):
        return True
    return bool(MARKETPLACE_NAME_RE.search(lead.get("full_content") or ""))


# Titles whose main profession is not AI/ML engineering: never add skills to the resume for them.
_NO_TAILOR = re.compile(r"(?i)data\s+architect|data\s+model|database|salesforce|\bsap\b|servicenow|\bjava\b"
                        r"|\.net\b|\bbi\b|analyst|tester|\bqa\b|devops|\bsre\b")


def tailor_allowed(title: str | None) -> bool:
    return not _NO_TAILOR.search(title or "")


_RESUME_TEXT: dict = {}


def _resume_text(attach: str | None, base_dir) -> str:
    """Text of the attached resume (the fact source for the email opener); '' if unreadable."""
    if not attach:
        return ""
    p = Path(attach) if Path(attach).is_absolute() else Path(base_dir) / attach
    key = (str(p), p.stat().st_mtime if p.exists() else 0)
    if key not in _RESUME_TEXT:
        try:
            _RESUME_TEXT[key] = extract_text(p)
        except Exception:
            _RESUME_TEXT[key] = ""
    return _RESUME_TEXT[key]


def normalize_domains(raw) -> list[str]:
    """Domains from a comma-separated string or list, tolerant of how people write them:
    `a.com, @b.com`, `['@a.com','@b.com']`, `"a.com"`. Returns lowercase bare domains."""
    items = raw.split(",") if isinstance(raw, str) else list(raw or [])
    out = []
    for d in items:
        d = str(d).strip().strip("[](){}\"'` \t").lstrip("@").strip().lower()
        if d and d not in out:
            out.append(d)
    return out


def _excluded(email: str | None, excluded_domains) -> bool:
    dom = _domain(email)
    return bool(dom) and dom in set(normalize_domains(excluded_domains))


def _rel(path) -> str:
    p = Path(path)
    try:
        return p.resolve().relative_to(REPO_ROOT).as_posix()
    except ValueError:
        return p.as_posix()


def _jd_spelling(text: str) -> dict:
    out = {}
    for s, e, canon in find_skill_spans(text or ""):
        out.setdefault(canon, text[s:e])
    return out


def created_today_count(out_dir, today: date) -> int:
    n = 0
    for v in load_variants(out_dir).values():
        try:
            ts = datetime.fromisoformat(v.get("created") or "")
        except (TypeError, ValueError):
            continue
        local = ts.astimezone() if ts.tzinfo else ts
        n += local.date() == today
    return n


def _write_index(out_dir, data: dict) -> None:
    path = Path(out_dir) / "index.json"
    tmp = path.with_suffix(".json.tmp")
    tmp.write_text(json.dumps(data, indent=2), encoding="utf-8")
    os.replace(tmp, path)


def bump_uses(out_dir, file: str) -> None:
    data = load_variants(out_dir)
    for v in data.values():
        if v.get("file") == file:
            v["uses"] = int(v.get("uses") or 0) + 1
            _write_index(out_dir, data)
            return


def _forget_variant(out_dir, key: str) -> None:
    data = load_variants(out_dir)
    if data.pop(key, None) is not None:
        _write_index(out_dir, data)


_GEN_NAME = re.compile(r"^Adarsh_Bansal_(.+)_[0-9a-f]{6}\.docx$")


def _is_generated(path: str) -> bool:
    return "resumes/generated/" in str(path).replace("\\", "/")


def _variant_families(variants: dict) -> dict:
    """file (posix) -> role family recorded in the variants index key ("<skills>#<family>")."""
    out = {}
    for key, v in (variants or {}).items():
        f = (v or {}).get("file") if isinstance(v, dict) else None
        if f:
            out[str(f).replace("\\", "/")] = key.partition("#")[2]
    return out


def _index_for_family(index: dict, rf: str | None, families: dict) -> dict:
    """Drop generated variants tailored for a different role family (their headline would mismatch)."""
    want = rf or ""
    out = {}
    for k, v in index.items():
        if _is_generated(k):
            posix = str(k).replace("\\", "/")
            fam = families.get(posix)
            if fam is None:
                m = _GEN_NAME.match(Path(posix).name)
                tag = m.group(1) if m else None
                if tag is None or tag != (want.replace(" ", "") or "AI_ML"):
                    continue
            elif fam != want:
                continue
        out[k] = v
    return out


def _skip(lead, reason, **kw) -> Action:
    return Action("skip", lead, skip_reason=reason, **kw)


def _attach_name(attach: str, rf: str | None) -> str:
    return attachment_name(rf) if attach.lower().endswith(".docx") else Path(attach).name


# --------------------------------------------------------------------- plan
def plan_actions(leads: list[dict], history: dict, index: dict, approved: dict, evidence: dict,
                 variants: dict, created_today: int, now: datetime, settings,
                 publish: Callable = publish_variant, excluded_domains: list[str] = (),
                 generated_dir=None, create: Callable = create_variant,
                 base_dir: Path = REPO_ROOT, call_llm: Callable[[str], str] | None = None) -> list[Action]:
    """One Action per lead. Creates (and publishes) a variant only for leads that will be contacted.
    With `call_llm`, a new variant also gets up to 2 project bullets rewritten (before publishing)."""
    latest = settings.latest_resume
    prefix = settings.resume_url_prefix
    real_gen = (Path(base_dir) / settings.generated_dir).resolve()
    gen_dir = Path(generated_dir) if generated_dir is not None else real_gen
    is_real_gen = gen_dir.resolve() == real_gen
    today = now.astimezone().date()
    log = recipient_log(history)
    seen_ids: set = set()
    seen_emails: set = set()
    seen_phones: set = set()
    out: list[Action] = []
    families = _variant_families(variants)
    listed = manual_ids(history)

    for lead in leads:
        lid = lead_id(lead)
        email = (lead.get("poster_email") or "").strip() or None
        phone = lead.get("poster_phone") or None
        if is_duplicate(lead, history, seen_ids):
            out.append(_skip(lead, "duplicate"))
            continue
        if lid:
            seen_ids.add(lid)
        if is_marketplace(lead):
            out.append(_skip(lead, "marketplace"))
            continue
        if email and _excluded(email, excluded_domains):
            out.append(_skip(lead, "excluded_domain"))
            continue
        if country_restriction(lead.get("full_content") or ""):
            out.append(_skip(lead, "country_restricted"))
            continue
        if open_to_work(lead.get("full_content") or ""):
            out.append(_skip(lead, "open_to_work"))
            continue
        if bench_only(lead.get("full_content") or ""):
            out.append(_skip(lead, "bench_only"))
            continue
        if local_language(lead.get("full_content") or ""):
            out.append(_skip(lead, "local_language"))
            continue
        fit = lead.get("fit_score")
        if not isinstance(fit, (int, float)) or isinstance(fit, bool) or fit < settings.fit_threshold:
            out.append(_skip(lead, "low_fit"))
            continue
        asks = special_application(lead.get("full_content") or "") if email else None
        if asks:  # the post wants more than an email (recording, test, form...): apply by hand
            out.append(Action("manual", lead, note=f"asks for {asks}; email {email}"))
            continue
        if not email and not phone:
            if lid and (lid in listed or is_duplicate(lead, {"contacted_urns": list(listed)})):
                out.append(_skip(lead, "manual_listed"))
            else:
                out.append(Action("manual", lead))
            continue

        content = lead.get("full_content") or ""
        title = lead.get("role_title") or ""
        jd = extract_jd_skills(content, title, lead.get("core_skills") or [])
        rf = role_family(title)
        fam_index = _index_for_family(index, rf, families) or index
        r = route(jd, fam_index, latest)
        core = sorted(jd.core, key=lambda s: (-jd.weights.get(s, 0), s))
        matched = next((s for s in core if evidence.get(s)), core[0] if core else None)

        kind, prev = "phone_only", None
        if not email:
            pkey = re.sub(r"\D", "", str(phone))[-10:]
            if pkey in seen_phones:
                out.append(_skip(lead, "phone_in_run", route_reason=r.reason))
                continue
            seen_phones.add(pkey)
        if email:
            key = email.lower()
            if key in seen_emails:
                out.append(_skip(lead, "recipient_in_run", to=email, route_reason=r.reason))
                continue
            kind, prev = decide_recipient(email, log, now, settings.cooldown_days)
            if kind == "skip":
                out.append(_skip(lead, "cooldown", to=email, route_reason=r.reason))
                continue
            if kind == "reengage" and now - log[key][-1]["ts"] < RECENT_CONTACT:
                out.append(_skip(lead, "recent_contact", to=email, route_reason=r.reason))
                continue
            kind = "send" if kind == "new" else "reengage"
            seen_emails.add(key)

        d = decide(r, jd, fam_index, approved, variants, created_today, latest, rf,
                   allow_tailor=tailor_allowed(title))
        published = False
        rewrites: list = []
        if d.action == "create":
            created_today += 1
            vkey = make_key(d.added, rf, d.base)
            path = create(Path(base_dir) / d.base, d.added, rf, _jd_spelling(content), gen_dir, approved)
            if call_llm is not None:
                rewrites = rewrite_variant(path, d.added, core, title or None, call_llm)
            rel = _rel(path)
            save_variant(gen_dir, vkey, Path(rel))
            published = bool(publish(path))
            if published:
                d.file = rel
                variants[vkey] = {"file": rel}
                bump_uses(gen_dir, rel)
            else:
                _forget_variant(gen_dir, vkey)
                if is_real_gen:
                    Path(path).unlink(missing_ok=True)  # never leave an unpushed file in the pool
        elif d.action == "reuse" and is_real_gen:
            bump_uses(gen_dir, d.file)

        url, attach = link_for(d, latest, prefix, published)
        attach = attach.replace("\\", "/")
        common = dict(resume_url=url, route_reason=r.reason, tailor=d, attach=attach,
                      attach_name=_attach_name(attach, rf), matched_skill=matched, core=core,
                      rewrites=rewrites)
        wa = whatsapp_text(lead, core, url, evidence) if phone else None

        if kind == "phone_only":
            out.append(Action("phone_only", lead, whatsapp=wa, **common))
        else:  # new recipient, or a known one with a new post: always a fresh, full email
            subj = subject(title, lead.get("contract_type"), lead.get("location"), today, job_id(content))
            op = write_opener(content, title or None, _resume_text(attach, base_dir), core, call_llm)
            body = email_body(lead, core, url, evidence, settings.facts, today, prior=kind == "reengage",
                              opener=op)
            out.append(Action(kind, lead, to=email, whatsapp=wa, subject=subj, body=body, opener=op,
                              thread_id=(prev or {}).get("thread_id") if kind == "reengage" else None,
                              **common))
    return out


def action_dict(a: Action) -> dict:
    """JSON-safe view of an action for run logs and the send queue (no attachment bytes)."""
    lead = a.lead or {}
    return {
        "kind": a.kind, "to": a.to, "thread_id": a.thread_id, "subject": a.subject, "body": a.body,
        "attach": a.attach, "attach_name": a.attach_name, "resume_url": a.resume_url,
        "route_reason": a.route_reason, "whatsapp": a.whatsapp, "skip_reason": a.skip_reason,
        "matched_skill": a.matched_skill, "reply_message_id": a.reply_message_id,
        "tailor": None if a.tailor is None else {"action": a.tailor.action, "file": a.tailor.file,
                                                 "added": list(a.tailor.added),
                                                 "not_added": list(a.tailor.not_added),
                                                 "base": a.tailor.base},
        "rewrites": [dict(r) for r in a.rewrites], "note": a.note, "opener": a.opener,
        "lead": {k: lead.get(k) for k in ("post_urn", "post_url", "source", "origin", "poster_name", "poster_email",
                                          "poster_phone", "company", "role_title", "fit_score",
                                          "contract_type", "location")},
    }
