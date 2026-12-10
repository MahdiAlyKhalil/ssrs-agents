"""Test links on every server (/AI_Test) and the share side kept in Reports_AI_Backup:
working copies in Working/ (the only share folder agents may write), the previous version of anything replaced in
Replaced/, a new report's source in New/ and in its project folder. One go-live approval updates server and share."""
import json
import os
import subprocess
import sys
from pathlib import Path

import pytest

from app import config, db, publish, reports, seed
from app.publish import PublishError

SERVER = config.PUBLISH_SERVER
OTHER = next(s for s in config.REPORT_SERVERS if s != SERVER)
TF = "/AI_Test"
FINAL = "/Sales/31xx_Sales_Analysis/All Companies"
LIVE = "/Sales/31xx_Sales_Analysis/NORTH/3105_Sales by Brand_NORTH"
SHARE = Path(config.SSRS_ROOT)
GUARD = Path(__file__).resolve().parent.parent / "app" / "guard.py"


@pytest.fixture(autouse=True)
def backup_dirs(tmp_path, monkeypatch):
    """A fresh Reports_AI_Backup for every test (inside the fake share)."""
    root = SHARE / f"Reports_AI_Backup_{tmp_path.name}"
    for mod in (config, reports, publish, seed):
        for name, sub in (("AI_BACKUP", ""), ("AI_WORKING", "Working"), ("AI_REPLACED", "Replaced"), ("AI_NEW", "New")):
            if hasattr(mod, name):
                monkeypatch.setattr(mod, name, root / sub if sub else root)
    return root


@pytest.fixture
def rdl_file(workspace, template_xml):
    f = workspace / "Sales Year vs Year by Item Category.rdl"
    f.write_text(template_xml, encoding="utf-8")
    return f


@pytest.fixture
def original(template_xml):
    d = SHARE / "Reports_Analysis_NORTH" / "Reports_Analysis_NORTH"
    d.mkdir(parents=True, exist_ok=True)
    f = d / "3105_Sales by Brand_NORTH.rdl"
    f.write_text(template_xml, encoding="utf-8")
    return f


@pytest.fixture
def server(fake_ssrs):
    fake_ssrs.items[FINAL] = "Folder"
    fake_ssrs.items[LIVE] = "Report"
    fake_ssrs.defs[LIVE] = b"<Report>live v1</Report>"
    return fake_ssrs


# ---------- working copies ----------
def test_copy_is_made_in_reports_ai_backup_working(original, backup_dirs):
    c = reports.make_copy(str(original))
    w = Path(c["working"])
    assert w.parent == backup_dirs / "Working" and w.is_file()
    assert w.name.startswith("3105_Sales by Brand_NORTH (AI copy ") and w.suffix == ".rdl"
    assert w.read_bytes() == original.read_bytes()


def test_copy_of_a_team_copy_is_refused(original):
    c = reports.make_copy(str(original))
    with pytest.raises(reports.ReportError, match="team's own copies"):
        reports.make_copy(c["working"])


def test_share_promotion_keeps_previous_version_in_replaced(original, backup_dirs):
    before = original.read_bytes()
    c = reports.make_copy(str(original))
    Path(c["working"]).write_text(Path(c["working"]).read_text(encoding="utf-8") + "<!-- fixed -->", encoding="utf-8")
    prev = Path(reports.promote(c["id"]))
    assert prev.parent == backup_dirs / "Replaced" and prev.read_bytes() == before
    assert original.read_text(encoding="utf-8").endswith("<!-- fixed -->")


# ---------- guard: Working is writable, Replaced/New and the rest of the share are not ----------
def _guard(ws, extra, path):
    env = {**os.environ, "AGENT_WORKSPACE": str(ws), "AGENT_EXTRA_WRITE": str(extra), "AGENT_BIG_RDL": "40000"}
    env.pop("AGENT_READ_SCOPE", None)
    ev = {"tool_name": "Write", "tool_input": {"file_path": str(path)}, "cwd": str(ws)}
    return subprocess.run([sys.executable, str(GUARD)], input=json.dumps(ev), capture_output=True, text=True,
                          env=env, timeout=30).returncode


