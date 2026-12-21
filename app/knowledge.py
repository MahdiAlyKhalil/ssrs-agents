"""Team knowledge: lessons the agents (or humans) propose and a human approves. An approved lesson aimed at a wiki
page is MERGED into it (app/wiki.py, status 'merged'); agents get the wiki index and read sections on demand. Only
CORE lessons (always needed, kept small) and one-report notes are handed to the agents in every run. Plus the scorecard numbers and the weekly retro digest that drive improvement over time."""
import difflib
import re
import time

from . import db, wiki
from .config import KNOWLEDGE_CHARS, LIBRARY

MAX_LESSON = 600


def _norm(t):
    return re.sub(r"\s+", " ", (t or "").strip().lower())


def _agents_csv(v):
    if not v or v == "*" or v == ["*"] or v == "all":
        return "*"
    if isinstance(v, str):
        v = re.split(r"[,\s]+", v)
    keys = {r["key"] for r in db.q("select key from agents")}
    ok = sorted({k.strip().lower() for k in v if k and k.strip().lower() in keys})
    return ",".join(ok) or "*"


_STOP = set("that this with from into than then them they their there when where which while what have been only also must "
             "should would could does dont doesn about after before other every each same more most less some such just like "
             "very used uses using".split())


def _words(t):
    return {w for w in re.findall(r"[a-z0-9_$]+", (t or "").lower()) if len(w) > 3 and w not in _STOP}


def overlap(a, b):
    """Share of the shorter text's meaningful words that the other one also has. Rewordings of one fact score 0.5+."""
    A, B = _words(a), _words(b)
    return len(A & B) / max(1, min(len(A), len(B)))


def related(text, skip=None, limit=3, floor=0.35):
    """Active or proposed lessons that cover much the same ground, best first."""
    rows = [(overlap(text, r["text"]), r) for r in db.q("select * from lessons where status in ('proposed','active')")
            if r["id"] != skip]
    return [r for s, r in sorted(rows, key=lambda x: -x[0]) if s >= floor][:limit]


SAME = 0.5


def similar(text, statuses=("proposed", "active")):
    n = _norm(text)
    marks = ",".join("?" * len(statuses))
    for r in db.q(f"select * from lessons where status in ({marks})", statuses):
        if difflib.SequenceMatcher(None, n, _norm(r["text"])).ratio() > 0.82:
            return r
    return None


KINDS = ("rule", "preference", "decision")   # business/house rule | a human's preference | a human's decision


