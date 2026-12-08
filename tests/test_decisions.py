"""Execution-first decision making (app/decisions.py + the orchestrator blocks): the team assumes low/medium-risk
gaps and keeps working, asks the human only when blocked or at high risk, never turns an unconfirmed assumption
into team knowledge, records the human's answers with their own words, and lists open items in every delivery."""
import json

import pytest

from app import db, decisions, knowledge, orchestrator, seed

TOPIC = "Stock Ageing by Brand"


@pytest.fixture
def team():
    seed.seed()
    ids = {r["key"]: r["id"] for r in db.q("select id, key from agents")}
    return ids


def route(agent_id, text):
    """Run orchestrator.route to completion without an event loop (on Windows the loop itself opens a socket pair,
    which the no-network fixture blocks). These blocks never suspend, so one send() finishes the coroutine."""
    coro = orchestrator.route(agent_id, text, 0)
    with pytest.raises(StopIteration):
        coro.send(None)


def block(kind, obj):
    return f"Working on it.\n```{kind}\n{json.dumps(obj)}\n```\n"


def msgs(agent_id):
    return [m["content"] for m in db.q("select content from messages where agent_id=? order by id", (agent_id,))]


def open_rows(kind):
    return db.q("select * from decisions where kind=? and status='open'", (kind,))


# ---------- the triage rule ----------
@pytest.mark.parametrize("d,kind,expected", [
    ({"risk": "low"}, "assumption", "assume"),
    ({"risk": "medium"}, "assumption", "assume"),
    ({}, "assumption", "assume"),                                                   # unknown risk = medium
    ({"risk": "high"}, "assumption", "refuse"),                                     # high risk is never assumed
    ({"risk": "low", "recommend": "thousands"}, "question", "assume"),              # not worth an interruption
    ({"risk": "medium", "recommend": "fiscal year"}, "question", "assume"),
    ({"risk": "medium"}, "question", "refuse"),                                     # no pick: decide it yourself
    ({"risk": "high", "why": "changes the totals; no report decides it"}, "question", "ask"),
    ({"risk": "low", "blocking": True, "why": "no data source holds budgets"}, "question", "ask"),
    ({"risk": "high"}, "question", "refuse"),                                       # must say why it can't be decided
    ({"risk": "HIGH", "why": "who may see salaries"}, "question", "ask"),
])
def test_triage(d, kind, expected):
    assert decisions.triage(d, kind)[0] == expected


# ---------- the manager's blocks ----------
def test_low_risk_assumption_is_recorded_and_work_continues(team):
    m = team["manager"]
    route(m, block("assumption", {"topic": TOPIC, "text": "Ageing buckets 0-30/31-60/61-90/90+ days",
                                  "risk": "low", "basis": "same as report 2131"}))
    (a,) = open_rows("assumption")
    assert a["topic"] == TOPIC and a["risk"] == "low" and a["basis"] == "same as report 2131"
    assert open_rows("question") == []


def test_high_risk_assumption_is_refused(team):
    m = team["manager"]
    route(m, block("assumption", {"topic": TOPIC, "text": "Consignment stock is excluded", "risk": "high"}))
    assert open_rows("assumption") == []
    assert any("can't be assumed" in c for c in msgs(m))


def test_non_blocking_question_becomes_an_assumption_not_an_interruption(team):
    m = team["manager"]
    route(m, block("question", {"topic": TOPIC, "text": "Show amounts in thousands or in full?",
                                "options": ["thousands", "full"], "recommend": "thousands", "risk": "low"}))
    assert open_rows("question") == []
    (a,) = open_rows("assumption")
    assert "thousands" in a["text"]


def test_blocking_question_is_asked_and_listed_for_delivery(team):
    m = team["manager"]
    route(m, block("question", {"topic": TOPIC, "text": "Should consignment stock be included?",
                                "options": ["include", "exclude"], "recommend": "exclude", "risk": "high",
                                "blocking": True, "why": "changes totals a lot; no existing report decides it"}))
    (q,) = open_rows("question")
    assert q["blocking"] == 1 and json.loads(q["options"]) == ["include", "exclude"] and q["recommend"] == "exclude"
    assert any("Keep working" in c for c in msgs(m))
    text = decisions.delivery_text(TOPIC)
    assert "QUESTIONS STILL WAITING" in text and "consignment" in text


def test_same_question_twice_is_not_duplicated(team):
    m = team["manager"]
    q = {"topic": TOPIC, "text": "Include consignment stock?", "risk": "high", "why": "changes the totals a lot"}
    route(m, block("question", q))
    route(m, block("question", q))
    assert len(open_rows("question")) == 1


def test_open_questions_are_capped(team):
    m = team["manager"]
    asks = ["Include consignment stock?", "Which companies are in scope?", "Who may see cost prices?",
            "Is stock in transit part of the total?"]
    assert len(asks) == decisions.MAX_OPEN_QUESTIONS + 1
    for text in asks:
        route(m, block("question", {"topic": TOPIC, "text": text,
                                    "risk": "high", "why": "nothing in the reports or data settles it"}))
    assert len(open_rows("question")) == decisions.MAX_OPEN_QUESTIONS
    assert any("already waiting" in c for c in msgs(m))


