"""Team wiki: the team's knowledge organised as pages and sections, instead of a growing list of lessons.

- Agents get only a short INDEX of the pages (plus the few CORE lessons and report notes, see knowledge.block) and
  read the sections a task needs with the read_wiki tool. The prompt stays the same size however much is known.
- An approved lesson is MERGED into the page/section it was proposed for (add a line, replace old wording, or start a
  new section). Every change keeps the previous text in wiki_history, so any merge can be undone.
- Reads are counted per section: sections nobody reads go on the stale list; pages that grow too big are flagged.
Content is site-specific, so it lives in the database (never in the public library/ folder)."""
import re
import time

from . import db

PAGE_CHARS = 6000          # a page bigger than this should be split
STALE_DAYS = 60            # sections not read for this long are listed for review
ACTIONS = ("add", "replace", "new_section")


def slugify(t):
    return re.sub(r"[^a-z0-9]+", "-", (t or "").lower()).strip("-")[:60]


def _nl(t):
    """One kind of line ending (the Knowledge page's textareas send \\r\\n, merges use \\n)."""
    return (t or "").replace("\r\n", "\n").replace("\r", "\n")


_TAG = re.compile(r"(\s*\[L\d+\])+\s*$")


def _core(line):
    """A wiki line without its bullet and [L#] tags, for matching an old_text against the section."""
    return re.sub(r"\s+", " ", _TAG.sub("", line.strip().lstrip("-*").strip())).strip().lower()


def _old_lines(old_text):
    return [c for c in (_core(x) for x in _nl(old_text).split("\n")) if c]


def _find(body, old_text):
    """(start, end) line indexes of the whole lines in body that old_text names, or None."""
    want = _old_lines(old_text)
    lines = _nl(body).split("\n")
    if not want:
        return None
    for i in range(len(lines)):
        j, k = i, 0
        while j < len(lines) and k < len(want):
            c = _core(lines[j])
            if not c:                     # blank lines inside the block don't matter
                j += 1
                continue
            if c != want[k]:
                break
            j, k = j + 1, k + 1
        if k == len(want) and _core(lines[i]):
            return i, j
    return None


def _for(agents, key):
    return not key or agents in ("*", "", None) or key in (agents or "").split(",")


# ---------- reading ----------
def pages(key=None):
    rows = db.q("select * from wiki_pages order by position, id")
    return [p for p in rows if _for(p["agents"], key)]


def page(ref):
    """A page by slug, id or title (case-insensitive)."""
    ref = str(ref or "").strip()
    return (db.one("select * from wiki_pages where slug=? or lower(title)=lower(?)", (slugify(ref) or ref, ref))
            or (db.one("select * from wiki_pages where id=?", (int(ref),)) if ref.isdigit() else None))


def sections(page_id):
    return db.q("select * from wiki_sections where page_id=? order by position, id", (page_id,))


def section(p, title, exact=False):
    """A section of page p by title: exact (case-insensitive) or same slug; unless exact, else the only one that
    contains the words."""
    t = (title or "").strip().lower()
    secs = sections(p["id"])
    hit = [s for s in secs if s["title"].lower() == t or (slugify(t) and slugify(t) == slugify(s["title"]))]
    if not hit and not exact:
        hit = [s for s in secs if t and (t in s["title"].lower() or slugify(t) == slugify(s["title"]))]
    return hit[0] if len(hit) == 1 else None


def _counted(rows):
    if rows:
        db.x(f"update wiki_sections set reads=reads+1, last_read=? where id in ({','.join(str(s['id']) for s in rows)})",
             (db.now(),))


def read(ref, title=None):
    """Text of one section, or of the whole page when no section is given. Counts as a read."""
    p = page(ref)
    if not p:
        return {"error": f"No wiki page '{ref}'. Pages: {', '.join(x['slug'] for x in pages())}"}
    secs = sections(p["id"])
    if title:
        s = section(p, title)
        if not s:
            return {"error": f"No section '{title}' on page '{p['slug']}'. Sections: {'; '.join(x['title'] for x in secs)}"}
        secs = [s]
    _counted(secs)
    return {"page": p["slug"], "title": p["title"],
            "text": "\n\n".join(f"## {s['title']}\n{s['body'].strip()}" for s in secs)}


