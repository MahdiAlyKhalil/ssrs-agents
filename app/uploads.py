"""Screenshots attached to chat messages.

Files live in data/uploads (git-ignored, like the database: a screenshot of a report may show real figures).
The type is decided by the file's first bytes, never by its name or the browser's claim, and only raster
images are kept (no SVG: it can carry script). Agents get the absolute paths in their prompt and open the
images with the Read tool; an agent without Read (the manager) gets Read for that run only, confined by
app/guard.py to this folder (AGENT_READ_SCOPE).
"""
import os
import re
import time
import uuid

from .config import DATA

UPLOADS = DATA / "uploads"
MAX_BYTES = int(os.environ.get("UPLOAD_MAX_MB", "5")) * 1024 * 1024
MAX_FILES = 4
KEEP_DAYS = int(os.environ.get("UPLOAD_DAYS", "30"))      # older screenshots are deleted (0 = keep forever)
NAME = re.compile(r"^[0-9a-f]{32}\.(png|jpg|gif|webp)$")
TYPES = {"png": "image/png", "jpg": "image/jpeg", "gif": "image/gif", "webp": "image/webp"}


def sniff(head: bytes):
    """File extension from the magic bytes, or None if it is not an image we accept."""
    if head.startswith(b"\x89PNG\r\n\x1a\n"):
        return "png"
    if head.startswith(b"\xff\xd8\xff"):
        return "jpg"
    if head[:6] in (b"GIF87a", b"GIF89a"):
        return "gif"
    if head[:4] == b"RIFF" and head[8:12] == b"WEBP":
        return "webp"
    return None


def save(data: bytes, original=""):
    """Store one image. Returns (stored_name, None) or (None, reason it was refused)."""
    label = (original or "file")[:80]
    if not data:
        return None, f"{label}: empty file"
    if len(data) > MAX_BYTES:
        return None, f"{label}: {len(data) / 1048576:.1f} MB, the limit is {MAX_BYTES // 1048576} MB"
    ext = sniff(data[:16])
    if not ext:
        return None, f"{label}: not a PNG, JPG, GIF or WebP image"
    UPLOADS.mkdir(parents=True, exist_ok=True)
    name = f"{uuid.uuid4().hex}.{ext}"
    (UPLOADS / name).write_bytes(data)
    return name, None


def path(name):
    """Absolute path of a stored upload, or None for anything that is not a valid upload name."""
    if not isinstance(name, str) or not NAME.match(name):
        return None
    return UPLOADS / name


def prompt_note(names, who=""):
    """What the agent is told about the screenshots attached to a message."""
    paths = [str(path(n)) for n in names if path(n)]
    if not paths:
        return ""
    s = "s" if len(paths) > 1 else ""
    return (f"\n\n[Screenshot{s} attached{' by ' + who if who else ''}: open each with the Read tool and look at it "
            "before you answer. If a teammate needs to see it, put the full path in their task.\n"
            + "\n".join(f"- {p}" for p in paths) + "]")


def mentions(text):
    """True if `text` refers to a file in the uploads folder (case-insensitive: Windows paths)."""
    return str(UPLOADS).lower() in (text or "").lower()


def cleanup(days=None, now=None):
    """Delete uploads older than `days`. Returns how many were removed."""
    days = KEEP_DAYS if days is None else days
    if days <= 0 or not UPLOADS.exists():
        return 0
    cut, n = (now or time.time()) - days * 86400, 0
    for f in UPLOADS.iterdir():
        if f.is_file() and NAME.match(f.name) and f.stat().st_mtime < cut:
            try:
                f.unlink()
                n += 1
            except OSError:
                pass
    return n
