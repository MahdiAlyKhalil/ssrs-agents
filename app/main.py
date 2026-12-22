import asyncio
import difflib
import html
import json
import re
import time
from pathlib import Path
from urllib.parse import quote

from markupsafe import escape
from fastapi import FastAPI, File, Form, Request, UploadFile
from fastapi.responses import FileResponse, HTMLResponse, JSONResponse, RedirectResponse, PlainTextResponse
from fastapi.staticfiles import StaticFiles
from fastapi.templating import Jinja2Templates
from starlette.middleware.sessions import SessionMiddleware

from . import auth, chats, db, decisions, index, knowledge, markdown, numbering, office, orchestrator, people, publish, rdl, reports, runner, seed, site, ssrs, uploads, usage, wiki
from .config import (SSRS_ROOT, HOST, PORT, MAX_PARALLEL, WATCH_EVERY, REPORT_SERVERS, PUBLISH_SERVER, RETRO_DAYS,
                     CONDENSE_AT, LIBRARY, LIBRARY_SRC, LIBRARY_LOCAL, SQL_SERVERS, SITE, EFFORTS)

HERE = Path(__file__).parent
app = FastAPI(title="SSRS Analytics Team", docs_url=None, redoc_url=None, openapi_url=None)
app.middleware("http")(auth.middleware)                      # inner
app.add_middleware(SessionMiddleware, secret_key=auth.secret_key(), session_cookie="ssrs_team",
                   max_age=12 * 3600, same_site="strict")    # outer (runs first)
app.mount("/static", StaticFiles(directory=HERE / "static"), name="static")
tpl = Jinja2Templates(directory=HERE / "templates")
tpl.env.globals["sql_servers"] = SQL_SERVERS
tpl.env.globals["people"] = people
tpl.env.globals["office"] = office
tpl.env.globals["asset_v"] = max(int(p.stat().st_mtime) for p in (HERE / "static").iterdir())   # browsers refetch after an update
tpl.env.globals["sql_login"] = SITE.get("sql_login", "")
MODELS = ["sonnet", "opus", "haiku"]
ALL_TOOLS = ["Read", "Glob", "Grep", "Write", "Edit", "ReportIndex", "SqlReadOnly"]
NIGHTLY_HOUR = 2   # in-app incremental index refresh (no OS scheduled task)


def _ago(ts):
    if not ts:
        return ""
    d = int(time.time()) - int(ts)
    for n, s in ((86400, "d"), (3600, "h"), (60, "m")):
        if d >= n:
            return f"{d // n}{s} ago"
    return "just now"


tpl.env.filters["ago"] = _ago
tpl.env.filters["clock"] = lambda ts: time.strftime("%d %b %H:%M", time.localtime(ts)) if ts else ""
def _day(ts):
    """Heading a chat is listed under."""
    t0, ts = time.mktime(time.localtime()[:3] + (0, 0, 0, 0, 0, -1)), ts or 0
    return ("Today" if ts >= t0 else "Yesterday" if ts >= t0 - 86400 else
            "Last 7 days" if ts >= t0 - 7 * 86400 else "Earlier")


tpl.env.filters["day"] = _day
tpl.env.filters["k"] = lambda n: f"{(n or 0) / 1000:.1f}k" if (n or 0) >= 1000 else str(n or 0)
tpl.env.filters["fromjson"] = lambda s: json.loads(s or "[]")
tpl.env.filters["xlsxname"] = lambda n: uploads.info(n).get("name") or "Excel file (no longer kept)"
tpl.env.filters["q"] = lambda s: quote(s or "", safe="")
tpl.env.filters["md"] = markdown.render          # agent text: **bold**, lists, tables... (escaped first, safe)


def fmt_ms(ms):
    ms = int(ms or 0)
    if ms < 1000:
        return f"{ms} ms"
    if ms < 60000:
        return f"{ms / 1000:.1f} s"
    return f"{ms // 60000} min {ms % 60000 // 1000:02d} s"


tpl.env.globals["fmt_ms"] = fmt_ms


async def _index_then_usage():
    index.start_background()
    while index.status["running"]:
        await asyncio.sleep(10)
    usage.start_background()      # needs fresh share hashes to match deployed reports


async def _nightly():
    last_day = None
    while True:
        await asyncio.sleep(300)
        lt = time.localtime()
        if lt.tm_hour == NIGHTLY_HOUR and last_day != lt.tm_yday:
            last_day = lt.tm_yday
            uploads.cleanup()
            chats.purge()
            await _index_then_usage()


async def _watch_loop():
    """Follow test links in the report server's execution log and tell the manager about new runs."""
    while True:
        await asyncio.sleep(WATCH_EVERY)
        try:
            await asyncio.to_thread(publish.watch)
        except Exception as e:
            print("publish.watch failed:", e)
        try:
            decisions.tidy()
        except Exception as e:
            print("tidying assumptions failed:", e)


async def _retro_loop():
    """Weekly: the manager reviews the week's feedback/costs and proposes lessons (humans approve)."""
    while RETRO_DAYS > 0:
        await asyncio.sleep(3600)
        try:
            last = db.one("select v from meta where k='last_retro'")
            last = int(last["v"]) if last else 0
            if not last:   # first install: start the clock now instead of running immediately
                db.x("insert or replace into meta values('last_retro', ?)", (str(db.now()),))
                continue
            busy = db.one("select count(*) n from tasks where created>?", (last,))["n"]
            if time.time() - last >= RETRO_DAYS * 86400 and busy and time.localtime().tm_hour >= 7:
                await orchestrator.run_retro("weekly schedule")
        except Exception as e:
            print("retro failed:", e)


@app.on_event("startup")
async def _startup():
    db.init()
    site.render_library([LIBRARY_SRC, LIBRARY_LOCAL], LIBRARY)    # library/ with site tokens filled -> data/library
    seed.seed()
    chats.init(orchestrator._manager_id())
    orchestrator.recover()           # tasks cut off by the last shutdown
    uploads.cleanup()                # screenshots older than UPLOAD_DAYS
    chats.purge()                    # chats deleted more than CHAT_TRASH_DAYS ago
    index.init()
    usage.init()
    if index.needs_rebuild():        # first run, interrupted build, or parser upgraded
        orchestrator.spawn(_index_then_usage())
    elif (usage.last_sync() or 0) < time.time() - 20 * 3600:   # usage data stale (e.g. server was off overnight)
        usage.start_background()
    orchestrator.spawn(_nightly())
    orchestrator.spawn(_watch_loop())
    orchestrator.spawn(_retro_loop())


def ctx(request, **kw):
    u = request.state.user
    kw["agents"] = db.q("select * from agents where enabled=1 order by can_delegate desc, id")
    for a in kw["agents"]:
        a["st"] = dict(runner.state(a["id"]))
        if not chats.is_admin(u):
            a["st"]["activity"] = ""      # it can quote someone else's private request
    kw["pending"] = (db.one("select count(*) n from approvals where status='pending'")["n"]
                     + db.one("select count(*) n from decisions where kind='question' and status='open'")["n"])
    kw["proposed_lessons"] = db.one("select count(*) n from lessons where status='proposed'")["n"]
    kw["path"] = request.url.path
    kw["user"] = u
    kw["can"] = lambda role: auth.can(u, role)
    kw["ix"] = index.status
    kw["modes"] = decisions.MODES
    kw["my_mode"] = decisions.user_mode(u) if u else decisions.default_mode()
    return kw