def test_guard_allows_working_only(tmp_path, backup_dirs):
    ws = tmp_path / "ws"
    ws.mkdir()
    working = backup_dirs / "Working"
    working.mkdir(parents=True, exist_ok=True)
    assert _guard(ws, working, working / "x (AI copy).rdl") == 0
    assert _guard(ws, working, ws / "new" / "x.rdl") == 0
    assert _guard(ws, working, backup_dirs / "Replaced" / "x.rdl") == 2
    assert _guard(ws, working, backup_dirs / "New" / "x.rdl") == 2
    assert _guard(ws, working, SHARE / "Reports_Analysis_NORTH" / "x.rdl") == 2
    assert _guard(ws, working, working / ".." / "Replaced" / "x.rdl") == 2


# ---------- which server ----------
def test_server_is_found_from_the_live_report(server, rdl_file):
    server.elsewhere[(OTHER, "/Remote/Fin/3803_Aging")] = "Report"
    assert publish.pick_server(replaces="/Remote/Fin/3803_Aging") == OTHER
    assert publish.pick_server(replaces=LIVE) == SERVER
    assert publish.pick_server(final_folder=FINAL) == SERVER
    assert publish.pick_server() == SERVER


def test_server_named_wins_and_unknown_or_ambiguous_is_refused(server):
    assert publish.pick_server(OTHER, replaces=LIVE) == OTHER
    with pytest.raises(PublishError, match="Unknown report server"):
        publish.pick_server("nowhere")
    server.elsewhere[(OTHER, LIVE)] = "Report"
    with pytest.raises(PublishError, match="say which"):
        publish.pick_server(replaces=LIVE)


def test_fix_is_published_to_ai_test_on_the_report_s_server(server, original):
    server.elsewhere[(OTHER, "/Remote/Fin/3803_Aging")] = "Report"
    c = reports.make_copy(str(original))
    r = publish.publish_test(c["working"], replaces="/Remote/Fin/3803_Aging")
    p = publish.get(r["publication_id"])
    assert p["server"] == OTHER and r["test_path"] == f"{TF}/3803_Aging (TEST {p['id']})"
    assert p["copy_id"] == c["id"]


# ---------- go-live of a fix: one approval, server and share ----------
def test_go_live_of_a_fix_updates_server_and_share_and_keeps_both_previous_versions(server, original, backup_dirs):
    share_before = original.read_bytes()
    c = reports.make_copy(str(original))
    Path(c["working"]).write_text(Path(c["working"]).read_text(encoding="utf-8") + "<!-- fixed -->", encoding="utf-8")
    pid = publish.publish_test(c["working"], replaces=LIVE)["publication_id"]
    msg = publish.go_live(pid, by="approver")
    replaced = sorted((backup_dirs / "Replaced").iterdir())
    assert len(replaced) == 2
    live_bak = next(f for f in replaced if "live on" in f.name)
    share_bak = next(f for f in replaced if "share file" in f.name)
    assert live_bak.read_bytes() == b"<Report>live v1</Report>" and share_bak.read_bytes() == share_before
    assert ("set_definition", LIVE) in server.calls
    assert original.read_text(encoding="utf-8").endswith("<!-- fixed -->")
    assert reports.get(c["id"])["status"] == "promoted"
    assert "Share file" in msg and "updated too" in msg


def test_go_live_refuses_before_touching_server_if_share_file_changed(server, original):
    c = reports.make_copy(str(original))
    pid = publish.publish_test(c["working"], replaces=LIVE)["publication_id"]
    original.write_text(original.read_text(encoding="utf-8") + "<!-- someone else -->", encoding="utf-8")
    with pytest.raises(PublishError, match="Nothing changed"):
        publish.go_live(pid)
    assert not any(x[0] in ("set_definition", "delete") for x in server.calls)
    assert publish.get(pid)["status"] == "testing"


