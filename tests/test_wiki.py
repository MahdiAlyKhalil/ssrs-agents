"""Team wiki: knowledge is organised in pages and sections. Agents carry only the index (plus core lessons and
report notes) and read sections on demand; an approved lesson is merged into its section, with history for undo."""
import json

import pytest

from app import db, knowledge, mcp_tools, orchestrator, seed, wiki

STOCK = "Stock as at a past date needs SUM(Quantity) up to that date; Remaining Quantity is today's state only."


@pytest.fixture
def team():
    seed.seed()
    for t in ("wiki_history", "wiki_sections", "wiki_pages"):
        db.x(f"delete from {t}")
    db.x("delete from lessons")
    wiki.create_page("data-model", "Data model", "where the numbers come from", "analyst,sql_dev,tester")
    wiki.add_section("data-model", "Stock", "- Consignment stock (CONSG) carries large negative open entries.",
                     "stock, ageing, inventory")
    wiki.create_page("workflow", "Team workflow", "how the team works")
    wiki.add_section("workflow", "Briefing", "- Put companies, dates and columns in the first brief.")
    return {r["key"]: r["id"] for r in db.q("select id, key from agents")}


def route(agent_id, text):
    coro = orchestrator.route(agent_id, text, 0)
    with pytest.raises(StopIteration):
        coro.send(None)


def test_agents_get_the_index_and_pointers_not_the_whole_wiki(team):
    b = knowledge.block("sql_dev", "Build a stock ageing report for NORTH")
    assert "TEAM WIKI" in b and "data-model: Data model" in b and "Sections: Stock" in b
    assert "Related to this task: data-model → Stock" in b
    assert "CONSG" not in b                                   # the content itself is read on demand
    assert "data-model" not in knowledge.block("designer", "stock")   # page is not for the designer


def test_the_manager_without_tools_gets_its_pages_and_the_related_sections_inline(team):
    db.x("update wiki_pages set agents='manager,designer' where slug='workflow'")
    b = knowledge.block("manager", "a stock report for NORTH")
    assert "Put companies, dates and columns in the first brief." in b          # its own page, in full
    assert "CONSG" not in b                                                      # data-model is not for the manager
    db.x("update wiki_pages set agents='*' where slug='data-model'")
    assert "CONSG" in knowledge.block("manager", "a stock report for NORTH")     # related to the task
    assert "CONSG" not in knowledge.block("manager", "a sales report")
    assert "read_wiki" not in knowledge.block("manager", "")


def test_reading_a_section_counts_and_unknown_names_list_the_options(team):
    r = wiki.read("data-model", "stock")
    assert "CONSG" in r["text"] and r["text"].startswith("## Stock")
    assert db.one("select reads from wiki_sections where title='Stock'")["reads"] == 1
    assert "Sections: Stock" in wiki.read("data-model", "Budget")["error"]
    assert "data-model" in mcp_tools.call("read_wiki", {"page": "nope"})["error"]
    hits = mcp_tools.call("search_knowledge", {"query": "consignment"})["wiki"]
    assert hits and hits[0]["section"] == "Stock"


def test_an_approved_lesson_is_merged_into_its_section_with_history(team):
    lid = knowledge.propose(STOCK, "*", source="agent", page="data-model", section="Stock")
    pv = wiki.preview(db.one("select * from lessons where id=?", (lid,)))
    assert "CONSG" in pv["before"] and STOCK in pv["after"]
    r = knowledge.decide(lid, True, "human")
    assert r["status"] == "merged" and r["where"] == "data-model → Stock"
    body = db.one("select body from wiki_sections where title='Stock'")["body"]
    assert f"- {STOCK} [L{lid}]" in body and "CONSG" in body
    assert "Stock as at" not in knowledge.block("sql_dev", "")       # merged lessons are not in every prompt
    h = wiki.history(db.one("select id from wiki_sections where title='Stock'")["id"])
    assert h[0]["lesson_id"] == lid and STOCK not in h[0]["before"]