def render(request, name, **kw):
    return tpl.TemplateResponse(request, name, ctx(request, **kw))


def uname(request):
    return request.state.user["username"] if request.state.user else None


def today_usage(where="", args=()):
    start = int(time.mktime(time.localtime()[:3] + (0, 0, 0, 0, 0, -1)))
    return db.one(f"""select coalesce(sum(input_tokens+cache_create),0) inp, coalesce(sum(output_tokens),0) outp,
                      coalesce(sum(cache_read),0) cr, count(*) runs from usage where ts>=? {where}""",
                  (start,) + tuple(args))


# ---------- auth ----------
@app.get("/login", response_class=HTMLResponse)
def login_form(request: Request, next: str = "/", error: str = ""):
    return tpl.TemplateResponse(request, "login.html", {"next": next, "error": error, "setup": False})


@app.post("/login")
def login_post(request: Request, username: str = Form(...), password: str = Form(...), next: str = Form("/")):
    u, err = auth.login(username, password)
    if not u:
        return RedirectResponse(f"/login?error={quote(err)}&next={quote(next)}", status_code=303)
    auth.start_session(request, u)
    return RedirectResponse(next if next.startswith("/") and not next.startswith("//") else "/", status_code=303)


@app.get("/logout")
def logout(request: Request):
    request.session.clear()
    return RedirectResponse("/login")


@app.get("/setup", response_class=HTMLResponse)
def setup_form(request: Request, error: str = ""):
    return tpl.TemplateResponse(request, "login.html", {"next": "/", "error": error, "setup": True})


@app.post("/setup")
def setup_post(request: Request, username: str = Form(...), password: str = Form(...), display: str = Form("")):
    if auth.user_count() > 0:
        return RedirectResponse("/login", status_code=303)
    try:
        uid = auth.create_user(username, password, "admin", display)
    except ValueError as e:
        return RedirectResponse(f"/setup?error={quote(str(e))}", status_code=303)
    auth.start_session(request, db.one("select * from users where id=?", (uid,)))
    return RedirectResponse("/", status_code=303)


@app.get("/account", response_class=HTMLResponse)
def account(request: Request, msg: str = ""):
    return render(request, "account.html", msg=msg)


@app.post("/account/autonomy")
def account_autonomy(request: Request, mode: str = Form(...), back: str = Form("/account")):
    try:
        decisions.set_user_mode(request.state.user["id"], mode)
    except decisions.DecisionError:
        pass
    back = back if back.startswith("/") and not back.startswith("//") else "/account"
    return RedirectResponse(back, status_code=303)


@app.post("/account/password")
def account_pw(request: Request, current: str = Form(...), new: str = Form(...)):
    u = request.state.user
    if not auth.check_pw(current, u["pw_hash"]):
        return RedirectResponse("/account?msg=" + quote("Current password is wrong"), status_code=303)
    if len(new) < 10:
        return RedirectResponse("/account?msg=" + quote("New password must be at least 10 characters"), status_code=303)
    db.x("update users set pw_hash=? where id=?", (auth.hash_pw(new), u["id"]))
    auth.start_session(request, db.one("select * from users where id=?", (u["id"],)))
    return RedirectResponse("/account?msg=" + quote("Password changed"), status_code=303)


@app.get("/users", response_class=HTMLResponse)
def users(request: Request, msg: str = ""):
    return render(request, "users.html", rows=db.q("select * from users order by username"), roles=auth.ROLES, msg=msg)


@app.post("/users/new")
def users_new(username: str = Form(...), password: str = Form(...), role: str = Form("member"), display: str = Form("")):
    try:
        auth.create_user(username, password, role, display)
        msg = f"User {username} created"
    except ValueError as e:
        msg = str(e)
    return RedirectResponse("/users?msg=" + quote(msg), status_code=303)


@app.post("/users/{uid}/update")
def users_update(request: Request, uid: int, role: str = Form(...), active: str = Form(""), password: str = Form("")):
    me = request.state.user
    if uid == me["id"] and (role != "admin" or not active):
        return RedirectResponse("/users?msg=" + quote("You can't demote or disable yourself"), status_code=303)
    if role not in auth.ROLES:
        return RedirectResponse("/users", status_code=303)
    db.x("update users set role=?, active=? where id=?", (role, int(bool(active)), uid))
    if password:
        if len(password) < 10:
            return RedirectResponse("/users?msg=" + quote("Password must be at least 10 characters"), status_code=303)
        db.x("update users set pw_hash=? where id=?", (auth.hash_pw(password), uid))
    return RedirectResponse("/users?msg=" + quote("Saved"), status_code=303)


# ---------- dashboard ----------
@app.get("/")
def home(request: Request):
    return RedirectResponse("/chat" if auth.can(request.state.user, "member") else "/dashboard", status_code=303)


@app.get("/dashboard", response_class=HTMLResponse)
def dashboard(request: Request):
    cond, args = chats.visible_sql(request.state.user, "t.conv_id")
    tasks = db.q(f"""select t.*, a.name aname, a.emoji from tasks t join agents a on a.id=t.to_agent
                     where {cond} order by t.id desc limit 8""", args)
    approvals = db.q("select ap.*, a.name aname from approvals ap join agents a on a.id=ap.agent_id "
                     "where status='pending' order by ap.id desc")
    return render(request, "dashboard.html", tasks=tasks, approvals=approvals, usage=today_usage(),
                  ssrs=SSRS_ROOT, slots=MAX_PARALLEL, istats=index.stats())


@app.get("/office/state")
def office_state(request: Request):
    return JSONResponse(office.snapshot(request.state.user), headers={"Cache-Control": "no-store"})


@app.get("/frag/roster", response_class=HTMLResponse)
def frag_roster(request: Request):
    return render(request, "_roster.html")


# ---------- conversations with the manager ----------
NOT_FOUND = "This chat doesn't exist, or it isn't shared with you."


def _open(request, cid):
    """The conversation if this user may open it, else None (the same answer as for one that doesn't exist)."""
    c = chats.get(cid)
    return c if chats.visible(request.state.user, c) else None


@app.get("/chat")
def chat_home(request: Request):
    cid = chats.latest(request.state.user)
    return RedirectResponse(f"/chat/{cid}" if cid else "/chat/new", status_code=303)


def _chat_page(request, c, everyone=False):
    u, mid = request.state.user, orchestrator._manager_id()
    if not mid:
        return RedirectResponse("/dashboard", status_code=303)
    return render(request, "chat.html", conv=c, agent=_agent(mid), owns=chats.owns(u, c),
                  writable=chats.writable(u, c) if c else auth.can(u, "member"), trash_days=chats.TRASH_DAYS,
                  lists=chats.listing(u, everyone=everyone), everyone=everyone, q="", condense_at=CONDENSE_AT)