def _words(t):
    return [w for w in re.findall(r"[a-z0-9_$]+", (t or "").lower()) if len(w) > 2]


def search(query, limit=6):
    """Sections that mention the query words most (title and keywords count double)."""
    words = set(_words(query))
    if not words:
        return []
    out = []
    for s in db.q("select s.*, p.slug, p.title ptitle from wiki_sections s join wiki_pages p on p.id=s.page_id"):
        head, body = (s["title"] + " " + s["keywords"]).lower(), s["body"].lower()
        score = sum(2 * head.count(w) + body.count(w) for w in words)
        if score:
            out.append((score, {"page": s["slug"], "section": s["title"], "excerpt": s["body"].strip()[:400]}))
    return [r for _, r in sorted(out, key=lambda x: -x[0])[:limit]]


def related_sections(context, key=None, limit=5):
    """Like related(), but the section rows themselves (page slug in 'slug')."""
    c = (context or "").lower()
    out = []
    for s in db.q("""select s.*, p.slug, p.agents from wiki_sections s join wiki_pages p on p.id=s.page_id
                     where s.keywords<>''"""):
        if not _for(s["agents"], key):
            continue
        hits = sum(1 for k in s["keywords"].split(",") if k.strip() and
                   re.search(rf"(?<![\w]){re.escape(k.strip().lower())}(?![\w])", c))
        if hits:
            out.append((hits, s))
    return [s for _, s in sorted(out, key=lambda x: -x[0])[:limit]]


def related(context, key=None, limit=5):
    """Sections whose keywords appear in a task text (whole words): pointers added to the agent's instructions."""
    c = (context or "").lower()
    if not c:
        return []
    out = []
    for s in db.q("""select s.title, s.keywords, p.slug, p.agents from wiki_sections s join wiki_pages p on p.id=s.page_id
                     where s.keywords<>''"""):
        if not _for(s["agents"], key):
            continue
        hits = sum(1 for k in s["keywords"].split(",") if k.strip() and
                   re.search(rf"(?<![\w]){re.escape(k.strip().lower())}(?![\w])", c))
        if hits:
            out.append((hits, f"{s['slug']} → {s['title']}"))
    return [t for _, t in sorted(out, key=lambda x: -x[0])[:limit]]


INLINE_CHARS = 6000        # agents without the read_wiki tool (the manager) get this much wiki text inline


def index_text(key=None, context="", can_read=True):
    ps = pages(key)
    if not ps:
        return ""
    lines = [f"- {p['slug']}: {p['title']}{' — ' + p['summary'] if p['summary'] else ''}. Sections: "
             + "; ".join(s["title"] for s in sections(p["id"])) for p in ps]
    if can_read:
        rel = related(context, key)
        return ("\n\n# TEAM WIKI (approved by the humans). Read the sections a task touches with read_wiki(page, section) "
                "BEFORE you work on it; search_knowledge searches it too.\n" + "\n".join(lines) + "\n"
                + (f"Related to this task: {'; '.join(rel)}\n" if rel else ""))
    # no tools: the pages written for this agent, then the sections related to the task, in full (capped)
    mine = [s for p in ps if key and key in (p["agents"] or "").split(",") for s in sections(p["id"])]
    for s in mine:
        s["slug"] = next(p["slug"] for p in ps if p["id"] == s["page_id"])
    seen, out, size = set(), [], 0
    for s in mine + related_sections(context, key):
        if s["id"] in seen or size + len(s["body"]) > INLINE_CHARS:
            continue
        seen.add(s["id"])
        out.append(f"## {s['slug']} → {s['title']}\n{s['body'].strip()}")
        size += len(s["body"])
    # not counted as reads: being handed a section on every run says nothing about whether it is still useful
    return ("\n\n# TEAM WIKI (approved by the humans). The team reads these pages; the sections for you and for this "
            "task are below. Name the related sections in briefs so workers read them.\n" + "\n".join(lines) + "\n\n"
            + "\n\n".join(out) + "\n")


