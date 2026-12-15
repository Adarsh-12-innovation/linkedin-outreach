"""Merged Gemini prompt: relevance + contacts + skills per batch of posts."""
import json
import re

_MAX_POST = 3000

# Deterministic post-classify guard: only UNAMBIGUOUS country / work-status restrictions (the prompt
# handles nuance). "US"/"USA" tokens are case-sensitive so "join us only" never matches. Location
# patterns fire only when US/USA/United States ends the segment, is followed by ")" or "only", and the
# same clause has no India-compatible cue (India, IST, offshore, shift, process, client, timezone ...).
_US = r"(?:USA|US|U\.S\.A?\.?|(?i:united\s+states))"
_END = r"(?=\s*(?:\)|(?i:only)(?![A-Za-z])|[,;|.](?:\s|$)|\s[-–—]\s|$))"
_LOC_CANCEL = re.compile(r"(?i)(?<![a-z])(?:india|indian|ist|offshore|shifts?|process|clients?|time\s*-?zones?"
                         r"|overlap|timings?|hours)(?![a-z])")
_RES_CANCEL = re.compile(r"(?i)(?<![a-z])(?:india|indian|ist|offshore|apac|asia)(?![a-z])")
_CLAUSE_BREAK = re.compile(r"[\n|•;]|(?<=\w\w)\.(?:\s|$)")
_REGION = r"(?:the\s+)?(?:us|usa|u\.s\.|united\s+states|uk|united\s+kingdom|canada|europe|eu)(?![a-z])"
_VISA_CTX = r"(?i:visa|candidates?|gc|usc|h-?1-?b|h4|cpt|work\s+authori[sz]ation)"
_OPT_EAD = r"(?<![A-Za-z])(?:OPT|EAD)(?![A-Za-z])(?!\s+(?i:not\s+(?:needed|required)))"  # upper-case only
_GUARD = [  # (name, pattern, clause cancel cues)
    ("w2", re.compile(r"(?i:(?<![a-z0-9])(?:on\s+w-?2|w-?2\s*(?:only|contract|employees?|employment|position|role"
                      r"|basis|candidates?)|c2c\s*[/|,&]\s*w-?2|w-?2\s*[/|,&]\s*(?:c2c|1099|c2h))(?![a-z0-9]))"), None),
    ("1099", re.compile(r"(?i:(?<![a-z0-9])(?:on\s+1099|1099\s*(?:only|contract|basis|position|role)"
                        r"|c2c\s*[/|,&]\s*1099|1099\s*[/|,&]\s*(?:c2c|w-?2))(?![a-z0-9]))"), None),
    ("h1b", re.compile(r"(?i:(?<![a-z0-9])(?:(?:no|visa\s*[:\-]?|usc|gc|ead|opt|green\s*card)\s*[/,|&]?\s*h-?1-?b"
                       r"|h-?1-?b\s*(?:transfer|candidates?|holders?|visa|sponsorship|only|welcome|ok|accepted)"
                       r"|h-?1-?b\s*[/,|]\s*(?:gc|usc|ead|opt|h4|tn))(?![a-z0-9]))"), None),
    ("opt_ead", re.compile(_VISA_CTX + r"[^.\n]{0,40}" + _OPT_EAD + "|" + _OPT_EAD + r"[^.\n]{0,40}" + _VISA_CTX),
     None),
    ("remote_us", re.compile(r"(?i:remote)\s*[-–—(:,]?\s*" + _US + r"(?![A-Za-z])" + _END, re.M), _LOC_CANCEL),
    ("us_only", re.compile(r"(?<![A-Za-z])" + _US + r"\s*[-–]?\s*(?:(?i:only)(?![A-Za-z])|(?i:based)" + _END + ")",
                           re.M), _LOC_CANCEL),
    ("location_us", re.compile(r"(?i:location)\s*[:\-–]\s*" + _US + r"(?![A-Za-z])" + _END, re.M), _LOC_CANCEL),
    ("must_reside", re.compile(r"(?i:(?:must|should|need\s+to|required\s+to)\s+(?:reside|be\s+located|be\s+based|live)"
                               r"\s+in\s+" + _REGION + ")"), _RES_CANCEL),
    ("located_tz", re.compile(r"(?i:(?:reside|residing|located|based)\s+(?:in|within)\s+(?:the\s+)?"
                              r"(?:est|pst|cst|mst|et|pt|ct|us|u\.s\.|eastern|pacific|central|mountain)"
                              r"(?:\s*/\s*[a-z]{2,3})*\s*(?:time\s*-?zones?|tz)\b)"), _RES_CANCEL),
    ("ir35", re.compile(r"(?<![A-Za-z0-9])IR-?35(?![A-Za-z0-9])", re.I), None),  # UK contractor tax rule
]


