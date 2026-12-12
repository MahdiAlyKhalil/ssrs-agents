"""Conversations with the manager: each person has their own, with its own messages AND its own agent memory.

kind 'chat'     a person's private conversation. Others see it only when its owner shares it (read-only); admins can
                open any of them (read-only).
kind 'team'     one per installation, "Team updates": weekly retro, and results whose own conversation is gone.
                Everyone reads it, admins write in it.
kind 'archive'  the old shared chat from before conversations existed. Read-only.

Deleting hides a conversation at once and erases it after CHAT_TRASH_DAYS. The work it produced (tasks, approvals,
publications, decisions) is the team's and stays; an empty row is kept so it still shows who asked.
"""
import json
import os
import re

from . import db, uploads

TRASH_DAYS = int(os.environ.get("CHAT_TRASH_DAYS", "30"))      # deleted chats are erased after this many days
WORK = ("tasks", "approvals", "decisions", "publications", "agent_notes")


def get(cid):
    return db.one("""select c.*, coalesce(nullif(u.display,''), u.username) owner from conversations c
                     left join users u on u.id=c.user_id where c.id=? and c.purged=0""", (cid,))


def is_admin(user):
    return bool(user) and user["role"] == "admin"


def visible(user, c):
    if not user or not c:
        return False
    if c["kind"] != "chat" or c["user_id"] == user["id"] or is_admin(user):
        return True
    return bool(c["shared"]) and not c["deleted"]


def owns(user, c):
    return bool(user and c) and c["kind"] == "chat" and c["user_id"] == user["id"]


def writable(user, c):
    if not user or not c or c["deleted"] or user["role"] == "viewer":
        return False
    return is_admin(user) if c["kind"] == "team" else owns(user, c)


def visible_sql(user, col):
    """(sql condition, args): `col` (a conv_id) belongs to a conversation this user may open."""
    if is_admin(user):
        return "1=1", ()
    return (f"""exists(select 1 from conversations vc where vc.id={col} and (vc.kind<>'chat' or vc.user_id=?
                or (vc.shared=1 and vc.deleted is null)))""", (user["id"] if user else -1,))


def title_from(text):
    line = next((ln.strip() for ln in (text or "").splitlines() if ln.strip()), "")
    line = re.sub(r"\s+", " ", line)
    if len(line) > 60:
        line = line[:60].rsplit(" ", 1)[0].rstrip(" ,.;:") + "…"
    return line or "Attached file"


def create(user, agent_id, text):
    return db.x("insert into conversations(user_id,agent_id,kind,title,created,updated) values(?,?,'chat',?,?,?)",
                (user["id"], agent_id, title_from(text), db.now(), db.now()))


def rename(cid, title):
    title = re.sub(r"\s+", " ", title or "").strip()[:80]
    if title:
        db.x("update conversations set title=? where id=?", (title, cid))


def share(cid, on):
    db.x("update conversations set shared=? where id=?", (1 if on else 0, cid))


def delete(cid):
    db.x("update conversations set deleted=? where id=? and kind='chat' and deleted is null", (db.now(), cid))


def restore(cid):
    db.x("update conversations set deleted=null where id=? and purged=0", (cid,))


def seen(cid):
    db.x("update conversations set seen_msg=last_msg where id=? and seen_msg<last_msg", (cid,))


def _like(q):
    for ch in "\\%_":
        q = q.replace(ch, "\\" + ch)
    return f"%{q}%"


def listing(user, q="", everyone=False):
    """The conversation list, in sections. `q` searches titles and message text."""
    base = """select c.id, c.title, c.kind, c.shared, c.deleted, c.updated, c.user_id, c.last_msg>c.seen_msg unread,
                     coalesce(nullif(u.display,''), u.username) owner,
                     exists(select 1 from tasks t where t.conv_id=c.id and t.status in ('queued','running')) busy
              from conversations c left join users u on u.id=c.user_id where c.purged=0 and """
    cond, args = "", ()
    q = (q or "").strip()
    if q:
        cond = """ and (c.title like ? escape '\\' or exists(select 1 from messages m where m.conv_id=c.id
                   and m.agent_id=c.agent_id and m.role in ('user','assistant') and m.content like ? escape '\\'))"""
        args = (_like(q), _like(q))
    order = " order by c.updated desc, c.id desc limit 200"
    me = user["id"]
    out = {
        "mine": db.q(base + "c.kind='chat' and c.user_id=? and c.deleted is null" + cond + order, (me, *args)),
        "shared": db.q(base + "c.kind='chat' and c.user_id<>? and c.shared=1 and c.deleted is null" + cond + order,
                       (me, *args)),
        "team": db.q(base + "c.kind<>'chat'" + cond + " order by c.kind desc", args),
        "trash": db.q(base + "c.kind='chat' and c.user_id=? and c.deleted is not null" + cond + order, (me, *args)),
        "others": [],
    }
    if everyone and is_admin(user):
        out["others"] = db.q(base + "c.kind='chat' and c.user_id<>? and c.shared=0 and c.deleted is null" + cond + order,
                             (me, *args))
    return out


