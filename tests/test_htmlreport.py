"""HTML reports (optional type): settings checked against the RDL, page built safely, and the page always follows its
report through test, go-live and removal. Classic reports must not change at all."""
import asyncio
import json
import re
from datetime import datetime

import pytest

from app import config, db, htmlreport, orchestrator, pagecheck, publish, ssrs
from app.publish import PublishError

SERVER = config.PUBLISH_SERVER
TF = config.REPORT_SERVERS[SERVER]["test_folder"]
FINAL = "/Sales/31xx_Sales_Analysis/All Companies"
LIVE = FINAL + "/3105_Sales by Brand"
TITLE = "Sales Year vs Year by Item Category"
NS = "http://schemas.microsoft.com/sqlserver/reporting/2010/01/reportdefinition"


def tablix(name, detail, total=(), group="Details"):
    def cells(cs):
        return "".join(f'<TablixCell><CellContents><Textbox Name="{n}"><Paragraphs><Paragraph><TextRuns><TextRun><Value>{v}</Value>'
                       "</TextRun></TextRuns></Paragraph></Paragraphs></Textbox></CellContents></TablixCell>" for n, v in cs)
    return (f'<Tablix Name="{name}"><TablixBody><TablixRows><TablixRow><TablixCells>{cells(detail)}</TablixCells></TablixRow>'
            f"<TablixRow><TablixCells>{cells(total)}</TablixCells></TablixRow></TablixRows></TablixBody><TablixRowHierarchy>"
            f'<TablixMembers><TablixMember><Group Name="{group}"/></TablixMember><TablixMember/></TablixMembers></TablixRowHierarchy></Tablix>')


def simple(fields, name="tblMain", sums=(), prefix="D", **kw):
    return tablix(name, [(f"{prefix}{i}", f"=Fields!{f}.Value") for i, f in enumerate(fields, 1)],
                  [(f"T{prefix}{f}", f"=Sum(Fields!{f}.Value)") for f in sums], **kw)


def rdl_of(*tables, params=("P_Company", "P_Location"), hidden=()):
    ps = "".join(f'<ReportParameter Name="{p}"><DataType>String</DataType><Prompt>{p}</Prompt>'
                 f'{"<Hidden>true</Hidden>" if p in hidden else ""}</ReportParameter>' for p in (*params, *hidden))
    return (f'<Report xmlns="{NS}"><ReportSections><ReportSection><Body><ReportItems>{"".join(tables)}</ReportItems></Body>'
            f"</ReportSection></ReportSections><ReportParameters>{ps}</ReportParameters></Report>")


@pytest.fixture
def rdl(tmp_path):
    f = tmp_path / "r.rdl"
    f.write_text(rdl_of(simple(["Code", "Name", "Sales", "SalesLY"], sums=["Sales", "SalesLY"]),
                        simple(["Month", "Amount"], "tblMonths", ["Amount"], "M", group="MonthDetails"), hidden=("P_CompanyPath",)), encoding="utf-8")
    return f


def spec(**kw):
    return {"title": TITLE, "context": "{P_Company}", "now": "now", "before": "before", "beforeText": "at this point last year",
            "data": {"main": {"table": "tblMain", "columns": {"code": {"from": "Code", "type": "text"}, "name": {"from": "Name", "type": "text"},
                                                                "sales": {"from": "Sales", "type": "money"}, "ly": "SalesLY"}},
                     "months": {"table": "tblMonths", "columns": {"m": {"from": "Month", "type": "date"}, "a": "Amount"}}},
            "item": {"id": "code", "name": "name", "one": "category", "many": "categories"},
            "measures": [{"label": "Sales", "now": "sales", "before": "ly"}],
            "tiles": [{"label": "Change", "value": "change(sales, ly)", "type": "percent"}],
            "blocks": [{"type": "bridge"}, {"type": "trend", "data": "months", "x": "m", "lines": [{"value": "a", "label": "Sales"}]},
                       {"type": "table", "groups": [{"label": "Sales", "columns": [{"value": "sales", "label": "Now"}]}]}], **kw}


def errors(s, rdl):
    return [i["msg"] for i in htmlreport.check(s, rdl)[0] if i["level"] == "error"]


# ---------- settings ----------
def test_fields_resolve_to_report_cells_and_totals(rdl):
    issues, cfg = htmlreport.check(spec(), rdl)
    assert not [i for i in issues if i["level"] == "error"]
    main = cfg["data"]["main"]
    assert (main["element"], main["row"]) == ("tblMain", "Details")
    assert main["columns"]["sales"] == {"cell": "D3", "type": "money", "total": "TDSales"}
    assert cfg["data"]["months"]["row"] == "MonthDetails"