@app.get("/chat/new", response_class=HTMLResponse)
def chat_new(request: Request):
    return _chat_page(request, None)


@app.get("/chat/list", response_class=HTMLResponse)
def chat_list(request: Request, q: str = "", everyone: int = 0, current: int = 0):
    return render(request, "_chatlist.html", lists=chats.listing(request.state.user, q, bool(everyone)), q=q.strip(),
                  everyone=bool(everyone), conv={"id": current} if current else None, trash_days=chats.TRASH_DAYS)


@app.get("/chat/{cid}", response_class=HTMLResponse)
def chat_page(request: Request, cid: int, everyone: int = 0):
    c = _open(request, cid)
    if not c:
        return PlainTextResponse(NOT_FOUND, status_code=404)
    return _chat_page(request, c, bool(everyone))


@app.get("/chat/{cid}/messages", response_class=HTMLResponse)
def chat_messages(request: Request, cid: int):
    c = _open(request, cid)
    if not c:
        return PlainTextResponse(NOT_FOUND, status_code=404)
    u = request.state.user
    if chats.owns(u, c):
        chats.seen(cid)
    rows = db.q("""select * from (select * from messages where conv_id=? and agent_id=? order by id desc limit 300)
                   order by id""", (cid, c["agent_id"]))
    return tpl.TemplateResponse(request, "_messages.html", {
        "msgs": _cards(_plain(rows)), "st": runner.IDLE, "plain": True, "base": f"/chat/{cid}", "live": _live(c),
        "held": chats.writable(u, c) and orchestrator.held(c["agent_id"], cid)})


_CARD = re.compile(r"^(?:🔔 Approval #(\d+) raised|🚀 Publication #(\d+) )")


def _cards(msgs):
    """Approval requests and test links become cards with their CURRENT status, instead of platform text."""
    hits = [(m, _CARD.match(m["content"])) for m in msgs if m["role"] == "system"]
    newest = {h[2]: m["id"] for m, h in hits if h and h[2]}
    for m, h in hits:
        if not h:
            continue
        if h[1]:
            a = db.one("select id, title, status, decided_by from approvals where id=?", (h[1],))
            if a:
                m["card"] = {**a, "type": "approval"}
        elif newest[h[2]] != m["id"]:
            m["content"] = "🚀 An earlier test version was published."
        else:
            p = publish.get(int(h[2]))
            if p:
                try:
                    href = publish.link(p) if p["status"] in ("testing", "live") else None
                except Exception:      # a server that is no longer configured
                    href = None
                m["card"] = {"type": "link", "id": p["id"], "title": p["name"] or p["title"], "status": p["status"],
                             "href": href}
    return msgs


def _live(c):
    """What the manager and the team are doing in this conversation right now: the panel beside the chat."""
    cid, mid = c["id"], c["agent_id"]
    last = lambda roles: db.one(f"""select role, content, ts from messages where conv_id=? and agent_id=? and role in ({roles})
                                    order by id desc limit 1""", (cid, mid))
    asked = last("'user'")
    team = db.q("""select t.id, t.title, t.status, a.key, a.name, a.emoji from tasks t join agents a on a.id=t.to_agent
                   where t.conv_id=? and (t.status in ('queued','running') or t.created>=?) order by t.id""",
                (cid, asked["ts"] if asked else db.now()))      # this request's work, finished or not
    busy = [t for t in team if t["status"] in ("queued", "running")]
    st = runner.conv_state(mid, cid)["status"]
    wait = db.one("select id from approvals where conv_id=? and status='pending' order by id desc limit 1", (cid,))
    ask = db.one("""select id from decisions where conv_id=? and kind='question' and status='open'
                    order by id desc limit 1""", (cid,))
    end = last("'user','assistant','system'") or {"role": "", "content": "", "ts": 0}
    mood, say, href = "idle", "Ready when you are.", None
    if c["deleted"] or c["kind"] == "archive":
        say = ""
    elif st != "idle":
        mood, say = "think", "Let me think…" if st == "working" else "One moment, I'm next in line."
    elif busy:
        names = list(dict.fromkeys(t["name"] for t in busy))
        mood = "team"
        say = (f"{names[0]} is on it." if len(names) == 1 else f"{names[0]} and {names[1]} are on it."
               if len(names) == 2 else f"{names[0]} and {len(names) - 1} others are on it.")
    elif orchestrator.held(mid, cid):
        mood, say = "ask", "I paused. Shall I continue?"
    elif wait:
        mood, say, href = "ask", "I need your approval.", f"/approvals#ap{wait['id']}"
    elif ask:
        mood, say, href = "ask", "I have a question for you.", f"/approvals#q{ask['id']}"
    elif end["role"] == "system" and end["content"].startswith("⚠"):
        mood, say = "worried", "Something went wrong. See the chat."
    elif end["role"] == "assistant" and db.now() - end["ts"] < 90:
        mood, say = "done", "Here you go!"
    return {"mood": mood, "say": say, "href": href, "team": team, "running": st != "idle" or bool(busy)}


@app.post("/chat/send", response_class=HTMLResponse)
async def chat_start(request: Request, text: str = Form(""), files: list[UploadFile] = File(default=[])):
    """First message of a new conversation: nothing is stored until there is something to say."""
    text = text.strip()
    mid = orchestrator._manager_id()
    saved, refused = await _take_files(files)
    if not mid or not (text or saved):
        return HTMLResponse(f'<div class="empty">{escape("; ".join(refused) or "Write a message first.")}</div>')
    cid = chats.create(request.state.user, mid, text)
    _post(request, mid, cid, text, saved, refused)
    return HTMLResponse("", headers={"HX-Redirect": f"/chat/{cid}"})


@app.post("/chat/{cid}/send", response_class=HTMLResponse)
async def chat_send(request: Request, cid: int, text: str = Form(""), files: list[UploadFile] = File(default=[])):
    c = _open(request, cid)
    if not chats.writable(request.state.user, c):
        return PlainTextResponse(NOT_FOUND if not c else "You can read this chat but not write in it.",
                                 status_code=403 if c else 404)
    saved, refused = await _take_files(files)
    _post(request, c["agent_id"], cid, text.strip(), saved, refused)
    return chat_messages(request, cid)


@app.post("/chat/{cid}/continue", response_class=HTMLResponse)
async def chat_continue(request: Request, cid: int):
    c = _open(request, cid)
    if not chats.writable(request.state.user, c):
        return PlainTextResponse(NOT_FOUND, status_code=404)
    if orchestrator.held(c["agent_id"], cid):
        orchestrator.spawn(orchestrator.continue_held(c["agent_id"], uname(request), cid))
        await asyncio.sleep(0.3)
    return chat_messages(request, cid)