# ---------- changing ----------
def create_page(slug, title, summary="", agents="*", position=None, by=None):
    slug = slugify(slug or title) or f"page-{int(time.time())}"
    if not (title or "").strip():
        raise ValueError("a wiki page needs a title")
    if page(slug) or db.one("select 1 from wiki_pages where slug=?", (slug,)):
        raise ValueError(f"wiki page '{slug}' already exists")
    pos = position if position is not None else (db.one("select coalesce(max(position),0)+1 n from wiki_pages")["n"])
    return db.x("insert into wiki_pages(slug,title,summary,agents,position,created) values(?,?,?,?,?,?)",
                (slug, title.strip(), summary.strip(), agents or "*", pos, db.now()))


def _history(sid, pid, title, before, after, by, lesson_id=None, note="", old_title=None, old_keywords=None):
    db.x("""insert into wiki_history(section_id,page_id,title,before,after,by,ts,lesson_id,note,old_title,old_keywords)
            values(?,?,?,?,?,?,?,?,?,?,?)""",
         (sid, pid, title, before, after, by, db.now(), lesson_id, note, old_title, old_keywords))


def add_section(ref, title, body="", keywords="", by=None, lesson_id=None, note=""):
    p = page(ref)
    if not p:
        raise ValueError(f"No wiki page '{ref}'")
    title, body = (title or "").strip(), _nl(body).strip()
    if not title:
        raise ValueError("A section needs a title")
    if section(p, title, exact=True):
        raise ValueError(f"Section '{title}' already exists on '{p['slug']}'")
    pos = db.one("select coalesce(max(position),0)+1 n from wiki_sections where page_id=?", (p["id"],))["n"]
    sid = db.x("""insert into wiki_sections(page_id,title,body,keywords,position,updated,updated_by)
                  values(?,?,?,?,?,?,?)""", (p["id"], title, body, keywords.strip(), pos, db.now(), by))
    _history(sid, p["id"], title, "", body, by, lesson_id, note or "new section", title, keywords.strip())
    return sid


def edit_section(sid, body=None, title=None, keywords=None, by=None, lesson_id=None, note=""):
    s = db.one("select * from wiki_sections where id=?", (sid,))
    if not s:
        raise ValueError(f"No wiki section #{sid}")
    nb = s["body"] if body is None else _nl(body).strip()
    nt = s["title"] if not (title or "").strip() else title.strip()
    nk = s["keywords"] if keywords is None else keywords.strip()
    if (nb, nt, nk) == (s["body"], s["title"], s["keywords"]):
        return sid
    db.x("update wiki_sections set body=?, title=?, keywords=?, updated=?, updated_by=? where id=?",
         (nb, nt, nk, db.now(), by, sid))
    _history(sid, s["page_id"], nt, s["body"], nb, by, lesson_id, note, s["title"], s["keywords"])
    return sid


def delete_section(sid, by=None):
    s = db.one("select * from wiki_sections where id=?", (sid,))
    if s:
        _history(sid, s["page_id"], s["title"], s["body"], "", by, note="section deleted", old_title=s["title"],
                 old_keywords=s["keywords"])
        db.x("delete from wiki_sections where id=?", (sid,))


def deleted(page_id=None):
    """Deleted sections that can be restored (newest first)."""
    rows = db.q("""select h.* from wiki_history h where h.note='section deleted'
                   and not exists(select 1 from wiki_sections s where s.id=h.section_id) order by h.id desc""")
    return [r for r in rows if page_id is None or r["page_id"] == page_id]


