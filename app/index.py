"""Searchable index of every report on the SSRS share (SQLite FTS5, separate DB file).
Incremental: a file is only re-read when its size or mtime changed."""
import hashlib
import json
import os
import re
import sqlite3
import threading
import time
from concurrent.futures import ThreadPoolExecutor

from . import rdl
from .config import SSRS_ROOT, DATA

IDX_PATH = DATA / "index.db"
WORKERS = 8
SCHEMA = """
create table if not exists files(
  path text primary key, folder text, company text, name text, is_copy_folder int,
  size int, mtime real, sha1 text, indexed real, error text,
  schema text, datasources text, parameters text, tables text, datasets text);
create index if not exists ix_files_sha on files(sha1);
create index if not exists ix_files_company on files(company);
create virtual table if not exists fts using fts5(path unindexed, name, company, params, tables, datasets, sql,
  tokenize="unicode61 tokenchars '_$'");
create table if not exists meta(k text primary key, v text);
"""
COMPANY = re.compile(r"Reports?_Analysis_([A-Za-z0-9]+)", re.I)

status = {"running": False, "phase": "idle", "seen": 0, "todo": 0, "done": 0, "errors": 0,
          "started": None, "finished": None, "message": ""}
_lock = threading.Lock()


def conn():
    c = sqlite3.connect(IDX_PATH, timeout=60)
    c.row_factory = sqlite3.Row
    c.execute("pragma journal_mode=wal")
    return c


def init():
    with conn() as c:
        c.executescript(SCHEMA)


def _company(rel):
    top = rel.split(os.sep)[0]
    m = COMPANY.search(top)
    return (m.group(1).upper() if m else top), (" - Copy" in top or top.lower().endswith("copy"))


def _scan():
    for dp, dns, fns in os.walk(SSRS_ROOT):
        for f in fns:
            if f.lower().endswith(".rdl"):
                full = os.path.join(dp, f)
                try:
                    st = os.stat(full)
                except OSError:
                    continue
                yield full, st.st_size, st.st_mtime


def _process(full):
    rel = os.path.relpath(full, SSRS_ROOT)
    company, is_copy = _company(rel)
    row = {"path": full, "folder": os.path.dirname(rel), "company": company, "name": os.path.basename(full),
           "is_copy_folder": int(is_copy), "error": None, "schema": "", "datasources": "[]", "parameters": "[]",
           "tables": "", "datasets": "[]", "sha1": ""}
    try:
        st = os.stat(full)
        row["size"], row["mtime"] = st.st_size, st.st_mtime
        data = open(full, "rb").read()
        row["sha1"] = hashlib.sha1(data).hexdigest()
        p = rdl.parse(data)
        row["schema"] = p["schema"]
        row["datasources"] = json.dumps([{k: d[k] for k in ("name", "shared_ref", "provider")} for d in p["datasources"]])
        row["parameters"] = json.dumps(p["parameters"])
        row["tables"] = "\n".join(p["tables"])
        row["datasets"] = json.dumps([{"name": d["name"], "datasource": d["datasource"], "command_type": d["command_type"],
                                       "fields": [f["name"] for f in d["fields"]], "tables": d.get("tables", []),
                                       "sql_len": len(d["command_text"])} for d in p["datasets"]])
        sql = "\n".join(d["command_text"] for d in p["datasets"])[:200000]
    except Exception as e:
        row["error"] = f"{type(e).__name__}: {e}"[:300]
        row.setdefault("size", 0)
        row.setdefault("mtime", 0)
        sql = ""
    return row, sql


def _remove(c, path):
    # fts rowid == files.rowid, so deletes are O(log n) instead of a full FTS scan
    old = c.execute("select rowid from files where path=?", (path,)).fetchone()
    if old:
        c.execute("delete from fts where rowid=?", (old[0],))
        c.execute("delete from files where rowid=?", (old[0],))


def _write(c, row, sql):
    row["indexed"] = time.time()
    _remove(c, row["path"])
    cols = ",".join(row)
    rid = c.execute(f"insert into files({cols}) values({','.join('?' * len(row))})", tuple(row.values())).lastrowid
    params = " ".join(p["name"] + " " + p.get("prompt", "") for p in json.loads(row["parameters"]))
    dsets = " ".join(d["name"] + " " + " ".join(d["fields"]) for d in json.loads(row["datasets"]))
    c.execute("insert into fts(rowid,path,name,company,params,tables,datasets,sql) values(?,?,?,?,?,?,?,?)",
              (rid, row["path"], row["name"].replace("_", " ") + " " + row["name"], row["company"], params,
               row["tables"].replace("\n", " "), dsets, sql))


PARSER_VERSION = "2"   # bump when rdl.py parsing changes -> next run re-reads everything


