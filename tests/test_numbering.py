"""app/numbering.py: folder ranges, name parsing, never-reused numbers, title rules."""
import pytest

from app import db, index, numbering

FOLDER = "/Sales/31xx_Sales_Analysis/All Companies"


def deploy(name, folder=FOLDER, server="main"):
    c = index.conn()
    try:
        c.execute("insert into deployed(server,item_id,path,name,folder) values(?,?,?,?,?)",
                  (server, name, f"{folder}/{name}", name, folder))
        c.commit()
    finally:
        c.close()


def share_file(name):
    c = index.conn()
    try:
        c.execute("insert into files(path,name,is_copy_folder) values(?,?,0)", (f"D:/share/{name}.rdl", name))
        c.commit()
    finally:
        c.close()


@pytest.mark.parametrize("folder,rng", [
    ("/Sales/31xx_Sales_Analysis/All Companies", (3100, 3199)),
    ("/Finance/51-52xx_Ledgers", (5100, 5299)),
    ("/Retail/105xx_Shrinkage/NORTH", (10500, 10599)),
    ("/7000_Admin", (7000, 7999)),
    ("/Sales/All Companies", None),
    ("", None),
])
def test_folder_range(folder, rng):
    assert numbering.folder_range(folder) == rng


@pytest.mark.parametrize("name,expected", [
    ("3164_Stock Ageing_NORTH", ("3164", "Stock Ageing", "NORTH")),
    ("3164_Stock Ageing", ("3164", "Stock Ageing", None)),
    ("Stock Ageing", (None, "Stock Ageing", None)),
    ("3164A_Stock Ageing_SOUTH", ("3164A", "Stock Ageing", "SOUTH")),
])
def test_split_name(name, expected):
    assert numbering.split_name(name) == expected


def test_suggest_first_number_in_empty_range():
    assert numbering.suggest(FOLDER)["number"] == "3101"


def test_suggest_follows_highest_used_anywhere():
    deploy("3105_Sales by Brand")
    share_file("3120_Old Sales Report")            # only on the share, never deployed: still taken
    r = numbering.suggest(FOLDER)
    assert r["ok"] and r["number"] == "3121"


def test_suggest_counts_platform_reservations():
    numbering.reserve("3150", "3150_Something", FOLDER)
    assert numbering.suggest(FOLDER)["number"] == "3151"


def test_full_top_of_range_falls_back_to_first_gap():
    deploy("3199_Last One")
    deploy("3101_First One")
    assert numbering.suggest(FOLDER)["number"] == "3102"


def test_folder_without_range_is_an_error():
    r = numbering.suggest("/Sales/All Companies")
    assert r["ok"] is False and "no number range" in r["error"]


@pytest.mark.parametrize("taken_by", ["deployed", "share", "reserved"])
def test_number_is_never_reused(taken_by):
    if taken_by == "deployed":
        deploy("3130_Sales Old")
    elif taken_by == "share":
        share_file("3130_Sales Old")
    else:
        numbering.reserve("3130", "3130_Sales Old", FOLDER)
    with pytest.raises(ValueError, match="already used"):
        numbering.reserve("3130", "3130_New Title", FOLDER)


def test_reservation_survives_removal_of_the_report():
    """A number stays retired even after its test copy is removed (reservations are never deleted)."""
    numbering.reserve("3140", "3140_X", FOLDER, publication_id=1)
    assert db.one("select number from report_numbers where number='3140'")
    assert numbering.suggest(FOLDER)["number"] == "3141"


def test_good_title_passes():
    r = numbering.check_title("Sales Year vs Year by Item Category")
    assert r["ok"], r["issues"]


@pytest.mark.parametrize("title,fragment", [
    ("Sales  by Brand", "single spaces"),
    ("Sales: by Brand", "Remove characters"),
    ("Sales by Brand Copy", "Copy/Test"),
    ("Sales by Brand v2", "Copy/Test"),
    ("Sales", "Too short"),
    ("Sales " * 20, "Too long"),
])
def test_bad_titles(title, fragment):
    r = numbering.check_title(title)
    assert not r["ok"]
    assert any(fragment in i for i in r["issues"]), r["issues"]


def test_requested_names_pass_and_all_companies_has_no_suffix():
    assert numbering.check_title("Sales_by_Brand")["ok"]                      # a name as the human wrote it
    assert numbering.check_title("Sales by Brand_NORTH")["ok"]                # a one-company report
    r = numbering.check_title("Sales by Brand_NORTH", all_companies=True)
    assert not r["ok"] and any("company suffix" in i for i in r["issues"])
    assert not numbering.check_title("Sales_by_Brand_Copy")["ok"]             # underscores don't hide Copy/Test


def test_title_already_deployed_is_flagged():
    deploy("3110_Sales by Brand")
    r = numbering.check_title("Sales by Brand")
    assert not r["ok"] and any("already exists" in i for i in r["issues"])


def test_audit_finds_number_conflicts_and_out_of_range():
    deploy("3110_Sales by Brand_NORTH")
    deploy("3110_Sales by Brand_SOUTH")              # company variants of one report: fine
    deploy("3111_Stock Ageing")
    deploy("3111_Customer Balance")                  # same number, different reports: conflict
    deploy("4200_Misfiled Report")                   # 4200 in a 31xx folder
    a = numbering.audit()
    assert [c["number"] for c in a["conflicts"]] == ["3111"]
    assert [o["number"] for o in a["out_of_range"]] == ["4200"]


def test_empty_folders_are_listed_when_looking_under_a_path(monkeypatch):
    from app import config, mcp_tools, ssrs
    srv = config.REPORT_SERVERS[config.PUBLISH_SERVER]["catalog_sql"]
    deploy("3101_Sales X_NORTH", "/Acc/31xx_End/NORTH", server=srv)
    monkeypatch.setattr(ssrs, "list_children", lambda s, p, recursive=False: [
        {"path": "/Acc/31xx_End", "name": "31xx_End", "type": "Folder"},
        {"path": "/Acc/31xx_End/NORTH", "name": "NORTH", "type": "Folder"},
        {"path": "/Acc/31xx_End/SOUTH", "name": "SOUTH", "type": "Folder"},
        {"path": "/Acc/31xx_End/NORTH/3101_Sales X_NORTH", "name": "3101_Sales X_NORTH", "type": "Report"}])
    out = mcp_tools.call("list_report_folders", {"under": "/Acc"})
    got = {f["folder"]: f["reports"] for f in out["folders"]}
    assert got["/Acc/31xx_End/NORTH"] == 1 and got["/Acc/31xx_End/SOUTH"] == 0
    assert "/Acc/31xx_End/NORTH/3101_Sales X_NORTH" not in got
