"""app/guard.py, the PreToolUse hook: writes only inside the workspace (never backups), big RDL files read in parts.

The hook is run exactly as Claude Code runs it: a separate process, the event as JSON on stdin,
exit code 2 = blocked (stderr goes back to the agent), 0 = allowed.
"""
import json
import os
import subprocess
import sys
from pathlib import Path

import pytest

GUARD = Path(__file__).resolve().parent.parent / "app" / "guard.py"


@pytest.fixture
def ws(tmp_path):
    w = tmp_path / "workspace"
    (w / "backups").mkdir(parents=True)
    (w / "working").mkdir()
    return w


def run_guard(ws, tool, tool_input, cwd=None, big=40000):
    env = {**os.environ, "AGENT_WORKSPACE": str(ws), "AGENT_BIG_RDL": str(big)}
    ev = {"tool_name": tool, "tool_input": tool_input, "cwd": str(cwd or ws)}
    r = subprocess.run([sys.executable, str(GUARD)], input=json.dumps(ev), capture_output=True, text=True,
                       env=env, timeout=30)
    return r.returncode, r.stderr


# ---------- writes ----------
@pytest.mark.parametrize("tool", ["Write", "Edit", "MultiEdit"])
def test_write_inside_workspace_allowed(ws, tool):
    code, _ = run_guard(ws, tool, {"file_path": str(ws / "working" / "Report.rdl")})
    assert code == 0


@pytest.mark.parametrize("tool", ["Write", "Edit", "MultiEdit"])
def test_write_outside_workspace_blocked(ws, tmp_path, tool):
    code, err = run_guard(ws, tool, {"file_path": str(tmp_path / "share" / "Live Report.rdl")})
    assert code == 2
    assert "BLOCKED" in err


def test_notebook_edit_outside_blocked(ws, tmp_path):
    code, _ = run_guard(ws, "NotebookEdit", {"notebook_path": str(tmp_path / "x.ipynb")})
    assert code == 2


def test_write_into_backups_blocked(ws):
    """Backups of live reports sit inside the workspace but are still off limits."""
    code, err = run_guard(ws, "Write", {"file_path": str(ws / "backups" / "old.rdl")})
    assert code == 2
    assert "backups" in err


def test_parent_traversal_blocked(ws):
    code, _ = run_guard(ws, "Write", {"file_path": str(ws / "working" / ".." / ".." / "escaped.rdl")})
    assert code == 2


def test_sibling_folder_with_same_prefix_blocked(ws, tmp_path):
    """'workspace_evil' starts with 'workspace' but is not inside it."""
    code, _ = run_guard(ws, "Write", {"file_path": str(tmp_path / "workspace_evil" / "x.rdl")})
    assert code == 2


def test_relative_path_resolved_against_cwd(ws, tmp_path):
    assert run_guard(ws, "Write", {"file_path": "working/a.rdl"}, cwd=ws)[0] == 0
    assert run_guard(ws, "Write", {"file_path": "../outside.rdl"}, cwd=ws)[0] == 2
    assert run_guard(ws, "Write", {"file_path": "a.rdl"}, cwd=tmp_path)[0] == 2


def test_drive_letter_case_does_not_block_legit_write(ws):
    """Windows paths are case-insensitive: an upper-cased path to the workspace is still the workspace."""
    if os.name != "nt":
        pytest.skip("Windows-only")
    code, _ = run_guard(ws, "Write", {"file_path": str(ws / "working" / "a.rdl").upper()})
    assert code == 0


def test_junction_out_of_workspace_blocked(ws, tmp_path):
    """A directory junction inside the workspace that points outside must not be a way out."""
    if os.name != "nt":
        pytest.skip("Windows-only")
    outside = tmp_path / "share"
    outside.mkdir()
    link = ws / "working" / "link"
    r = subprocess.run(["cmd", "/c", "mklink", "/J", str(link), str(outside)], capture_output=True)
    if r.returncode != 0:
        pytest.skip("could not create a junction here")
    code, _ = run_guard(ws, "Write", {"file_path": str(link / "Live Report.rdl")})
    assert code == 2


def test_event_without_path_is_allowed(ws):
    assert run_guard(ws, "Write", {})[0] == 0


# ---------- big-RDL read guard (token saver) ----------
def _file(path, size):
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_bytes(b"x" * size)
    return path


def test_whole_big_rdl_read_blocked(ws):
    f = _file(ws / "big.rdl", 50_000)
    code, err = run_guard(ws, "Read", {"file_path": str(f)}, big=40000)
    assert code == 2
    assert "rdl_outline" in err


def test_big_rdl_read_with_limit_allowed(ws):
    f = _file(ws / "big.rdl", 50_000)
    assert run_guard(ws, "Read", {"file_path": str(f), "offset": 100, "limit": 200}, big=40000)[0] == 0


def test_big_rdl_extension_case_insensitive(ws):
    f = _file(ws / "BIG.RDL", 50_000)
    assert run_guard(ws, "Read", {"file_path": str(f)}, big=40000)[0] == 2


def test_big_rdlc_blocked(ws):
    f = _file(ws / "big.rdlc", 50_000)
    assert run_guard(ws, "Read", {"file_path": str(f)}, big=40000)[0] == 2


def test_small_rdl_and_big_other_files_allowed(ws):
    assert run_guard(ws, "Read", {"file_path": str(_file(ws / "small.rdl", 1000))}, big=40000)[0] == 0
    assert run_guard(ws, "Read", {"file_path": str(_file(ws / "big.sql", 90_000))}, big=40000)[0] == 0


def test_reads_are_not_confined_to_workspace(ws, tmp_path):
    """Agents may read the share (read-only); only writes are confined."""
    f = _file(tmp_path / "share" / "small.rdl", 1000)
    assert run_guard(ws, "Read", {"file_path": str(f)})[0] == 0


def test_read_of_missing_file_allowed(ws):
    assert run_guard(ws, "Read", {"file_path": str(ws / "nope.rdl")})[0] == 0
