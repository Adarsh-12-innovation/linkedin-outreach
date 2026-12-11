# Outreach v2 — Design

Date: 2026-12-10
Status: draft for approval

## 1. Intent

`search_outreach.py` finds AI/ML **contract** hiring posts on LinkedIn, extracts recruiter contacts with Gemini and sends a templated email with a keyword-mapped resume. It produces calls, but the hit rate is held back by: wrong resumes attached (~30% of recent sends were routed by generic words like "training", "testing", "nlp"), repeated identical emails to the same recruiters (one address got 62 emails in 120 runs), one generic subject/body for every post, wasted Gemini calls, and a single LinkedIn source.

v2 raises interview-call rate per send by (a) attaching the most relevant resume and making it score high on ATS keyword matching for each post, (b) making every email look written for that post, (c) protecting sender reputation, (d) adding non-LinkedIn sources of *real* contract requirements that carry a direct contact.

Success = more recruiter replies/calls per email sent, measured (see §4.7).

## 2. Goals / non-goals / anti-goals

Goals
- New script `search_outreach_v2.py` (copy of `search_outreach.py`, then extended) + `run_outreach_v2.bat`.
- Deterministic (no-LLM) resume routing across all existing resumes + the new `Adarsh_Bansal_ML_GenAI_Agentic_AI_Latest.docx`.
- No-LLM ATS keyword tailoring of the `.docx` when core skills are missing, with bounded variant creation and reuse.
- Per-post subject line and a "match" block in the email body, no extra LLM call.
- Fewer Gemini calls per lead than today.
- New sources: Hacker News, Reddit, Telegram (open-source libs / free public APIs only).
- WhatsApp: short native message, manual tap-to-send queue (no automated sending).

Non-goals
- Changing `search_outreach.py`, `saved_posts_outreach.py`, `run_outreach.bat`, or the GitHub workflows.
- Changing the contract-only targeting. v2 keeps contract/freelance/C2H only.
- PDF generation. Tailored resumes are sent as `.docx`.
- Automated WhatsApp sending (unofficial libs risk a ban; official Business API forbids cold business-initiated messages without opt-in).
- Paid APIs (Google CSE, SerpAPI, RapidAPI).

Anti-goals (failure even if it "works")
- Adding skills to a resume that the user has not approved (see §4.3 approved-skills list).
- Emailing the same recruiter more often than today or with identical content repeatedly.
- Creating a new resume file for every application.
- Breaking the shared `outreach_history.json` so v1 and v2 double-contact people.

## 3. Constraints

- Gemini free-tier keys only (7 extraction + 4 filter keys today). Prefer fewer calls.
- Runs locally on the user's Windows PC (residential IP for LinkedIn). Python venv at `.venv`. No Word / LibreOffice installed; not needed since output is `.docx`.
- Repo stays **public** (user decision) so raw GitHub resume links keep working for recruiters. Generated resume variants must be committed and pushed before a link to them is sent.
- Follow-up stays at **24 h** (user decision: posts close fast).
- Gmail API send; daily volume similar to today (~20–60/day).
- **v2 replaces v1.** v1's schedule is currently disabled and stays so. Once v2 is proven with manual runs, `run_outreach_v2.bat` is scheduled in Windows Task Scheduler at 10:00, 12:00, 14:00, 16:00, 18:00 IST. v1 and v2 never run side by side, so v2 owns follow-ups and throttling going forward.

## 4. Design

### 4.1 Pipeline (v2)

```
git pull
→ Sources: LinkedIn search (multiple phrases) + HN + Reddit + Telegram   [each -> common Lead dict]
→ Dedupe vs history (post id) 
→ Stage I: keyword rules (unchanged rules) + regex contact presence (LLM contact check REMOVED)
→ Stage II: ONE merged Gemini call per batch of 5 → relevance + fit_score + contacts + required skills
→ Validate contacts (email must literally appear in text; MX lookup on domain)
→ Recipient throttle (§4.5)
→ Resume router (§4.2) → ATS tailor if needed (§4.3)
→ Compose email (§4.4) → send / queue → follow-ups (24h) → summary email
→ save run + git push
```

