"""Conversations: each person's chats and the agent memory behind them are separate and private, results go back to the
chat that asked, deleting is undoable and then final, and the old shared chat is migrated without losing anything."""
import asyncio
import contextvars
import json

import pytest
from starlette.requests import Request

from app import auth, chats, db, decisions, main, orchestrator, runner, seed, uploads


@pytest.fixture
def env(monkeypatch):
    seed.seed()
    mid = orchestrator._manager_id()
    chats.init(mid)
    users = {}
    for name, role in (("alex", "member"), ("sam", "member"), ("kim", "admin"), ("vic", "viewer")):
        uid = db.x("insert into users(username,display,pw_hash,role,created) values(?,?,?,?,0)",
                   (name, name.title(), "x", role))
        users[name] = db.one("select * from users where id=?", (uid,))
    e = type("Env", (), {})()
    e.mid, e.team, e.u = mid, db.team_conv(mid), users
    e.ids = {a["key"]: a["id"] for a in db.q("select id, key from agents")}
    e.spawned = []
    monkeypatch.setattr(orchestrator, "spawn", lambda coro: e.spawned.append(coro))
    runner._stops.clear()
    runner._state.clear()
    yield e
    for c in e.spawned:
        c.close()


def req(user, path="/chat"):
    r = Request({"type": "http", "method": "GET", "path": path, "headers": [], "query_string": b"",
                 "server": ("127.0.0.1", 8700), "scheme": "http", "root_path": ""})
    r.state.user = user
    return r


def drive(coro):
    """Finish a coroutine that never really waits (in its own context, as an asyncio task would run it)."""
    def go():
        try:
            coro.send(None)
        except StopIteration as s:
            return s.value
        raise AssertionError("coroutine did not finish synchronously")
    return contextvars.copy_context().run(go)


def fake_agent(monkeypatch, reply):
    """Replace the CLI run. `reply` is a text or a function(agent_id, prompt, conv)."""
    calls = []

    async def run(agent_id, prompt, task_id=None, fresh=False, model=None, no_tools=False, conv=None):
        calls.append({"agent": agent_id, "prompt": prompt, "conv": conv or db.CONV.get(), "task": task_id})
        out = reply(agent_id, prompt, conv) if callable(reply) else reply
        return out if isinstance(out, tuple) else (out, False)
    monkeypatch.setattr(runner, "run_agent", run)
    return calls


def texts(conv):
    return [m["content"] for m in db.q("select content from messages where conv_id=? order by id", (conv,))]


# ---------- privacy ----------
def test_a_private_chat_is_invisible_to_other_members(env):
    cid = chats.create(env.u["alex"], env.mid, "Salary report")
    for call in (main.chat_page, main.chat_messages):
        assert call(req(env.u["sam"]), cid).status_code == 404
        assert call(req(env.u["alex"]), cid).status_code == 200
        assert call(req(env.u["kim"]), cid).status_code == 200          # admins may open any chat
    assert "Salary" not in main.chat_list(req(env.u["sam"])).body.decode()
    assert "Salary" not in main.chat_list(req(env.u["sam"]), everyone=1).body.decode()     # the flag is for admins
    assert "Salary" not in main.chat_list(req(env.u["kim"])).body.decode()
    assert "Salary" in main.chat_list(req(env.u["kim"]), everyone=1).body.decode()


@pytest.mark.parametrize("who", ["sam", "kim", "vic"])
@pytest.mark.parametrize("action", ["rename", "share", "unshare", "delete", "restore", "stop", "condense"])
def test_only_the_owner_can_act_on_a_chat(env, who, action):
    cid = chats.create(env.u["alex"], env.mid, "Mine")
    chats.share(cid, True)
    assert drive(main.chat_action(req(env.u[who]), cid, action, "x")).status_code == 403
    assert drive(main.chat_send(req(env.u[who]), cid, "hi", [])).status_code == 403
    c = chats.get(cid)
    assert c["title"] == "Mine" and c["shared"] and not c["deleted"] and not env.spawned


