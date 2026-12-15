"""v2 settings. Read from env (V2_<NAME>) at import time; no .env loading here."""
import os
from dataclasses import dataclass, field


def _s(name, default):
    return os.getenv("V2_" + name, default)


def _i(name, default):
    v = os.getenv("V2_" + name)
    try:
        return int(v) if v not in (None, "") else default
    except ValueError:
        return default


def _b(name, default):
    v = os.getenv("V2_" + name)
    if v is None or v.strip() == "":
        return default
    return v.strip().lower() in ("1", "true", "yes")


def _window(default):
    v = os.getenv("V2_SEND_WINDOW_IST")
    if not v:
        return default
    try:
        a, b = v.replace("-", ",").split(",")
        return (int(a), int(b))
    except ValueError:
        return default


_FACT_DEFAULTS = {
    "total_exp": "auto",
    "relevant_exp": "",
    "location": "India (open to remote)",
    "availability": "Immediate",
    "contract_pref": "Contract / C2H / Freelance",
    "rate": "",
}


def _facts():
    return {k: os.getenv("V2_FACT_" + k.upper(), d) for k, d in _FACT_DEFAULTS.items()}


@dataclass(frozen=True)
class Settings:
    cooldown_days: int = field(default_factory=lambda: _i("COOLDOWN_DAYS", 7))
    max_new_variants_per_day: int = field(default_factory=lambda: _i("MAX_NEW_VARIANTS_PER_DAY", 5))
    fit_threshold: int = field(default_factory=lambda: _i("FIT_THRESHOLD", 75))
    # runs are started manually, so send immediately at any hour; set V2_SEND_WINDOW_IST=9,20 to restrict
    send_window_ist: tuple = field(default_factory=lambda: _window((0, 24)))
    resume_dir: str = field(default_factory=lambda: _s("RESUME_DIR", "resumes"))
    latest_resume: str = field(default_factory=lambda: _s(
        "LATEST_RESUME", _s("RESUME_DIR", "resumes").rstrip("/") + "/Adarsh_Bansal_ML_GenAI_Agentic_AI_Latest.docx"))
    resume_url_prefix: str = field(default_factory=lambda: _s("RESUME_URL_PREFIX", "https://github.com/Adarsh-12-innovation/linkedin-outreach/raw/main/"))
    resume_docx_glob: str = field(default_factory=lambda: _s("RESUME_DOCX_GLOB", "Adarsh_Bansal_*.docx"))
    generated_dir: str = field(default_factory=lambda: _s("GENERATED_DIR", "resumes/generated"))
    bulk_model: str = field(default_factory=lambda: _s("BULK_MODEL", "gemini-3.5-flash-lite"))
    facts: dict = field(default_factory=_facts)
    exp_anchor: str = field(default_factory=lambda: _s("EXP_ANCHOR", "2026-12"))
    exp_anchor_months: int = field(default_factory=lambda: _i("EXP_ANCHOR_MONTHS", 84))
    current_role_start: str = field(default_factory=lambda: _s("CURRENT_ROLE_START", "2025-10"))
    autoreply_max_age_days: int = field(default_factory=lambda: _i("AUTOREPLY_MAX_AGE_DAYS", 3))
    current_role_company: str = field(default_factory=lambda: _s("CURRENT_ROLE_COMPANY", "Docusign"))
    enable_hn: bool = field(default_factory=lambda: _b("ENABLE_HN", True))
    enable_xray: bool = field(default_factory=lambda: _b("ENABLE_XRAY", False))


SETTINGS = Settings()