def test_replace_new_section_and_bad_targets(team):
    old = "- Consignment stock (CONSG) carries large negative open entries."
    better = "- Consignment stock (CONSG) carries large negative open entries: exclude CONSG from stock totals."
    lid = knowledge.propose(better, "*", source="agent", page="data-model", section="Stock", action="replace", old_text=old)
    knowledge.decide(lid, True, "human")
    body = db.one("select body from wiki_sections where title='Stock'")["body"]
    assert "exclude CONSG" in body and body.count("Consignment") == 1
    with pytest.raises(ValueError, match="old_text"):
        knowledge.propose("Something new about stock values and dates.", "*", source="agent", page="data-model",
                          section="Stock", action="replace", old_text="not in the section")
    with pytest.raises(ValueError, match="Sections: Stock"):
        knowledge.propose("Budget rows are revisions: sum every row.", "*", source="agent", page="data-model",
                          section="Budget")
    lid = knowledge.propose("Budget rows are revisions: sum every row.", "*", source="agent", page="data-model",
                            section="Budget", action="new_section")
    knowledge.decide(lid, True, "human")
    assert wiki.read("data-model", "Budget")["text"].startswith("## Budget\n- Budget rows")


def test_what_the_wiki_already_says_is_refused(team):
    with pytest.raises(ValueError, match="data-model → Stock"):
        knowledge.propose("CONSG consignment stock carries large negative open entries in the ledger.", "*",
                          source="agent", page="data-model", section="Stock")


def test_core_lessons_stay_in_every_prompt_and_come_first(team):
    a = knowledge.propose("An older agent lesson for everyone about naming reports.", "*", source="agent", status="active")
    lid = knowledge.propose("UAE means the five companies NORTH, SOUTH, EAST, WEST and CO1.", "*", source="agent",
                            page="workflow", section="Briefing")
    knowledge.decide(lid, True, "human", core=True)
    rows = knowledge.for_agent("designer")
    assert [r["id"] for r in rows][:2] == [lid, a] and rows[0]["status"] == "active"
    assert "UAE means" in knowledge.block("designer", "")
    assert "UAE means" not in db.one("select body from wiki_sections where title='Briefing'")["body"]


def test_the_manager_proposes_for_a_page_and_workers_suggestion_carries_it(team):
    route(team["manager"], "Done.\n```lesson\n" + json.dumps({"text": STOCK, "page": "data-model", "section": "Stock"})
          + "\n```\n")
    r = db.one("select * from lessons where status='proposed'")
    assert r["page"] == "data-model" and r["section"] == "Stock" and r["action"] == "add"
    db.x("delete from lessons")
    route(team["sql_dev"], "Done.\n```lesson\n" + json.dumps({"text": "Use the indexed view for inventory value per item.",
                                                              "page": "data-model", "section": "Stock"}) + "\n```\n")
    note = db.one("select text from agent_notes where agent_id=? order by id desc", (team["manager"],))["text"]
    assert "Suggested place: data-model → Stock" in note


def test_upkeep_flags_big_pages_and_unread_sections(team, monkeypatch):
    monkeypatch.setattr(wiki, "PAGE_CHARS", 40)
    assert {b["page"] for b in wiki.oversize()} == {"data-model", "workflow"}
    old = db.now() - 100 * 86400
    db.x("update wiki_sections set updated=?, last_read=null", (old,))
    assert {s["title"] for s in wiki.stale()} == {"Stock", "Briefing"}
    assert "nobody read" in wiki.upkeep_text() and "over the size limit" in wiki.upkeep_text()


def test_team_instructions_point_to_the_wiki():
    seed.seed()
    for key in ("manager", "sql_dev", "designer"):
        p = db.one("select system_prompt p from agents where key=?", (key,))["p"]
        assert "TEAM WIKI sections the task touches" in p
    assert '"page": "<wiki page>"' in db.one("select system_prompt p from agents where key='sql_dev'")["p"]
    assert '"action": "add"' in db.one("select system_prompt p from agents where key='manager'")["p"]