@app.post("/chat/{cid}/{action}")
async def chat_action(request: Request, cid: int, action: str, title: str = Form("")):
    u, c = request.state.user, _open(request, cid)
    back = RedirectResponse(f"/chat/{cid}", status_code=303)
    if not c:
        return PlainTextResponse(NOT_FOUND, status_code=404)
    if action in ("stop", "condense"):
        if not chats.writable(u, c):
            return PlainTextResponse("Only the chat's owner can do that.", status_code=403)
        if action == "stop":
            runner.stop_conv(cid)
            orchestrator.drop_held(c["agent_id"], cid)
            db.add_message(c["agent_id"], "system", f"⏹ Stopped by {uname(request)}.", conv=cid)
            return PlainTextResponse("ok")
        orchestrator.spawn(runner.condense(c["agent_id"], cid))
        db.add_message(c["agent_id"], "system", f"🗜 Condensing requested by {uname(request)}…", conv=cid)
        return back
    if action not in ("rename", "share", "unshare", "delete", "restore"):
        return PlainTextResponse("Unknown action", status_code=404)
    if not chats.owns(u, c):
        return PlainTextResponse("Only the chat's owner can do that.", status_code=403)
    if action == "rename":
        chats.rename(cid, title)
    elif action in ("share", "unshare"):
        chats.share(cid, action == "share")
    elif action == "restore":
        chats.restore(cid)
    else:
        runner.stop_conv(cid)
        orchestrator.drop_held(c["agent_id"], cid)
        chats.delete(cid)
        return RedirectResponse("/chat", status_code=303)
    return back


# ---------- the other agents (admins: their logs, and direct questions) ----------
def _agent(aid):
    return db.one("select * from agents where id=?", (aid,))


@app.get("/agents/{aid}", response_class=HTMLResponse)
def chat(request: Request, aid: int):
    a = _agent(aid)
    if not a:
        return RedirectResponse("/")
    if aid == orchestrator._manager_id() or not chats.is_admin(request.state.user):
        return RedirectResponse("/chat", status_code=303)
    return render(request, "agent.html", agent=a, st=runner.state(aid), usage=today_usage("and agent_id=?", (aid,)),
                  condense_at=CONDENSE_AT, lessons=len(knowledge.for_agent(a["key"])))


# Manager chat = plain English only: hide delegate/approval/... blocks, tool lines and team plumbing.
# (Everything stays in the DB; full detail is on the Tasks page.)
_PLUMBING = ("➡ Task", "✅ Batch finished", "📄 Copy #", "Control block ignored", "Delegation skipped",
             "Delegation to ", "🔁 Weekly retro", "Only delegating", "Only the manager", "Approval not raised",
             "Approval ignored", "prompt_change", "Lesson not added", "Promotion request passed", "🔧 Publication",
             "📝 ", "Assumption not recorded", "Question not ", "Question passed", "❓ Question", "✔ Question",
             "✔ Assumption", "Decision not recorded", "Only the manager records", "↪ ")


def _plain(rows):
    out = []
    for m in rows:
        if m["role"] == "tool":
            continue
        c = m["content"] or ""
        if m["role"] == "assistant":
            c = re.sub(r"\n{3,}", "\n\n", orchestrator.BLOCK.sub("", c)).strip()
            if not c:
                continue
        elif m["role"] == "system":
            if c.startswith(_PLUMBING):
                continue
            if c.startswith("🗜"):
                c = c.split("\n", 1)[0]
        out.append({**m, "content": c})
    return out


@app.get("/agents/{aid}/messages", response_class=HTMLResponse)
def messages(request: Request, aid: int):
    rows = db.q("select * from (select * from messages where agent_id=? order by id desc limit 200) order by id", (aid,))
    a = db.one("select can_delegate from agents where id=?", (aid,))
    plain = bool(a and a["can_delegate"])
    if plain:
        rows = _plain(rows)
    return tpl.TemplateResponse(request, "_messages.html", {"msgs": rows, "st": runner.state(aid), "plain": plain,
                                                            "base": f"/agents/{aid}", "held": plain and auth.can(request.state.user, "member") and orchestrator.held(aid)})


@app.post("/agents/{aid}/continue", response_class=HTMLResponse)
async def continue_held(request: Request, aid: int):
    if orchestrator.held(aid):
        orchestrator.spawn(orchestrator.continue_held(aid, uname(request)))
        await asyncio.sleep(0.3)
    return messages(request, aid)


async def _take_files(files):
    saved, refused = [], []
    for f in files:
        if f is None or not f.filename:      # the empty file field the browser sends with no file chosen
            continue
        if len(saved) >= uploads.MAX_FILES:
            refused.append(f"{f.filename[:80]}: at most {uploads.MAX_FILES} files per message")
            continue
        data = await f.read(max(uploads.MAX_BYTES, uploads.MAX_XLSX) + 1)
        if data.startswith(b"PK"):           # reading a big workbook takes seconds: don't hold up everyone else
            stored, why = await asyncio.to_thread(uploads.save, data, f.filename)
        else:
            stored, why = uploads.save(data, f.filename)
        if stored:
            saved.append(stored)
        else:
            refused.append(why)
    return saved, refused


def _post(request, aid, conv, text, saved, refused):
    """Store the human's message and set the agent to work on it."""
    who = request.state.user
    name = who["display"] or who["username"]
    if refused:
        db.add_message(aid, "system", "📎 Not attached: " + "; ".join(refused), conv=conv)
    if text or saved:
        orchestrator.drop_held(aid, conv)   # a new instruction replaces any paused step (the manager decides afresh)
        db.add_message(aid, "user", text, user=name, attachments=saved, conv=conv)
        body = text or "(no text, see the attached file)"
        orchestrator.spawn(orchestrator.dispatch(aid, f"[{name}]: {body}" + uploads.prompt_note(saved, name), 0, conv=conv))


@app.post("/agents/{aid}/send", response_class=HTMLResponse)
async def send(request: Request, aid: int, text: str = Form(""), files: list[UploadFile] = File(default=[])):
    if aid == orchestrator._manager_id():
        return PlainTextResponse("Talk to the manager on the Chat page.", status_code=404)
    saved, refused = await _take_files(files)
    _post(request, aid, None, text.strip(), saved, refused)
    return messages(request, aid)


@app.get("/uploads/{name}")
def upload_file(request: Request, name: str):
    p = uploads.path(name)
    if not p or not p.is_file() or not chats.may_see_upload(request.state.user, name):
        return PlainTextResponse("This file is no longer kept.", status_code=404)
    if p.suffix == ".xlsx":
        return FileResponse(p, media_type=uploads.TYPES["xlsx"], filename=uploads.info(name).get("name") or name,
                            headers={"Cache-Control": "private, no-store", "X-Content-Type-Options": "nosniff"})
    return FileResponse(p, media_type=uploads.TYPES[p.suffix[1:]],
                        headers={"Cache-Control": "private, max-age=604800, immutable",
                                 "X-Content-Type-Options": "nosniff", "Content-Disposition": "inline"})


@app.post("/agents/{aid}/stop")
def stop(request: Request, aid: int):
    runner.stop(aid)
    db.add_message(aid, "system", f"⏹ Stopped by {uname(request)}.")
    return PlainTextResponse("ok")