def propose(text, agents="*", tags="", source="agent", agent_id=None, task_id=None, status="proposed", by=None,
            kind="rule", report=None, replaces=None, page=None, section=None, action=None, old_text=None, core=False):
    text = wiki._nl(text).strip()
    old_text = wiki._nl(old_text).strip() or None
    page = (str(page).strip() or None) if page else None
    if page and not core:
        action = action or "add"
        p, s = wiki.check(page, section, action, text, old_text)    # raises at once if it can't be merged
        page, section = p["slug"], (s["title"] if s else (section or "").strip())   # the section it resolved to
    if len(text) < 15:
        raise ValueError("lesson too short (one concrete, reusable sentence or two)")
    if len(text) > MAX_LESSON:
        raise ValueError(f"lesson too long ({len(text)} chars, max {MAX_LESSON}): keep it to the reusable rule")
    if replaces is not None:
        old = db.one("select * from lessons where id=? and status in ('proposed','active')", (int(replaces),))
        if not old:
            raise ValueError(f"lesson #{replaces} is not active or proposed, so there is nothing to replace")
        replaces = old["id"]
    dup = similar(text)
    if dup and dup["id"] != replaces:
        raise ValueError(f"already known as lesson #{dup['id']} ({dup['status']})")
    if source not in ("human", "seed") and action != "replace":
        w = wiki.near(text, SAME)
        if w:
            raise ValueError(f"the wiki already says this in {w['page']} → {w['section']}: \"{w['line'][:300]}\". If yours "
                             f"adds something, propose it with action \"replace\" and that line as \"old_text\"; "
                             f"otherwise drop it.")
    if source not in ("human", "seed"):
        near = [r for r in related(text, skip=replaces, limit=1) if overlap(text, r["text"]) >= SAME]
        if near:
            r = near[0]
            raise ValueError(f"lesson #{r['id']} ({r['status']}) already covers this: \"{r['text'][:300]}\". If yours adds "
                             f"something, propose ONE full improved wording with \"replaces\": {r['id']}; otherwise drop it.")
    if source not in ("human", "seed"):
        # an unconfirmed assumption is the team's own guess: it can't be passed off as team knowledge
        from . import decisions
        a = decisions.open_assumption_like(text)
        if a:
            raise ValueError(f"that is unconfirmed assumption #{a['id']}; a human must confirm it before it can "
                             f"become a lesson")
    if isinstance(tags, list):
        tags = ",".join(tags)
    kind = kind if kind in KINDS else "rule"
    report = (str(report).strip()[:80] or None) if report else None
    lid = db.x("""insert into lessons(text,agents,tags,status,source,agent_id,task_id,created,decided,decided_by,kind,report,replaces,
                                      page,section,action,old_text,core)
                  values(?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?)""",
               (text, _agents_csv(agents), str(tags or "")[:120], status, source, agent_id, task_id, db.now(),
                db.now() if status == "active" else None, by, kind, report, replaces,
                page, section, action if page else None, old_text if page else None, int(bool(core))))
    if status == "active":
        if page and not core:          # a human adding it directly: straight into the wiki
            wiki.apply(db.one("select * from lessons where id=?", (lid,)), by)
            db.x("update lessons set status='merged' where id=?", (lid,))
        _retire_replaced(lid, by)
    return lid


def _retire_replaced(lid, by):
    r = db.one("select replaces from lessons where id=?", (lid,))
    if r and r["replaces"]:
        db.x("update lessons set status='retired', decided=?, decided_by=?, note=? where id=? and status in ('proposed','active')",
             (db.now(), by, f"Replaced by #{lid}.", r["replaces"]))


def decide(lid, approve, by, text=None, agents=None, note="", core=None, target=None, need_place=False):
    """Approve or reject a proposal. Approved + aimed at a wiki page (and not core) -> merged into that section.
    target: optional (page, section, action, old_text) the human corrected. Raises ValueError if the merge can't apply.
    need_place: an approval must say where it goes (a wiki page, one report, or core), so the prompt doesn't grow.
    Only a 'proposed' lesson is decided: a second click (or a resubmitted form) changes nothing."""
    r = db.one("select * from lessons where id=?", (lid,))
    if not r:
        return None
    if r["status"] != "proposed":
        r["where"] = None
        return r
    if text is not None and text.strip():
        db.x("update lessons set text=? where id=?", (text.strip()[:MAX_LESSON * 2], lid))
    if agents is not None:
        db.x("update lessons set agents=? where id=?", (_agents_csv(agents), lid))
    if target is not None:
        pg, sec, act, old = target
        db.x("update lessons set page=?, section=?, action=?, old_text=? where id=?",
             ((pg or "").strip() or None, (sec or "").strip() or None, act or "add", wiki._nl(old).strip() or None, lid))
    if core is not None:
        db.x("update lessons set core=? where id=?", (int(bool(core)), lid))
    r = db.one("select * from lessons where id=?", (lid,))
    status = "active" if approve else "rejected"
    if approve and need_place and not (r["page"] or r["core"] or r["report"]):
        raise ValueError("say where it goes: a wiki page and section, a report, or Make core")
    # claim it first, so two approvals at once can't merge the same line twice
    if not db.x("update lessons set status='deciding' where id=? and status='proposed'", (lid,), rowcount=True):
        r["where"] = None
        return r
    if approve and r["page"] and not r["core"]:
        try:
            r["where"] = wiki.apply(r, by)
        except Exception:
            db.x("update lessons set status='proposed' where id=?", (lid,))
            raise
        status = "merged"
    db.x("update lessons set status=?, decided=?, decided_by=?, note=? where id=?", (status, db.now(), by, note, lid))
    if approve:
        _retire_replaced(lid, by)
    out = db.one("select * from lessons where id=?", (lid,))
    out["where"] = r.get("where")
    return out


