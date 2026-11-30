"""Copy-first safety layer for SSRS reports.
- Agents NEVER touch originals. Every edit starts with make_copy().
- Promotion over the original happens only after a human approval, with a backup and a
  'original changed since copy' check."""
import hashlib
import os
import shutil
import time
import xml.etree.ElementTree as ET
import difflib
from pathlib import Path

from . import db
from .config import SSRS_ROOT, REPORT_EXTS, WORKING, BACKUPS


class ReportError(Exception):
    pass


def _sha(p):
    h = hashlib.sha256()
    with open(p, "rb") as f:
        for chunk in iter(lambda: f.read(1 << 20), b""):
            h.update(chunk)
    return h.hexdigest()


def _inside_root(p):
    try:
        Path(os.path.realpath(p)).relative_to(Path(os.path.realpath(SSRS_ROOT)))
        return True
    except ValueError:
        return False


def ensure_readable(path):
    """Only report files on the share or in the workspace may be opened through the UI."""
    from .config import WORKSPACE
    p = Path(path)
    if p.suffix.lower() not in REPORT_EXTS or not p.is_file():
        raise ReportError("Not a report file")
    rp = Path(os.path.realpath(p))
    for root in (SSRS_ROOT, str(WORKSPACE)):
        try:
            rp.relative_to(Path(os.path.realpath(root)))
            return rp
        except ValueError:
            pass
    raise ReportError("Path outside the SSRS share and workspace")


def make_copy(original, requested_by=None):
    src = Path(original.strip().strip('"'))
    if src.suffix.lower() not in REPORT_EXTS:
        raise ReportError(f"Not a report file ({', '.join(sorted(REPORT_EXTS))}): {src.name}")
    if not src.is_file():
        raise ReportError(f"File not found: {src}")
    if not _inside_root(src):
        raise ReportError(f"Outside the SSRS root, refused: {src}")
    ts = time.strftime("%Y%m%d-%H%M%S")
    dst = WORKING / f"{ts}_{src.name}"
    shutil.copy2(src, dst)
    cid = db.x("insert into report_copies(original,working,sha_original,requested_by,created) values(?,?,?,?,?)",
               (str(src), str(dst), _sha(src), requested_by, db.now()))
    return db.one("select * from report_copies where id=?", (cid,))


def get(copy_id):
    return db.one("select * from report_copies where id=?", (copy_id,))


def check_promotable(copy):
    if copy["status"] != "open":
        raise ReportError(f"Copy #{copy['id']} is already {copy['status']}")
    orig, work = Path(copy["original"]), Path(copy["working"])
    if not work.is_file():
        raise ReportError("Working copy is missing")
    try:
        ET.parse(work)
    except ET.ParseError as e:
        raise ReportError(f"Working copy is not valid XML, cannot promote: {e}")
    if not orig.is_file():
        raise ReportError("Original no longer exists")
    if _sha(orig) != copy["sha_original"]:
        raise ReportError("The ORIGINAL changed on the share after the copy was made. "
                          "Promotion refused to avoid overwriting someone's edits. Make a fresh copy.")


def promote(copy_id):
    copy = get(copy_id)
    if not copy:
        raise ReportError("Unknown copy")
    check_promotable(copy)
    orig = Path(copy["original"])
    backup = BACKUPS / f"{time.strftime('%Y%m%d-%H%M%S')}_{orig.name}"
    shutil.copy2(orig, backup)                       # 1. backup
    shutil.copy2(copy["working"], orig)              # 2. overwrite
    db.x("update report_copies set status='promoted', backup=?, promoted=? where id=?",
         (str(backup), db.now(), copy_id))
    return str(backup)


def discard(copy_id):
    db.x("update report_copies set status='discarded' where id=? and status='open'", (copy_id,))


def diff(copy_id, limit=4000):
    copy = get(copy_id)
    a = Path(copy["original"]).read_text(encoding="utf-8-sig", errors="replace").splitlines()
    b = Path(copy["working"]).read_text(encoding="utf-8-sig", errors="replace").splitlines()
    out = list(difflib.unified_diff(a, b, "original", "working copy", lineterm="", n=2))
    if len(out) > limit:
        out = out[:limit] + [f"... diff truncated ({len(out) - limit} more lines)"]
    return "\n".join(out) or "(no differences)"