@app.post("/agents/{aid}/reset")
def reset(request: Request, aid: int):
    db.x("update agents set session_id=null, handover=null, ctx_tokens=0 where id=?", (aid,))
    db.add_message(aid, "system", f"— new conversation started by {uname(request)} (agent memory of earlier chat cleared) —")
    return RedirectResponse(f"/agents/{aid}", status_code=303)


# ---------- agent edit / create ----------
@app.get("/agents/{aid}/edit", response_class=HTMLResponse)
def edit_form(request: Request, aid: int):
    return render(request, "agent_edit.html", a=_agent(aid), models=MODELS, efforts=EFFORTS, all_tools=ALL_TOOLS, new=False)


@app.get("/new-agent", response_class=HTMLResponse)
def new_form(request: Request):
    blank = dict(id=0, key="", name="", title="", emoji="🤖", model="sonnet", effort="medium", tools="Read,Glob,Grep,ReportIndex",
                 can_delegate=0, system_prompt=seed.COMMON + "\n" + seed.LEARNING_TEXT + seed.AUTONOMY_TEAM, enabled=1)
    return render(request, "agent_edit.html", a=blank, models=MODELS, efforts=EFFORTS, all_tools=ALL_TOOLS, new=True)


@app.post("/agents/{aid}/edit")
def edit_save(aid: int, name: str = Form(...), title: str = Form(""), emoji: str = Form("🤖"),
              model: str = Form("sonnet"), effort: str = Form(""), tools: list[str] = Form([]), can_delegate: str = Form(""),
              enabled: str = Form(""), system_prompt: str = Form(""), key: str = Form("")):
    t = ",".join(x for x in tools if x in ALL_TOOLS)
    cd, en = int(bool(can_delegate)), int(bool(enabled))
    if model not in MODELS:
        model = "sonnet"
    if effort not in EFFORTS:      # not sent: keep what the agent has
        effort = (db.one("select effort from agents where id=?", (aid,)) or {}).get("effort") or "medium"
    if aid == 0:
        key = "".join(c for c in (key or name).lower().replace(" ", "_") if c.isalnum() or c == "_")
        if not key or db.one("select id from agents where key=?", (key,)):
            return PlainTextResponse("Agent key missing or already used", status_code=400)
        aid = db.x("insert into agents(key,name,title,emoji,model,effort,tools,can_delegate,system_prompt,enabled) "
                   "values(?,?,?,?,?,?,?,?,?,?)", (key, name, title, emoji, model, effort, t, cd, system_prompt, en))
    else:
        db.x("update agents set name=?,title=?,emoji=?,model=?,effort=?,tools=?,can_delegate=?,system_prompt=?,enabled=?, "
             "session_id=null where id=?", (name, title, emoji, model, effort, t, cd, system_prompt, en, aid))
    return RedirectResponse(f"/agents/{aid}", status_code=303)


# ---------- report library (index) ----------
@app.get("/library", response_class=HTMLResponse)
def library(request: Request, q: str = "", company: str = "", copies: str = "", page: int = 1):
    rows, total = ([], 0)
    st = index.stats()
    if st.get("files"):
        rows, total = index.search(q, company, bool(copies), 50, (max(page, 1) - 1) * 50)
    dep = usage.status_for_files([r for r in rows if r.get("path")]) if rows else {}
    return render(request, "library.html", rows=rows, total=total, q=q, company=company, copies=copies, page=page,
                  companies=index.companies() if st.get("files") else [], istats=st, dep=dep)


@app.get("/frag/indexstatus", response_class=HTMLResponse)
def frag_indexstatus(request: Request):
    return render(request, "_indexstatus.html", istats=index.stats())


@app.post("/library/reindex")
def reindex():
    index.start_background()
    return RedirectResponse("/library", status_code=303)


@app.get("/library/view", response_class=HTMLResponse)
def library_view(request: Request, path: str):
    try:
        reports.ensure_readable(path)
        parsed = rdl.summary(rdl.parse(path), max_sql=20000)
        issues = rdl.lint(path)
    except Exception as e:
        return render(request, "report_view.html", path=path, error=str(e), p=None, issues=[], meta=None)
    return render(request, "report_view.html", path=path, error="", p=parsed, issues=issues, meta=index.details(path),
                  use=usage.for_report(path))


# ---------- report usage (SSRS execution logs) ----------
@app.get("/reportusage", response_class=HTMLResponse)
def reportusage(request: Request, kind: str = "top", days: int = 60, server: str = "", folder: str = ""):
    days = max(1, min(days, 3650))
    return render(request, "reportusage.html", s=usage.summary(days), daily=usage.daily(days),
                  rows=usage.overview(kind, days, server, folder, 200), kind=kind, days=days, server=server,
                  folder=folder, synced=usage.last_sync(), st=usage.status)


@app.get("/reportusage/view", response_class=HTMLResponse)
def reportusage_view(request: Request, server: str, item: str, days: int = 60):
    c = index.conn()
    try:
        d = c.execute("select path from deployed where server=? and item_id=?", (server, item)).fetchone()
    finally:
        c.close()
    rows = usage.for_report(d["path"], days) if d else []
    r = next((x for x in rows if isinstance(x, dict) and x.get("item_id") == item), None) if isinstance(rows, list) else None
    return render(request, "reportusage_view.html", r=r, days=days)


@app.post("/reportusage/sync")
def reportusage_sync():
    usage.start_background()
    return RedirectResponse("/reportusage", status_code=303)


# ---------- approvals ----------
# display name of the person whose conversation a row came from (null: team updates / before conversations existed)
ASKED = ("(select coalesce(nullif(cu.display,''), cu.username) from conversations cc join users cu on cu.id=cc.user_id "
         "where cc.id={}.conv_id)")


@app.get("/approvals", response_class=HTMLResponse)
def approvals(request: Request):
    rows = db.q(f"""select ap.*, {ASKED.format('ap')} asked, a.name aname, a.emoji, rc.original, rc.working, rc.status cstatus
                   from approvals ap join agents a on a.id=ap.agent_id
                   left join report_copies rc on rc.id=ap.copy_id order by (ap.status='pending') desc, ap.id desc limit 100""")
    open_ = db.q(f"""select d.*, {ASKED.format('d')} asked, a.name aname, a.emoji from decisions d left join agents a on a.id=d.agent_id
                    where d.status='open' order by d.kind desc, d.id""")
    for d in open_:
        d["opts"] = json.loads(d["options"]) if d["options"] else []
    return render(request, "approvals.html", questions=[d for d in open_ if d["kind"] == "question"],
                  waiting=[r for r in rows if r["status"] == "pending"], history=[r for r in rows if r["status"] != "pending"],
                  groups=_assumption_groups([d for d in open_ if d["kind"] == "assumption"]))


def _topic_key(t):
    return re.sub(r"[\s_]+", " ", (t or "").strip().lower())