def test_shared_chat_is_readable_and_unsharing_hides_it(env):
    cid = chats.create(env.u["alex"], env.mid, "Stock")
    drive(main.chat_action(req(env.u["alex"]), cid, "share", ""))
    html = main.chat_page(req(env.u["sam"]), cid).body.decode()
    assert "Alex's chat, shared with the team" in html and "Read-only" in html and 'id="sendform"' not in html
    drive(main.chat_action(req(env.u["alex"]), cid, "unshare", ""))
    assert main.chat_page(req(env.u["sam"]), cid).status_code == 404


def test_search_covers_text_but_never_someone_elses_chat(env):
    a = chats.create(env.u["alex"], env.mid, "One")
    db.add_message(env.mid, "user", "candles 100% wax", user="Alex", conv=a)
    assert [c["id"] for c in chats.listing(env.u["alex"], "100%")["mine"]] == [a]
    assert not chats.listing(env.u["alex"], "100_")["mine"]               # wildcards are literal
    assert not any(chats.listing(env.u["sam"], "candles").values())


def test_screenshots_are_as_private_as_their_chat(env, tmp_path, monkeypatch):
    monkeypatch.setattr(uploads, "UPLOADS", tmp_path / "up")
    name, _ = uploads.save(b"\x89PNG\r\n\x1a\n" + b"\0" * 40, "a.png")
    cid = chats.create(env.u["alex"], env.mid, "Shot")
    db.add_message(env.mid, "user", "see", user="Alex", attachments=[name], conv=cid)
    code = lambda who: main.upload_file(req(env.u[who]), name).status_code
    assert (code("alex"), code("kim"), code("sam")) == (200, 200, 404)
    chats.share(cid, True)
    assert code("sam") == 200


def test_tasks_of_a_private_chat_are_hidden_from_others(env):
    cid = chats.create(env.u["alex"], env.mid, "x")
    tid = db.x("insert into tasks(to_agent,from_agent,title,instructions,created,conv_id) values(?,?,?,?,?,?)",
               (env.ids["scout"], env.mid, "Secret bonus lookup", "i", db.now(), cid))
    for page in (main.tasks, main.dashboard, main.scorecard):
        assert "Secret bonus" not in page(req(env.u["sam"])).body.decode()
        assert "Secret bonus" in page(req(env.u["alex"])).body.decode()
        assert "Secret bonus" in page(req(env.u["kim"])).body.decode()
    assert main.task_rate(req(env.u["sam"]), tid, 1, "", "/scorecard").status_code == 404


def test_members_only_talk_to_the_manager(env):
    for p in ("messages", "send", "stop", "reset", "condense", "edit"):
        assert auth.required_role("POST", f"/agents/2/{p}") == "admin"
    assert auth.required_role("GET", "/agents/2/messages") == "admin"
    assert auth.required_role("GET", "/sqllog") == "admin"
    assert auth.required_role("POST", "/chat/send") == "member"
    scout = env.ids["scout"]
    assert main.chat(req(env.u["sam"]), scout).headers["location"] == "/chat"
    assert main.chat(req(env.u["kim"]), scout).status_code == 200
    assert main.chat(req(env.u["kim"]), env.mid).headers["location"] == "/chat"


# ---------- separate memory ----------
def test_first_message_creates_the_chat_and_an_empty_one_does_not(env):
    r = drive(main.chat_start(req(env.u["alex"]), "  ", []))
    assert b"Write a message" in r.body and not db.q("select 1 from conversations where kind='chat'")
    r = drive(main.chat_start(req(env.u["alex"]), "Sales by brand\nfor all companies", []))
    c = db.one("select * from conversations where kind='chat'")
    assert r.headers["HX-Redirect"] == f"/chat/{c['id']}"
    assert (c["title"], c["user_id"]) == ("Sales by brand", env.u["alex"]["id"]) and len(env.spawned) == 1