@pytest.mark.parametrize("change,says", [
    ({"colour": "red"}, "Unknown setting 'colour'"),
    ({"title": None}, "title is missing"),
    ({"context": "{P_Nope}"}, "not a parameter"),
    ({"context": "{P_CompanyPath}"}, "hidden parameter"),
    ({"measures": [{"label": "X", "now": "nope"}]}, "'nope' is not one of the columns"),
    ({"measures": [{"label": "X", "now": "name"}]}, "a figure is needed"),
    ({"tiles": [{"label": "X", "value": "sales;alert(1)"}]}, "not a calculation"),
    ({"tiles": "x"}, "must be a list"),
    ({"blocks": [{"type": "pie"}]}, "'pie' is not one of"),
    ({"blocks": [{"type": "bridge"}]}, "exactly one table"),
    ({"blocks": [{"type": "compare"}, {"type": "rank"}]}, "same items as another chart"),
    ({"blocks": [{"type": "bridge"}, {"type": "bridge"}]}, "there twice"),
    ({"measures": [{"label": "X", "now": "sales", "whole": "ly"}]}, "also needs 'wholeText'"),
    ({"measures": [{"label": "X", "now": "sales"}], "blocks": [{"type": "compare"}]}, "a part against its whole"),
    ({"before": None}, "also give 'now', 'before'"),
])
def test_mistakes_are_explained(rdl, change, says):
    assert any(says in e for e in errors(spec(**change), rdl)), errors(spec(**change), rdl)


def part_of_whole(**kw):
    """No comparison with last year: the part that needs attention against its whole."""
    buckets = [{"value": ["ly", "sales"], "label": "New"}, {"value": ["sales", "ly"], "label": "Old"}]
    return spec(measures=[{"label": "Old stock", "now": "sales", "whole": "ly", "wholeText": "all stock", "goodWhen": "down"},
                          {"label": "Old pieces", "now": "ly", "goodWhen": "down"}],
                blocks=[{"type": "bridge"}, {"type": "ageing", "buckets": buckets},
                        {"type": "scatter", "x": {"value": "ly", "label": "All"}, "size": "sales",
                         "y": {"value": "sales/ly", "label": "Share", "type": "percent", "goodWhen": "down"}},
                        spec()["blocks"][-1]], **kw)


def test_rich_charts_work_without_a_comparison(rdl):
    issues, cfg = htmlreport.check(part_of_whole(), rdl)
    assert issues == [] and cfg
    s = part_of_whole()
    s["blocks"][1]["buckets"][0]["value"] = ["ly"]
    assert any("one per measure" in e for e in errors(s, rdl))
    s["blocks"][1]["buckets"][0]["value"] = "ly"
    assert any("every bucket or no bucket" in e for e in errors(s, rdl))


def test_scatter_can_follow_the_measure(rdl):
    s = part_of_whole()
    s["blocks"][2].update(x={"value": ["ly", "sales"], "label": ["All value", "All pieces"], "type": ["money", "number"]}, size=["sales", "ly"])
    assert htmlreport.check(s, rdl)[0] == []
    s["blocks"][2]["size"] = ["sales"]
    assert any("one per measure" in e for e in errors(s, rdl))
    s["blocks"][2]["size"] = ["sales", "nope"]
    assert any("'nope' is not one of" in e for e in errors(s, rdl))


def test_a_page_of_look_alike_charts_is_pointed_out(rdl):
    s = part_of_whole()
    s["blocks"] = [s["blocks"][0], s["blocks"][1], s["blocks"][-1]]
    told = " ".join(i["msg"] for i in htmlreport.check(s, rdl)[0])
    assert "three different ones" in told and "stands alone" in told


def test_field_that_is_not_in_the_report_lists_the_ones_that_are(rdl):
    s = spec()
    s["data"]["main"]["columns"]["sales"]["from"] = "Budget"
    assert any("Fields in the table: Code, Name, Sales, SalesLY" in e for e in errors(s, rdl))


def test_main_figure_needs_a_total_in_the_report(tmp_path):
    f = tmp_path / "r.rdl"
    f.write_text(rdl_of(simple(["Code", "Name", "Sales", "SalesLY"]), simple(["Month", "Amount"], "tblMonths")), encoding="utf-8")
    assert any("can't prove its figures" in e for e in errors(spec(), f))