def _assumption_groups(items):
    """Open assumptions per report/request (topic spellings differ a little between agents), newest first.
    Medium/high ones are shown on their own; low-risk ones are folded away."""
    groups = {}
    for a in items:
        g = groups.setdefault(_topic_key(a["topic"]), {"topic": a["topic"] or "General", "items": [], "last": 0})
        g["items"].append(a)
        g["last"] = max(g["last"], a["created"] or 0)
    out = sorted(groups.values(), key=lambda g: -g["last"])
    for g in out:
        g["ids"] = [a["id"] for a in g["items"]]
        g["important"] = [a for a in g["items"] if a["risk"] != "low"]
        g["low"] = [a for a in g["items"] if a["risk"] == "low"]
    return out


def _tell_manager(text, wake, conv=None):
    mid = orchestrator._manager_id()
    if not mid:
        return
    if wake:   # the answer unblocks work: the manager picks it up now
        db.add_message(mid, "system", text, conv=conv)
        orchestrator.spawn(orchestrator.dispatch(mid, text, 0, conv=conv))
    else:      # no rush: handed over at the start of its next turn
        db.note(mid, text, conv=conv)


@app.post("/approvals/questions/{did}/answer")
async def question_answer(request: Request, did: int, answer: str = Form(...)):
    r = db.one("select * from decisions where id=? and kind='question' and status='open'", (did,))
    if r and answer.strip():
        decisions.answer(did, answer, uname(request), "answered on the Approvals page")
        _tell_manager(f"✅ {uname(request)} answered question #{did} ({r['text']}): {answer.strip()}. "
                      f"Carry on with it; anything built on your recommended option may need adjusting.", wake=True, conv=r["conv_id"])
    return RedirectResponse("/approvals", status_code=303)


@app.post("/approvals/assumptions/{did}/decide")
async def assumption_decide(request: Request, did: int, decision: str = Form(...), note: str = Form("")):
    r = db.one("select * from decisions where id=? and kind='assumption' and status='open'", (did,))
    if not r:
        return RedirectResponse("/approvals", status_code=303)
    by = uname(request)
    if decision == "reject":
        decisions.reject(did, by, note)
        _tell_manager(f"❌ {by} rejected assumption #{did} ({r['text']}){': ' + note if note else ''}. "
                      f"Rework what depends on it.", wake=True, conv=r["conv_id"])
    else:
        d = decisions.confirm(did, by, note, as_rule=(decision == "rule"))
        _tell_manager(f"👍 {by} confirmed assumption #{did} ({r['text']})"
                      + (f" and made it team rule #{d['lesson_id']}" if d and d["lesson_id"] else "") + ".", wake=False,
                      conv=r["conv_id"])
    return RedirectResponse("/approvals", status_code=303)


@app.post("/approvals/assumptions/confirm-group")
async def assumption_confirm_group(request: Request, ids: list[int] = Form(default=[]), topic: str = Form("")):
    by, done = uname(request), {}
    for did in ids:
        d = db.one("select conv_id from decisions where id=? and kind='assumption' and status='open'", (did,))
        if d:
            decisions.confirm(did, by, "confirmed together with the other assumptions for this report")
            done.setdefault(d["conv_id"], []).append(did)
    for conv, nums in done.items():      # each conversation hears about its own
        _tell_manager(f"👍 {by} confirmed all {len(nums)} open assumptions for {topic or 'this request'} "
                      f"(#{', #'.join(map(str, nums))}).", wake=False, conv=conv)
    return RedirectResponse("/approvals", status_code=303)


@app.get("/approvals/{apid}/diff", response_class=PlainTextResponse)
def approval_diff(apid: int):
    ap = db.one("select * from approvals where id=?", (apid,))
    if not ap or not ap["copy_id"]:
        return "No diff for this approval."
    try:
        return reports.diff(ap["copy_id"])
    except Exception as e:
        return f"Could not build diff: {e}"


@app.get("/copies/{cid}/check", response_class=HTMLResponse)
def copy_check(request: Request, cid: int):
    c = reports.get(cid)
    if not c:
        return HTMLResponse("unknown copy")
    try:
        res = rdl.compare(c["original"], c["working"])
    except Exception as e:
        res = {"error": str(e)}
    return tpl.TemplateResponse(request, "_check.html", {"r": res})


@app.post("/approvals/{apid}/decide")
async def decide(request: Request, apid: int, decision: str = Form(...), note: str = Form("")):
    await orchestrator.decide(apid, decision == "approve", note, by=uname(request))
    return RedirectResponse("/approvals", status_code=303)


# ---------- publishing / numbering ----------
_cache = {}


def _cached(key, ttl, fn):
    hit = _cache.get(key)
    if hit and time.time() - hit[0] < ttl:
        return hit[1]
    v = fn()
    _cache[key] = (time.time(), v)
    return v


@app.get("/publishing", response_class=HTMLResponse)
def publishing(request: Request, msg: str = "", error: str = ""):
    rows = db.q(f"""select p.*, {ASKED.format('p')} asked, a.name aname, a.emoji from publications p left join agents a on a.id=p.agent_id
                   order by (p.status='testing') desc, p.id desc limit 100""")
    for r in rows:
        r["link"] = publish.link(r) if r["status"] in ("testing", "live") else None
        r["in_test"] = bool(r["test_path"]) and publish._in_test(r["server"], r["test_path"])
    return render(request, "publishing.html", rows=rows, msg=msg, error=error, servers=list(REPORT_SERVERS.values()))


@app.get("/frag/publish-ready", response_class=HTMLResponse)
def frag_publish_ready(request: Request, fresh: int = 0):
    if fresh:
        _cache.pop("ready", None)
    rs = _cached("ready", 300, lambda: [publish.readiness(s) for s in REPORT_SERVERS])
    return tpl.TemplateResponse(request, "_publish_ready.html", {"rs": rs})


@app.post("/publishing/{pid}/remove")
async def publishing_remove(request: Request, pid: int):
    try:
        m = await asyncio.to_thread(publish.remove_test, pid, uname(request))
        p = publish.get(pid)
        if p and p["agent_id"]:
            db.note(p["agent_id"], f"🗑 {uname(request)} removed the test copy of publication #{pid}. {m}", conv=p["conv_id"])
        return RedirectResponse(f"/publishing?msg={quote(m)}", status_code=303)
    except Exception as e:
        return RedirectResponse(f"/publishing?error={quote(str(e))}", status_code=303)


@app.post("/publishing/watch")
async def publishing_watch():
    try:
        await asyncio.to_thread(publish.watch)
        return RedirectResponse("/publishing?msg=" + quote("Test runs checked."), status_code=303)
    except Exception as e:
        return RedirectResponse(f"/publishing?error={quote(str(e))}", status_code=303)


@app.get("/numbering", response_class=HTMLResponse)
def numbering_page(request: Request, show: str = "conflicts", folder: str = "", sug: str = ""):
    a = _cached("audit", 600, numbering.audit)
    suggestion = numbering.suggest(folder) if folder else None
    title_chk = numbering.check_title(sug) if sug else None
    return render(request, "numbering.html", a=a, show=show, folder=folder, suggestion=suggestion, sug=sug,
                  title_chk=title_chk, reserved=db.q("select * from report_numbers order by reserved desc limit 50"))