def run_index(force=False):
    if not _lock.acquire(blocking=False):
        return False
    try:
        init()
        status.update(running=True, phase="scanning share", seen=0, todo=0, done=0, errors=0,
                      started=time.time(), finished=None, message="")
        c = conn()
        pv = c.execute("select v from meta where k='parser_version'").fetchone()
        force = force or not pv or pv[0] != PARSER_VERSION
        known = {} if force else {r["path"]: (r["size"], r["mtime"])
                                  for r in c.execute("select path,size,mtime from files")}
        if force:
            known_paths = {r[0] for r in c.execute("select path from files")}
        todo, present = [], set()
        for full, size, mtime in _scan():
            present.add(full)
            status["seen"] += 1
            k = known.get(full)
            if not k or k[0] != size or abs((k[1] or 0) - mtime) > 1:
                todo.append(full)
        gone = (known_paths if force else set(known)) - present
        for g in gone:
            _remove(c, g)
        c.commit()
        status.update(phase="reading reports", todo=len(todo))
        with ThreadPoolExecutor(WORKERS) as ex:
            for i, (row, sql) in enumerate(ex.map(_process, todo), 1):
                _write(c, row, sql)
                status["done"] = i
                if row["error"]:
                    status["errors"] += 1
                if i % 200 == 0:
                    c.commit()
        c.execute("insert or replace into meta values('last_full', ?)", (str(time.time()),))
        c.execute("insert or replace into meta values('parser_version', ?)", (PARSER_VERSION,))
        c.commit()
        c.close()
        status.update(phase="idle", finished=time.time(),
                      message=f"{status['seen']} files, {len(todo)} (re)indexed, {len(gone)} removed")
        return True
    except Exception as e:
        status.update(phase="failed", message=str(e)[:300])
        return False
    finally:
        status["running"] = False
        _lock.release()


def needs_rebuild():
    init()
    c = conn()
    try:
        pv = c.execute("select v from meta where k='parser_version'").fetchone()
        return not pv or pv[0] != PARSER_VERSION
    finally:
        c.close()


def start_background():
    if status["running"]:
        return False
    threading.Thread(target=run_index, daemon=True, name="rdl-indexer").start()
    return True


# ---------------- queries ----------------
def _fts_query(q):
    terms = re.findall(r"[\w$]+", q)
    return " ".join(f'"{t}"*' for t in terms) if terms else None


def stats():
    if not IDX_PATH.exists():
        return {"files": 0}
    c = conn()
    try:
        init()
        r = c.execute("""select count(*) files, sum(error is not null) broken, count(distinct sha1) uniq,
                         count(distinct company) companies from files""").fetchone()
        last = c.execute("select v from meta where k='last_full'").fetchone()
        return dict(r) | {"last_full": float(last["v"]) if last else None}
    finally:
        c.close()


def search(q="", company="", include_copies=False, limit=25, offset=0):
    c = conn()
    try:
        where, args = [], []
        fq = _fts_query(q) if q else None
        base, cte = "from files f", ""
        if fq:
            # MATERIALIZED stops SQLite flattening bm25() into the grouped query (bm25 can't run in an aggregate)
            cte = "with s as materialized (select rowid rid, bm25(fts, 0, 10, 3, 2, 4, 3, 1) score from fts where fts match ?) "
            base += " join s on s.rid=f.rowid"
            args.append(fq)
        if company:
            where.append("f.company=?")
            args.append(company.upper())
        if not include_copies:
            where.append("f.is_copy_folder=0")
        w = (" where " + " and ".join(where)) if where else ""
        # identical files (same sha1) collapse to one row; 'dupes' says how many copies exist
        grp = " group by coalesce(nullif(f.sha1,''), f.path)"
        score = "min(s.score) score," if fq else ""
        order = " order by score" if fq else " order by f.company, f.name"
        rows = c.execute(f"""{cte}select {score} f.path,f.name,f.company,f.folder,f.size,f.mtime,f.sha1,f.error,f.parameters,
                             f.tables,f.datasets,(select count(*) from files d where d.sha1=f.sha1 and d.sha1!='')-1 dupes
                             {base}{w}{grp}{order} limit ? offset ?""", args + [limit, offset]).fetchall()
        total = c.execute(f"{cte}select count(*) from (select 1 {base}{w}{grp})", args).fetchone()[0]
        return [dict(r) for r in rows], total
    except sqlite3.OperationalError as e:
        return [{"error": str(e)}], 0
    finally:
        c.close()


def details(path):
    c = conn()
    try:
        r = c.execute("select * from files where path=?", (path,)).fetchone()
        if not r:
            return None
        d = dict(r)
        d["duplicates"] = [x["path"] for x in c.execute(
            "select path from files where sha1=? and path!=? and sha1!='' limit 50", (d["sha1"], path))]
        return d
    finally:
        c.close()


def by_table(table, limit=50):
    c = conn()
    try:
        rows = c.execute("""select path,name,company from files where is_copy_folder=0 and
                            (lower(tables) like ? ) order by company,name limit ?""",
                         (f"%{table.lower().strip('[]')}%", limit)).fetchall()
        return [dict(r) for r in rows]
    finally:
        c.close()


def companies():
    c = conn()
    try:
        init()
        return [r[0] for r in c.execute("select distinct company from files order by 1")]
    finally:
        c.close()
