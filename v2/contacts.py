"""Contact validation: drop hallucinated emails, normalize phones."""
import re
from functools import lru_cache

import phonenumbers

_TOK = r"[A-Za-z0-9._%+-]"
_BRACKET_AT = re.compile(r"\s*[\[(]\s*at\s*[\])]\s*", re.I)
_BRACKET_DOT = re.compile(r"\s*[\[(]\s*dot\s*[\])]\s*", re.I)
_WORD_DOT = re.compile(rf"(?<={_TOK})\s+dot\s+(?={_TOK})", re.I)
# plain " at " only counts when the right side looks like a domain (has a dotted TLD)
_WORD_AT = re.compile(rf"(?<={_TOK})\s+at\s+(?=[A-Za-z0-9-]+(?:\.[A-Za-z0-9-]+)*\.[A-Za-z]{{2,}})", re.I)


def deobfuscate(text: str) -> str:
    text = text or ""
    text = _BRACKET_AT.sub("@", text)
    text = _BRACKET_DOT.sub(".", text)
    text = _WORD_DOT.sub(".", text)
    text = _WORD_AT.sub("@", text)
    return text


def email_in_text(email: str, text: str) -> bool:
    if not email or not text:
        return False
    # whole-address match: "doe@acme.co" must not match inside "john.doe@acme.co.in";
    # trailing sentence punctuation ("hr@acme.com.") is fine
    pat = r"(?<![\w.%+-])" + re.escape(email.strip()) + r"(?![\w-]|\.[a-z0-9])"
    return re.search(pat, deobfuscate(text), re.I) is not None


@lru_cache(maxsize=None)
def has_mx(domain: str) -> bool:
    import dns.resolver
    try:
        dns.resolver.resolve(domain, "MX", lifetime=5, raise_on_no_answer=True)
        return True
    except (dns.resolver.NXDOMAIN, dns.resolver.NoAnswer):
        return False
    except Exception:
        return True


def _normalize_phone(phone):
    if not phone:
        return None
    try:
        num = phonenumbers.parse(str(phone), "IN")
        if phonenumbers.is_valid_number(num):
            return phonenumbers.format_number(num, phonenumbers.PhoneNumberFormat.E164)
    except Exception:
        pass
    return None


def validate_lead(lead: dict) -> dict:
    out = dict(lead)
    email = (out.get("poster_email") or "").strip() or None
    if email:
        if not email_in_text(email, out.get("full_content") or ""):
            out["poster_email"] = None
            out["email_dropped_reason"] = "not_in_text"
        elif "@" not in email or not has_mx(email.rsplit("@", 1)[1].lower()):
            out["poster_email"] = None
            out["email_dropped_reason"] = "no_mx"
        else:
            out["poster_email"] = email
    else:
        out["poster_email"] = None
    out["poster_phone"] = _normalize_phone(out.get("poster_phone"))
    return out