def test_team_member_questions_go_to_the_manager_not_the_human(team):
    m, s = team["manager"], team["sql_dev"]
    route(s, block("question", {"topic": TOPIC, "text": "Which cost: unit cost or last direct cost?",
                                "risk": "high", "blocking": True, "recommend": "unit cost",
                                "why": "two reports disagree"}))
    assert open_rows("question") == []                                   # nothing shown to the human
    notes = db.take_notes(m)
    assert notes and "needs a decision" in notes[0] and "unit cost" in notes[0]


def test_team_member_can_record_assumptions(team):
    route(team["designer"], block("assumption", {"topic": TOPIC, "text": "Sorted by brand, then by age",
                                                 "risk": "low", "basis": "house default"}))
    (a,) = open_rows("assumption")
    assert a["agent_id"] == team["designer"]


# ---------- assumptions are never knowledge ----------
def test_open_assumption_is_not_team_knowledge(team):
    m = team["manager"]
    route(m, block("assumption", {"topic": TOPIC, "text": "Stock ageing counts days from the last receipt date",
                                  "risk": "medium", "basis": "report 2131 does the same"}))
    for key in ("manager", "sql_dev", "designer"):
        assert "last receipt date" not in knowledge.block(key)
    assert knowledge.search("receipt date ageing") == []
    assert decisions.search("receipt date ageing") == []


def test_unconfirmed_assumption_cannot_be_proposed_as_a_lesson(team):
    m = team["manager"]
    text = "Stock ageing counts days from the last receipt date"
    route(m, block("assumption", {"topic": TOPIC, "text": text, "risk": "medium"}))
    route(m, block("lesson", {"text": text + " for every ageing report.", "for": ["sql_dev"]}))
    assert db.q("select * from lessons where text like '%receipt date%'") == []
    assert any("unconfirmed assumption" in c for c in msgs(m))
    with pytest.raises(ValueError, match="unconfirmed assumption"):
        knowledge.propose(text, "sql_dev", "", "agent")


def test_human_can_still_write_the_same_rule_directly(team):
    route(team["manager"], block("assumption", {"topic": TOPIC, "text": "Ageing from the last receipt date",
                                                "risk": "medium"}))
    lid = knowledge.propose("Ageing from the last receipt date", "*", "", "human", status="active", by="alex")
    assert db.one("select status from lessons where id=?", (lid,))["status"] == "active"


def test_confirm_as_team_rule_makes_an_active_decision_lesson(team):
    route(team["manager"], block("assumption", {"topic": TOPIC, "text": "Ageing counts from the last receipt date",
                                                "risk": "medium"}))
    (a,) = open_rows("assumption")
    d = decisions.confirm(a["id"], "alex", as_rule=True)
    assert d["status"] == "confirmed" and d["lesson_id"]
    lesson = db.one("select * from lessons where id=?", (d["lesson_id"],))
    assert lesson["status"] == "active" and lesson["kind"] == "decision" and lesson["source"] == "human"
    assert "(decision)" in knowledge.block("sql_dev") and "last receipt date" in knowledge.block("sql_dev")
    assert decisions.search("receipt date")[0]["status"] == "confirmed"


def test_plain_confirm_is_scoped_to_its_topic_not_a_global_rule(team):
    route(team["manager"], block("assumption", {"topic": TOPIC, "text": "Brand comes from the item's brand code",
                                                "risk": "low"}))
    (a,) = open_rows("assumption")
    decisions.confirm(a["id"], "alex")
    assert "brand code" not in knowledge.block("sql_dev")
    assert decisions.search("brand code")[0]["topic"] == TOPIC
    assert "brand code" in decisions.manager_context()                 # recent human decision, with its topic


# ---------- recording the human's answers ----------
def test_decision_needs_the_human_to_have_replied(team):
    m = team["manager"]
    route(m, block("question", {"topic": TOPIC, "text": "Include consignment stock?", "risk": "high",
                                "why": "changes totals a lot"}))
    (q,) = open_rows("question")
    route(m, block("decision", {"question_id": q["id"], "answer": "exclude"}))
    assert open_rows("question")                                       # the manager can't answer for the human
    assert any("hasn't replied" in c for c in msgs(m))

    db.add_message(m, "user", "Leave consignment stock out please", user="Alex")
    route(m, block("decision", {"question_id": q["id"], "answer": "exclude consignment stock"}))
    r = db.one("select * from decisions where id=?", (q["id"],))
    assert r["status"] == "answered" and r["answer"] == "exclude consignment stock"
    assert r["decided_by"] == "Alex" and r["evidence"] == "Leave consignment stock out please"


def test_assumption_confirmed_in_chat(team):
    m = team["manager"]
    route(m, block("assumption", {"topic": TOPIC, "text": "Default location is the main warehouse", "risk": "medium"}))
    (a,) = open_rows("assumption")
    db.add_message(m, "user", "yes the main warehouse is right", user="Alex")
    route(m, block("decision", {"assumption_id": a["id"], "status": "confirmed"}))
    r = db.one("select * from decisions where id=?", (a["id"],))
    assert r["status"] == "confirmed" and r["lesson_id"] is None      # confirming in chat never creates a rule


