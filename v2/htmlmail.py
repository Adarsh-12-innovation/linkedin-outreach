"""Plain-text email bodies -> multipart/alternative (plain + HTML) so every mail client keeps the
line breaks, blank lines and indentation (plain-text-only mail gets re-flowed by some clients)."""
from __future__ import annotations

import html
import re
from email.mime.multipart import MIMEMultipart
from email.mime.text import MIMEText

_URL = re.compile(r"(https?://[^\s<>()\"']+)")
_RULE = re.compile(r"^\s*[-=─]{5,}\s*$")
_STYLE = "font-family:Arial,Helvetica,sans-serif;font-size:14px;line-height:1.6;color:#222"


def _line(ln: str) -> str:
    stripped = ln.lstrip(" ")
    esc = _URL.sub(r'<a href="\1">\1</a>', html.escape(stripped, quote=False))
    return "&nbsp;" * (len(ln) - len(stripped)) + esc


def text_to_html(text: str) -> str:
    lines = (text or "").replace("\r\n", "\n").split("\n")
    out: list[str] = []
    i = 0
    while i < len(lines):
        ln = lines[i]
        if i + 1 < len(lines) and ln.strip() and _RULE.match(lines[i + 1]):  # "HEADING\n------"
            out.append(f'<div style="font-weight:bold;font-size:15px;margin-top:14px;'
                       f'border-bottom:1px solid #ccc;padding-bottom:2px">{_line(ln)}</div>')
            i += 2
            continue
        if _RULE.match(ln):
            out.append('<hr style="border:0;border-top:1px solid #ccc">')
        elif not ln.strip():
            out.append('<div style="height:10px"></div>')
        else:
            out.append(f"<div>{_line(ln)}</div>")
        i += 1
    return f'<div style="{_STYLE}">\n' + "\n".join(out) + "\n</div>"


def body_part(text: str) -> MIMEMultipart:
    """multipart/alternative with the plain text first and the HTML rendering second."""
    alt = MIMEMultipart("alternative")
    alt.attach(MIMEText(text, "plain", "utf-8"))
    alt.attach(MIMEText(text_to_html(text), "html", "utf-8"))
    return alt