def restore(hid, by=None):
    """Bring a deleted section back (same id, so its history stays with it)."""
    h = db.one("select * from wiki_history where id=? and note='section deleted'", (hid,))
    if not h or db.one("select 1 from wiki_sections where id=?", (h["section_id"],)):
        raise ValueError("Nothing to restore")
    p = db.one("select * from wiki_pages where id=?", (h["page_id"],))
    if not p:
        raise ValueError("Its page no longer exists")
    if section(p, h["old_title"] or h["title"], exact=True):
        raise ValueError(f"Page '{p['slug']}' already has a section '{h['title']}'")
    pos = db.one("select coalesce(max(position),0)+1 n from wiki_sections where page_id=?", (p["id"],))["n"]
    db.x("""insert into wiki_sections(id,page_id,title,body,keywords,position,updated,updated_by)
            values(?,?,?,?,?,?,?,?)""", (h["section_id"], p["id"], h["old_title"] or h["title"], h["before"],
                                       h["old_keywords"] or "", pos, db.now(), by))
    _history(h["section_id"], p["id"], h["old_title"] or h["title"], "", h["before"], by, note=f"restored (#{hid})")
    return h["section_id"], p["slug"]


def undo(sid, by=None):
    """Step back one change: the newest change not yet undone (undoing twice goes two steps back, not forth).
    Returns the history row undone; an undone lesson merge sets that lesson back to 'proposed'."""
    s = db.one("select * from wiki_sections where id=?", (sid,))
    if not s:
        raise ValueError(f"No wiki section #{sid}")
    rows = db.q("select * from wiki_history where section_id=? order by id desc", (sid,))
    done = {int(m) for r in rows for m in re.findall(r"^undo of change #(\d+)", r["note"] or "")}
    h = next((r for r in rows if r["id"] not in done and not (r["note"] or "").startswith(("undo of", "restored"))
              and r["id"] != rows[-1]["id"] and r["note"] != "section deleted"), None)   # rows[-1] created it
    if not h:
        raise ValueError("Nothing to undo")
    db.x("update wiki_sections set body=?, title=?, keywords=?, updated=?, updated_by=? where id=?",
         (h["before"], h["old_title"] or s["title"], s["keywords"] if h["old_keywords"] is None else h["old_keywords"],
          db.now(), by, sid))
    _history(sid, s["page_id"], h["old_title"] or s["title"], s["body"], h["before"], by,
             note=f"undo of change #{h['id']}", old_title=s["title"], old_keywords=s["keywords"])
    if h["lesson_id"]:
        db.x("update lessons set status='proposed', note=? where id=? and status='merged'",
             (f"merge undone by {by}", h["lesson_id"]))
    return h


def check(page_ref, section_title, action, text, old_text=None):
    """Raise ValueError if a proposed change can't be applied (so the agent hears it at once, not the approver)."""
    if action not in ACTIONS:
        raise ValueError(f"action must be one of {', '.join(ACTIONS)}")
    p = page(page_ref)
    if not p:
        raise ValueError(f"No wiki page '{page_ref}'. Pages: {', '.join(x['slug'] for x in pages())}")
    s = section(p, section_title, exact=(action == "new_section"))
    if action == "new_section":
        if s:
            raise ValueError(f"Section '{s['title']}' already exists on '{p['slug']}': use action add or replace")
        if not (section_title or "").strip():
            raise ValueError("A new section needs a title (\"section\")")
        return p, None
    if not s:
        raise ValueError(f"No section '{section_title}' on '{p['slug']}'. Sections: "
                         f"{'; '.join(x['title'] for x in sections(p['id']))} (or use action new_section)")
    if action == "replace" and not _find(s["body"], old_text):
        raise ValueError(f"For replace, \"old_text\" must be whole line(s) of section '{s['title']}', copied as they are "
                         f"(the bullet and [L#] tags may be left out). The section now says:\n{s['body'].strip()[:1500]}")
    return p, s


def _bulleted(text):
    text = _nl(text).strip()
    return text if text.startswith(("-", "*", "#")) or "\n" in text else f"- {text}"


def merged_body(body, action, text, old_text=None):
    body = _nl(body)
    if action == "replace":
        i, j = _find(body, old_text)
        lines = body.split("\n")
        return "\n".join(lines[:i] + _bulleted(text).split("\n") + lines[j:]).strip()
    return (body.rstrip() + "\n" + _bulleted(text)).strip()


