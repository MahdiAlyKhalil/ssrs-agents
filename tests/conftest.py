"""Test isolation: fictional settings, a throwaway runtime folder, and NO network.

The env vars below are set before any `app` module is imported, so app.config/app.site never touch the real
settings.json, data/ or workspace/ of a running installation.
"""
import os
import socket
import sys
import tempfile
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parent.parent
RUNTIME = Path(tempfile.mkdtemp(prefix="ssrs-agents-tests-"))
os.environ["SSRS_AGENTS_SETTINGS"] = str(ROOT / "settings.example.json")
os.environ["SSRS_AGENTS_RUNTIME"] = str(RUNTIME)
os.environ["SSRS_ROOT"] = str(RUNTIME / "share")           # the report share (Reports_AI_Backup lives in it)
(RUNTIME / "share").mkdir()
sys.path.insert(0, str(ROOT))

from app import config, db, index, pagecheck, publish, sqldata, ssrs, usage  # noqa: E402

TEMPLATE = ROOT / "library" / "templates" / "AllCompanies_Skeleton.rdl"
CHARTS = ROOT / "library" / "charts"


class NetworkBlocked(RuntimeError):
    pass


def _blocked(*a, **k):
    raise NetworkBlocked("network access attempted in a test")


@pytest.fixture(autouse=True)
def no_network(monkeypatch):
    """Any socket, ODBC connection or report-server SOAP call fails the test unless a fixture fakes it."""
    monkeypatch.setattr(socket.socket, "connect", _blocked)
    monkeypatch.setattr(socket, "create_connection", _blocked)
    monkeypatch.setattr(sqldata.pyodbc, "connect", _blocked)
    monkeypatch.setattr(ssrs, "_call", _blocked)
    monkeypatch.setattr(ssrs, "render", _blocked)
    monkeypatch.setattr(pagecheck, "run", _blocked)        # never start a browser


@pytest.fixture(autouse=True)
def fresh_db(tmp_path, monkeypatch):
    """A new, empty platform database and report index for every test."""
    monkeypatch.setattr(db, "DB_PATH", tmp_path / "app.db")
    monkeypatch.setattr(sqldata, "DB_PATH", tmp_path / "app.db")
    monkeypatch.setattr(index, "IDX_PATH", tmp_path / "index.db")
    db.init()
    index.init()
    c = index.conn()
    try:
        c.executescript(usage.SCHEMA)
    finally:
        c.close()
    from app import numbering
    numbering._comp_cache.update(t=0, v=set())
    yield


@pytest.fixture
def template_xml():
    """The template as agents get it: {@KEY} site tokens filled (here with the fictional example site)."""
    from app import site
    return site.fill(TEMPLATE.read_text(encoding="utf-8"))


@pytest.fixture
def workspace():
    ws = config.WORKSPACE / "tests"
    ws.mkdir(parents=True, exist_ok=True)
    return ws


class FakeSSRS:
    """In-memory report server: path -> item type, plus a log of every write call (in order)."""

    def __init__(self, test_folder):
        self.items = {test_folder: "Folder"}
        self.defs = {}
        self.calls = []
        self.elsewhere = {}          # (server, path) -> type, for every server except the default publish server

    def item_type(self, server, path):
        if server != config.PUBLISH_SERVER:
            return self.elsewhere.get((server, path), "Unknown")
        return self.items.get(path, "Unknown")

    def list_children(self, server, path, recursive=False):
        return []

    def create_report(self, server, folder, name, definition):
        path = f"{folder}/{name}"
        assert path not in self.items, "create_report must never overwrite"
        self.calls.append(("create_report", path))
        self.items[path], self.defs[path] = "Report", definition
        return []

    def set_shared_datasources(self, server, path, mapping):
        self.calls.append(("set_shared_datasources", path))

    def set_definition(self, server, path, definition):
        self.calls.append(("set_definition", path))
        self.defs[path] = definition
        return []

    def get_definition(self, server, path):
        self.calls.append(("get_definition", path))
        return self.defs[path]

    def put_page(self, server, path, page, create):
        assert create == (path not in self.items), "create never overwrites, update never creates"
        self.calls.append(("put_page", path))
        self.items[path], self.defs[path] = "Resource", page

    def page_link(self, server, path):
        return f"https://reports.invalid/page{path}"

    def move(self, server, path, target):
        self.calls.append(("move", path, target))
        self.items[target] = self.items.pop(path)
        self.defs[target] = self.defs.pop(path, b"")

    def delete(self, server, path):
        self.calls.append(("delete", path))
        self.items.pop(path, None)

    def portal_link(self, server, path, folder=False):
        return f"https://reports.invalid{path}"

    def render(self, server, path, params=None, **kw):
        self.calls.append(("render", path))
        return True, "12 rows"


@pytest.fixture
def fake_ssrs(monkeypatch):
    fake = FakeSSRS(config.REPORT_SERVERS[config.PUBLISH_SERVER]["test_folder"])
    for name in ("item_type", "list_children", "create_report", "set_shared_datasources", "set_definition",
                 "get_definition", "move", "delete", "portal_link", "render", "put_page", "page_link"):
        monkeypatch.setattr(ssrs, name, getattr(fake, name))
    return fake
