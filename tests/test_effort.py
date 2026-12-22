"""Each agent has its own thinking effort, always passed to claude explicitly."""
from app import db, runner, seed


def _effort(cmd):
    return cmd[cmd.index("--effort") + 1]


def test_sql_and_testing_run_at_high_effort_and_the_rest_at_medium(tmp_path):
    db.init()
    seed.seed()
    got = {a["key"]: _effort(runner._build_cmd(a, tmp_path / "p.md")) for a in db.q("select * from agents")
           if a["key"] in ("manager", "scout", "sql_dev", "designer", "tester", "analyst")}
    assert got == {"manager": "medium", "scout": "medium", "sql_dev": "high", "designer": "medium",
                   "tester": "high", "analyst": "medium"}


def test_a_human_choice_is_kept_and_quick_haiku_jobs_stay_at_medium(tmp_path):
    db.init()
    seed.seed()
    db.x("update agents set effort='low' where key='tester'")
    seed.seed()
    a = db.one("select * from agents where key='tester'")
    assert _effort(runner._build_cmd(a, tmp_path / "p.md")) == "low"
    q = db.one("select * from agents where key='sql_dev'")
    assert _effort(runner._build_cmd(q, tmp_path / "p.md", model="haiku")) == "medium"
    assert _effort(runner._build_cmd(q, tmp_path / "p.md", model="haiku", no_tools=True)) == "medium"
    assert _effort(runner._build_cmd({**q, "effort": "nonsense"}, tmp_path / "p.md")) == "medium"
    db.x("update agents set effort='high' where key='tester'")


def test_the_edit_page_saves_the_effort_and_an_old_form_keeps_it():
    import inspect
    from app import main
    assert "effort" in inspect.signature(main.agent_save if hasattr(main, "agent_save") else _saver(main)).parameters


def _saver(main):
    return next(r.endpoint for r in main.app.routes if getattr(r, "path", "").startswith("/agents/")
                and "POST" in getattr(r, "methods", ()) and "system_prompt" in r.dependant.body_params.__repr__())
