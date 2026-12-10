"""The Approvals page: open assumptions grouped per report (topic spellings normalised), medium/high shown first,
low-risk folded away, and 'Confirm all' for one report's group."""
import pytest

from app import db, decisions, main, seed


@pytest.fixture
def team():
    seed.seed()
    return {r["key"]: r["id"] for r in db.q("select id, key from agents")}


def _drive(coro):
    try:
        coro.send(None)
    except StopIteration as s:
        return s.value
    raise AssertionError("coroutine did not finish synchronously")


class _Req:
    def __init__(self):
        self.state = type("S", (), {"user": {"display": "Alex", "username": "alex", "role": "admin"}})()


def _assume(aid, text, topic, risk="low"):
    return decisions.assume({"text": text, "risk": risk, "topic": topic, "basis": "the existing report"}, aid,
                            m="autonomous")


def test_groups_merge_topic_spellings_and_split_by_risk(team):
    q = team["sql_dev"]
    a1 = _assume(q, "Blank codes map to 00840.", "3803_Customer Aging Balance_CO1")
    a2 = _assume(q, "VIP True means the dimension exists.", "3803 Customer Aging  Balance_CO1", "medium")
    a3 = _assume(q, "Headings shortened to fit.", "Sales Year vs Year")
    groups = main._assumption_groups(db.q("select d.*, '' aname, '' emoji from decisions d where status='open'"))
    assert len(groups) == 2
    g = next(g for g in groups if "3803" in g["topic"])
    assert sorted(g["ids"]) == sorted([a1, a2])
    assert [a["id"] for a in g["important"]] == [a2] and [a["id"] for a in g["low"]] == [a1]
    assert next(g for g in groups if "Sales" in g["topic"])["ids"] == [a3]


def test_confirm_all_confirms_only_that_group_and_tells_the_manager(team, monkeypatch):
    q = team["sql_dev"]
    a1 = _assume(q, "Blank codes map to 00840.", "3803")
    a2 = _assume(q, "Totals exclude blocked items.", "3803")
    other = _assume(q, "Headings shortened to fit.", "Sales")
    _drive(main.assumption_confirm_group(_Req(), [a1, a2], "3803"))
    st = {r["id"]: r["status"] for r in db.q("select id, status from decisions")}
    assert st[a1] == st[a2] == "confirmed" and st[other] == "open"
    note = db.one("select text from agent_notes where agent_id=?", (team["manager"],))["text"]
    assert "all 2" in note and "3803" in note
    # confirming twice changes nothing and says nothing more
    _drive(main.assumption_confirm_group(_Req(), [a1, a2], "3803"))
    assert db.one("select count(*) n from agent_notes where agent_id=?", (team["manager"],))["n"] == 1


def test_confirm_all_never_turns_assumptions_into_rules(team):
    a1 = _assume(team["sql_dev"], "Blank codes map to 00840.", "3803")
    _drive(main.assumption_confirm_group(_Req(), [a1], "3803"))
    assert not db.q("select 1 from lessons where kind='decision'")


def test_page_renders_pending_first_and_folds_low_risk(team):
    q = team["sql_dev"]
    _assume(q, "Blank codes map to 00840.", "3803")
    _assume(q, "VIP True means the dimension exists.", "3803", "medium")
    db.x("insert into approvals(agent_id,kind,title,summary,status,created) values(?,?,?,?,?,?)",
         (team["manager"], "general", "Fix 3803", "s", "pending", db.now()))
    db.x("insert into approvals(agent_id,kind,title,summary,status,created) values(?,?,?,?,?,?)",
         (team["manager"], "general", "Old one", "s", "approved", db.now()))
    rows = db.q("""select ap.*, a.name aname, a.emoji, null original, null working, null cstatus
                   from approvals ap join agents a on a.id=ap.agent_id""")
    open_ = db.q("select d.*, a.name aname, a.emoji from decisions d left join agents a on a.id=d.agent_id where status='open'")
    html = main.tpl.env.get_template("approvals.html").render(
        questions=[], waiting=[r for r in rows if r["status"] == "pending"],
        history=[r for r in rows if r["status"] != "pending"], groups=main._assumption_groups(open_),
        can=lambda role: True, user={"display": "Alex"}, agents=[], pending_count=0, path="/approvals",
        ix={"running": False}, modes=decisions.MODES, my_mode="autonomous", proposed_lessons=0)
    assert html.index("Fix 3803") < html.index("Choices the team made") < html.index("History")
    assert "Confirm all 2" in html and "1 worth a look" in html and "1 low-risk detail<" in html
    assert html.index("VIP True") < html.index("low-risk detail") < html.index("Blank codes")


def test_real_route_renders_waiting_approvals(team):
    """Through main.approvals + ctx(), which also sets its own `pending` (the menu badge count): the lists the page
    gets must not be overwritten by it."""
    from starlette.requests import Request
    _assume(team["sql_dev"], "VIP True means the dimension exists.", "3803", "medium")
    db.x("insert into approvals(agent_id,kind,title,summary,status,created) values(?,?,?,?,?,?)",
         (team["manager"], "general", "Fix 3803 aging", "s", "pending", db.now()))
    req = Request({"type": "http", "method": "GET", "path": "/approvals", "headers": [], "query_string": b"",
                   "server": ("127.0.0.1", 8700), "scheme": "http", "root_path": ""})
    req.state.user = {"id": 1, "display": "Alex", "username": "alex", "role": "admin", "autonomy": None}
    html = main.approvals(req).body.decode()
    assert "Fix 3803 aging" in html and "Nothing to approve right now" not in html
    assert "Confirm all 1" in html
