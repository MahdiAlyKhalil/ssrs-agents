"""Screenshots in chat: app/uploads.py, the scoped Read for agents without Read, the guard, and the routes."""
import json
import os
import subprocess
import sys
import time
from pathlib import Path

import pytest

from app import db, runner, uploads

GUARD = Path(__file__).resolve().parent.parent / "app" / "guard.py"
PNG = b"\x89PNG\r\n\x1a\n" + b"\x00" * 64
JPG = b"\xff\xd8\xff\xe0" + b"\x00" * 64
GIF = b"GIF89a" + b"\x00" * 64
WEBP = b"RIFF\x24\x00\x00\x00WEBPVP8 " + b"\x00" * 64


@pytest.fixture(autouse=True)
def upl(tmp_path, monkeypatch):
    d = tmp_path / "uploads"
    monkeypatch.setattr(uploads, "UPLOADS", d)
    return d


# ---------- type sniffing ----------
@pytest.mark.parametrize("data,ext", [(PNG, "png"), (JPG, "jpg"), (GIF, "gif"), (WEBP, "webp")])
def test_sniff_accepts_raster_images(data, ext):
    assert uploads.sniff(data[:16]) == ext


@pytest.mark.parametrize("data", [b"<svg xmlns='http://www.w3.org/2000/svg'><script>alert(1)</script></svg>",
                                  b"<html><script>alert(1)</script>", b"%PDF-1.7", b"MZ\x90\x00", b"RIFF\x00\x00\x00\x00WAVE", b""])
def test_sniff_refuses_everything_else(data):
    assert uploads.sniff(data[:16]) is None


def test_save_decides_type_by_content_not_name(upl):
    name, why = uploads.save(PNG, "report.jpg")
    assert why is None and name.endswith(".png")
    assert (upl / name).read_bytes() == PNG
    name, why = uploads.save(b"<script>alert(1)</script>", "shot.png")
    assert name is None and "not a PNG" in why


def test_save_refuses_too_big_and_empty(monkeypatch):
    monkeypatch.setattr(uploads, "MAX_BYTES", 100)
    assert uploads.save(PNG + b"\x00" * 200, "big.png")[0] is None
    assert "limit" in uploads.save(PNG + b"\x00" * 200, "big.png")[1]
    assert uploads.save(b"", "e.png") == (None, "e.png: empty file")


# ---------- names / paths ----------
@pytest.mark.parametrize("bad", ["../app.db", "..\\secret.key", "a.png", "0" * 32 + ".svg", "0" * 32 + ".png/../x",
                                 "C:/Windows/win.ini", None, 5])
def test_path_rejects_anything_but_stored_names(bad):
    assert uploads.path(bad) is None


def test_path_of_valid_name(upl):
    assert uploads.path("a" * 32 + ".png") == upl / ("a" * 32 + ".png")


def test_prompt_note_lists_absolute_paths(upl):
    n = "b" * 32 + ".png"
    note = uploads.prompt_note([n, "../evil"], "Alex")
    assert str(upl / n) in note and "evil" not in note
    assert "Read tool" in note and "by Alex" in note
    assert uploads.prompt_note([]) == ""
    assert uploads.mentions(note) and uploads.mentions(note.upper())
    assert not uploads.mentions("plain text")


def test_cleanup_removes_only_old_uploads(upl):
    upl.mkdir()
    old, new, other = upl / ("c" * 32 + ".png"), upl / ("d" * 32 + ".png"), upl / "keep.txt"
    for f in (old, new, other):
        f.write_bytes(PNG)
    t = time.time() - 40 * 86400
    os.utime(old, (t, t))
    os.utime(other, (t, t))
    assert uploads.cleanup(days=30) == 1
    assert not old.exists() and new.exists() and other.exists()
    assert uploads.cleanup(days=0) == 0


# ---------- runner: scoped Read ----------
MANAGER = {"key": "manager", "model": "sonnet", "tools": "", "session_id": None}
WORKER = {"key": "scout", "model": "sonnet", "tools": "Read,Glob,Grep", "session_id": None}


def _tools(cmd):
    return cmd[cmd.index("--tools") + 1]


def test_manager_gets_read_only_when_a_screenshot_is_attached(tmp_path):
    note = uploads.prompt_note(["e" * 32 + ".png"])
    assert runner._scoped_read(MANAGER, "[Alex]: hi" + note)
    assert not runner._scoped_read(MANAGER, "[Alex]: hi")
    assert not runner._scoped_read(WORKER, "[Alex]: hi" + note)       # has Read already: not scoped
    cmd = runner._build_cmd(MANAGER, tmp_path / "p.md", read_scope=True)
    assert _tools(cmd) == "Read" and "Read" in cmd[cmd.index("--allowedTools") + 1]
    assert _tools(runner._build_cmd(MANAGER, tmp_path / "p.md")) == ""


def test_uploads_folder_is_an_added_dir_and_no_tools_stays_no_tools(tmp_path):
    cmd = runner._build_cmd(WORKER, tmp_path / "p.md")
    dirs = [cmd[i + 1] for i, a in enumerate(cmd) if a == "--add-dir"]
    assert str(uploads.UPLOADS) in dirs
    assert _tools(runner._build_cmd(MANAGER, tmp_path / "p.md", no_tools=True, read_scope=True)) == ""


