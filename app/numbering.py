"""Report numbering & naming. House scheme seen on both servers:
   /<N>000_Area/<NN>xx_Subject/<Company|All Companies>/<number>_<Title>[_<COMPANY>]
A number belongs to its folder range (21xx -> 2100-2199, 51-52xx -> 5100-5299, 105xx -> 10500-10599, 9000_ -> 9000-9999).
Company variants of one report share a number (2164_X_CO1, 2164_X_CO2). A report is built for what was asked: one
company (suffix _CO), one report per company, or All Companies (no suffix). A new number is NEVER used before anywhere
(both servers, the share, every number this platform issued), except by company variants of the same title. The human
may choose the number; it need not fit the folder range."""
import re
import time
from collections import defaultdict

from . import db, index
from .config import SITE

NUM = re.compile(r"^(\d{3,5}[A-Z]?)(?=[ _.\-])")
RANGE_SUB = re.compile(r"^(\d{2,3})(?:-(\d{2,3}))?xx", re.I)      # 21xx, 51-52xx, 105xx
RANGE_TOP = re.compile(r"^([1-9]\d?)000(?=[_ ])")                  # 2000_Retail, 13000_SETS
BAD_CHARS = re.compile(r'[\\/:*?"<>|#%&+;]')
NOISE = re.compile(r"(?<![A-Za-z0-9])(copy|test|new|old|final|v\d+|temp|tmp)(?![A-Za-z0-9])", re.I)   # "_" separates words too


KNOWN_COMPANIES = set(SITE["companies"])
_comp_cache = {"t": 0, "v": set()}


def companies():
    """Company codes (settings.json "companies" + share folder codes); used to detect company suffixes."""
    if time.time() - _comp_cache["t"] > 600:
        try:
            share = {c.upper() for c in index.companies() if c and c.isalpha() and len(c) <= 6}
        except Exception:
            share = set()
        _comp_cache.update(t=time.time(), v=KNOWN_COMPANIES | share)
    return _comp_cache["v"]


def split_name(name):
    """'2164_Stock X_CO1' -> ('2164', 'Stock X', 'CO1')"""
    m = NUM.match(name)
    num = m.group(1) if m else None
    rest = name[m.end():].lstrip(" _.-") if m else name
    comp = None
    mm = re.search(r"[_ ]([A-Za-z]{2,6})$", rest)
    if mm and mm.group(1).upper() in companies():
        comp, rest = mm.group(1).upper(), rest[:mm.start()]
    else:
        mm = re.search(r"[_ ]?((?:RBO)?_?\d{5})$", rest, re.I)      # per-store variants: _RBO13203, RBO_08101, _09203
        if mm and len(rest) > len(mm.group(0)) + 3:
            comp, rest = mm.group(1).upper(), rest[:mm.start()]
    return num, rest.strip(), comp


def folder_range(folder):
    """(lo, hi) for the deepest numbered segment of a deployed folder path, or None."""
    for seg in reversed([s for s in (folder or "").split("/") if s]):
        m = RANGE_SUB.match(seg)
        if m:
            a = int(m.group(1))
            b = int(m.group(2) or a)
            return a * 100, b * 100 + 99
        m = RANGE_TOP.match(seg)
        if m:
            n = int(m.group(1))
            return n * 1000, n * 1000 + 999
    return None


def used_numbers():
    """number -> set of places it is used (deployed on either server, share files, platform reservations)."""
    used = defaultdict(set)
    c = index.conn()
    try:
        for srv, path, name in c.execute("select server, path, name from deployed"):
            m = NUM.match(name)
            if m:
                used[m.group(1)].add(f"{srv}:{path}")
        for (name,) in c.execute("select name from files where is_copy_folder=0"):
            m = NUM.match(name)
            if m:
                used[m.group(1)].add("share:" + name)
    finally:
        c.close()
    for r in db.q("select number, name from report_numbers"):
        used[r["number"]].add("reserved:" + (r["name"] or ""))
    return used