def _once_recorder(monkeypatch, tmp_path, result=lambda agent, prompt: ("ok", False)):
    seen = []

    async def once(agent, prompt, prompt_file, task_id, fresh, model, no_tools, conv, run):
        assert prompt_file.exists()
        seen.append((conv, agent.get("session_id"), prompt))
        return result(agent, prompt)
    monkeypatch.setattr(runner, "_once", once)
    monkeypatch.setattr(runner, "DATA", tmp_path)
    monkeypatch.setattr(runner, "_sem", None)
    runner._locks.clear()
    return seen


def test_each_chat_resumes_its_own_session(env, monkeypatch, tmp_path):
    a, b = chats.create(env.u["alex"], env.mid, "a"), chats.create(env.u["sam"], env.mid, "b")
    runner.set_session(env.mid, a, session_id="sess-a", ctx_tokens=5)
    seen = _once_recorder(monkeypatch, tmp_path)
    drive(runner.run_agent(env.mid, "hi", conv=a))
    drive(runner.run_agent(env.mid, "hi", conv=b))
    assert seen == [(a, "sess-a", "hi"), (b, None, "hi")]
    assert not list(tmp_path.glob("prompt_*"))     # per-run prompt files are cleaned up
    assert runner.state(env.mid)["status"] == "idle"


def test_dropped_session_restarts_with_that_chats_history_only(env, monkeypatch, tmp_path):
    a, b = chats.create(env.u["alex"], env.mid, "a"), chats.create(env.u["sam"], env.mid, "b")
    db.add_message(env.mid, "assistant", "Brand report is ready", conv=a)
    db.add_message(env.mid, "assistant", "SAMS SECRET", conv=b)
    runner.set_session(env.mid, a, session_id="gone")
    seen = _once_recorder(monkeypatch, tmp_path, lambda agent, p: ("No conversation found with session ID", True)
                          if agent["session_id"] else ("ok", False))
    assert drive(runner.run_agent(env.mid, "and now?", conv=a)) == ("ok", False)
    assert "Brand report is ready" in seen[1][2] and "SAMS SECRET" not in seen[1][2]


def test_different_chats_run_side_by_side_and_one_chat_in_order(env, monkeypatch, tmp_path):
    a, b = chats.create(env.u["alex"], env.mid, "a"), chats.create(env.u["sam"], env.mid, "b")
    running = []

    class Gate:
        def __await__(self):
            yield

    async def once(agent, prompt, *args):
        running.append(prompt)
        await Gate()
        return "ok", False
    monkeypatch.setattr(runner, "_once", once)
    monkeypatch.setattr(runner, "DATA", tmp_path)
    monkeypatch.setattr(runner, "_sem", None)
    runner._locks.clear()
    one, two = runner.run_agent(env.mid, "a1", conv=a), runner.run_agent(env.mid, "b1", conv=b)
    one.send(None)
    two.send(None)
    assert running == ["a1", "b1"]
    assert runner._locks[(env.mid, a)].locked() and runner._locks[(env.mid, a)] is not runner._locks[(env.mid, b)]
    for c in (one, two):
        with pytest.raises(StopIteration):
            c.send(None)


def test_autonomy_and_open_items_follow_the_chat(env):
    a, b = chats.create(env.u["alex"], env.mid, "a"), chats.create(env.u["sam"], env.mid, "b")
    decisions.set_user_mode(env.u["alex"]["id"], "consultative")
    decisions.set_user_mode(env.u["sam"]["id"], "autonomous")
    tok = db.CONV.set(a)
    decisions.assume({"text": "Net sales excludes returns", "risk": "low", "topic": "Alex report"}, env.mid)
    assert decisions.mode() == "consultative" and "Alex report" in decisions.manager_context()
    db.CONV.set(b)
    assert decisions.mode() == "autonomous" and "Alex report" not in decisions.manager_context()
    assert "Net sales" in decisions.delivery_text("Alex report")       # by topic: whoever asked
    db.CONV.reset(tok)


