"""app/publish.py state machine (report server faked in memory):
test folder only, never overwrite, validated RDL, house style for new reports, numbers reserved,
go-live only from 'testing', backup BEFORE replacing a live report."""
import pytest

from app import config, db, publish
from app.publish import PublishError

SERVER = config.PUBLISH_SERVER
TF = config.REPORT_SERVERS[SERVER]["test_folder"]
FINAL = "/Sales/31xx_Sales_Analysis/All Companies"
LIVE = FINAL + "/3105_Sales by Brand"


@pytest.fixture
def rdl_file(workspace, template_xml):
    f = workspace / "Sales Year vs Year by Item Category.rdl"
    f.write_text(template_xml, encoding="utf-8")
    return f


@pytest.fixture
def server(fake_ssrs):
    fake_ssrs.items[FINAL] = "Folder"
    fake_ssrs.items[LIVE] = "Report"
    fake_ssrs.defs[LIVE] = b"<Report>live v1</Report>"
    return fake_ssrs


def new_pub(rdl_file, **kw):
    return publish.publish_test(str(rdl_file), title=kw.pop("title", "Sales Year vs Year by Item Category"),
                                final_folder=kw.pop("final_folder", FINAL), **kw)


# ---------- _in_test: the one gate every write path uses ----------
@pytest.mark.parametrize("path,ok", [
    (f"{TF}/3101_Report", True),
    (f"{TF.upper()}/3101_Report", True),               # SSRS paths are case-insensitive
    (f"{TF}/Sub/3101_Report", False),                  # only direct children
    (f"{TF}", False),
    (f"{TF}x/3101_Report", False),                     # sibling folder sharing the prefix
    (LIVE, False),
])
def test_in_test_folder(path, ok):
    assert publish._in_test(SERVER, path) is ok


@pytest.fixture
def no_test_folder(monkeypatch):
    """A server whose test folder is not configured."""
    other = next(s for s in config.REPORT_SERVERS if s != SERVER)
    monkeypatch.setitem(config.REPORT_SERVERS, other, {**config.REPORT_SERVERS[other], "test_folder": None})
    return other


def test_every_server_has_a_test_folder():
    assert all(c["test_folder"] == "/AI_Test" for c in config.REPORT_SERVERS.values())


def test_server_without_test_folder_never_counts_as_test(no_test_folder):
    assert publish._in_test(no_test_folder, "/anything/x") is False


# ---------- publish_test ----------
def test_new_report_goes_to_test_folder_with_reserved_number(server, rdl_file):
    r = new_pub(rdl_file)
    assert r["test_path"] == f"{TF}/3101_Sales Year vs Year by Item Category"
    assert server.calls[0] == ("create_report", r["test_path"])
    assert db.one("select status from publications where id=?", (r["publication_id"],))["status"] == "testing"
    assert db.one("select number from report_numbers where publication_id=?", (r["publication_id"],))["number"] == "3101"
    assert not any(c[0] in ("set_definition", "move", "delete") for c in server.calls)   # nothing live touched


def test_file_outside_workspace_refused(server, tmp_path, template_xml):
    f = tmp_path / "elsewhere.rdl"
    f.write_text(template_xml, encoding="utf-8")
    with pytest.raises(PublishError, match="workspace"):
        new_pub(f)
    assert server.calls == []


def test_non_rdl_refused(server, workspace):
    f = workspace / "notes.txt"
    f.write_text("hi")
    with pytest.raises(PublishError, match=".rdl"):
        new_pub(f)


def test_validator_errors_block_publish(server, workspace, template_xml):
    f = workspace / "broken.rdl"
    f.write_text(template_xml.replace("Fields!Item_No.Value", "Fields!Nope.Value"), encoding="utf-8")
    with pytest.raises(PublishError, match="Validator errors"):
        new_pub(f)
    assert server.calls == []


def test_house_style_required_for_new_reports_only(server, workspace, template_xml):
    f = workspace / "Off Style.rdl"
    f.write_text(template_xml.replace("Tahoma", "Comic Sans MS"), encoding="utf-8")
    with pytest.raises(PublishError, match="House style"):
        new_pub(f)
    # the same file as a change to an EXISTING report is allowed: style is advice only there
    r = publish.publish_test(str(f), replaces=LIVE)
    assert r["test_path"] == f"{TF}/3105_Sales by Brand (TEST {r['publication_id']})"