# ---------- guard: AGENT_READ_SCOPE ----------
def run_guard(tmp_path, path, scope):
    env = {**os.environ, "AGENT_WORKSPACE": str(tmp_path / "ws"), "AGENT_BIG_RDL": "40000"}
    env.pop("AGENT_READ_SCOPE", None)
    if scope:
        env["AGENT_READ_SCOPE"] = str(scope)
    ev = {"tool_name": "Read", "tool_input": {"file_path": str(path)}, "cwd": str(tmp_path)}
    r = subprocess.run([sys.executable, str(GUARD)], input=json.dumps(ev), capture_output=True, text=True, env=env, timeout=30)
    return r.returncode, r.stderr


def test_scoped_read_allows_uploads_only(tmp_path, upl):
    upl.mkdir()
    shot = upl / ("f" * 32 + ".png")
    shot.write_bytes(PNG)
    assert run_guard(tmp_path, shot, upl)[0] == 0
    code, err = run_guard(tmp_path, tmp_path / "data" / "secrets.dpapi", upl)
    assert code == 2 and "only Read the attached screenshots" in err
    assert run_guard(tmp_path, upl / ".." / "app.db", upl)[0] == 2
    assert run_guard(tmp_path, tmp_path / "uploads_evil" / "x.png", upl)[0] == 2


def test_unscoped_read_unchanged(tmp_path):
    f = tmp_path / "share" / "a.rdl"
    f.parent.mkdir()
    f.write_text("x")
    assert run_guard(tmp_path, f, None)[0] == 0


# ---------- routes ----------
def _drive(coro):
    try:
        coro.send(None)
    except StopIteration as s:
        return s.value
    raise AssertionError("coroutine did not finish synchronously")


class _File:
    def __init__(self, name, data):
        self.filename, self._d = name, data

    async def read(self, n=-1):
        return self._d if n < 0 else self._d[:n]


class _Req:
    def __init__(self):
        self.state = type("S", (), {"user": {"display": "Alex", "username": "alex", "role": "admin"}})()


def _send(monkeypatch, text, files):
    from app import main, orchestrator
    sent = []

    def spawn(coro):
        sent.append(coro.cr_frame.f_locals.get("prompt"))
        coro.close()
    monkeypatch.setattr(orchestrator, "spawn", spawn)
    monkeypatch.setattr(main, "messages", lambda request, aid: "ok")
    aid = db.x("insert into agents(key,name,can_delegate) values('scout','Skye',0)")
    _drive(main.send(_Req(), aid, text, files))
    return aid, sent


def test_send_with_screenshot_only(monkeypatch, upl):
    aid, sent = _send(monkeypatch, "  ", [_File("shot.png", PNG), _File("", b"")])
    m = db.one("select * from messages where agent_id=? and role='user'", (aid,))
    names = json.loads(m["attachments"])
    assert len(names) == 1 and (upl / names[0]).exists()
    assert len(sent) == 1 and str(upl / names[0]) in sent[0] and "[Alex]" in sent[0]


def test_send_refuses_bad_files_and_caps_count(monkeypatch):
    files = [_File(f"s{i}.png", PNG) for i in range(5)] + [_File("evil.svg", b"<svg onload=alert(1)>")]
    aid, sent = _send(monkeypatch, "look", files)
    m = db.one("select * from messages where agent_id=? and role='user'", (aid,))
    assert len(json.loads(m["attachments"])) == uploads.MAX_FILES
    warn = db.one("select content from messages where agent_id=? and role='system'", (aid,))["content"]
    assert "evil.svg" in warn and "at most 4" in warn
    assert len(sent) == 1


def test_send_nothing_does_nothing(monkeypatch):
    aid, sent = _send(monkeypatch, "", [_File("x.txt", b"hello")])
    assert not sent and not db.one("select 1 from messages where agent_id=? and role='user'", (aid,))


def test_plain_text_message_has_no_attachments(monkeypatch):
    aid, sent = _send(monkeypatch, "hello", [])
    assert db.one("select attachments from messages where agent_id=? and role='user'", (aid,))["attachments"] is None
    assert sent == ["[Alex]: hello"]


def test_upload_route_serves_only_stored_names(upl):
    from app import main
    name, _ = uploads.save(PNG, "a.png")
    db.add_message(1, "user", "see", attachments=[name])
    r = main.upload_file(_Req(), name)
    assert r.media_type == "image/png" and r.headers["x-content-type-options"] == "nosniff"
    assert main.upload_file(_Req(), "../app.db").status_code == 404
    assert main.upload_file(_Req(), "a" * 32 + ".png").status_code == 404


def test_message_template_shows_thumbnails():
    from app import main
    html = main.tpl.env.get_template("_messages.html").render(
        msgs=[{"role": "user", "content": "see", "attachments": json.dumps(["a" * 32 + ".png"]), "user": "Alex",
               "ts": 0, "task_id": None}], st={"status": "idle"}, plain=True, aid=1, held=False)
    assert f'src="/uploads/{"a" * 32}.png"' in html and 'class="att"' in html