def _clause(text: str, m) -> str:
    """The clause (line / bullet / sentence) around a match."""
    start = 0
    for b in _CLAUSE_BREAK.finditer(text, 0, m.start()):
        start = b.end()
    nxt = _CLAUSE_BREAK.search(text, m.end())
    return text[start:nxt.start() if nxt else len(text)]


_BENCH = re.compile(r"(?i)\b(?:must|currently|only)\b[^.\n]{0,25}?\bon\s+(?:the\s+)?\**\s*bench\b"
                    r"|\bbench\s+(?:candidates?|profiles?|resources?|consultants?)\b")


_FOREIGN = re.compile(r"(?i)(?<![\w'])(?:le|la|les|des|une|vous|nous|pour|avec|dans|sur|est|du|et|der|die|das|und"
                      r"|mit|für|wir|sie|ist|een|het|wij|voor|los|las|para|con|una|estamos|buscamos)(?![\w'])")
_ENGLISH = re.compile(r"(?i)(?<![\w'])(?:the|and|for|with|you|we|are|is|of|to|in|our|your|will|this|have)(?![\w'])")
_OPEN_WORLD = re.compile(r"(?i)remote\s*[-–(:]?\s*(?:worldwide|global|anywhere)|open\s+to\s+(?:india|all\s+countries)"
                         r"|\bindia\b")


def local_language(text: str) -> bool:
    """Post written mainly in French/German/Dutch/Spanish for a local market (not open worldwide/India)."""
    t = text or ""
    foreign, english = len(_FOREIGN.findall(t)), len(_ENGLISH.findall(t))
    return foreign >= 8 and foreign > 1.5 * english and not _OPEN_WORLD.search(t)


_SPECIAL = [  # (what the post asks for, pattern) — things a generic email cannot deliver
    ("a screen recording / video", r"screen\s*-?\s*record|\bloom\b|video\s+(?:intro|introduction|of|showing|walkthrough)"
                                   r"|record(?:ing)?\s+(?:a|of)\s+(?:short\s+)?(?:video|demo)"),
    ("a take-home / coding test", r"take\s*-?\s*home|coding\s+(?:test|challenge|assignment|assessment)"
                                  r"|(?:complete|finish)\s+(?:the|an?|our)\s+(?:assignment|assessment)"),
    ("an application form", r"(?:fill|complete)\s+(?:out|in)?\s*(?:the|this|our)\s+(?:google\s+)?form"
                            r"|google\s+form|forms\.gle/|typeform|application\s+form"),
    ("links to things you built", r"links?\s+to\s+(?:things|projects|work|something)\s+(?:you(?:'ve)?\s+)?(?:have\s+)?built"
                                  r"|portfolio\s+(?:link|url)s?\s+(?:is\s+)?(?:required|mandatory)"),
]
_SPECIAL_RX = [(what, re.compile(rx, re.I)) for what, rx in _SPECIAL]


def special_application(text: str) -> str | None:
    """What extra the post asks applicants to send (recording, test, form, links), else None."""
    found = [what for what, rx in _SPECIAL_RX if rx.search(text or "")]
    return ", ".join(found) if found else None


_SELF_PROMO = re.compile(
    r"(?i)(?:^\W*(?:#\s*)?open\s*to\s*work\b"
    r"|\b(?:i'?m|i\s+am)\s+(?:currently\s+|actively\s+|now\s+)?(?:open\s+to|exploring|looking\s+for|seeking"
    r"|available\s+for)\b[^.\n]{0,60}\b(?:opportunit|roles?\b|positions?\b|jobs?\b|work\b|projects?\b"
    r"|engagements?\b|freelance|contracts?\b|gigs?\b)"
    r"|\bopen\s+to\s+(?:the\s+following\s+)?(?:new\s+)?(?:opportunities|roles)\b[^.\n]{0,10}(?::|\n)"
    r"|\bhire\s+me\b|\bif\s+you(?:'re|\s+are)\s+hiring\b)")
_HIRING = re.compile(
    r"(?i)\bwe(?:'re|\s+are)\s+(?:hiring|looking\s+for|seeking)\b|\bshare\s+(?:your\s+)?(?:updated\s+)?(?:resume|cv)s?\b"
    r"|\bsend\s+(?:your|us\s+your|me\s+your)\s+(?:updated\s+)?(?:resume|cv)s?\b|\binterested\s+candidates\b"
    r"|\bkey\s+responsibilities\b|\bmust[-\s]have\s+skills\b|\bjob\s+description\b"
    r"|\b(?:professionals|candidates|engineers|developers|people|talent)\s+to\s+join\b|\bjoin\s+our\s+team\b")


