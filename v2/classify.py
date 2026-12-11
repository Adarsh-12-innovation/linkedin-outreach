"""Merged Gemini prompt: relevance + contacts + skills per batch of posts."""
import json
import re

_MAX_POST = 3000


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
* **Non-Technical:** Reject Marketing, Sales, or pure Recruitment roles.
* **Nature of Work:** Training, teaching, academic internships, or "shadowing" roles.
* **AI Trainer / Data Annotation:** Reject AI trainer, data annotation, data labeling, RLHF rater, and tutoring roles.
* **AI-Training Marketplaces:** Reject posts from AI-training or vetting marketplaces such as micro1, Turing, Mercor, Outlier, or Braintrust.
* **Location & Authorization:** Reject roles that are "US-only", "UK-only", or require "US Citizenship/Green Card". Reject any "Onsite/Hybrid" requirement outside of India. 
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