def apply(lesson, by=None):
    """Merge an approved lesson into its page/section. Returns 'page → section'."""
    p, s = check(lesson["page"], lesson["section"], lesson["action"] or "add", lesson["text"], lesson["old_text"])
    tag = f" [L{lesson['id']}]"
    t = _nl(lesson["text"]).strip()
    text = t + ("" if "\n" in t else tag)
    if s is None:
        add_section(p["slug"], lesson["section"], merged_body("", "add", text), by=by, lesson_id=lesson["id"],
                    note=f"lesson #{lesson['id']}")
        return f"{p['slug']} → {lesson['section'].strip()}"
    edit_section(s["id"], merged_body(s["body"], lesson["action"] or "add", text, lesson["old_text"]), by=by,
                 lesson_id=lesson["id"], note=f"lesson #{lesson['id']}")
    return f"{p['slug']} → {s['title']}"


def preview(lesson):
    """(current section text, text after the merge) for the approval screen; error text if it can't apply."""
    try:
        p, s = check(lesson["page"], lesson["section"], lesson["action"] or "add", lesson["text"], lesson["old_text"])
    except ValueError as e:
        return {"error": str(e)}
    before = s["body"] if s else ""
    return {"page": p["slug"], "section": s["title"] if s else lesson["section"], "before": before,
            "after": merged_body(before, lesson["action"] or "add", lesson["text"], lesson["old_text"])}


# ---------- upkeep ----------
def near(text, floor=0.5):
    """The wiki line that already says much the same (for the duplicate check on new lessons)."""
    from .knowledge import overlap
    best = None
    for s in db.q("select s.title, s.body, p.slug from wiki_sections s join wiki_pages p on p.id=s.page_id"):
        for ln in s["body"].splitlines():
            ln = ln.strip(" -*")
            if len(ln) > 20:
                sc = overlap(text, ln)
                if sc >= floor and (not best or sc > best[0]):
                    best = (sc, s["slug"], s["title"], ln)
    return best and {"page": best[1], "section": best[2], "line": best[3]}


def oversize():
    out = []
    for p in pages():
        n = sum(len(s["body"]) for s in sections(p["id"]))
        if n > PAGE_CHARS:
            out.append({"page": p["slug"], "chars": n})
    return out


def stale(days=STALE_DAYS):
    cut = db.now() - days * 86400
    return db.q("""select s.id, s.title, s.reads, s.last_read, p.slug from wiki_sections s join wiki_pages p on p.id=s.page_id
                   where coalesce(s.last_read, 0) < ? and coalesce(s.updated, 0) < ? order by s.last_read""", (cut, cut))


def history(sid, limit=20):
    return db.q("select * from wiki_history where section_id=? order by id desc limit ?", (sid, limit))


def upkeep_text():
    """For the weekly retro: what needs tidying."""
    parts = []
    big = oversize()
    if big:
        parts.append("Wiki pages over the size limit (propose a split into sections or pages):\n"
                     + "\n".join(f"- {b['page']}: {b['chars']:,} chars" for b in big))
    old = stale()
    if old:
        parts.append(f"Wiki sections nobody read in {STALE_DAYS} days (the human decides to keep or remove):\n"
                     + "\n".join(f"- {s['slug']} → {s['title']} (read {s['reads']}×)" for s in old[:15]))
    return "\n\n".join(parts)


def full_text(limit=16000):
    """The whole wiki (for the weekly retro), cut at limit characters."""
    out, size = ["THE TEAM WIKI as it stands (page → section):"], 0
    for p in pages():
        for s in sections(p["id"]):
            t = f"## {p['slug']} → {s['title']}\n{s['body'].strip()}"
            if size + len(t) > limit:
                out.append("(… cut here: the rest is on the Knowledge page)")
                return "\n\n".join(out)
            out.append(t)
            size += len(t)
    return "\n\n".join(out)


def stats():
    return {"pages": db.one("select count(*) n from wiki_pages")["n"],
            "sections": db.one("select count(*) n from wiki_sections")["n"],
            "chars": db.one("select coalesce(sum(length(body)),0) n from wiki_sections")["n"], "time": time.time()}
