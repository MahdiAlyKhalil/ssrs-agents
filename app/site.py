"""Site settings: everything specific to one company's environment (servers, share, companies, wording).

settings.json (git-ignored) holds the real values; settings.example.json (committed) is a fictional demo site.
Text in the code and in library/ can contain {@KEY} tokens, filled from settings["terms"].
"""
import json
import os
import re
import shutil
from pathlib import Path

BASE = Path(__file__).resolve().parent.parent
# SSRS_AGENTS_SETTINGS points at another settings file (the test suite uses settings.example.json)
SETTINGS = Path(os.environ.get("SSRS_AGENTS_SETTINGS") or BASE / "settings.json")
EXAMPLE = BASE / "settings.example.json"

if not SETTINGS.exists() and not os.environ.get("SSRS_AGENTS_SETTINGS"):
    shutil.copyfile(EXAMPLE, SETTINGS)
S = json.loads(SETTINGS.read_text(encoding="utf-8"))
TERMS = S.get("terms", {})
TERMS.setdefault("SHARE_FWD", S["ssrs_root"].replace("\\", "/"))   # share path with forward slashes (for JSON)

_TOKEN = re.compile(r"\{@([A-Z0-9_]+)\}")


def fill(text: str) -> str:
    """Replace {@KEY} tokens with the site's terms (unknown tokens are left as-is)."""
    return _TOKEN.sub(lambda m: str(TERMS.get(m.group(1), m.group(0))), text)


_TEXT_EXTS = {".md", ".sql", ".rdl", ".txt", ".json", ".xml"}


def render_library(src, dst: Path) -> None:
    """Copy library/ (and the git-ignored library_local/, which holds site-specific files such as reference reports)
    to the rendered library the agents use, filling {@KEY} tokens in text files. Later sources win on a clash."""
    dst.mkdir(parents=True, exist_ok=True)
    sources = [Path(s) for s in (src if isinstance(src, (list, tuple)) else [src]) if Path(s).is_dir()]
    wanted = set()
    for src, p in ((s, p) for s in sources for p in s.rglob("*")):
        if not p.is_file():
            continue
        rel = p.relative_to(src)
        wanted.add(rel.as_posix())
        out = dst / rel
        out.parent.mkdir(parents=True, exist_ok=True)
        if p.suffix.lower() in _TEXT_EXTS:
            body = fill(p.read_text(encoding="utf-8"))
            if not out.exists() or out.read_text(encoding="utf-8") != body:
                tmp = out.with_suffix(out.suffix + ".tmp")
                tmp.write_text(body, encoding="utf-8")
                tmp.replace(out)
        elif not out.exists() or out.stat().st_mtime < p.stat().st_mtime:
            shutil.copy2(p, out)
    for p in list(dst.rglob("*")):           # drop files removed from library/
        if p.is_file() and p.relative_to(dst).as_posix() not in wanted:
            p.unlink()