def set_status(lid, status, by):
    db.x("update lessons set status=?, decided=?, decided_by=? where id=?", (status, db.now(), by, lid))


def for_agent(key):
    """Active lessons handed to this agent: core first, then the humans' own, then the newest (so a full block drops
    the oldest agent lessons, never the latest corrections)."""
    return db.q("""select * from lessons where status='active' and (agents='*' or ','||agents||',' like ?)
                   order by coalesce(core,0) desc, (source in ('human','seed')) desc, id desc""", (f"%,{key},%",))


def mentions(report, context):
    """Does a task text talk about this report? Numbers match as whole words ("2401", not "24010"); titles anywhere."""
    if not report or not context:
        return False
    c = context.lower()
    return any(re.search(rf"(?<![\w]){re.escape(k)}(?![\w])", c) for k in (x.strip().lower() for x in report.split(",")) if k)


def block(key, context=""):
    """The 'team knowledge' section appended to an agent's instructions for one run. Lessons for one report only come
    along when the task mentions that report."""
    rows = [r for r in for_agent(key) if not r.get("report") or mentions(r["report"], context)]
    a = db.one("select tools from agents where key=?", (key,))
    index = wiki.index_text(key, context, can_read=not a or "ReportIndex" in (a["tools"] or ""))
    if not rows:
        return index
    out, size, used = [], 0, []
    for r in rows:
        kind = r.get("kind") or "rule"
        line = (f"- [L{r['id']}]{'' if kind == 'rule' else ' (' + kind + ')'}"
                f"{' (report ' + r['report'] + ')' if r.get('report') else ''} {r['text']}")
        if size + len(line) > KNOWLEDGE_CHARS:
            out.append(f"- (+{len(rows) - len(used)} more lessons: use search_knowledge)")
            break
        out.append(line)
        size += len(line)
        used.append(r["id"])
    if used:
        db.x(f"update lessons set used=used+1 where id in ({','.join(map(str, used))})")
    return ("\n\n# TEAM KNOWLEDGE (approved by the humans; follow it, it overrides older habits)\n"
            + "\n".join(out) + "\n" + index)


def search(query, limit=10):
    words = [w for w in re.findall(r"\w+", (query or "").lower()) if len(w) > 2]
    rows = db.q("select id,text,agents,tags,kind from lessons where status='active'")
    scored = []
    for r in rows:
        hay = (r["text"] + " " + r["tags"]).lower()
        s = sum(hay.count(w) for w in words)
        if s:
            scored.append((s, r))
    scored.sort(key=lambda t: -t[0])
    return [r for _, r in scored[:limit]]


_BINARY = {".png": "Image", ".jpg": "Image", ".jpeg": "Image", ".gif": "Image", ".pdf": "PDF", ".xlsx": "Workbook"}


def _about(p):
    """A one-line description of a library file for the UI (never binary bytes or raw markup)."""
    kind = _BINARY.get(p.suffix.lower())
    if kind:
        return f"{kind}: {p.stem.split(' - ', 1)[-1]}" if " - " in p.stem else kind
    try:
        head = p.read_text(encoding="utf-8-sig", errors="replace")[:1200]
    except Exception:
        return ""
    m = re.search(r"(?:PURPOSE|Purpose):\s*(.+)", head)
    if m:
        return re.sub(r"\s*-->\s*$", "", m.group(1)).strip()[:200]
    for line in head.splitlines():
        line = re.sub(r"^\s*(<!--|--|#+|//|/\*)\s*|\s*(-->|\*/)\s*$", "", line).strip()
        if line and not line.startswith(("<?xml", "<")):
            return line[:200]
    return {".rdl": "Report definition (RDL)", ".sql": "SQL"}.get(p.suffix.lower(), "")