def test_replace_works_on_whole_lines_and_ignores_line_endings_and_tags(team):
    sid = db.one("select id from wiki_sections where title='Stock'")["id"]
    wiki.edit_section(sid, "- Dates are UTC on the server. [L3]\r\n- Consignment stock (CONSG) carries large negative "
                           "open entries.\r\n", by="human")
    assert "\r" not in db.one("select body from wiki_sections where id=?", (sid,))["body"]
    with pytest.raises(ValueError, match="whole line"):     # a part of a line is not a line
        knowledge.propose("Dates are local time on the server, not UTC.", "*", source="agent", page="data-model",
                          section="Stock", action="replace", old_text="UTC")
    with pytest.raises(ValueError, match="whole line"):
        knowledge.propose("Dates are local time on the server, not UTC.", "*", source="agent", page="data-model",
                          section="Stock", action="replace", old_text="   ")
    lid = knowledge.propose("Dates are local time on the server, not UTC.", "*", source="agent", page="data-model",
                            section="Stock", action="replace", old_text="Dates are UTC on the server.\r\n")
    knowledge.decide(lid, True, "human")
    body = db.one("select body from wiki_sections where id=?", (sid,))["body"]
    assert body.splitlines()[0] == f"- Dates are local time on the server, not UTC. [L{lid}]"
    assert "[L3]" not in body and "CONSG" in body


def test_a_second_approval_changes_nothing(team):
    lid = knowledge.propose(STOCK, "*", source="agent", page="data-model", section="Stock")
    knowledge.decide(lid, True, "human")
    knowledge.decide(lid, True, "human")
    assert db.one("select body from wiki_sections where title='Stock'")["body"].count("Stock as at") == 1
    lid = knowledge.propose("Budget rows are revisions: sum every row of a budget.", "*", source="agent")
    with pytest.raises(ValueError, match="where it goes"):
        knowledge.decide(lid, True, "human", need_place=True)
    assert db.one("select status from lessons where id=?", (lid,))["status"] == "proposed"


def test_new_section_needs_a_new_title_and_add_names_the_section_it_found(team):
    wiki.add_section("data-model", "Dates and times", "- Server dates are local time.")
    lid = knowledge.propose("Fiscal dates start in April for every company.", "*", source="agent", page="data-model",
                            section="Dates", action="new_section")       # not refused just because "Dates and times" exists
    assert db.one("select section from lessons where id=?", (lid,))["section"] == "Dates"
    lid = knowledge.propose("Posting dates may be in the future for planned entries.", "*", source="agent",
                            page="data-model", section="dates and")
    assert db.one("select section from lessons where id=?", (lid,))["section"] == "Dates and times"


def test_undo_steps_back_and_deleted_sections_come_back(team):
    sid = db.one("select id from wiki_sections where title='Stock'")["id"]
    first = db.one("select body from wiki_sections where id=?", (sid,))["body"]
    wiki.edit_section(sid, "- two", title="Stock levels", keywords="stock", by="human")
    lid = knowledge.propose(STOCK, "*", source="agent", page="data-model", section="Stock levels")
    knowledge.decide(lid, True, "human")
    wiki.undo(sid, "human")                                   # takes back the merge
    assert db.one("select body from wiki_sections where id=?", (sid,))["body"] == "- two"
    assert db.one("select status from lessons where id=?", (lid,))["status"] == "proposed"
    wiki.undo(sid, "human")                                   # and then the edit (not a redo of the merge)
    s = db.one("select * from wiki_sections where id=?", (sid,))
    assert (s["body"], s["title"], s["keywords"]) == (first, "Stock", "stock, ageing, inventory")
    with pytest.raises(ValueError, match="Nothing to undo"):
        wiki.undo(sid, "human")
    wiki.delete_section(sid, "human")
    gone = wiki.deleted()
    assert gone and gone[0]["section_id"] == sid
    wiki.restore(gone[0]["id"], "human")
    assert wiki.read("data-model", "Stock")["text"].startswith("## Stock\n- Consignment")
    assert not wiki.deleted()


def test_inline_sections_are_not_counted_as_reads_and_odd_titles_get_a_slug(team):
    db.x("update wiki_pages set agents='*'")
    knowledge.block("manager", "a stock report")
    assert db.one("select reads from wiki_sections where title='Stock'")["reads"] == 0
    pid = wiki.create_page("", "تقارير", "")
    assert wiki.page(pid)["slug"].startswith("page-")