def test_someone_elses_words_dont_answer_a_question(env):
    a, b = chats.create(env.u["alex"], env.mid, "a"), chats.create(env.u["sam"], env.mid, "b")
    tok = db.CONV.set(a)
    _, qid, _ = decisions.ask({"text": "Include consignment stock?", "risk": "high", "why": "it changes every total"},
                              {"id": env.mid, "can_delegate": 1})
    db.add_message(env.mid, "user", "yes", user="Sam", conv=b)
    with pytest.raises(decisions.DecisionError):
        decisions.record({"question_id": qid, "answer": "yes"}, env.mid)
    db.add_message(env.mid, "user", "yes", user="Alex", conv=a)
    assert "answered" in decisions.record({"question_id": qid, "answer": "yes"}, env.mid)
    db.CONV.reset(tok)


# ---------- results go back to the chat that asked ----------
def test_delegated_work_reports_back_to_its_chat(env, monkeypatch):
    a, b = chats.create(env.u["alex"], env.mid, "a"), chats.create(env.u["sam"], env.mid, "b")
    plan = "On it.\n```delegate\n" + json.dumps([{"agent": "scout", "title": "Find it", "instructions": "look"}]) + "\n```"
    calls = fake_agent(monkeypatch, lambda aid, p, conv: plan if "[Alex]" in p else "found it")
    drive(orchestrator.dispatch(env.mid, "[Alex]: find", conv=a))
    t = db.one("select * from tasks")
    assert t["conv_id"] == a and chats.active_tasks(a) and not chats.active_tasks(b)
    drive(env.spawned.pop())           # the task
    drive(env.spawned.pop())           # the manager, woken with the result
    assert [c["conv"] for c in calls] == [a, a, a] and calls[-1]["agent"] == env.mid
    assert "found it" in texts(a) and not texts(b) and not texts(env.team)
    assert chats.listing(env.u["alex"])["mine"][0]["unread"]
    main.chat_messages(req(env.u["alex"]), a)
    assert not chats.listing(env.u["alex"])["mine"][0]["unread"]


def test_approval_answer_goes_to_the_chat_that_raised_it(env, monkeypatch):
    a = chats.create(env.u["alex"], env.mid, "a")
    ask = '```approval\n{"title": "Need access", "summary": "s"}\n```'
    calls = fake_agent(monkeypatch, lambda aid, p, conv: ask if "[Alex]" in p else "thanks")
    drive(orchestrator.dispatch(env.mid, "[Alex]: go", conv=a))
    ap = db.one("select * from approvals")
    assert ap["conv_id"] == a
    assert "asked by <b>Alex</b>" in main.approvals(req(env.u["kim"])).body.decode()
    drive(orchestrator.decide(ap["id"], True, "", "kim"))
    drive(env.spawned.pop())
    assert calls[-1]["conv"] == a and any("APPROVED by kim" in t for t in texts(a))


def test_results_of_a_deleted_chat_go_to_team_updates(env):
    a = chats.create(env.u["alex"], env.mid, "a")
    chats.delete(a)
    db.note(env.mid, "Publication #1 is live", conv=a)
    assert not texts(a) and texts(env.team) == ["Publication #1 is live"]
    assert db.take_notes(env.mid, env.team) == ["Publication #1 is live"]


def test_notes_reach_only_their_own_chat(env):
    a, b = chats.create(env.u["alex"], env.mid, "a"), chats.create(env.u["sam"], env.mid, "b")
    db.note(env.mid, "for a", conv=a)
    assert db.take_notes(env.mid, b) == [] and db.take_notes(env.mid, a) == ["for a"]


# ---------- stop ----------
def test_stop_ends_the_chats_tasks_and_wakes_nobody(env, monkeypatch, tmp_path):
    a, b = chats.create(env.u["alex"], env.mid, "a"), chats.create(env.u["sam"], env.mid, "b")
    new = "insert into tasks(batch,from_agent,to_agent,title,instructions,created,conv_id) values('b1',?,?,'t','i',0,?)"
    ta, tb = (db.x(new, (env.mid, env.ids["scout"], c)) for c in (a, b))
    _once_recorder(monkeypatch, tmp_path, lambda agent, p: (runner.stop_conv(a), ("half done", False))[1])
    drive(orchestrator._run_task(ta))            # stopped while running
    st = {t["id"]: (t["status"], t["result"]) for t in db.q("select * from tasks")}
    assert st == {ta: ("error", runner.STOPPED), tb: ("queued", None)}
    assert not env.spawned                       # no report to the manager
    drive(orchestrator._run_task(ta))            # and a task stopped before it began never starts
    assert not env.spawned