def test_the_guide_example_is_valid(tmp_path):
    doc = (config.LIBRARY_SRC / "HTML_REPORTS.md").read_text(encoding="utf-8")
    s = json.loads(re.search(r"```json\n(.*?)```", doc, re.S)[1])
    f = tmp_path / "r.rdl"
    figures = ["Quantity", "Value_0_90", "Value_91_180", "Value_Over_180", "StockValue"]
    f.write_text(rdl_of(simple(["BrandCode", "BrandName", *figures], sums=figures)), encoding="utf-8")
    assert htmlreport.check(s, f)[0] == []


# ---------- building ----------
def test_page_is_self_contained_and_settings_cannot_break_out(rdl, tmp_path):
    f = tmp_path / "x.page.json"
    evil = 'A </script><script>alert(1)</script> & "B"'
    f.write_text(json.dumps(spec(title=evil)), encoding="utf-8")
    page = htmlreport.build(f, rdl, "/AI_Test/x").decode()
    assert "%%" not in page and "<script>alert" not in page and "/AI_Test/x" in page
    assert not re.search(r'(src|href)="https?://', page)
    assert htmlreport.spec_of(page.encode())["title"] == evil
    assert htmlreport.spec_of(b"<html>someone else's page</html>") is None


def test_check_never_changes_the_saved_settings(rdl, tmp_path):
    f = tmp_path / "x.page.json"
    f.write_text(json.dumps(spec()), encoding="utf-8")
    assert htmlreport.spec_of(htmlreport.build(f, rdl, "/x")) == spec()


# ---------- publishing ----------
@pytest.fixture
def server(fake_ssrs):
    fake_ssrs.items.update({FINAL: "Folder", LIVE: "Report"})
    fake_ssrs.defs[LIVE] = b"<Report>live v1</Report>"
    return fake_ssrs


@pytest.fixture
def files(workspace, monkeypatch):
    """A report and its page settings. The house-style check has its own tests (test_publish.py)."""
    r, p = workspace / f"{TITLE}.rdl", workspace / f"{TITLE}.page.json"
    r.write_text(rdl_of(simple(["Code", "Name", "Sales", "SalesLY"], sums=["Sales", "SalesLY"]),
                        simple(["Month", "Amount"], "tblMonths", ["Amount"], "M", group="MonthDetails")), encoding="utf-8")
    p.write_text(json.dumps(spec()), encoding="utf-8")
    monkeypatch.setattr(publish.rdl, "lint", lambda *a: [])
    yield str(r), str(p)
    p.unlink(missing_ok=True)


def pub(files, **kw):
    return publish.publish_test(files[0], title=TITLE, final_folder=FINAL, page=files[1], **kw)


def test_html_report_is_published_beside_its_report(server, files):
    r = pub(files)
    assert r["test_link"].endswith(r["test_path"] + ".html")
    assert server.items[r["test_path"]] == "Report" and server.items[r["test_path"] + ".html"] == "Resource"
    assert f'"reportPath": "{r["test_path"]}"'.encode() in server.defs[r["test_path"] + ".html"]


def test_classic_report_never_gets_a_page(server, files):
    r = publish.publish_test(files[0], title=TITLE, final_folder=FINAL)
    assert r["test_link"] == f"https://reports.invalid{r['test_path']}"
    publish.go_live(r["publication_id"], by="x")
    assert not [c for c in server.calls if c[0] == "put_page" or c[-1].endswith(".html")]


def test_bad_settings_stop_before_anything_is_sent(server, files, workspace):
    (workspace / f"{TITLE}.page.json").write_text(json.dumps(spec(blocks=[])), encoding="utf-8")
    with pytest.raises(PublishError, match="exactly one table"):
        pub(files)
    assert server.calls == [] and not db.q("select * from publications")


def test_settings_outside_the_workspace_are_refused(server, files, tmp_path):
    f = tmp_path / "x.page.json"
    f.write_text(json.dumps(spec()), encoding="utf-8")
    with pytest.raises(PublishError, match="workspace"):
        pub((files[0], str(f)))


def test_refused_page_takes_the_test_report_with_it(server, files, monkeypatch):
    def no(*a, **k):
        raise ssrs.RSError("rsResourceTypeNotAllowed")
    monkeypatch.setattr(ssrs, "put_page", no)
    with pytest.raises(PublishError, match="may not accept HTML"):
        pub(files)
    assert not [p for p in server.items if p.startswith(TF + "/")]
    assert db.one("select status from publications")["status"] == "failed"


def test_go_live_moves_both(server, files):
    r = pub(files)
    publish.go_live(r["publication_id"], by="x")
    live = f"{FINAL}/3101_{TITLE}"
    assert server.items[live] == "Report" and server.items[live + ".html"] == "Resource"
    assert f'"reportPath": "{live}"'.encode() in server.defs[live + ".html"]
    assert not [p for p in server.items if p.startswith(TF + "/")]
    assert publish.link(publish.get(r["publication_id"])).endswith(live + ".html")


