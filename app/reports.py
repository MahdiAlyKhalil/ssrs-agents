"""Copy-first safety layer for SSRS reports.
- Agents NEVER touch originals. Every edit starts with make_copy().
- Promotion over the original happens only after a human approval, with a backup and a
  'original changed since copy' check."""
import hashlib
import os
import re
import shutil
import time
import xml.etree.ElementTree as ET
import difflib
from pathlib import Path

from . import db
from .config import SSRS_ROOT, REPORT_EXTS, AI_WORKING, AI_REPLACED, AI_NEW, AI_BACKUP, SITE


class ReportError(Exception):
    pass


def _sha(p):
    h = hashlib.sha256()
    with open(p, "rb") as f:
        for chunk in iter(lambda: f.read(1 << 20), b""):
            h.update(chunk)
    return h.hexdigest()


def _inside(p, root):
    try:
        Path(os.path.realpath(p)).relative_to(Path(os.path.realpath(root)))
        return True
    except ValueError:
        return False


def _inside_root(p):
    return _inside(p, SSRS_ROOT)


def stamped(folder, stem, label, suffix=".rdl"):
    """A not-yet-existing file name in `folder`: '<stem> (<label> <date time>).rdl'."""
    folder = Path(folder)
    folder.mkdir(parents=True, exist_ok=True)
    base = f"{stem} ({label} {time.strftime('%Y-%m-%d %H%M%S')})"
    p, n = folder / f"{base}{suffix}", 2
    while p.exists():
        p, n = folder / f"{base} {n}{suffix}", n + 1
    return p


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
    if _inside(src, AI_BACKUP):
        raise ReportError(f"That file is one of the team's own copies; copy the real report instead: {src}")
    AI_WORKING.mkdir(parents=True, exist_ok=True)
    dst = AI_WORKING / f"{src.stem} (AI copy {time.strftime('%Y-%m-%d %H%M%S')}){src.suffix}"
    shutil.copy2(src, dst)
    cid = db.x("insert into report_copies(original,working,sha_original,requested_by,created) values(?,?,?,?,?)",
               (str(src), str(dst), _sha(src), requested_by, db.now()))
    return db.one("select * from report_copies where id=?", (cid,))


def open_copy_for(path):
    """The open working copy stored at `path` (paths compared resolved: S:\ vs \\server\share, short vs long names)."""
    want = os.path.normcase(os.path.realpath(path))
    for c in db.q("select * from report_copies where status='open' order by id desc"):
        if os.path.normcase(os.path.realpath(c["working"])) == want:
            return c
    return None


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
    backup = stamped(AI_REPLACED, orig.stem, "previous share file, replaced", orig.suffix)
    shutil.copy2(orig, backup)                       # 1. backup (Reports_AI_Backup/Replaced)
    shutil.copy2(copy["working"], orig)              # 2. overwrite
    db.x("update report_copies set status='promoted', backup=?, promoted=? where id=?",
         (str(backup), db.now(), copy_id))
    return str(backup)


def project_dir(final_folder):
    """Share folder a NEW report's source belongs in, from its report-server folder:
    '.../All Companies' -> Reports_Analysis_All_Companies/Reports_Analysis_All_Companies,
    '.../<CO>' -> Reports_Analysis_<CO>/Reports_Analysis_<CO> (or the single-folder variant). None if unclear."""
    parts = [x.strip() for x in (final_folder or "").strip("/").split("/") if x.strip()]
    if any(x.lower() == "all companies" for x in parts):
        code = "All_Companies"
    else:
        cos = {c.upper() for c in SITE.get("companies", [])}
        hits = [x.upper() for x in parts if x.upper() in cos]
        if not hits:
            return None
        code = hits[-1]
    root = Path(SSRS_ROOT)
    pat = re.compile(rf"^Reports?_Analysis_{re.escape(code)}$", re.I)
    try:
        dirs = [d for d in root.iterdir() if d.is_dir() and pat.match(d.name)]
    except OSError:
        return None
    if not dirs:
        return None
    d = sorted(dirs, key=lambda d: (not d.name.lower().startswith("reports_"), d.name))[0]
    inner = d / d.name
    return inner if inner.is_dir() else d


def keep_new(file, name, final_folder, page_file=None):
    """After a NEW report went live: keep its source in Reports_AI_Backup/New and put it in its project folder on
    the share (never overwriting). Returns plain-English notes."""
    src = Path(file)
    notes = []
    if not src.is_file():
        return [f"The source file {src} is gone, so it was not copied to the share."]
    AI_NEW.mkdir(parents=True, exist_ok=True)
    kept = AI_NEW / f"{name}{src.suffix}"
    if kept.exists():
        kept = stamped(AI_NEW, name, "kept", src.suffix)
    shutil.copy2(src, kept)
    notes.append(f"Source kept in {kept}.")
    if page_file and Path(page_file).is_file():       # HTML report: its page settings stay next to the source
        shutil.copy2(page_file, kept.with_suffix(".page.json"))
    proj = project_dir(final_folder)
    if not proj:
        notes.append(f"No project folder on the share matches {final_folder}; copy it there by hand if it needs one.")
        return notes
    target = proj / f"{name}{src.suffix}"
    if target.exists():
        notes.append(f"{target} already exists, so it was NOT overwritten; compare and copy by hand.")
    else:
        shutil.copy2(src, target)
        notes.append(f"Added to the project folder: {target} (add it to the .rptproj in Visual Studio if you use it).")
    return notes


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