def test_restart_closes_cut_off_tasks_and_tells_the_chat(env):
    a = chats.create(env.u["alex"], env.mid, "a")
    db.x("insert into tasks(from_agent,to_agent,title,instructions,status,created,conv_id) values(?,?,'Build it','i','running',0,?)",
         (env.mid, env.ids["designer"], a))
    assert orchestrator.recover() == 1 and orchestrator.recover() == 0
    assert "Build it" in texts(a)[0] and not chats.active_tasks(a)


# ---------- delete / restore / erase ----------
def test_delete_restore_then_erase(env, tmp_path, monkeypatch):
    monkeypatch.setattr(uploads, "UPLOADS", tmp_path / "up")
    name, _ = uploads.save(b"\x89PNG\r\n\x1a\n" + b"\0" * 40, "a.png")
    a, keep = chats.create(env.u["alex"], env.mid, "a"), chats.create(env.u["alex"], env.mid, "keep")
    db.add_message(env.mid, "user", "private", user="Alex", attachments=[name], conv=a)
    db.add_message(env.ids["scout"], "tool", "step", 1, conv=a)
    db.add_message(env.mid, "user", "kept", user="Alex", conv=keep)
    db.x("insert into approvals(agent_id,title,created,conv_id) values(?,?,?,?)", (env.mid, "Go live", 0, a))
    me = req(env.u["alex"])
    drive(main.chat_action(me, a, "delete", ""))
    assert [c["id"] for c in chats.listing(env.u["alex"])["mine"]] == [keep]
    assert drive(main.chat_send(me, a, "hi", [])).status_code == 403
    assert "Restore" in main.chat_page(me, a).body.decode()
    drive(main.chat_action(me, a, "restore", ""))
    assert len(chats.listing(env.u["alex"])["mine"]) == 2 and texts(a)

    drive(main.chat_action(me, a, "delete", ""))
    assert chats.purge() == 0                                    # not yet
    assert chats.purge(db.now() + (chats.TRASH_DAYS + 1) * 86400) == 1
    assert not texts(a) and texts(keep) and not (uploads.UPLOADS / name).exists()
    assert main.chat_page(me, a).status_code == 404
    assert "asked by <b>Alex</b>" in main.approvals(me).body.decode()       # the work stays, with who asked


# ---------- migration ----------
def test_old_shared_chat_becomes_an_archive_and_open_work_moves_to_team_updates():
    seed.seed()
    mid = orchestrator._manager_id()
    scout = db.one("select id from agents where key='scout'")["id"]
    db.add_message(mid, "user", "old question", user="Alex")
    db.add_message(scout, "tool", "old step", 1)
    db.note(mid, "undelivered")
    db.x("insert into approvals(agent_id,title,created) values(?,'Pending',0)", (mid,))
    db.x("update agents set session_id='s1', handover='h' where id=?", (mid,))
    chats.init(mid)
    chats.init(mid)                # idempotent
    kinds = {c["kind"]: c for c in db.q("select * from conversations")}
    assert set(kinds) == {"team", "archive"} and len(db.q("select 1 from conversations")) == 2
    team = kinds["team"]["id"]
    assert texts(kinds["archive"]["id"]) == ["old question", "undelivered"]
    assert kinds["team"]["session_id"] == "s1" and kinds["team"]["handover"] == "h"
    assert db.one("select conv_id from approvals")["conv_id"] == team
    assert db.take_notes(mid) == ["undelivered"]
    assert db.one("select conv_id from messages where agent_id=?", (scout,))["conv_id"] is None
    viewer = {"id": 99, "role": "viewer"}
    assert all(chats.visible(viewer, c) and not chats.writable(viewer, c) for c in kinds.values())
    assert not chats.writable({"id": 1, "role": "admin"}, kinds["archive"])


