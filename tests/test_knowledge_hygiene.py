"""Team knowledge stays small and useful: one voice proposes lessons (the manager), near copies are refused, a fact
about one report only reaches tasks about that report, and finished assumptions stop being repeated to the human."""
import json

import pytest

from app import db, decisions, knowledge, orchestrator, seed

TRANSFER = ("For RMG, location 99999 holds internal transfers: exclude it from every sales and stock figure, or "
            "totals count the same goods twice.")


@pytest.fixture
def team():
    seed.seed()
    return {r["key"]: r["id"] for r in db.q("select id, key from agents")}


def route(agent_id, text):
    coro = orchestrator.route(agent_id, text, 0)
    with pytest.raises(StopIteration):
        coro.send(None)


def lesson(obj):
    return f"Done.\n```lesson\n{json.dumps(obj)}\n```\n"


def test_a_worker_suggests_and_the_manager_hears_it(team):
    route(team["sql_dev"], lesson({"text": "The item table has about 820,000 rows: filter item lookups by category first."}))
    assert db.q("select * from lessons where status='proposed'") == []
    note = db.one("select text from agent_notes where agent_id=? order by id desc", (team["manager"],))["text"]
    assert "suggests a lesson" in note and "820,000" in note


def test_a_reworded_copy_is_refused_but_an_improvement_replaces(team):
    first = knowledge.propose(TRANSFER, "*", source="agent")
    copy = "Exclude RMG location 99999 (internal transfers) from sales and stock figures, else goods are counted twice."
    with pytest.raises(ValueError, match=f"#{first}"):
        knowledge.propose(copy, "*", source="agent")
    better = knowledge.propose(copy + " Transfer orders show it as the in-transit code.", "*", source="agent", replaces=first)
    knowledge.decide(better, True, "Alex")
    assert db.one("select status from lessons where id=?", (first,))["status"] == "retired"


def test_different_lessons_on_one_topic_both_pass(team):
    knowledge.propose("Sales budget comes from Item Budget Entry with Budget Name S_ICAT; sum every row.", "*", source="agent")
    knowledge.propose("Division names are in the selected company's Division table, joined on Item Category.", "*", source="agent")


def test_one_report_lesson_only_comes_with_its_report(team):
    knowledge.propose("Test runs need P_Vendor set to an empty value because its default is not valid.", "tester",
                      source="human", status="active", report="2401")
    assert "P_Vendor" in knowledge.block("tester", "Re-test 2401 Sales Purchase and Stock for the second company")
    assert "P_Vendor" not in knowledge.block("tester", "Review the new stock age report")
    assert "P_Vendor" not in knowledge.block("tester", "Check report 24010")


def test_finished_assumptions_close_and_seen_ones_are_only_counted(team):
    m = team["manager"]
    a = decisions.assume({"topic": "Stock Age", "text": "Age counts from the posting date", "risk": "low"}, m)
    b = decisions.assume({"topic": "Stock Age", "text": "Buckets are 0-90, 91-180, 181-270, 271+", "risk": "low"}, m)
    first = decisions.delivery_text("Stock Age", mark=True)
    assert "posting date" in first and "0-90" in first
    c = decisions.assume({"topic": "Stock Age", "text": "Consignment stock is left out", "risk": "medium"}, m)
    again = decisions.delivery_text("Stock Age", mark=True)
    assert "Consignment" in again and "posting date" not in again and "+ 2 the human has already seen" in again

    db.x("insert into publications(server,file,title,status,created) values('x','f','Stock Age','live',?)", (db.now(),))
    assert decisions.tidy() == 3
    assert {r["status"] for r in db.q(f"select status from decisions where id in ({a},{b},{c})")} == {"closed"}


def test_old_assumptions_of_an_ended_chat_close(team):
    m = team["manager"]
    a = decisions.assume({"topic": "Candle buyers", "text": "Candles found by description", "risk": "low"}, m)
    assert decisions.tidy() == 0                                     # still fresh
    db.x("update decisions set created=? where id=?", (db.now() - 5 * 86400, a))
    assert decisions.tidy() == 1
    assert db.one("select status from decisions where id=?", (a,))["status"] == "closed"
