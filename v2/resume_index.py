"""Resume text extraction and cached skill index (no LLM)."""
import hashlib
import json
import logging
from pathlib import Path

from v2 import skills as _skills
from v2.config import SETTINGS
from v2.skills import find_skills

log = logging.getLogger(__name__)
TAXONOMY_PATH = _skills.DEFAULT

ROOT = Path(__file__).resolve().parent.parent
DEFAULT_CACHE = Path("v2/.cache/resume_index.json")


def extract_text(path: Path) -> str:
    path = Path(path)
    suffix = path.suffix.lower()
    if suffix == ".pdf":
        from pypdf import PdfReader
        return "\n".join((pg.extract_text() or "") for pg in PdfReader(str(path)).pages)
    if suffix == ".docx":
        import docx
        d = docx.Document(str(path))
        parts = [p.text for p in d.paragraphs]
        for t in d.tables:
            for row in t.rows:
                for cell in row.cells:
                    parts.append(cell.text)
        return "\n".join(parts)
    raise ValueError(f"unsupported resume type: {path}")


def _load(cache_path: Path) -> dict:
    try:
        data = json.loads(Path(cache_path).read_text(encoding="utf-8"))
        return data if isinstance(data, dict) else {}
    except (OSError, ValueError):
        return {}


def _taxonomy_sig() -> str:
    """Hash of the taxonomy file: editing it re-indexes every resume."""
    try:
        return hashlib.sha1(Path(TAXONOMY_PATH).read_bytes()).hexdigest()[:12]
    except OSError:
        return ""


def build_index(paths, cache_path: Path = DEFAULT_CACHE) -> dict:
    cache_path = Path(cache_path)
    cache = _load(cache_path)
    tax = _taxonomy_sig()
    result, changed = {}, False
    for p in paths:
        p = Path(p)
        key = str(p)
        try:
            mtime = p.stat().st_mtime
            entry = cache.get(key)
            if isinstance(entry, dict) and entry.get("mtime") == mtime and entry.get("taxonomy") == tax:
                skills = set(entry.get("skills", []))
            else:
                skills = set(find_skills(extract_text(p)))
                cache[key] = {"mtime": mtime, "taxonomy": tax, "skills": sorted(skills)}
                changed = True
        except Exception as e:  # one unreadable resume must not stop the run
            log.warning("resume index: skipping %s (%s: %s)", p.name, type(e).__name__, e)
            continue
        result[key] = skills
    if changed:
        cache_path.parent.mkdir(parents=True, exist_ok=True)
        cache_path.write_text(json.dumps(cache, indent=2), encoding="utf-8")
    return result


def resume_dir() -> Path:
    """Folder holding the base resumes (SETTINGS.resume_dir, env V2_RESUME_DIR), repo-relative."""
    return ROOT / SETTINGS.resume_dir


def root_docx_paths() -> list:
    """.docx resumes directly in the resume folder matching SETTINGS.resume_docx_glob (env
    V2_RESUME_DOCX_GLOB), plus Latest; Word `~$` lock files are skipped. Non-recursive, so
    resumes/generated/ variants are not double-counted."""
    paths = [p for p in sorted(resume_dir().glob(SETTINGS.resume_docx_glob)) if not p.name.startswith("~$")]
    latest = ROOT / SETTINGS.latest_resume
    if latest.exists() and latest not in paths:
        paths.append(latest)
    return paths


def default_resume_paths() -> list:
    paths = sorted(resume_dir().glob("*.pdf")) + root_docx_paths()
    gen = ROOT / SETTINGS.generated_dir
    if gen.is_dir():
        paths.extend(p for p in sorted(gen.glob("*.docx")) if p not in paths)
    return paths


def relative_index(paths=None, cache_path: Path = DEFAULT_CACHE) -> dict:
    """Index keyed by repo-relative posix paths, so keys match SETTINGS.latest_resume
    (the router's default) and the paths used in raw GitHub links."""
    idx = build_index(default_resume_paths() if paths is None else paths, cache_path)
    out = {}
    for k, v in idx.items():
        p = Path(k)
        try:
            key = p.resolve().relative_to(ROOT).as_posix()
        except ValueError:
            key = p.as_posix()
        out[key] = v
    return out