def latest(user):
    r = db.one("""select id from conversations where kind='chat' and user_id=? and deleted is null
                  order by updated desc, id desc limit 1""", (user["id"],))
    return r["id"] if r else None


def requester(cid):
    """The user a conversation's work is done for (None for team updates)."""
    return db.one("select u.* from conversations c join users u on u.id=c.user_id where c.id=?", (cid,)) if cid else None


def active_tasks(cid):
    return db.q("""select t.id, t.title, t.status, a.name aname, a.emoji from tasks t join agents a on a.id=t.to_agent
                   where t.conv_id=? and t.status in ('queued','running') order by t.id""", (cid,))


def may_see_upload(user, name):
    """A screenshot is as private as the message it is attached to."""
    for m in db.q("select distinct conv_id from messages where attachments like ?", (_like(name),)):
        if is_admin(user) or (m["conv_id"] and visible(user, get(m["conv_id"]))):
            return True
    return False


def has_excel(cid):
    """A workbook was attached somewhere in this conversation."""
    return bool(cid and db.one("select 1 from messages where conv_id=? and attachments like '%.xlsx\"%' limit 1", (cid,)))


def purge(now=None):
    """Erase conversations deleted more than TRASH_DAYS ago: messages, agent step logs and screenshots."""
    cut, n = (now or db.now()) - TRASH_DAYS * 86400, 0
    for c in db.q("select id, agent_id from conversations where deleted is not null and deleted<? and purged=0", (cut,)):
        for m in db.q("select attachments from messages where conv_id=? and attachments is not null", (c["id"],)):
            for name in json.loads(m["attachments"]):
                uploads.remove(name)
        db.x("delete from messages where conv_id=?", (c["id"],))
        db.x("delete from agent_notes where conv_id=?", (c["id"],))
        db.x("delete from meta where k=?", (f"held_{c['agent_id']}_{c['id']}",))
        db.x("update conversations set purged=1, title='', session_id=null, handover=null where id=?", (c["id"],))
        n += 1
    return n


def init(manager_id):
    """Once: turn the old shared chat into a read-only archive and hand its memory and open work to Team updates."""
    if not manager_id or db.one("select 1 from conversations where kind='team' and agent_id=?", (manager_id,)):
        return
    a, t = db.one("select * from agents where id=?", (manager_id,)), db.now()
    c = db.conn()
    try:      # one transaction: a crash half-way must not leave a half-migrated chat
        new = "insert into conversations(agent_id,kind,title,shared,session_id,handover,ctx_tokens,created,updated) values(?,?,?,1,?,?,?,?,?)"
        team = c.execute(new, (manager_id, "team", "Team updates", a["session_id"], a["handover"], a["ctx_tokens"] or 0,
                               t, t)).lastrowid
        if c.execute("select 1 from messages where agent_id=? and conv_id is null limit 1", (manager_id,)).fetchone():
            old = c.execute(new, (manager_id, "archive", "Old team chat", None, None, 0, t, t)).lastrowid
            c.execute("update messages set conv_id=? where agent_id=? and conv_id is null", (old, manager_id))
        for table in WORK:
            c.execute(f"update {table} set conv_id=? where conv_id is null"
                      + (f" and agent_id={int(manager_id)}" if table == "agent_notes" else ""), (team,))
        c.execute("update meta set k=? where k=?", (f"held_{manager_id}_{team}", f"held_{manager_id}"))
        c.execute("update agents set session_id=null, handover=null, ctx_tokens=0 where id=?", (manager_id,))
        c.commit()
    finally:
        c.close()