def suggest(folder):
    rng = folder_range(folder)
    if not rng:
        return {"ok": False, "error": f"Folder '{folder}' has no number range (expected e.g. /2000_Retail/21xx_Stock_Analysis/...). "
                                       "Ask the human where the report belongs."}
    lo, hi = rng
    used = used_numbers()
    ints = {int(n) for n in used if n.isdigit()}
    in_range = sorted(n for n in ints if lo <= n <= hi)
    nxt = (in_range[-1] + 1) if in_range else lo + 1
    if nxt > hi:   # range exhausted at the top: first number never used anywhere
        free = [n for n in range(lo + 1, hi + 1) if n not in ints]
        if not free:
            return {"ok": False, "error": f"Range {lo}-{hi} is full. Ask the human which number to use "
                                           f"(publish it with \"number\")."}
        nxt = free[0]
    return {"ok": True, "number": str(nxt), "range": f"{lo}-{hi}", "used_in_range": len(in_range),
            "highest_used": in_range[-1] if in_range else None}


def reserve(number, name, folder, publication_id=None, variants_ok=False):
    if variants_ok:
        chk = check_number(number, name.split("_", 1)[-1] if NUM.match(name) else name)
        if not chk["ok"]:
            raise ValueError(chk["error"])
        if db.one("select 1 from report_numbers where number=?", (number,)):
            return    # already reserved by a company variant of this report: they share it
    elif used_numbers().get(number):
        raise ValueError(f"Number {number} is already used: {sorted(used_numbers()[number])[:3]}")
    db.x("insert into report_numbers(number,name,publication_id,reserved,folder) values(?,?,?,?,?)",
         (number, name, publication_id, db.now(), folder))


def clean_title(title):
    """Title as requested (underscores kept), with runs of spaces collapsed."""
    return re.sub(r"\s+", " ", (title or "")).strip(" .-")


def take_number(title):
    """'3206_Item Check_NORTH' -> ('3206', 'Item Check_NORTH'): a number the human put in the requested name."""
    m = NUM.match((title or "").strip())
    return (m.group(1), title.strip()[m.end():].lstrip(" _.-")) if m else (None, title)


def title_key(n):
    """Title without number, company suffix, case or spacing: what company variants of one report share."""
    _, base, comp = split_name("0000_" + (n or ""))
    if not comp:    # a code not in the company list (e.g. one with a digit, or no share folder)
        m = re.search(r"[\s_]+(?=[A-Z0-9]*[A-Z])[A-Z0-9]{2,6}$", base)
        if m:
            base = base[:m.start()]
    return re.sub(r"[\s_]+", " ", base).strip().lower()


def _same_report(a, b):
    """Same title (any company suffix, spaces or underscores)."""
    return title_key(a) == title_key(b)


def share_allowed(number, title):
    """A human approved this title sharing this number with different reports."""
    return bool(db.one("select 1 from number_shares where number=? and title_key=?", (str(number), title_key(title))))


def allow_share(number, title, approval_id=None, by=None):
    if not share_allowed(number, title):
        db.x("insert into number_shares(number,title_key,title,approval_id,by,created) values(?,?,?,?,?,?)",
             (str(number), title_key(title), title, approval_id, by, db.now()))


def _entry_title(u):
    """'share:3501_X_CO1.rdl' / 'srv:/a/b/3501_X_CO1' -> 'X_CO1'"""
    return split_name(u.split(":", 1)[1].rsplit("/", 1)[-1].rsplit("\\", 1)[-1].removesuffix(".rdl"))[1] or ""


def existing_versions(number, title):
    """Live reports and share files that are another company's version of this report (same number, same title).
    A new report that copies one of them is a COPY: it keeps the original's look (house style is advice only)."""
    if not number:
        return []
    return sorted(u for u in used_numbers().get(str(number), ())
                  if not u.startswith("reserved:") and "/AI_Test/" not in u and _same_report(_entry_title(u), title))