def library_files():
    out = []
    for p in sorted(LIBRARY.rglob("*")):
        if p.is_file():
            desc = _about(p)
            out.append({"path": str(p), "name": p.relative_to(LIBRARY).as_posix(), "bytes": p.stat().st_size,
                        "about": desc})
    return out


# ---------- scorecard ----------
def _week_start(ts):
    lt = time.localtime(ts)
    midnight = time.mktime(lt[:3] + (0, 0, 0, 0, 0, -1))
    return int(midnight - lt.tm_wday * 86400)


def task_rows(limit=60):
    return db.q("""select t.id, t.title, t.status, t.created, t.finished, t.model, t.rating, t.rating_note, t.rated_by,
                          a.name aname, a.emoji, a.key akey, a.model amodel,
                          coalesce(sum(u.input_tokens+u.cache_create+u.cache_read+u.output_tokens),0) tokens,
                          coalesce(sum(u.output_tokens),0) outp, coalesce(sum(u.duration_ms),0) ms, count(u.id) runs
                   from tasks t join agents a on a.id=t.to_agent left join usage u on u.task_id=t.id
                   group by t.id order by t.id desc limit ?""", (limit,))


def weekly(weeks=8):
    since = _week_start(time.time()) - (weeks - 1) * 7 * 86400
    tasks = db.q("""select t.id, t.created, t.status, t.rating,
                           coalesce(sum(u.input_tokens+u.cache_create+u.cache_read+u.output_tokens),0) tokens,
                           coalesce(sum(u.duration_ms),0) ms
                    from tasks t left join usage u on u.task_id=t.id where t.created>=? group by t.id""", (since,))
    chat = db.q("""select ts, input_tokens+cache_create+cache_read+output_tokens tokens from usage
                   where task_id is null and ts>=?""", (since,))
    appr = db.q("select created, status from approvals where created>=?", (since,))
    les = db.q("select decided, status from lessons where status='active' and source<>'seed' and decided>=?", (since,))
    out = []
    for i in range(weeks):
        ws = since + i * 7 * 86400
        we = ws + 7 * 86400
        t = [r for r in tasks if ws <= r["created"] < we]
        n = len(t)
        out.append({
            "week": time.strftime("%d %b", time.localtime(ws)), "tasks": n,
            "avg_tokens": int(sum(r["tokens"] for r in t) / n) if n else 0,
            "avg_secs": round(sum(r["ms"] for r in t) / n / 1000) if n else 0,
            "errors": sum(r["status"] == "error" for r in t),
            "good": sum(r["rating"] == 1 for r in t), "bad": sum(r["rating"] == -1 for r in t),
            "chat_tokens": sum(r["tokens"] for r in chat if ws <= r["ts"] < we),
            "approved": sum(a["status"] == "approved" for a in appr if ws <= a["created"] < we),
            "denied": sum(a["status"] == "denied" for a in appr if ws <= a["created"] < we),
            "lessons": sum(ws <= (r["decided"] or 0) < we for r in les),
        })
    return out


def per_agent(days=7):
    now = time.time()
    rows = []
    for a in db.q("select id, name, emoji, key, model from agents where enabled=1 order by can_delegate desc, id"):
        cur = db.one("""select count(distinct task_id) n, coalesce(sum(input_tokens+cache_create+cache_read+output_tokens),0) tok,
                        coalesce(sum(duration_ms),0) ms from usage where agent_id=? and task_id is not null and ts>=?""",
                     (a["id"], now - days * 86400))
        prev = db.one("""select count(distinct task_id) n, coalesce(sum(input_tokens+cache_create+cache_read+output_tokens),0) tok,
                         coalesce(sum(duration_ms),0) ms from usage where agent_id=? and task_id is not null and ts>=? and ts<?""",
                      (a["id"], now - 2 * days * 86400, now - days * 86400))
        rate = db.one("""select sum(rating=1) good, sum(rating=-1) bad from tasks where to_agent=? and created>=?""",
                      (a["id"], now - days * 86400))
        a.update(tasks=cur["n"], avg=int(cur["tok"] / cur["n"]) if cur["n"] else 0,
                 secs=round(cur["ms"] / cur["n"] / 1000) if cur["n"] else 0,
                 prev_avg=int(prev["tok"] / prev["n"]) if prev["n"] else 0,
                 good=rate["good"] or 0, bad=rate["bad"] or 0, lessons=len(for_agent(a["key"])))
        rows.append(a)
    return rows