# ---------- team knowledge / scorecard ----------
@app.get("/knowledge", response_class=HTMLResponse)
def knowledge_page(request: Request, show: str = "", page: str = "", msg: str = "", error: str = ""):
    counts = {r["status"]: r["n"] for r in db.q("select status, count(*) n from lessons group by status")}
    show = show or ("proposed" if counts.get("proposed") else "wiki")
    rows, pg, secs = [], None, []
    if show == "wiki":
        pg = wiki.page(page) if page else (wiki.pages() or [None])[0]
        secs = wiki.sections(pg["id"]) if pg else []
    else:
        rows = db.q("""select l.*, a.name aname, a.emoji from lessons l left join agents a on a.id=l.agent_id
                       where l.status=? order by coalesce(l.core,0) desc, l.id desc limit 300""", (show,))
        for r in rows:
            if r["status"] == "proposed" and r["page"]:
                pv = wiki.preview(r)
                r["preview"] = pv
                if not pv.get("error"):
                    r["diff"] = [(ln[0], ln[2:]) for ln in difflib.ndiff(pv["before"].splitlines(), pv["after"].splitlines())
                                 if ln[0] in " +-"]
    return render(request, "knowledge.html", rows=rows, show=show, counts=counts, msg=msg, error=error,
                  keys=[a["key"] for a in db.q("select key from agents where enabled=1 order by id")],
                  lib=knowledge.library_files(), pages=wiki.pages(), pg=pg, secs=secs, stats=wiki.stats(),
                  big={b["page"]: b["chars"] for b in wiki.oversize()}, stale={s["id"] for s in wiki.stale()},
                  gone=wiki.deleted(pg["id"]) if pg else [])


def _kback(msg="", error="", **kw):
    q = "&".join(f"{k}={quote(str(v))}" for k, v in kw.items() if v)
    return RedirectResponse(f"/knowledge?{q}&msg={quote(msg)}&error={quote(error)}", status_code=303)


@app.post("/knowledge/new")
def knowledge_new(request: Request, text: str = Form(...), agents: str = Form("*"), tags: str = Form(""),
                  kind: str = Form("rule"), page: str = Form(""), section: str = Form(""), core: str = Form(""),
                  report: str = Form("")):
    try:
        new_sec = bool(page and section and not wiki.section(wiki.page(page) or {"id": 0}, section, exact=True))
        lid = knowledge.propose(text, agents, tags, "human", status="active", by=uname(request), kind=kind,
                                page=page or None, section=section or None, report=report or None,
                                action="new_section" if new_sec else "add", core=bool(core) or not (page or report))
        where = f"merged into the wiki ({page} → {section})" if page and not core else "added and active"
        return _kback(f"Lesson #{lid} {where}.", show="wiki" if page and not core else "active", page=page)
    except ValueError as e:
        return _kback(error=str(e), show="wiki" if page else "active", page=page)


@app.post("/knowledge/{lid}/decide")
def knowledge_decide(request: Request, lid: int, decision: str = Form(...), text: str = Form(""),
                     agents: str = Form(""), note: str = Form(""), report: str = Form(None), page: str = Form(None),
                     section: str = Form(""), action: str = Form("add"), old_text: str = Form("")):
    if report is not None:
        db.x("update lessons set report=? where id=?", (report.strip()[:80] or None, lid))
    target = (page, section, action, old_text) if page is not None else None
    try:
        r = knowledge.decide(lid, decision in ("approve", "core"), uname(request), text or None, agents or None, note,
                             core=True if decision == "core" else (False if decision == "approve" else None), target=target,
                             need_place=decision == "approve")
    except ValueError as e:
        return _kback(error=f"Lesson #{lid} not merged: {e}", show="proposed")
    if r and r["agent_id"]:
        said = {"merged": f"APPROVED and merged into the wiki ({r.get('where')})",
                "active": "APPROVED: the team now gets it in every run", "rejected": "rejected"}.get(r["status"], r["status"])
        db.note(r["agent_id"], f"💡 Lesson #{lid} {said} by {uname(request)}.{(' Note: ' + note) if note else ''}")
    return _kback(f"Lesson #{lid}: {r['status'] if r else 'not found'}.", show="proposed")


@app.post("/knowledge/{lid}/status")
def knowledge_status(request: Request, lid: int, status: str = Form(...), text: str = Form(""), agents: str = Form(""),
                     report: str = Form(None)):
    if status in ("active", "retired"):
        if report is not None:
            db.x("update lessons set report=? where id=?", (report.strip()[:80] or None, lid))
        if text.strip():
            db.x("update lessons set text=? where id=?", (text.strip(), lid))
        if agents.strip():
            db.x("update lessons set agents=? where id=?", (knowledge._agents_csv(agents), lid))
        knowledge.set_status(lid, status, uname(request))
    return RedirectResponse(f"/knowledge?show={'retired' if status == 'retired' else 'active'}", status_code=303)


@app.post("/knowledge/wiki/section/{sid}")
def wiki_section_save(request: Request, sid: int, body: str = Form(""), title: str = Form(""), keywords: str = Form(""),
                      do: str = Form("save")):
    s = db.one("select s.*, p.slug from wiki_sections s join wiki_pages p on p.id=s.page_id where s.id=?", (sid,))
    if not s:
        return _kback(error="No such section.", show="wiki")
    try:
        if do == "delete":
            wiki.delete_section(sid, uname(request))
            return _kback(f"Section '{s['title']}' deleted (kept in history).", show="wiki", page=s["slug"])
        if do == "undo":
            h = wiki.undo(sid, uname(request))
            back = f" Lesson #{h['lesson_id']} is a proposal again." if h["lesson_id"] else ""
            return _kback(f"Change #{h['id']} to '{s['title']}' undone.{back}", show="wiki", page=s["slug"])
        wiki.edit_section(sid, body, title, keywords, uname(request), note="edited on the Knowledge page")
        return _kback(f"Section '{title or s['title']}' saved.", show="wiki", page=s["slug"])
    except ValueError as e:
        return _kback(error=str(e), show="wiki", page=s["slug"])


@app.post("/knowledge/wiki/restore/{hid}")
def wiki_section_restore(request: Request, hid: int):
    try:
        sid, slug = wiki.restore(hid, uname(request))
        return _kback("Section restored.", show="wiki", page=slug)
    except ValueError as e:
        return _kback(error=str(e), show="wiki")


@app.post("/knowledge/wiki/new-section")
def wiki_section_new(request: Request, page: str = Form(...), title: str = Form(...), body: str = Form(""),
                     keywords: str = Form("")):
    try:
        wiki.add_section(page, title, body, keywords, uname(request), note="added on the Knowledge page")
        return _kback(f"Section '{title}' added.", show="wiki", page=page)
    except ValueError as e:
        return _kback(error=str(e), show="wiki", page=page)


