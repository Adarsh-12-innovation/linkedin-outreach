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


# "Why I'm a fit:" alone on a line -> bold section heading
_HEADING = re.compile(r"^[A-Z][^:\n]{1,40}:$")
# "Total experience: 7 years", "   Email:    a@b.com" -> bold label (at most 4 words before the colon)
_LABEL = re.compile(r"^(\s*)([A-Z][\w'’()/&-]*(?: [\w'’()/&-]+){0,3}):(\s+)(\S.*)$")


_PLACEHOLDER = re.compile(r"\[TO FILL[^\]]*\]")


def _decorate(escaped: str) -> str:
    """Link URLs and highlight '[TO FILL: ...]' placeholders so an unfinished draft is hard to send."""
    out = _URL.sub(r'<a href="\1">\1</a>', escaped)
    return _PLACEHOLDER.sub(lambda m: f'<mark style="background:#fff176;color:#000">{m.group(0)}</mark>', out)


def _line(ln: str) -> str:
    stripped = ln.lstrip(" ")
    pad = "&nbsp;" * (len(ln) - len(stripped))
    m = _LABEL.match(stripped)
    if m and not m.group(2).lower().startswith(("http", "www")):
        rest = _decorate(html.escape(m.group(4), quote=False))
        return f"{pad}<b>{html.escape(m.group(2), quote=False)}:</b>{m.group(3)}{rest}"
    return pad + _decorate(html.escape(stripped, quote=False))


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
        elif _HEADING.match(ln.strip()) and not ln.startswith(" "):
            out.append(f'<div style="font-weight:bold;font-size:15px;margin-top:6px;margin-bottom:2px">'
                       f'{html.escape(ln.strip()[:-1], quote=False)}</div>')
        elif not ln.strip():
            out.append('<div style="height:14px"></div>')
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