def test_a_copy_of_an_existing_report_for_another_company_keeps_its_look(server, workspace, template_xml,
                                                                         monkeypatch):
    from app import numbering
    monkeypatch.setattr(numbering, "companies", lambda: {"NORTH", "SOUTH"})
    monkeypatch.setattr(numbering, "used_numbers", lambda: {
        "3105": {f"{SERVER}:{FINAL}/3105_Ledger Journals_QX2", "reserved:3105_Ledger Journals_QX2"},
        "3106": {"reserved:3106_Stock Count_NORTH", f"{SERVER}:{TF}/3106_Stock Count_NORTH"}})
    f = workspace / "Old Look.rdl"
    f.write_text(template_xml.replace("Tahoma", "Comic Sans MS"), encoding="utf-8")
    r = new_pub(f, title="3105_Ledger Journals_SOUTH")              # another company's version exists: a copy
    assert r["test_path"] == f"{TF}/3105_Ledger Journals_SOUTH"
    assert any("Copy of the existing report" in w for w in r["warnings"])
    publish.update_test(r["publication_id"], str(f))              # fixing the test copy doesn't restyle it either
    with pytest.raises(PublishError, match="House style"):         # only reserved/test versions: still a new report
        new_pub(f, title="3106_Stock Count_SOUTH")


def test_an_excel_export_report_may_be_wider_than_the_page(server, workspace, template_xml):
    import re
    wide = re.sub(r"(</Body>\s*)<Width>[^<]+</Width>", r"\1<Width>120cm</Width>", template_xml)
    f = workspace / "Wide Export.rdl"
    f.write_text(wide, encoding="utf-8")
    with pytest.raises(PublishError, match="page width"):
        new_pub(f, title="Wide Export")
    r = new_pub(f, title="Wide Export", export_only=True)
    assert db.one("select export_only from publications where id=?", (r["publication_id"],))["export_only"] == 1
    publish.update_test(r["publication_id"], str(f))              # still advice when the test copy is fixed


def test_a_page_over_the_servers_160_inch_limit_is_an_error(workspace, template_xml):
    import re
    from app import rdl
    f = workspace / "Too Wide.rdl"
    f.write_text(re.sub(r"<PageWidth>[^<]+</PageWidth>", "<PageWidth>410cm</PageWidth>", template_xml), encoding="utf-8")
    assert any(i["code"] == "page-too-wide" and i["level"] == "error" for i in rdl.lint(str(f)))


def test_bad_title_refused(server, rdl_file):
    with pytest.raises(PublishError, match="naming rules"):
        new_pub(rdl_file, title="Sales_Report_Copy")


def test_final_folder_must_exist(server, rdl_file):
    with pytest.raises(PublishError, match="does not exist"):
        new_pub(rdl_file, final_folder="/Sales/32xx_Nowhere")


def test_never_overwrites_an_existing_test_item(server, rdl_file):
    server.items[f"{TF}/3101_Sales Year vs Year by Item Category"] = "Report"
    with pytest.raises(PublishError, match="refusing to overwrite"):
        new_pub(rdl_file)
    assert db.one("select status from publications")["status"] == "failed"
    assert not any(c[0] == "create_report" for c in server.calls)


def test_replacement_must_target_a_live_report(server, rdl_file):
    with pytest.raises(PublishError, match="(not an existing|does not exist as a) live report"):
        publish.publish_test(str(rdl_file), replaces=FINAL + "/9999_Missing")
    server.items[f"{TF}/3101_X"] = "Report"
    with pytest.raises(PublishError, match="(not an existing|does not exist as a) live report"):
        publish.publish_test(str(rdl_file), replaces=f"{TF}/3101_X")       # a test item is not "live"


def test_server_without_test_folder_refuses(server, rdl_file, no_test_folder):
    with pytest.raises(PublishError, match="no test folder"):
        publish.publish_test(str(rdl_file), title="Sales Year vs Year by Item Category", server=no_test_folder)


# ---------- go_live ----------
def test_go_live_moves_new_report_to_final_folder(server, rdl_file):
    pid = new_pub(rdl_file)["publication_id"]
    publish.go_live(pid, by="approver")
    target = f"{FINAL}/3101_Sales Year vs Year by Item Category"
    assert ("move", f"{TF}/3101_Sales Year vs Year by Item Category", target) in server.calls
    row = db.one("select * from publications where id=?", (pid,))
    assert row["status"] == "live" and row["final_path"] == target and row["moved_by"] == "approver"


def test_go_live_backs_up_live_definition_before_replacing(server, rdl_file):
    pid = publish.publish_test(str(rdl_file), replaces=LIVE)["publication_id"]
    publish.go_live(pid, by="approver")
    order = [c for c in server.calls if c[0] in ("get_definition", "set_definition", "delete")]
    assert order[0] == ("get_definition", LIVE)                  # 1. read live for the backup
    assert order.index(("set_definition", LIVE)) > 0             # 2. only then replace
    assert order[-1][0] == "delete" and publish._in_test(SERVER, order[-1][1])   # 3. delete the TEST copy only
    backup = db.one("select live_backup from publications where id=?", (pid,))["live_backup"]
    assert open(backup, "rb").read() == b"<Report>live v1</Report>"
    assert str(config.AI_REPLACED) in backup