def test_only_the_manager_records_decisions(team):
    m, t = team["manager"], team["tester"]
    route(m, block("question", {"topic": TOPIC, "text": "Include consignment stock?", "risk": "high",
                                "why": "changes totals a lot"}))
    (q,) = open_rows("question")
    db.add_message(m, "user", "exclude it", user="Alex")
    route(t, block("decision", {"question_id": q["id"], "answer": "exclude"}))
    assert open_rows("question")


def test_decision_block_cannot_approve_an_approval(team):
    m = team["manager"]
    aid = db.x("insert into approvals(agent_id,kind,title,created,data) values(?,?,?,?,?)",
               (m, "report_live", "Go live", db.now(), json.dumps({"publication_id": 1})))
    db.add_message(m, "user", "go ahead", user="Alex")
    route(m, block("decision", {"approval_id": aid, "status": "confirmed"}))
    assert db.one("select status from approvals where id=?", (aid,))["status"] == "pending"


# ---------- delivery ----------
def test_manager_context_lists_open_items_and_is_empty_otherwise(team):
    assert decisions.manager_context() == ""
    route(team["manager"], block("assumption", {"topic": TOPIC, "text": "Ageing buckets of 30 days", "risk": "low"}))
    ctx = decisions.manager_context()
    assert "UNCONFIRMED ASSUMPTIONS" in ctx and "Ageing buckets of 30 days" in ctx
    assert len(ctx) < decisions.CONTEXT_CHARS + 100


def test_delivery_text_is_scoped_by_topic(team):
    m = team["manager"]
    route(m, block("assumption", {"topic": TOPIC, "text": "Ageing buckets of 30 days", "risk": "low"}))
    route(m, block("assumption", {"topic": "Other report", "text": "Fiscal year starts in April", "risk": "low"}))
    t = decisions.delivery_text(TOPIC)
    assert "30 days" in t and "April" not in t


def test_go_live_approval_warns_that_assumptions_stay_unconfirmed(team, fake_ssrs):
    m = team["manager"]
    pid = db.x("""insert into publications(server,file,title,test_path,status,final_folder,created)
                  values(?,?,?,?,?,?,?)""",
               ("main", "x.rdl", TOPIC, "/Test/TEST 1_" + TOPIC, "testing", "/Sales/All Companies", db.now()))
    route(m, block("assumption", {"topic": TOPIC, "text": "Ageing buckets of 30 days", "risk": "low"}))
    route(m, block("approval", {"kind": "report_live", "publication_id": pid, "title": "Go live"}))
    ap = db.one("select * from approvals where kind='report_live'")
    assert ap and ap["status"] == "pending"                            # go-live still needs the human
    assert "does NOT confirm" in ap["summary"] and "Ageing buckets of 30 days" in ap["summary"]


def test_rejected_assumptions_feed_the_weekly_retro(team):
    route(team["manager"], block("assumption", {"topic": TOPIC, "text": "Ageing buckets of 30 days", "risk": "low"}))
    (a,) = open_rows("assumption")
    decisions.reject(a["id"], "alex", "we use 0-90/91-180/180+")
    assert "REJECTED" in knowledge.retro_digest() and "0-90/91-180/180+" in knowledge.retro_digest()


# ---------- instructions ----------
def test_seeded_instructions_are_execution_first(team):
    p = {r["key"]: r["system_prompt"] for r in db.q("select key, system_prompt from agents")}
    assert "EXECUTION FIRST" in p["manager"] and p["manager"].count("EXECUTION FIRST") == 1
    assert "ask instead of guessing" not in "".join(p.values())
    assert "ASK the human (you may publish" not in p["manager"]
    for key in ("scout", "sql_dev", "designer", "tester", "analyst"):
        assert "DECIDING WITHOUT THE HUMAN" in p[key] and "EXECUTION FIRST" not in p[key]
    # the guardrails are still spelled out
    assert "copy-first" in p["manager"] and "human approvals for promotions and go-live" in p["manager"]


def test_seed_is_idempotent(team):
    before = {r["key"]: r["system_prompt"] for r in db.q("select key, system_prompt from agents")}
    seed.seed()
    after = {r["key"]: r["system_prompt"] for r in db.q("select key, system_prompt from agents")}
    assert before == after


def test_v13_rewrites_an_older_manager_prompt(team):
    m = team["manager"]
    old = (seed.OLD_ASK_LINE + "\n" + seed.V13_MANAGER[0][0])
    db.x("update agents set system_prompt=? where id=?", (old, m))
    db.x("delete from meta where k='seed_v13'")
    seed.seed()
    p = db.one("select system_prompt from agents where id=?", (m,))["system_prompt"]
    assert seed.OLD_ASK_LINE not in p and seed.V13_MANAGER[0][1] in p and "EXECUTION FIRST" in p