def check_number(number, title):
    """A number chosen by the human: free, or used only by company variants of this same title."""
    if not re.fullmatch(r"\d{3,5}[A-Z]?", str(number or "")):
        return {"ok": False, "error": f"'{number}' is not a report number."}
    others = sorted(u for u in used_numbers().get(str(number), ()) if not _same_report(_entry_title(u), title))
    if others and share_allowed(number, title):
        return {"ok": True, "number": str(number), "shared_with": others[:5], "shared_by_human": True}
    if others:
        return {"ok": False, "used_by": others, "error": f"Number {number} is already used by another report: {others[:3]}. "
                                                         f"Only the human can allow sharing it (or choose another number)."}
    return {"ok": True, "number": str(number)}


def check_title(title, all_companies=False):
    """House naming rules for a NEW report title. A leading number and a company suffix are allowed (one-company
    reports, numbers the human chose); all_companies=True refuses the suffix."""
    issues = []
    number, title = take_number(title)
    t = clean_title(title)
    if "  " in (title or "").strip():
        issues.append("Use single spaces inside the title.")
    if BAD_CHARS.search(t):
        issues.append('Remove characters \\ / : * ? " < > | # % & + ;')
    if NOISE.search(t):
        issues.append("Remove words like Copy/Test/New/Old/Final/v2: the title describes the content.")
    _, base, comp = split_name("0000_" + t)
    if all_companies and comp:
        issues.append(f"All Companies reports have no company suffix (_{comp}): the company is a parameter.")
    t = base or t
    if len(t) > 70:
        issues.append(f"Too long ({len(t)} chars, max 70).")
    if len(t) < 8:
        issues.append("Too short to be descriptive.")
    small = {"and", "or", "of", "by", "per", "vs", "in", "on", "for", "to", "the", "a", "with", "without"}
    words = t.split(" ")
    suggestion = " ".join(w if (w.isupper() and len(w) > 1) else (w.lower() if (i and w.lower() in small) else w[:1].upper() + w[1:])
                          for i, w in enumerate(words))
    # same title already deployed?
    c = index.conn()
    try:
        same = [f"{s}:{p}" for s, p, n in c.execute("select server, path, name from deployed")
                if _same_report(n.split("_", 1)[-1] if NUM.match(n) else n, title) and split_name(n)[2] == comp
                and not p.lower().startswith(("/ai_test/", "ai_test/"))]
    finally:
        c.close()
    if same:
        issues.append(f"A report with this title already exists: {same[:3]}. Reuse/extend it or pick a distinct title.")
    out = {"ok": not issues, "issues": issues, "suggested_title": suggestion + (f"_{comp}" if comp and not all_companies else ""),
           "company": comp}
    if number:
        out["number"] = check_number(number, title)
        if not out["number"]["ok"]:
            out["ok"] = False
            issues.append(out["number"]["error"])
    return out


def audit():
    """Numbering problems on the servers (read-only report; nothing is renamed)."""
    c = index.conn()
    try:
        rows = c.execute("select server, path, name, folder from deployed").fetchall()
    finally:
        c.close()
    by_num = defaultdict(list)
    no_number, out_of_range, spacing = [], [], []
    for srv, path, name, folder in rows:
        num, title, comp = split_name(name)
        if not num:
            no_number.append({"server": srv, "path": path})
            continue
        by_num[num].append({"server": srv, "path": path, "title": title, "company": comp})
        rng = folder_range(folder)
        if rng and num.isdigit() and not (rng[0] <= int(num) <= rng[1]):
            out_of_range.append({"server": srv, "path": path, "number": num, "range": f"{rng[0]}-{rng[1]}"})
        if "  " in name or name != name.strip():
            spacing.append({"server": srv, "path": path})
    conflicts = []
    for num, items in by_num.items():
        titles = {i["title"].lower() for i in items}
        if len(titles) > 1:   # same number, genuinely different reports (company variants of one title are OK)
            conflicts.append({"number": num, "titles": sorted({i["title"] for i in items}), "where": items})
    conflicts.sort(key=lambda x: (-len(x["titles"]), x["number"]))
    return {"checked": len(rows), "when": time.time(), "conflicts": conflicts, "no_number": no_number,
            "out_of_range": out_of_range, "spacing": spacing}