@pytest.mark.parametrize("status", ["live", "removed", "failed", "publishing"])
def test_go_live_only_from_testing(server, rdl_file, status):
    pid = new_pub(rdl_file)["publication_id"]
    db.x("update publications set status=? where id=?", (status, pid))
    with pytest.raises(PublishError, match="not waiting in test"):
        publish.go_live(pid)


def test_go_live_refuses_tampered_test_path(server, rdl_file):
    pid = new_pub(rdl_file)["publication_id"]
    db.x("update publications set test_path=? where id=?", (LIVE, pid))
    with pytest.raises(PublishError, match="not inside the test folder"):
        publish.go_live(pid)
    assert not any(c[0] in ("move", "set_definition", "delete") for c in server.calls)


def test_go_live_never_overwrites_target(server, rdl_file):
    pid = new_pub(rdl_file)["publication_id"]
    server.items[f"{FINAL}/3101_Sales Year vs Year by Item Category"] = "Report"
    with pytest.raises(PublishError, match="refusing to overwrite"):
        publish.go_live(pid)


def test_go_live_without_final_folder_asks_the_human(server, rdl_file):
    pid = publish.publish_test(str(rdl_file), title="Sales Year vs Year by Item Category")["publication_id"]
    with pytest.raises(PublishError, match="No final folder"):
        publish.go_live(pid)


def test_go_live_to_other_range_gets_a_fresh_number(server, rdl_file):
    other = "/Sales/32xx_Margins/All Companies"
    server.items[other] = "Folder"
    pid = new_pub(rdl_file)["publication_id"]
    publish.go_live(pid, final_folder=other)
    assert db.one("select number from publications where id=?", (pid,))["number"] == "3201"
    assert {r["number"] for r in db.q("select number from report_numbers")} == {"3101", "3201"}   # 3101 stays retired


# ---------- update_test / remove_test / smoke ----------
def test_update_test_only_touches_the_test_copy(server, rdl_file):
    r = new_pub(rdl_file)
    publish.update_test(r["publication_id"], str(rdl_file))
    assert ("set_definition", r["test_path"]) in server.calls
    assert ("set_definition", LIVE) not in server.calls


def test_update_test_refuses_live_publication(server, rdl_file):
    pid = new_pub(rdl_file)["publication_id"]
    publish.go_live(pid)
    with pytest.raises(PublishError, match="no test copy"):
        publish.update_test(pid, str(rdl_file))


def test_update_test_refuses_tampered_path(server, rdl_file):
    pid = new_pub(rdl_file)["publication_id"]
    db.x("update publications set test_path=? where id=?", (LIVE, pid))
    with pytest.raises(PublishError, match="only reports inside the test folder"):
        publish.update_test(pid, str(rdl_file))


def test_remove_test_deletes_only_test_items(server, rdl_file):
    r = new_pub(rdl_file)
    publish.remove_test(r["publication_id"], by="approver")
    assert server.calls[-1] == ("delete", r["test_path"])
    assert db.one("select status from publications")["status"] == "removed"


def test_remove_test_refuses_tampered_path(server, rdl_file):
    pid = new_pub(rdl_file)["publication_id"]
    db.x("update publications set test_path=? where id=?", (LIVE, pid))
    with pytest.raises(PublishError, match="not inside the test folder"):
        publish.remove_test(pid)
    assert LIVE in server.items


def test_smoke_runs_only_against_test_folder(server, rdl_file):
    r = new_pub(rdl_file)
    res = publish.smoke(r["publication_id"], [{"P_Company": "NORTH"}, {"P_Company": "WEST"}])
    assert [x["ok"] for x in res] == [True, True]
    db.x("update publications set test_path=? where id=?", (LIVE, r["publication_id"]))
    with pytest.raises(PublishError):
        publish.smoke(r["publication_id"])


def test_multi_value_parameters_repeat_the_key():
    from app import ssrs
    q = ssrs.param_query({"P_Posting": ["CE", "C M"], "P_LCY": 1})
    assert q == "P_Posting=CE&P_Posting=C%20M&P_LCY=1"
    assert ssrs.param_query(None) == ""


def test_requested_name_and_number_are_published_as_given(server, rdl_file, monkeypatch):
    from app import numbering
    monkeypatch.setattr(numbering, "companies", lambda: {"NORTH", "SOUTH"})
    a = new_pub(rdl_file, title="3206_Einvoice_Item_DataControl_NORTH")           # outside the 31xx range: human's choice
    assert a["test_path"] == f"{TF}/3206_Einvoice_Item_DataControl_NORTH"
    b = new_pub(rdl_file, title="Einvoice_Item_DataControl_SOUTH", number="3206")  # company variant shares it
    assert b["test_path"] == f"{TF}/3206_Einvoice_Item_DataControl_SOUTH"
    with pytest.raises(PublishError, match="already used by another report"):
        new_pub(rdl_file, title="3206_Other Report_NORTH")
