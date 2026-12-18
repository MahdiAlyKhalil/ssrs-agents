"""Names and numbers the human asks for are used as given; one report per company shares a number."""
from app import numbering


def _used(monkeypatch, used):
    monkeypatch.setattr(numbering, "used_numbers", lambda: used)
    monkeypatch.setattr(numbering, "companies", lambda: {"NORTH", "SOUTH", "EAST", "WEST"})


def test_a_one_company_name_with_a_chosen_number_passes(monkeypatch):
    _used(monkeypatch, {})
    r = numbering.check_title("3206_Einvoice_Item_DataControl_NORTH")
    assert r["ok"], r
    assert r["company"] == "NORTH" and r["number"]["ok"]
    assert numbering.take_number("3206_Einvoice_Item_DataControl_NORTH") == ("3206", "Einvoice_Item_DataControl_NORTH")
    assert numbering.clean_title("Einvoice_Item_DataControl_NORTH") == "Einvoice_Item_DataControl_NORTH"


def test_all_companies_still_refuses_a_suffix_when_asked_for(monkeypatch):
    _used(monkeypatch, {})
    r = numbering.check_title("Einvoice Item DataControl_NORTH", all_companies=True)
    assert not r["ok"] and any("suffix" in i for i in r["issues"])


def test_company_variants_share_a_number_but_another_report_does_not(monkeypatch):
    _used(monkeypatch, {"3206": {"reserved:3206_Einvoice_Item_DataControl_NORTH",
                                 "dubai:/AI_Test/3206_Einvoice_Item_DataControl_SOUTH"},
                        "3202": {"share:3202_Branch Stock Count_WEST.rdl"}})
    assert numbering.check_number("3206", "Einvoice_Item_DataControl_EAST")["ok"]
    bad = numbering.check_number("3202", "Einvoice_Item_DataControl_NORTH")
    assert not bad["ok"] and "Stock Count" in bad["error"]
    assert not numbering.check_number("3206", "Something Else_NORTH")["ok"]


def test_variants_with_codes_not_in_the_company_list_still_share_a_number(monkeypatch):
    _used(monkeypatch, {"3501": {"share:3501_Ledger Journals_ZQ2.rdl",
                                 "lebanon:/3000_Accounting/35xx/QXM/3501_Ledger Journals_QXM"}})
    assert numbering.check_number("3501", "Ledger Journals_NORTH")["ok"]
    _used(monkeypatch, {"3604": {"share:3604_G L Balance _QXM.rdl", "share:3604_G L Balance _ZQ2.rdl"}})
    assert numbering.check_number("3604", "G L Balance _SOUTH")["ok"]
    assert not numbering.check_number("3604", "G L Detail _SOUTH")["ok"]


def test_a_chosen_number_outside_the_folder_range_is_reserved(monkeypatch, tmp_path):
    from app import db
    _used(monkeypatch, {"3206": {"reserved:3206_Einvoice_Item_DataControl_NORTH"}})
    numbering.reserve("3206", "3206_Einvoice_Item_DataControl_SOUTH", "/Finance/31xx_Month_End/SOUTH",
                      variants_ok=True)
    assert db.one("select 1 from report_numbers where name='3206_Einvoice_Item_DataControl_SOUTH'")


def test_the_manager_is_told_to_retry_what_was_asked():
    from app import db, seed
    seed.seed()
    p = db.one("select system_prompt from agents where key='manager'")["system_prompt"]
    assert p.count("TRY AGAIN WHEN TOLD") == 1
    assert p.count("Don't swap a requested") == 1 and p.count("PUBLISHING (the platform") == 1


def test_the_team_gets_the_one_server_and_export_rules_once():
    from app import db, seed
    seed.seed()
    for key in ("manager", "scout", "sql_dev", "designer", "tester"):
        p = db.one("select system_prompt from agents where key=?", (key,))["system_prompt"]
        assert p.count("ALL COMPANIES ON ONE SQL SERVER") == 1, key
    assert db.one("select system_prompt from agents where key='manager'")["system_prompt"].count("EXCEL EXPORT") == 1


def test_the_team_copies_existing_reports_as_they_are():
    from app import db, seed
    seed.seed()
    for key in ("manager", "designer", "tester"):
        p = db.one("select system_prompt from agents where key=?", (key,))["system_prompt"]
        assert p.count("COPIES OF EXISTING REPORTS") == 1, key
    assert "a copy of an existing report keeps the original's look" in \
        db.one("select system_prompt from agents where key='manager'")["system_prompt"]
    assert "or a COPY of one" in db.one("select system_prompt from agents where key='designer'")["system_prompt"]