# ---------- the chat page: cards, the live panel, navigation ----------
def test_panel_mood_follows_what_is_happening(env):
    a = chats.create(env.u["alex"], env.mid, "a")
    mood = lambda: main._live(chats.get(a))["mood"]
    assert mood() == "idle"
    db.add_message(env.mid, "user", "hi", user="Alex", conv=a)
    runner._set((env.mid, a), "working")
    assert mood() == "think"
    runner._set((env.mid, a), "idle")
    tid = db.x("""insert into tasks(from_agent,to_agent,title,instructions,status,created,conv_id)
                  values(?,?,'Write SQL','i','running',?,?)""", (env.mid, env.ids["sql_dev"], db.now(), a))
    live = main._live(chats.get(a))
    assert (live["mood"], live["say"], live["running"]) == ("team", "Quinn is on it.", True)
    db.x("update tasks set status='done' where id=?", (tid,))
    ap = db.x("insert into approvals(agent_id,title,created,conv_id) values(?,'Go live',0,?)", (env.mid, a))
    live = main._live(chats.get(a))
    assert (live["mood"], live["href"], live["running"]) == ("ask", f"/approvals#ap{ap}", False)
    assert [t["status"] for t in live["team"]] == ["done"]        # finished work stays listed until the next request
    db.x("update approvals set status='approved'")
    db.add_message(env.mid, "system", "⚠ it broke", conv=a)
    assert mood() == "worried"
    db.add_message(env.mid, "assistant", "All done", conv=a)
    assert mood() == "done"
    b = main._live(chats.get(chats.create(env.u["sam"], env.mid, "b")))
    assert b["mood"] == "idle" and not b["team"]                  # nobody else's work


def test_approvals_and_test_links_show_as_cards_with_current_status(env, monkeypatch):
    a = chats.create(env.u["alex"], env.mid, "a")
    ap = db.x("insert into approvals(agent_id,title,created,conv_id) values(?,'Go live <b>',0,?)", (env.mid, a))
    pub = db.x("""insert into publications(server,file,title,test_path,status)
                  values('x','f','Stock','/AI_Test/Stock','testing')""")
    monkeypatch.setattr(main.publish, "link", lambda p: "https://reports.invalid/stock")
    for text in (f"🔔 Approval #{ap} raised: Go live", f"🚀 Publication #{pub} is on the test server: p",
                 f"🚀 Publication #{pub} was updated: p", "🚀 Publication #999 is on the test server: p"):
        db.add_message(env.mid, "system", text, conv=a)
    page = lambda: main.chat_messages(req(env.u["alex"]), a).body.decode()
    html = page()
    assert f'href="/approvals#ap{ap}"' in html and "Go live &lt;b&gt;" in html
    assert html.count('href="https://reports.invalid/stock"') == 1 and "earlier test version" in html
    assert "Publication #999" in html                             # unknown: shown as it was
    db.x("update approvals set status='approved', decided_by='kim'")
    db.x("update publications set status='removed'")
    html = page()
    assert "Approved by kim" in html and "Review" not in html and "reports.invalid" not in html


def test_navigation_starts_at_chat_and_hides_admin_pages(env):
    assert main.home(req(env.u["sam"])).headers["location"] == "/chat"
    assert main.home(req(env.u["vic"])).headers["location"] == "/dashboard"
    member, admin = (main.chat_new(req(env.u[w], "/chat/new")).body.decode() for w in ("sam", "kim"))
    assert "Chat with Marcus" in member and 'href="/users"' not in member and 'href="/usage"' not in member
    assert 'href="/users"' in admin and 'class="mk"' not in admin          # the drawn manager is opt-in for now
    assert auth.required_role("GET", "/usage") == "admin" and auth.required_role("GET", "/reportusage") == "viewer"


def test_chat_day_headings():
    now = db.now()
    assert [main._day(t) for t in (now, now - 9 * 86400, None)] == ["Today", "Earlier", "Earlier"]