def test_failed_move_leaves_nothing_live(server, files, monkeypatch):
    r = pub(files)

    def no(*a):
        raise ssrs.RSError("denied")
    monkeypatch.setattr(ssrs, "move", no)
    with pytest.raises(ssrs.RSError):
        publish.go_live(r["publication_id"], by="x")
    assert not [p for p in server.items if p.startswith(FINAL + "/31") and p != LIVE]
    assert r["test_path"] in server.items


def test_remove_test_removes_both(server, files):
    publish.remove_test(pub(files)["publication_id"])
    assert not [p for p in server.items if p.startswith(TF + "/")]


def live_page(server, files):
    server.items[LIVE + ".html"] = "Resource"
    server.defs[LIVE + ".html"] = htmlreport.build(files[1], files[0], LIVE)


def test_fixing_a_live_report_brings_its_page_along(server, files, workspace):
    live_page(server, files)
    (workspace / f"{TITLE}.page.json").unlink()               # the team only has the fixed report
    r = publish.publish_test(files[0], replaces=LIVE)
    assert r["test_path"] + ".html" in server.items
    publish.go_live(r["publication_id"], by="x")
    p = publish.get(r["publication_id"])
    assert p["status"] == "live" and f'"reportPath": "{LIVE}"'.encode() in server.defs[LIVE + ".html"]
    assert not [x for x in server.items if x.startswith(TF + "/")]


def test_failed_page_puts_the_live_report_back(server, files, monkeypatch):
    live_page(server, files)
    r = publish.publish_test(files[0], replaces=LIVE)

    def no(*a, **k):
        raise ssrs.RSError("boom")
    monkeypatch.setattr(ssrs, "put_page", no)
    with pytest.raises(PublishError, match="put back"):
        publish.go_live(r["publication_id"], by="x")
    assert server.defs[LIVE] == b"<Report>live v1</Report>"
    assert publish.get(r["publication_id"])["status"] == "testing"


def test_a_strangers_html_file_is_never_overwritten(server, files):
    r = pub(files)
    server.items[f"{FINAL}/3101_{TITLE}.html"] = "Resource"
    server.defs[f"{FINAL}/3101_{TITLE}.html"] = b"<html>mine</html>"
    with pytest.raises(PublishError, match="refusing to overwrite"):
        publish.go_live(r["publication_id"], by="x")
    assert server.defs[f"{FINAL}/3101_{TITLE}.html"] == b"<html>mine</html>"


# ---------- the browser check ----------
def result(**kw):
    return {"ok": True, "problems": [], "warnings": [], "shots": [], "rows": 3, "checked": ["sales"], "seconds": 1.0, **kw}


def run(coro):
    """Drive a coroutine without an event loop (the loop needs a socket, which tests block)."""
    try:
        while True:
            coro.send(None)
    except StopIteration as e:
        return e.value


@pytest.fixture
def agent(monkeypatch):
    async def direct(f, *a, **k):
        return f(*a, **k)
    monkeypatch.setattr(asyncio, "to_thread", direct)
    notes = []
    monkeypatch.setattr(db, "note", lambda aid, text, **k: notes.append(text))
    return notes


@pytest.mark.parametrize("res,given", [(result(), True), (result(ok=False, problems=["Totals differ"]), False)])
def test_link_is_only_given_when_the_page_passes(server, files, agent, monkeypatch, res, given):
    monkeypatch.setattr(pagecheck, "run", lambda *a, **k: dict(res))
    run(orchestrator._publish({"id": 1}, {"file": files[0], "page": files[1], "title": TITLE, "final_folder": FINAL,
                                          "test_params": [{"P_Company": "NORTH"}]}))
    assert ("Test link:" in agent[-1]) is given
    assert given or "Totals differ" in agent[-1]


def test_designer_looks_once_then_the_link_is_handed_over(server, files, agent, monkeypatch):
    monkeypatch.setattr(pagecheck, "run", lambda *a, **k: result())
    first = run(orchestrator._publish({"id": 1}, {"file": files[0], "page": files[1], "title": TITLE, "final_folder": FINAL}))
    again = run(orchestrator._publish({"id": 1}, {"publication_id": 1, "file": files[0], "page": files[1]}))
    assert first == orchestrator._LOOK and again == orchestrator._HAND_OVER


def test_classic_publish_never_opens_a_browser(server, files, agent):
    assert run(orchestrator._publish({"id": 1}, {"file": files[0], "title": TITLE, "final_folder": FINAL})) is None   # pagecheck.run is blocked
    assert "Test link:" in agent[-1] and "HTML" not in agent[-1]