def open_to_work(text: str) -> bool:
    """A candidate advertising themselves ('Open to Work', 'I'm exploring new opportunities'), not a job."""
    t = text or ""
    return bool(_SELF_PROMO.search(t)) and not _HIRING.search(t)


def bench_only(text: str) -> bool:
    """Vendor-only posts that want consultants 'on the bench' of another company, not freelancers."""
    return bool(_BENCH.search(text or ""))


def country_restriction(text: str) -> str | None:
    """Name of the first unambiguous country/work-status restriction in the post, else None."""
    t = text or ""
    for name, rx, cancel in _GUARD:
        for m in rx.finditer(t):
            if cancel is not None and cancel.search(_clause(t, m)):
                continue
            return name
    return None


def build_prompt(posts: list[str]) -> str:
    posts_block = ""
    for i, p in enumerate(posts):
        posts_block += f"\n===== Post {i + 1} =====\n{(p or '')[:_MAX_POST]}\n"
    return f"""
Analyze the following job description to determine if it is a GENUINE and RELEVANT contract/freelance opportunity for an AI/ML Engineer, Data Scientist, or Python AI Developer based in India.

### **1. Mandatory Technical Relevancy (Must involve IMPLEMENTING AI):**
* **AI/ML & Data Science:** Roles involving Machine Learning models, NLP, Computer Vision, LLMs, Generative AI, RAG, or Python-based AI Data Engineering.
*  * **Microsoft Ecosystem & Low-Code AI:** Roles specifically requiring Microsoft Power Platform (Power Apps, Power Automate), Copilot Studio, M365 Copilot extensibility, or Dataverse.

### **2. STRICT REJECTION CRITERIA (Reject if ANY of these apply):**
* **Generic Software Engineering:** Reject pure Java, .NET, C#, or C++ developer roles even if they mention "AI-enabled" or "using AI tools." If the primary task is building standard web apps, APIs, or enterprise systems in Java/JS WITHOUT developing/fine-tuning ML models, REJECT.
* **Design/UX:** Reject AI Product Designers, UX Designers, UI Architects, or any design-first roles. We are looking for CODING and IMPLEMENTATION engineers only.
* **AI Is Not The Core Work:** Reject roles whose main job is not building AI/ML/data-science systems, even if AI is mentioned: CRM developers (Salesforce, Dynamics, HubSpot), SAP / ABAP / ERP consultants, Data Analyst or BI/reporting roles (dashboards, Excel, Power BI, Tableau, SQL reporting) with no ML model work, Java / full-stack / web developers, and AI security, AI governance, compliance or audit roles. Data Scientist and ML/LLM/GenAI engineering roles are NOT in this group. ACCEPT roles that build AI INTO such systems — e.g. LLM agents or copilots for Salesforce/Dynamics, GenAI or ML integration with SAP/ERP, RAG or chatbots over CRM data, Agentforce or Einstein AI implementation, AI-driven analytics with ML models — but ONLY when the role is mainly AI/ML engineering. REJECT when the role requires years of platform-specific expertise as a must-have (e.g. "5+ years Salesforce", Apex/LWC, Sales/Service Cloud, SAP ABAP/FICO, ServiceNow admin, SAP AI Core / Joule agents, Oracle Fusion AI Studio / OCI / OIC / VBCS / Oracle ERP) or is a platform Solution Architect/Consultant/Developer role, even if it mentions Agentforce, AI agents or GenAI. Reject when the main work is traditional CRM/SAP/BI/web development with AI as a side mention.
* **Data Architecture Roles:** Reject Data Architect, Data Modeler, Database Architect and semantic-layer / data-warehouse design roles (data modeling, BigQuery/Snowflake warehouse design, dbt, Looker/LookML, data governance) even if they mention GenAI or agents as a nice-to-have.
* **Not A Job Post:** Reject posts by a candidate advertising themselves ("Open to Work", "#OpenToWork", "I'm exploring new opportunities", "available for freelance projects", portfolio/service offers), vendors advertising available consultants, and opinion, news or advice posts. Only posts where an employer, client or recruiter is HIRING for a role are relevant — even if the candidate's skills match the AI/ML profile perfectly.
* **Vendor Bench Only:** Reject posts that only accept consultants "on the bench" of a vendor company ("candidates must be currently on the bench", "bench profiles only") — individual freelancers cannot apply.
* **Local-Language Posts:** Reject posts written mainly in a language other than English (French, German, Dutch, Spanish, ...) for a local market, unless they explicitly say fully remote worldwide or open to India.
* **Experience:** NEVER reject or lower fit_score because the post asks for more years of experience than the candidate has (e.g. 10+ or 12+ years) — the candidate applies anyway.
* **Non-Technical:** Reject Marketing, Sales, or pure Recruitment roles.
* **Nature of Work:** Training, teaching, academic internships, or "shadowing" roles. This includes freelance trainers, "formateurs", instructors, course/bootcamp teachers and tutors, even when the subject is AI.
* **AI Trainer / Data Annotation:** Reject AI trainer, data annotation, data labeling, RLHF rater, and tutoring roles — including AI labs "onboarding" domain experts (scientists, chemists, doctors, lawyers, finance experts) to design scenarios, evaluate pipelines or curate datasets in their own field.
* **Per-Task Gigs:** Reject pay-per-task work: "paid per approved task", "per submission", "per problem", "solve ML problems on your own schedule", benchmark/evaluation-task contributors, and similar piecework with no ongoing engagement.
* **AI-Training Marketplaces:** Reject posts from AI-training or vetting marketplaces such as micro1, Turing, Mercor, Outlier, Braintrust, Alignerr, DataAnnotation, SuperAnnotate, Deccan AI, Toloka, or Mindrift.
* **Location & Authorization:** The candidate wants REMOTE work only. ACCEPT remote (global, APAC or India) and unspecified-location roles (no location stated is NOT a reason to reject). REJECT roles that require onsite, hybrid or work-from-office (WFO) attendance in ANY city, including Indian cities (e.g. "Hyderabad/Bangalore – Hybrid", "Pan India Hybrid/WFO", "Onsite Pune"), unless a fully remote option is clearly offered. If the location is one or more specific cities (e.g. "Location: Hyderabad / Bangalore", "Mumbai") and the post never says remote / WFH / work from home, treat it as onsite and REJECT. "PAN India", "anywhere in India" or "India" alone are NOT cities — ACCEPT those. Technical uses of the word "remote" ("Remote Transports", remote servers/APIs/execution) and "distributed systems" are NOT remote work and do not make a city-based role remote. REJECT roles restricted to a country/region that excludes India (e.g. "US-only", "UK-only", "EU residents only"), roles requiring a specific work permit, visa, citizenship, green card or security clearance, and roles that are onsite outside India (including "Onsite/Hybrid" outside India).
  "Remote" means global ONLY when no country/region qualifier is attached. REJECT: "Remote-USA", "Remote (US)", "Remote – USA", "Location: USA", a US (or other non-India) city or state plus Remote (e.g. "Nashville, TN – Remote"); W2 or 1099 tax status; visa/work-status lists (H1B, OPT, EAD, GC, TN visa, USC); "must reside / be located / be based in the US/UK/EU/Canada..."; "must be located in a US time zone / EST / PST". Also REJECT implicit restrictions: "US remote or <US region>" (e.g. "US remote or Tri-State"), projects for a US state or government agency, UK day rates in £ with IR35 status ("Inside/Outside IR35") or a UK city, and EU day rates tied to an EU city. A location or time-zone RESIDENCE requirement is NOT a working-hours requirement. "C2C" alone is NOT a reason to reject (Indian vendors use it).
* **NOTE ON TIMINGS:** DO NOT reject roles based on working hours. US timings, UK timings, or Night Shifts are PERFECTLY FINE as long as the role is Remote-Global or Remote-India.
* **Job Type:** Full-time permanent roles (Only Contract/Freelance/Temporary allowed).

### **3. Extraction (use null when not stated; NEVER guess or invent contact details):**
Copy poster_email and poster_phone only if they appear in the post text.
core_skills is a list of the main technical skills the role requires.
fit_score is an integer 0-100 for how well the role fits an AI/ML contract engineer.

{posts_block}

Respond with ONLY a JSON array, one object per post:
[ {{"index": 1, "relevant": true/false, "reason": "concise reason", "fit_score": 0, "poster_name": null, "poster_email": null, "poster_phone": null, "company": null, "role_title": null, "contract_type": null, "location": null, "rate": null, "duration": null, "core_skills": []}} ]
"""


def _load_array(raw: str):
    if not raw:
        return None
    s = raw.strip()
    s = re.sub(r"```(?:json)?", "", s, flags=re.I)
    start, end = s.find("["), s.rfind("]")
    if start == -1 or end <= start:
        return None
    try:
        data = json.loads(s[start:end + 1])
    except (ValueError, TypeError):
        return None
    return data if isinstance(data, list) else None


def parse_response(raw: str, n: int) -> dict[int, dict]:
    data = _load_array(raw)
    if not data:
        return {}
    out: dict[int, dict] = {}
    for obj in data:
        if not isinstance(obj, dict):
            continue
        idx = obj.get("index")
        if isinstance(idx, bool) or not isinstance(idx, int):
            try:
                idx = int(idx)
            except (TypeError, ValueError):
                continue
        idx -= 1
        if 0 <= idx < n:
            out[idx] = obj
    return out
