"""Public raw-GitHub resume links and git publishing of generated variants."""
from __future__ import annotations

import subprocess
from pathlib import Path
from urllib.parse import quote

from v2.config import SETTINGS
from v2.tailor import TailorDecision

REPO_ROOT = Path(__file__).resolve().parent.parent
INDEX_PATH = "resumes/generated/index.json"


def _rel_posix(path) -> str:
    s = str(path).replace("\\", "/")
    p = Path(s)
    if p.is_absolute():
        try:
            return p.resolve().relative_to(REPO_ROOT).as_posix()
        except ValueError:
            return p.name
    return s.lstrip("/")


def resume_url(path: str, prefix: str) -> str:
    return prefix + quote(_rel_posix(path), safe="/")


def _branch_from_prefix(prefix: str) -> str:
    after = prefix.split("/raw/", 1)[1] if "/raw/" in prefix else ""
    return after.strip("/").split("/")[0]


def publish_variant(path: Path, run=subprocess.run) -> bool:
    """git add/commit/push a variant; True only if it is verifiably on the pushed branch."""
    rel = _rel_posix(path)
    kw = dict(cwd=REPO_ROOT, capture_output=True, text=True)
    try:
        want = _branch_from_prefix(SETTINGS.resume_url_prefix)
        cur = run(["git", "rev-parse", "--abbrev-ref", "HEAD"], timeout=15, **kw)
        if cur.returncode != 0 or (cur.stdout or "").strip() != want:
            return False  # link points at another branch: never push, fall back to Latest
        targets = [rel] + ([INDEX_PATH] if (REPO_ROOT / INDEX_PATH).exists() else [])
        if run(["git", "add", *targets], timeout=15, **kw).returncode != 0:
            return False
        # commit only our own paths, never whatever else happens to be staged
        commit = run(["git", "commit", "-m", f"add resume variant {Path(rel).name}", "--", *targets],
                     timeout=15, **kw)
        committed = commit.returncode == 0
        if not committed:
            out = f"{commit.stdout or ''}{commit.stderr or ''}"
            if "nothing to commit" not in out and "nothing added to commit" not in out:
                return False
        if run(["git", "push", "origin", "HEAD"], timeout=60, **kw).returncode != 0:
            if committed:  # don't leave an orphan commit for a later push to publish
                run(["git", "reset", "--soft", "HEAD~1"], timeout=15, **kw)
                run(["git", "reset", "-q", "HEAD", "--", *targets], timeout=15, **kw)
            return False
        return run(["git", "cat-file", "-e", f"HEAD:{rel}"], timeout=15, **kw).returncode == 0
    except Exception:
        return False


def link_for(decision: TailorDecision, latest: str, prefix: str, published: bool):
    """Return (url, attach_path).

    "reuse" variants were pushed when first created, so they are always treated
    as published; `published` only gates "create" (unpublished -> its base docx, else Latest).
    "use" returns its file as-is.
    """
    if decision.action == "create" and not published:
        base = decision.base or latest
        return resume_url(base, prefix), base
    return resume_url(decision.file, prefix), decision.file