def test_a_refused_or_failed_classic_publish_wakes_the_manager(server, files, agent, monkeypatch):
    refused = run(orchestrator._publish({"id": 1}, {"file": files[0], "title": TITLE, "final_folder": "/Nowhere/31xx_X"}))
    assert refused == orchestrator._REFUSED and "refused" in agent[-1]
    monkeypatch.setattr(publish, "smoke", lambda pid, tp=None: [{"params": {}, "ok": False, "detail": "Login failed",
                                                                 "secs": 1}])
    failed = run(orchestrator._publish({"id": 1}, {"file": files[0], "title": TITLE, "final_folder": FINAL}))
    assert failed == orchestrator._FAILED and "FAILED" in agent[-1] and "Login failed" in agent[-1]


def test_a_used_number_can_be_shared_only_when_the_human_approves(server, files, agent, monkeypatch):
    from app import numbering
    monkeypatch.setattr(numbering, "used_numbers", lambda: {"3150": {"share:3150_Branch Stock Count_WEST.rdl"}})
    said = []
    monkeypatch.setattr(db, "add_message", lambda aid, role, text, **k: said.append(text))
    monkeypatch.setattr(orchestrator, "spawn", lambda coro: coro.close())
    block = {"file": files[0], "title": TITLE, "number": "3150", "final_folder": FINAL}
    assert run(orchestrator._publish({"id": 1}, block)) is None
    assert "already used" in agent[-1] and said[-1].startswith("🔔 Approval #")
    ap = db.one("select * from approvals where kind='share_number' order by id desc")
    assert ap["status"] == "pending" and "3150" in ap["title"]
    run(orchestrator._publish({"id": 1}, block))                 # asking again does not pile up approvals
    assert db.one("select count(*) n from approvals where kind='share_number'")["n"] == 1 and "waiting" in agent[-1]
    orchestrator._approval({"id": 1, "can_delegate": 1}, {"kind": "share_number", "title": "x"})   # agents can't raise it
    assert "only the human" in said[-1] and db.one("select count(*) n from approvals where kind='share_number'")["n"] == 1
    run(orchestrator.decide(ap["id"], True, by="human"))
    assert numbering.check_number("3150", TITLE + "_NORTH")["ok"] and not numbering.check_number("3150", "Other Thing")["ok"]
    monkeypatch.setattr(publish, "smoke", lambda pid, tp=None: [{"params": {}, "ok": True, "detail": "ok", "secs": 1}])
    run(orchestrator._publish({"id": 1}, block))
    assert "Test link:" in agent[-1]


def test_our_own_page_checks_are_not_counted_as_test_runs(server, files, monkeypatch):
    monkeypatch.setattr(pagecheck, "run", lambda *a, **k: result())
    pid = pub(files)["publication_id"]
    publish.check_page(pid, {})
    p, row = publish.get(pid), ["", "", datetime.now(), "rsSuccess", 1, 1, "XML"]
    assert publish._own_check(p, row)
    row[2] = datetime(2020, 1, 1)
    assert not publish._own_check(p, row)


def test_no_browser_means_not_checked_not_passed(monkeypatch):
    monkeypatch.undo()
    monkeypatch.setattr(pagecheck, "browser", lambda: None)
    r = pagecheck.run("http://reports.invalid/x")
    assert not r["ok"] and "no Edge or Chrome" in r["problems"][0]


def test_test_parameters_become_the_page_link():
    assert pagecheck.fragment({"P_A": "x y", "P_B": ["1", "2"], "P_C": None}) == "P_A=x+y&P_B=1&P_B=2"


# ---------- the team's instructions ----------
def test_team_learns_about_html_reports_once():
    from app import seed
    seed.run() if hasattr(seed, "run") else seed.seed()
    for key in ("manager", "designer", "sql_dev", "tester"):
        p = db.one("select system_prompt p from agents where key=?", (key,))["p"]
        assert p.count("HTML REPORTS (optional") == 1
    assert "HTML REPORTS" not in db.one("select system_prompt p from agents where key='scout'")["p"]


def test_the_classic_view_of_an_html_report_is_tables_only(rdl):
    said = lambda: " ".join(i["msg"] for i in htmlreport.check(spec(), rdl)[0])  # noqa: E731
    assert "classic view" not in said()
    rdl.write_text(rdl.read_text(encoding="utf-8").replace("</ReportItems>", '<Chart Name="c1"></Chart></ReportItems>', 1),
                   encoding="utf-8")
    assert "Remove the charts from the RDL" in said()
