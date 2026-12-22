"""The dashboard office: everyone has a desk, it shows what is really happening, and it leaks nobody's private work."""
import json
import re
from xml.dom import minidom

import pytest

from app import auth, chats, db, main, office, people, runner
from tests.test_chats import env, req  # noqa: F401  (fixture)


def state(user):
    return json.loads(main.office_state(req(user, "/office/state")).body)


def task(env, key, status, result=None, ago=5, title="Secret bonus lookup"):
    now = db.now()
    return db.x("""insert into tasks(to_agent,from_agent,title,instructions,status,result,created,finished,conv_id)
                   values(?,?,?,?,?,?,?,?,?)""",
                (env.ids[key], env.mid, title, "i", status, result, now - ago, now - 1 if status in ("done", "error") else None,
                 chats.create(env.u["alex"], env.mid, "x")))


def desk(user, env, key):
    return state(user)["desks"][str(env.ids[key])]


def test_every_agent_has_a_desk_also_ones_added_later(env):
    db.x("insert into agents(key,name,title,model,system_prompt) values('extra','A <b>& B','Helper','sonnet','')")
    agents = db.q("select * from agents where enabled=1")
    svg = str(office.room(agents, True))
    minidom.parseString(svg.replace("<svg ", '<svg xmlns="http://www.w3.org/2000/svg" ', 1))     # well-formed, name escaped
    assert svg.count('class="st face') == 7 and "A &lt;b&gt;&amp; B" in svg
    assert office.seated(agents)[1]["key"] == "manager" and office.seated(agents)[-1]["key"] == "extra"
    minidom.parseString(str(people.marcus('M "x"')))


def test_links_only_where_the_user_may_go(env):
    page = lambda u: main.dashboard(req(env.u[u], "/dashboard")).body.decode()
    assert re.search(r'href="/agents/\d+" data-id', page("kim")) and not re.search(r'href="/agents/\d+" data-id', page("sam"))
    assert 'class="st face idle" href="/chat"' in page("sam")
    assert auth.required_role("GET", "/office/state") == "viewer"


@pytest.mark.parametrize("key,status,result,want", [
    ("sql_dev", "done", "Query written", "done"), ("sql_dev", "error", "boom", "error"),
    ("tester", "done", "**Verdict: PASS.** No failures, nothing failed", "done"),
    ("tester", "done", "**Verdict: FAIL**, on item 4 only", "error"),
    ("designer", "done", "Verdict: FAIL quoted from the tester", "done"),
    ("scout", "error", runner.STOPPED, "idle")])
def test_finished_work_shows_for_a_minute(env, key, status, result, want):
    tid = task(env, key, status, result)
    assert desk(env.u["kim"], env, key)["state"] == want
    db.x("update tasks set created=created-900, finished=finished-900 where id=?", (tid,))
    assert desk(env.u["kim"], env, key) == {"state": "idle", "text": "Idle"}


def test_only_admins_see_what_it_is_about(env):
    task(env, "scout", "running")
    runner._state[(env.ids["scout"], 1)] = {"status": "working", "activity": "Searching for secret bonus " + "x" * 60}
    admin, member = desk(env.u["kim"], env, "scout"), desk(env.u["sam"], env, "scout")
    assert admin["text"].startswith("Searching for secret bonus") and len(admin["text"]) <= 44
    assert member == {"state": "working", "text": "Searching the reports"}
    assert "ecret" not in json.dumps(state(env.u["sam"]))
    assert desk(env.u["sam"], env, "manager")["text"] == "Waiting for the team"
    runner._state[(env.ids["scout"], 1)] = {"status": "queued", "activity": "secret"}
    assert desk(env.u["kim"], env, "scout") == {"state": "queued", "text": "Waiting for a turn"}


def test_papers_follow_real_handovers_and_the_card_counts_what_waits(env):
    assert state(env.u["sam"])["moves"] == [] and state(env.u["sam"])["card"] == ""
    cid = chats.create(env.u["alex"], env.mid, "x")
    m = db.add_message(env.mid, "user", "Secret request", user="alex", conv=cid)
    t = task(env, "scout", "done", "ok")
    a = db.x("insert into approvals(agent_id,title,created) values(?,?,?)", (env.mid, "Secret approval", db.now()))
    s = state(env.u["sam"])
    assert {(x["id"], x["from"], x["to"]) for x in s["moves"]} == {
        (f"m{m}", 0, env.mid), (f"t{t}", env.mid, env.ids["scout"]), (f"r{t}", env.ids["scout"], env.mid), (f"a{a}", env.mid, 0)}
    assert s["waiting"] == 1 and s["card"] == "1 thing waiting for you" and "Secret" not in json.dumps(s)
    db.x("update approvals set status='approved'")
    assert state(env.u["sam"])["card"] == ""


def test_the_chat_uses_the_same_faces(env):
    html = main.chat_new(req(env.u["sam"], "/chat/new")).body.decode()
    assert "/static/people.js?v=" in html and 'class="mk face"' in html
    cid = chats.create(env.u["alex"], env.mid, "x")
    db.add_message(env.mid, "user", "hi", user="alex", conv=cid)
    db.x("insert into tasks(to_agent,from_agent,title,instructions,status,created,conv_id) values(?,?,?,?,'running',?,?)",
         (env.ids["tester"], env.mid, "t", "i", db.now(), cid))
    msgs = main.chat_messages(req(env.u["alex"]), cid).body.decode()
    assert 'class="mate running"' in msgs and 'class="mface face"' in msgs