def repeated_titles(days=30):
    """Tasks that look like the same question asked again (rediscovery = a missing lesson)."""
    rows = db.q("select id, title from tasks where created>=? order by id", (time.time() - days * 86400,))
    groups, seen = [], set()
    for i, r in enumerate(rows):
        if r["id"] in seen:
            continue
        g = [r]
        for s in rows[i + 1:]:
            if s["id"] not in seen and difflib.SequenceMatcher(None, _norm(r["title"]), _norm(s["title"])).ratio() > 0.6:
                g.append(s)
                seen.add(s["id"])
        if len(g) > 1:
            groups.append(g)
    return groups


# ---------- weekly retro ----------
def retro_digest(days=7):
    since = time.time() - days * 86400
    parts = []
    bad = db.q("""select t.id, t.title, t.rating_note, a.key from tasks t join agents a on a.id=t.to_agent
                  where t.rating=-1 and t.created>=?""", (since,))
    if bad:
        parts.append("Tasks the humans rated 👎:\n" + "\n".join(
            f"- #{r['id']} ({r['key']}) {r['title']}: {r['rating_note'] or '(no note)'}" for r in bad))
    good = db.q("""select t.id, t.title, t.rating_note, a.key from tasks t join agents a on a.id=t.to_agent
                   where t.rating=1 and t.rating_note<>'' and t.created>=?""", (since,))
    if good:
        parts.append("Tasks rated 👍 with a note:\n" + "\n".join(
            f"- #{r['id']} ({r['key']}) {r['title']}: {r['rating_note']}" for r in good))
    den = db.q("select id, title, note from approvals where status='denied' and decided>=?", (since,))
    if den:
        parts.append("Approvals the humans DENIED:\n" + "\n".join(
            f"- #{r['id']} {r['title']}: {r['note'] or '(no note)'}" for r in den))
    wrong = db.q("""select id, topic, text, answer from decisions where kind='assumption' and status='rejected'
                    and decided>=?""", (since,))
    if wrong:
        parts.append("Assumptions the humans REJECTED (the team guessed wrong; a lesson may prevent it next time):\n"
                     + "\n".join(f"- A{r['id']} [{r['topic'] or 'general'}] {r['text']}: {r['answer'] or '(no note)'}"
                                 for r in wrong))
    err = db.q("""select t.id, t.title, substr(t.result,1,300) r, a.key from tasks t join agents a on a.id=t.to_agent
                  where t.status='error' and t.created>=?""", (since,))
    if err:
        parts.append("Tasks that FAILED:\n" + "\n".join(f"- #{r['id']} ({r['key']}) {r['title']}: {r['r']}" for r in err))
    heavy = [r for r in task_rows(200) if (r["created"] or 0) >= since]
    heavy.sort(key=lambda r: -r["tokens"])
    if heavy:
        parts.append("Most expensive tasks (tokens incl. re-read context):\n" + "\n".join(
            f"- #{r['id']} ({r['akey']}, {r['model'] or r['amodel']}) {r['title']}: {r['tokens']:,} tokens, "
            f"{r['ms'] // 1000}s" for r in heavy[:6]))
    rep = repeated_titles(30)
    if rep:
        parts.append("Same question asked more than once (a lesson was missing):\n" + "\n".join(
            "- " + " | ".join(f"#{t['id']} {t['title']}" for t in g) for g in rep[:6]))
    prop = db.q("select id, text from lessons where status='proposed'")
    if prop:
        parts.append("Lessons still waiting for the human: " + ", ".join(f"#{r['id']}" for r in prop))
    up = wiki.upkeep_text()
    if up:
        parts.append(up)
    return "\n\n".join(parts)