@app.post("/knowledge/wiki/new-page")
def wiki_page_new(request: Request, title: str = Form(...), summary: str = Form(""), agents: str = Form("*")):
    try:
        pid = wiki.create_page(title, title, summary, knowledge._agents_csv(agents), by=uname(request))
        return _kback(f"Page '{title}' created.", show="wiki", page=wiki.page(pid)["slug"])
    except ValueError as e:
        return _kback(error=str(e), show="wiki")


@app.get("/knowledge/wiki/section/{sid}/history", response_class=HTMLResponse)
def wiki_section_history(request: Request, sid: int):
    rows = wiki.history(sid)
    out = []
    for h in rows:
        d = "\n".join(ln for ln in difflib.ndiff((h["before"] or "").splitlines(), (h["after"] or "").splitlines())
                      if ln[0] in "+-")
        out.append(f"<div class='role'>{html.escape(time.strftime('%d %b %Y %H:%M', time.localtime(h['ts'])))} · "
                   f"{html.escape(h['by'] or '?')} · {html.escape(h['note'] or '')}</div><pre class='diff'>{html.escape(d) or '(no text change)'}</pre>")
    return HTMLResponse("".join(out) or "<div class='role'>No changes yet.</div>")


@app.get("/scorecard", response_class=HTMLResponse)
def scorecard(request: Request, msg: str = ""):
    weeks = knowledge.weekly(8)
    last = db.one("select v from meta where k='last_retro'")
    # the manager has one context per conversation: show the biggest
    ctx_rows = db.q("""select name, emoji, max(coalesce(ctx_tokens,0), coalesce((select max(c.ctx_tokens) from conversations c
                       where c.agent_id=agents.id and c.deleted is null and c.session_id is not null),0)) ctx_tokens
                       from agents where enabled=1 order by can_delegate desc, id""")
    u = request.state.user
    cond, args = chats.visible_sql(u, "t.conv_id")
    mine = {t["id"] for t in db.q(f"select t.id from tasks t where {cond}", args)}      # other people's stay private
    task_rows = [t for t in knowledge.task_rows(200) if t["id"] in mine][:40]
    repeated = [g for g in knowledge.repeated_titles(30) if all(t["id"] in mine for t in g)]
    return render(request, "scorecard.html", weeks=weeks, per_agent=knowledge.per_agent(7), tasks=task_rows,
                  repeated=repeated, last_retro=int(last["v"]) if last else None, msg=msg,
                  retro_days=RETRO_DAYS, ctx_rows=ctx_rows, condense_at=CONDENSE_AT,
                  wmax=max([w["avg_tokens"] for w in weeks] + [1]))


@app.post("/tasks/{tid}/rate")
def task_rate(request: Request, tid: int, rating: int = Form(...), note: str = Form(""), back: str = Form("/scorecard")):
    cond, args = chats.visible_sql(request.state.user, "t.conv_id")
    if not db.one(f"select 1 from tasks t where t.id=? and {cond}", (tid, *args)):
        return PlainTextResponse("No such task.", status_code=404)
    lid = orchestrator.rate_task(tid, 1 if rating > 0 else -1, note.strip(), uname(request))
    m = f"Task #{tid} rated." + (f" Lesson draft #{lid} created from your note (approve it on Team knowledge)." if lid else "")
    back = back if back.startswith("/") and not back.startswith("//") else "/scorecard"
    return RedirectResponse(f"{back}{'&' if '?' in back else '?'}msg={quote(m)}", status_code=303)


@app.post("/scorecard/retro")
async def scorecard_retro(request: Request):
    m = await orchestrator.run_retro(f"started by {uname(request)}")
    return RedirectResponse(f"/scorecard?msg={quote(m)}", status_code=303)


@app.post("/agents/{aid}/condense")
async def agent_condense(request: Request, aid: int):
    orchestrator.spawn(runner.condense(aid))
    db.add_message(aid, "system", f"🗜 Condensing requested by {uname(request)}…")
    return RedirectResponse(f"/agents/{aid}", status_code=303)


# ---------- tasks / copies / usage ----------
@app.get("/tasks", response_class=HTMLResponse)
def tasks(request: Request):
    cond, args = chats.visible_sql(request.state.user, "t.conv_id")
    rows = db.q(f"""select t.*, {ASKED.format('t')} asked, a.name aname, a.emoji, f.name fname from tasks t
                    join agents a on a.id=t.to_agent left join agents f on f.id=t.from_agent
                    where {cond} order by t.id desc limit 100""", args)
    return render(request, "tasks.html", rows=rows)


@app.get("/copies", response_class=HTMLResponse)
def copies(request: Request, error: str = ""):
    rows = db.q("select * from report_copies order by id desc limit 100")
    return render(request, "copies.html", rows=rows, error=error, ssrs=SSRS_ROOT)


@app.post("/copies/new")
def copies_new(request: Request, original: str = Form(...)):
    try:
        c = reports.make_copy(original)
        db.x("update report_copies set requested_by_user=? where id=?", (uname(request), c["id"]))
        return RedirectResponse("/copies", status_code=303)
    except reports.ReportError as e:
        return RedirectResponse(f"/copies?error={quote(str(e))}", status_code=303)


@app.get("/sqllog", response_class=HTMLResponse)
def sqllog(request: Request, status: str = ""):
    db.x("""create table if not exists sql_log(id integer primary key autoincrement, ts integer, agent text,
            server text, database text, sql text, status text, rows integer, ms integer)""")
    where = {"ok": "where status='ok'", "refused": "where status like 'refused%'",
             "error": "where status like 'error%'"}.get(status, "")
    rows = db.q(f"select * from sql_log {where} order by id desc limit 200")
    counts = db.one("""select count(*) n, sum(status='ok') ok, sum(status like 'refused%') refused,
                       sum(status like 'error%') err from sql_log""")
    return render(request, "sqllog.html", rows=rows, counts=counts, status=status)


@app.get("/usage", response_class=HTMLResponse)
def token_usage(request: Request):   # (not named `usage`: that would shadow the usage module)
    per_agent = db.q("""select a.name, a.emoji, a.model, count(u.id) runs,
        coalesce(sum(u.input_tokens+u.cache_create),0) inp, coalesce(sum(u.output_tokens),0) outp,
        coalesce(sum(u.cache_read),0) cr, coalesce(sum(u.duration_ms),0)/1000 secs
        from agents a left join usage u on u.agent_id=a.id group by a.id order by outp desc""")
    daily = db.q("""select date(ts,'unixepoch','localtime') d, count(*) runs,
        sum(input_tokens+cache_create+cache_read+output_tokens) tot, sum(output_tokens) outp
        from usage group by d order by d desc limit 14""")
    mx = max([d["tot"] for d in daily] + [1])
    total = db.one("select coalesce(sum(notional_usd),0) n from usage")["n"]
    return render(request, "usage.html", per_agent=per_agent, daily=daily, mx=mx, notional=total,
                  today=today_usage())


def run():
    import uvicorn
    uvicorn.run(app, host=HOST, port=PORT, log_level="info")