Lead dict keeps v1 field names (`post_urn`, `post_url`, `full_content`, `poster_email`, `poster_phone`, `poster_name`, `company`, `role_title`) plus `source` (`linkedin|hn|reddit|telegram`), `fit_score`, `required_skills`, `core_skills`, `location`, `rate`, `duration`. Non-LinkedIn leads use a source-prefixed id (e.g. `hn:41234567`) in `contacted_urns`.

### 4.2 Resume router (no LLM)

**Skills taxonomy** — `skills_taxonomy.json`: canonical skill → aliases + category. E.g. `"Hugging Face": ["huggingface","hugging face","hf transformers"]`, `"Next.js": ["nextjs","next.js"]`, `"Kubernetes": ["k8s","kubernetes","aks","eks","gke"]`. ~200–300 skills covering AI/ML, GenAI, data, cloud, backend, MLOps. Generic words ("training", "testing", "ai", "data", "hybrid") are NOT skills. Matching is case-insensitive with non-alphanumeric boundaries.

**JD skill extraction** — run taxonomy over post text. Weight per skill:
- ×3 if in the role title, or in a "must have / required / mandatory / key skills" section (or in Gemini's `core_skills` output).
- ×1 otherwise ("good to have" / "nice to have" sections ×0.5).
Core skills = weight ≥ 3 (fallback: top 5 by weight if no section markers).

**Resume index** — at startup, extract text from every resume file (PDF via pypdf, DOCX via python-docx, including table cells), run the taxonomy, store `{file → skill set}` in a cache keyed by file mtime. The `.env` `RESUME_MAPPING` is no longer used by v2. Pool = the 11 existing PDFs + Latest docx + previously generated variants.

**Scoring** — for each resume: `score = Σ weight(skill) for JD skills present in resume / Σ weight(all JD skills)`. Also `core_cov = core skills present / core skills`.
- Default = Latest docx.
- A specialist resume beats Latest only if its `core_cov` is strictly higher, or equal `core_cov` with `score` ≥ Latest + 0.10.
- Tie-break: Latest > generated variant of Latest > others.

**Explanation** — every lead logs and carries `resume_reason`, e.g. `Latest.docx — core 5/6 (missing: Kafka), overall 0.82; runner-up AZSF 0.71`. Shown in the summary email.

**Backtest** — `python search_outreach_v2.py --backtest-routing N` replays the last N extracted leads from `results/*.json`, prints old (mapping) vs new pick + reason as a table/CSV for spot-checking. Required before go-live.

### 4.3 ATS keyword tailoring (no LLM, `.docx` only)

Triggered only when the best resume's `core_cov < 1.0` AND at least one missing core skill is in **`approved_skills.json`** (user-maintained list of skills they are comfortable being interviewed on; seeded by Claude from the gap analysis, reviewed and edited by the user before go-live). Missing core skills not in the approved list are never inserted; they are reported in the summary email ("not added: Java").

Base for tailoring is always the Latest docx (the only docx; PDFs are not edited). If a PDF won routing but tailoring is needed, compare: tailored-Latest's projected `core_cov` vs the PDF's; take the higher (tie → PDF, no new file).

Edits (python-docx, formatting preserved by appending to existing runs):
1. **Technical Skills**: append each missing approved skill to the matching category line (category from taxonomy → mapped to the docx's skill line labels such as "Cloud & DevOps:", "Agent Frameworks & Platforms:"). Use the JD's own spelling, plus full form for acronyms where the taxonomy defines one ("Retrieval-Augmented Generation (RAG)").
2. **Professional Summary**: first-line title mirrors the JD's role family when it maps to a known title (e.g. "GenAI Engineer", "ML Engineer", "Data Scientist") and the missing core skills (max 4) are appended in one sentence: "Also hands-on with Kafka, Airflow and Terraform."
3. Optional per-skill **evidence phrase** from `approved_skills.json` (`"Kafka": {"phrase": "streaming ingestion with Kafka", "project": "Banking Document Lakehouse"}`) appended as a clause to the last bullet of the named project. Only if the user wrote a phrase; otherwise skip.

**Bounded variants** — variant key = sorted tuple of added skills (+ summary title). Saved as `resumes/generated/Adarsh_Bansal_<TitleShort>_<hash6>.docx` with an index `resumes/generated/index.json` (key → file, created, uses). Before creating, reuse any existing variant whose added-skill set is a superset of what's needed and adds ≤ 2 unneeded skills. Cap: `MAX_NEW_VARIANTS_PER_DAY` (default 5); over cap → send best existing file. Attachment filename for recruiters stays clean: `Adarsh_Bansal_<RoleFamily>_Resume.docx`.

### 4.3a LLM project-bullet rewrite + multi-docx bases (user decision, added 2026-12-11)

- **Resume pool:** every root-level `.docx` resume (Latest, `Adarsh_Bansal_GenAI_Conversational_AI_Engineer.docx`, future ones; excluding `~$` temp files) joins the routing pool and the monthly experience refresh, alongside PDFs and generated variants.
- **Tailoring base:** when the routed resume is a root-level `.docx`, tailoring builds the variant from that file; when it is a PDF, the base is Latest. Variant key includes the base file so variants from different bases never mix.
- **LLM rewrite (only when a new variant is created, ≤5/day):** after the keyword insertion (§4.3), one Gemini call (bulk model) rewrites at most 2 existing project bullets so the added approved skills appear as genuine project work, phrased impactfully. Constraints given to the model and enforced by validation: only skills from the added (approved) list; keep the project/company context and every existing number/metric verbatim; introduce no new numbers, companies, clients or projects; similar length (0.8–1.4× original, ≤ 320 chars); single sentence-style bullet, past tense. A rewrite is applied only if it passes validation; otherwise that bullet stays as is.
- **Formatting:** paragraph style, bullet/numbering and indentation are untouched; the new text goes into the bullet's first run (keeping its formatting) and the remaining runs are emptied.
- **Fallback:** if the LLM call fails (rate limit / keys exhausted / bad JSON) the variant keeps the keyword-only tailoring (current behaviour).
- **Visibility:** the summary email lists each rewritten bullet (before → after) per lead. Dry runs also perform the rewrite (variants stay in the dry-run cache) so previews show it.

### 4.3b Live experience figures (user decision, added 2026-12-10)

- Total experience counts up monthly from an anchor of 7 years 0 months at Dec 2026, shown as years + months ("7 years 1 month"); used in the resume summary, the email subject ("7 yrs 1 mo") and the quick-facts block.
- Current role (Docusign, since Oct 2025) keeps "Present" and shows running tenure: "Oct 2025 – Present (1 yr 2 mos)", updated monthly.
- At the start of each run v2 refreshes these figures in the Latest docx and all generated variants, and commits/pushes changed files before sending. Existing PDFs are not edited.

### 4.4 Email composition (no extra LLM)

- **Subject**: `{role_title} ({contract_type}, {remote}) — {years} yrs | Immediate joiner`, truncated to ~78 chars; role_title from Gemini, fallback "AI/ML Engineer". Source-specific opener ("your LinkedIn post", "your HN post", "your requirement in <Telegram channel>").
- **Body**: greeting → 1 line referencing post + link → **match block**: up to 3 lines "• {JD core skill(s)} — {evidence}" where evidence comes from `evidence_bank.json` (skill → one-line proof drawn from the Latest resume, e.g. "RAG — built hybrid RAG on Azure AI Search at Docusign"); seeded by Claude from the resume, user-reviewed → **quick facts block**: Total exp, Relevant AI/ML exp, Location (India, remote), Availability (immediate), Contract type preference, Expected rate (configurable; blank → omitted) → LinkedIn → sign-off with phone.
- Plain text, as today. Resume attached **and** linked (raw GitHub URL of the routed resume, same push-before-link rule as §4.9) in every outgoing message: first email, cooldown re-engagement reply, 24 h follow-up, and WhatsApp.
- **Follow-up (24 h, unchanged timing)**: in-thread; text references role title and one matched skill instead of "any update on my application".

### 4.5 Recipient throttle & deliverability

- `contacted_emails_log`: email → list of {ts, post_id, thread_id}. v2 writes it; also reads v1's `contacted_details` to backfill.
- Same recipient within `RECIPIENT_COOLDOWN_DAYS` (default 7): do not start a new thread; instead reply in the last thread with a 3-line "saw your new {role} requirement — still available, resume attached" (max 1 such reply per cooldown window). Beyond that → skip and log.
- Extracted email must appear verbatim (case-insensitive, de-obfuscated) in the post text; domain must have MX (dnspython). Fail → drop email, keep phone.
- Send window: if run outside 09:00–20:00 IST, sends are queued to `send_queue.json` and flushed at the next run inside the window.

### 4.6 Gemini call budget

- Remove Stage I LLM contact detection (regex already covers it; LLM was a duplicate).
- Merge Stage II relevance + contact extraction into one call per batch of 5 returning: `relevant, reason, fit_score(0–100), poster_name, poster_email, poster_phone, company, role_title, contract_type, location, rate, duration, core_skills[]`.
- `fit_score < FIT_THRESHOLD` (default 60) → not emailed. Explicitly reject AI-trainer / data-annotation / non-engineering roles in the prompt.
- Model is configurable; keep current flash-lite default; allow a Gemma model name via env for the bulk call (higher free daily limit reported, unverified).

### 4.7 Measurement

- After each run, scan threads of the last 14 days: classify any non-self message as `bounce` (mailer-daemon/postmaster), `auto_reply` (Auto-Submitted header / out-of-office phrases), `negative` (regex: "not a fit", "position closed", "filled"), else `positive`. No LLM.
- Store on the history entry: `reply_class`, `resume_file`, `subject_variant`, `source`, `fit_score`.
- Summary email gets a 7-day block: sends, reply rate by source / resume / tailored-vs-not.

### 4.7b Auto-reply to recruiter detail requests (user decision, added 2026-12-10)

Recruiters often reply asking for the same details (CTC, notice period, DOB, years per skill...). v2 answers them in-thread.
- **Knowledge base:** `v2/private/personal_kb.json` (gitignored — repo is public), built from 385 of the user's past hand-written replies plus user-confirmed values; user-confirmed values are stored only in the private KB (v2/private/personal_kb.json). Relevant experience = total experience (auto, from §4.3b). A committed `v2/data/personal_kb.example.json` documents the keys.
- **Field labels:** `v2/data/field_aliases.json` (committed, no personal data) maps each KB key to the label variants recruiters actually used (mined: "CCTC", "Current monthly in-hand salary", "Notice period duration", ...).
- **Skill-years questions** ("years of experience in X"): skill backed by a project bullet in the Latest docx → years from the start of the earliest job whose bullets mention it to today, clamped to [3, total years], answered "N+ years". Skill only in a skills list, only tailored-in, or absent → "2+ years".
- **Which threads:** every history thread (v1 and v2) with a thread_id, last 30 days, whose newest message is from the recruiter, classified positive, and not already handled (handled recruiter message ids stored on the history entry).
- **Send vs draft:** if every detected ask maps to a KB key or skill-years → send the reply in-thread automatically. If any ask is sensitive (PAN, Aadhaar, bank/account/IFSC/UPI, nominee/relation), unknown, or the recruiter **proposes a rate/compensation** (currency or rate pattern in their text) → fill in everything known and save a **Gmail draft** in the thread with `[FILL IN: ...]` markers for the rest. Requires adding the `gmail.compose` scope (one-time local re-login).
- Reply mirrors the recruiter's labels and order ("Label: value"), includes the resume link, signs off as usual. Cap 20 auto-replies per run.
- Summary email lists auto-replies sent and drafts created (with what's left to fill).

### 4.8 New sources (open-source / free)

Each source module returns Lead dicts and goes through the same Stage I/II pipeline.
- **Hacker News**: Algolia HN Search API (public, no key). Find current month's `whoishiring` threads ("Who is hiring?", "Freelancer? Seeking freelancer?"), pull top-level comments, keep "SEEKING FREELANCER" and contract/remote AI posts. Run at most once per day (state file of seen comment ids).
- **Reddit**: user has no API app yet and will create one (approval may take time). Use PRAW when `REDDIT_CLIENT_ID/SECRET` are in `.env`; until then fall back to Reddit's public `.json` listing endpoints (no auth, low volume, custom User-Agent without personal details). Subreddits: r/forhire, r/MachineLearningJobs and similar AI/remote subs (configurable list); `[Hiring]` title/flair only; last 24 h.
- **Telegram**: user is in no channels yet. Build the Telethon module (API id/hash from my.telegram.org in `.env`; one-time interactive login; session file gitignored), **disabled by default** until the user joins channels and lists them in config. Claude will suggest candidate channels for the user to vet and join.
- **Build order for sources**: Hacker News → Reddit → Telegram.
- **LinkedIn X-ray (optional, off by default)**: `ddgs` (open-source DuckDuckGo search) for `site:linkedin.com/posts` queries; post text fetched via existing LinkedIn session. Unofficial and fragile — feature-flagged.
- LinkedIn search: `SEARCH_PHRASES` extended to ~5 phrases (e.g. "ai contract hiring", "genai contract", "llm freelance", "machine learning c2h", "agentic ai contract remote"), sharing the existing `MAX_POSTS_PER_RUN` budget.

### 4.9 WhatsApp

- Message = 3–4 lines: greeting, role + post reference, 1 match line, resume link (raw GitHub URL of the routed resume), phone.
- If the routed resume is a newly generated variant, v2 commits and pushes it before building the link (link only included once push succeeds; otherwise fall back to the Latest resume link).
- Summary email lists phone leads with `wa.me` links. Also writes `whatsapp_queue.html` (local, gitignored) with one-tap links.

### 4.10 Repo

- Repo stays public (user decision). `resumes/generated/` is committed and pushed so links work.
- New local-only files gitignored: Telegram session, `whatsapp_queue.html`, `send_queue.json`.

## 5. Approaches considered

Resume routing
- A. Keep `.env` keyword mapping, reorder/prune keywords — cheap, but still first-match-wins and needs manual upkeep; doesn't compare resumes. Rejected.
- B. **Taxonomy-weighted coverage scoring with auto-indexed resumes** — deterministic, explainable, zero LLM, self-maintaining. **Chosen.**
- C. Embedding similarity (local sentence-transformers / Gemini embeddings) — handles fuzzy matches but opaque, heavier install, and ATS scoring is keyword-based anyway. Rejected (could be a later tie-breaker).

Tailoring
- A. LLM rewrites bullets per JD — best prose, but costs calls and risks fabricated experience. Rejected (user has limited Gemini).
- B. Bullet bank of pre-written project bullets per skill — truthful and strong, but requires authoring effort; user prefers keyword coverage. Deferred; §4.3 step 3 "evidence phrase" is a lightweight version.
- C. **Keyword insertion into skills line + summary, gated by approved-skills list, bounded variants** — maximizes ATS keyword match, no LLM. **Chosen (user decision).**

Resume hosting
- **Keep repo public, keep raw GitHub links** — **chosen (user decision)**. Private repo (breaks links) and a separate public resume repo were both rejected.

## 6. Decided by the user
- Keep 24 h follow-up.
- Don't modify existing script; copy to v2.
- Repo stays public; no new repo.
- v2 replaces v1; schedule 10/12/14/16/18 IST after v2 is proven.
- Reddit app to be created by user; Telegram deferred until channels are joined.
- Resume link included in every outgoing message.
- v2 reads all v1 history for the recipient cooldown, but does not follow up on threads v1 started (they lack role data). (Claude's call.)
- Send tailored resumes as `.docx`, no PDF conversion.
- Missing skills handled as ATS keyword presence (not generated project prose).
- Reuse existing resumes first; create a new one only when core stack is missing; cap creation.
- Open-source / free sources only.

## 7. Left to the builder
- Exact taxonomy contents (seeded from §4.2 examples + the gap list in the appendix).
- Internal module layout (single file vs `v2/` package), as long as entry point is `search_outreach_v2.py`.
- Regex details for reply classification and section detection.
- Exact weights/thresholds (defaults given above, all configurable via env).

## Appendix: gap analysis seed
In-demand skills missing from Latest docx in last 938 Stage-II posts (approx counts): MLOps 136, TypeScript 107, Kubernetes 87, Bedrock 87, Java 79, Terraform 49, Copilot Studio* 36, Computer Vision 35, Pinecone 35, Airflow 34, dbt 34, Semantic Kernel 32, AutoGen 32, OCR 31, Voice 31, Django 29, Gemini 25, Langfuse 21, BigQuery 20, LangSmith 18, A2A 18, Kafka 17, Power Apps 17. (*present in resume under a different spelling — aliasing needed.)

## 4.12 Resume folder (user decision, added 2026-12-11)
All resumes (PDFs and `Adarsh_Bansal_*.docx`) live in `resumes/` (tailored variants stay in `resumes/generated/`). Raw links become `…/raw/main/resumes/<file>`. v1 scripts keep working via `.env` (`RESUME_PATH`, `RESUME_MAPPING` values prefixed with `resumes/`); v1 code is not changed. Links previously sent to the old root paths stop working (accepted).

## 4.13 Recall-oriented post filtering (user decision, added 2026-12-11)
Measured on 43,971 saved posts: of ~14.6k plausibly relevant (AI/ML/DS + contract wording + hiring), v1 Stage I passed 19%; 3,950 were dropped only for lacking a remote word, 4,570 for "onsite"/"hybrid" (1,279 of which also offered remote), 2,642 for no contact.
- **Stage I (LinkedIn)** keeps the contract requirement (employment-type words, broadened with "contract-to-hire", "contract to hire", "freelance"/"freelancer"/"freelancing", "project-based", "project basis", "temporary") and the domain requirement. The location group is no longer required.
- **Hard blocks** only for: citizenship/green-card/work-authorisation/security-clearance requirements; internship/apprenticeship. **Conditional block**: onsite/hybrid/WFO/in-office/office-based only when the post has no remote cue (remote, WFH, work from home, anywhere, pan india, global, distributed, fully remote, remote-first). "FTE"/"direct hire" no longer block.
- **Contact** is no longer required at Stage I. Posts without email/phone that the classifier marks relevant are listed in a new summary-email section "Apply or DM manually" (role, company, post link, fit), each listed once (tracked in history `manual_listed`).
- **Classifier**: batches of 10; temperature 0; `fit_threshold` default 50. Prompt: accept remote/global/APAC/India-based/unspecified-location roles; reject roles restricted to a country/region that excludes India, requiring a specific work permit/citizenship, or onsite outside India. Contract/freelance only (unchanged); micro1/Turing/Mercor/Outlier/Braintrust rejected (unchanged).
- **No loss on LLM failure**: posts in a failed classify batch are saved to `v2/.cache/pending_classify.json` and retried first next run (max age 48 h).
- **Search phrases** add: "freelance machine learning", "data scientist contract", "remote contract llm engineer", "ai consultant contract" (same total budget).