def test_go_live_of_a_fix_without_copy_says_the_share_file_was_not_changed(server, rdl_file):
    pid = publish.publish_test(str(rdl_file), replaces=LIVE)["publication_id"]
    assert "share file was not changed" in publish.go_live(pid)


# ---------- go-live of a NEW report: kept in New/ and put in its project folder ----------
def _project(name, inner=True):
    d = SHARE / name
    (d / name if inner else d).mkdir(parents=True, exist_ok=True)
    return d / name if inner else d


def test_new_report_is_kept_in_new_and_added_to_all_companies_project(server, rdl_file, backup_dirs):
    proj = _project("Reports_Analysis_All_Companies")
    pid = publish.publish_test(str(rdl_file), title="Sales Year vs Year by Item Category",
                               final_folder=FINAL)["publication_id"]
    msg = publish.go_live(pid, by="approver")
    name = publish.get(pid)["name"]
    assert (backup_dirs / "New" / f"{name}.rdl").read_bytes() == rdl_file.read_bytes()
    assert (proj / f"{name}.rdl").read_bytes() == rdl_file.read_bytes()
    assert "Added to the project folder" in msg


def test_project_folder_is_never_overwritten(server, rdl_file):
    proj = _project("Reports_Analysis_All_Companies")
    pid = publish.publish_test(str(rdl_file), title="Sales Year vs Year by Item Category",
                               final_folder=FINAL)["publication_id"]
    name = publish.get(pid)["name"]
    (proj / f"{name}.rdl").write_text("someone's file", encoding="utf-8")
    msg = publish.go_live(pid)
    assert (proj / f"{name}.rdl").read_text(encoding="utf-8") == "someone's file"
    assert "NOT overwritten" in msg


@pytest.mark.parametrize("folder,make,expect", [
    ("/Sales/31xx/All Companies", ("Reports_Analysis_All_Companies", True), "Reports_Analysis_All_Companies/Reports_Analysis_All_Companies"),
    ("/Sales/31xx/NORTH", ("Reports_Analysis_NORTH", True), "Reports_Analysis_NORTH/Reports_Analysis_NORTH"),
    ("/Sales/31xx/south", ("Report_Analysis_SOUTH", False), "Report_Analysis_SOUTH"),     # singular, no inner folder
    ("/Sales/31xx/Nobody", None, None),
])
def test_project_dir(folder, make, expect):
    if make:
        _project(*make)
    got = reports.project_dir(folder)
    assert (got and got.relative_to(SHARE).as_posix()) == expect


def test_copies_folder_is_ignored_for_project_dir():
    _project("Reports_Analysis_EAST - Copy")
    assert reports.project_dir("/Sales/31xx/EAST") is None


# ---------- agents are told ----------
def test_seed_v15_moves_the_manager_to_test_links_for_fixes():
    seed.seed()
    db.x("delete from meta where k='seed_v15'")
    mid = db.one("select id from agents where can_delegate=1")["id"]
    old = db.one("select system_prompt from agents where id=?", (mid,))["system_prompt"]
    assert seed.PUBLISH_TEXT.strip() in old
    stale = old.replace(seed.PUBLISH_TEXT.strip(), "PUBLISHING (old text about one test folder). Also raise report_promote. "
                        "Never invent report numbers.").replace(seed.NEW_PROMOTE_LINE, seed.OLD_PROMOTE_LINE)
    stale += f"\nCopies go under {config.WORKING}."
    db.x("update agents set system_prompt=? where id=?", (stale, mid))
    seed.seed()
    p = db.one("select system_prompt from agents where id=?", (mid,))["system_prompt"]
    assert "old text about one test folder" not in p and "ONE report_live approval does all of that" in p
    assert seed.NEW_PROMOTE_LINE in p and seed.OLD_PROMOTE_LINE not in p
    assert str(config.AI_WORKING) in p and str(config.WORKING) not in p
    assert p.count("PUBLISHING (") == 1
    seed.seed()                                                   # runs once
    assert db.one("select system_prompt from agents where id=?", (mid,))["system_prompt"] == p
