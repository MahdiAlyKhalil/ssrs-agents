"""Read-only SQL Server access for agents.
Defense in depth: (1) the login itself is db_datareader + db_denydatawriter (verified),
(2) statement filter: SELECT-only, (3) READ UNCOMMITTED + lock timeout so production NAV is never blocked,
(4) every query rolled back, time/row capped and audit-logged."""
import datetime
import decimal
import os
import re
import sqlite3
import time
import xml.etree.ElementTree as ET

import pyodbc

from . import secrets_store
from .config import DB_PATH, SSRS_ROOT, SQL_SERVERS, SITE

SERVERS = list(SQL_SERVERS)
LOGIN = SITE.get("sql_login", "report_reader")
QUERY_TIMEOUT = 60
MAX_ROWS_CAP = 1000

# One left-to-right pass, like SQL Server's own lexer: whichever of string / quoted name / comment STARTS first wins,
# so '--' inside a string can't hide code, and 'drop' inside [brackets] or a comment can't trigger a false refusal.
# Unclosed strings/comments don't match and stay visible to the keyword check (fails safe).
_LEX = re.compile(r"(?P<str>N?'(?:[^']|'')*')|(?P<name>\[[^\]]*\]|\"(?:[^\"]|\"\")*\")|(?P<comment>--[^\n]*|/\*.*?\*/)",
                  re.S)
FORBIDDEN = re.compile(
    r"\b(insert|update|delete|merge|drop|alter|create|truncate|exec|execute|grant|revoke|deny|backup|restore|dbcc|"
    r"shutdown|kill|openrowset|opendatasource|openquery|openxml|bulk|reconfigure|waitfor|use|sp_\w+|xp_\w+|"
    r"begin\s+tran\w*|commit|rollback|save\s+tran\w*|setuser|revert)\b", re.I)
INTO = re.compile(r"\binto\b(?!\s*#)", re.I)  # SELECT ... INTO #temp is allowed (tempdb), INTO real table is not


class SqlError(Exception):
    pass


def check_sql(sql):
    s = _LEX.sub(lambda m: "''" if m.group("str") else "[x]" if m.group("name") else " ", sql)
    m = FORBIDDEN.search(s)
    if m:
        raise SqlError(f"Refused: '{m.group(0)}' is not allowed. Only read-only SELECT queries "
                       "(with DECLARE/SET @variables, CTEs and #temp tables) are permitted.")
    if INTO.search(s):
        raise SqlError("Refused: SELECT ... INTO is only allowed into #temp tables.")
    if not re.search(r"\bselect\b", s, re.I):
        raise SqlError("Refused: the statement must contain a SELECT.")
    return True


def _connect(server, database=None):
    if server.lower() not in SERVERS:
        raise SqlError(f"Unknown server '{server}'. Available: {', '.join(SERVERS)}")
    pw = secrets_store.get_secret("sql_password")
    if not pw:
        raise SqlError("SQL password not configured (admin: Settings).")
    cs = (f"DRIVER={{SQL Server}};SERVER={server};UID={LOGIN};PWD={{{pw}}};APP=SSRS-Agents (read-only)"
          + (f";DATABASE={database}" if database else ""))
    cn = pyodbc.connect(cs, timeout=10, autocommit=False)
    cn.timeout = QUERY_TIMEOUT
    cur = cn.cursor()
    cur.execute("SET TRANSACTION ISOLATION LEVEL READ UNCOMMITTED; SET LOCK_TIMEOUT 5000; SET NOCOUNT ON;")
    return cn


def _val(v):
    if v is None or isinstance(v, (int, float, bool)):
        return v
    if isinstance(v, decimal.Decimal):
        return float(v)
    if isinstance(v, (datetime.date, datetime.datetime, datetime.time)):
        return v.isoformat()
    if isinstance(v, (bytes, bytearray)):
        return "0x" + bytes(v[:16]).hex() + ("…" if len(v) > 16 else "")
    s = str(v)
    return s if len(s) <= 300 else s[:300] + "…"


def _log(server, database, sql, status, rows, ms, agent):
    try:
        c = sqlite3.connect(DB_PATH, timeout=30)
        c.execute("""create table if not exists sql_log(id integer primary key autoincrement, ts integer, agent text,
                     server text, database text, sql text, status text, rows integer, ms integer)""")
        c.execute("insert into sql_log(ts,agent,server,database,sql,status,rows,ms) values(?,?,?,?,?,?,?,?)",
                  (int(time.time()), agent, server, database, sql[:20000], status[:500], rows, ms))
        c.commit()
        c.close()
    except Exception:
        pass


def _too_wide_for_ssrs(description, rows):
    """Decimal columns whose values (integer digits + scale) reach 27+ digits: at or near the report server's .NET
    decimal limit (~28-29). Value-based, so plain NAV columns with small values don't raise noise; a bigger company or
    year pushes such a column over the limit."""
    import decimal
    out = []
    for i, d in enumerate(description):
        if d[1] is not decimal.Decimal:
            continue
        scale = d[5] or 0
        digits = 0
        for r in rows:
            v = r[i]
            if isinstance(v, decimal.Decimal) and v.is_finite():
                t = v.as_tuple()
                digits = max(digits, max(len(t.digits) + t.exponent, 0) + max(scale, -t.exponent))
        if digits >= 27:
            out.append(f"{d[0]} ({digits} digits)")
    return out


def run_query(server, database, sql, params=None, max_rows=100, agent=None):
    max_rows = max(1, min(int(max_rows or 100), MAX_ROWS_CAP))
    t0 = time.time()
    try:
        check_sql(sql)
    except SqlError as e:
        _log(server, database, sql, f"refused: {e}", 0, 0, agent)
        raise
    # parameters -> DECLARE @name NVARCHAR(4000) = ?   (implicit conversion handles dates/numbers)
    decl, vals = "", []
    for k, v in (params or {}).items():
        if not re.fullmatch(r"@?\w+", k):
            raise SqlError(f"Bad parameter name {k}")
        decl += f"DECLARE @{k.lstrip('@')} NVARCHAR(4000) = ?;\n"
        vals.append(None if v is None else str(v))
    cn = None
    try:
        cn = _connect(server, database)
        cur = cn.cursor()
        cur.execute(decl + sql, vals)
        while cur.description is None and cur.nextset():   # skip DECLARE/SET/#temp statements
            pass
        if cur.description is None:
            raise SqlError("The batch returned no result set.")
        cols = [d[0] for d in cur.description]
        rows = cur.fetchmany(max_rows + 1)
        more = len(rows) > max_rows
        out = {"columns": cols, "rows": [[_val(v) for v in r] for r in rows[:max_rows]],
               "row_count": min(len(rows), max_rows), "truncated": more,
               "elapsed_ms": int((time.time() - t0) * 1000)}
        wide = _too_wide_for_ssrs(cur.description, rows)
        if wide:
            out["warning"] = ("SSRS overflow risk: column(s) " + ", ".join(wide) + " are decimals wider than the report "
                              "server's .NET decimal (28-29 digits). In a report this crashes with OverflowException. "
                              "CAST them to decimal(19,2) in the dataset query.")
        _log(server, database, sql, "ok", out["row_count"], out["elapsed_ms"], agent)
        return out
    except pyodbc.Error as e:
        msg = re.sub(r"\[Microsoft\]\[ODBC SQL Server Driver\]\[SQL Server\]", "", str(e.args[-1] if e.args else e))
        _log(server, database, sql, f"error: {msg}", 0, int((time.time() - t0) * 1000), agent)
        raise SqlError(f"SQL error: {msg[:800]}")
    finally:
        if cn is not None:
            try:
                cn.rollback()
            finally:
                cn.close()


def _meta(server, database, sql, params=()):
    cn = _connect(server, database)
    try:
        cur = cn.cursor()
        cur.execute(sql, params)
        cols = [d[0] for d in cur.description]
        return [dict(zip(cols, [_val(v) for v in r])) for r in cur.fetchall()]
    finally:
        cn.rollback()
        cn.close()


def list_databases(server=None):
    out = {}
    for s in ([server] if server else SERVERS):
        out[s] = [r["name"] for r in _meta(s, None, "select name from sys.databases where state_desc='ONLINE' "
                                                    "and has_dbaccess(name)=1 and database_id>4 order by name")]
    return out


def list_tables(server, database, filter="", limit=200):
    like = f"%{filter}%" if filter else "%"
    return _meta(server, database, f"""
        select top {int(min(limit, 1000))} s.name [schema], o.name [table], o.type_desc [type],
               (select sum(p.rows) from sys.partitions p where p.object_id=o.object_id and p.index_id in (0,1)) approx_rows
        from sys.objects o join sys.schemas s on s.schema_id=o.schema_id
        where o.type in ('U','V') and o.name like ? order by o.name""", (like,))


def describe_table(server, database, table):
    name = table.replace("[", "").replace("]", "")
    schema, tbl = (name.split(".", 1) if "." in name and name.count("$") == 0 else ("dbo", name))
    cols = _meta(server, database, """
        select c.name [column], t.name [type], c.max_length, c.precision, c.scale, c.is_nullable
        from sys.columns c join sys.types t on t.user_type_id=c.user_type_id
        where c.object_id=object_id(?) order by c.column_id""", (f"[{schema}].[{tbl}]",))
    if not cols:
        raise SqlError(f"Table/view not found: [{schema}].[{tbl}] in {database} on {server}")
    idx = _meta(server, database, """
        select i.name [index], i.type_desc, i.is_primary_key,
          stuff((select ','+c.name from sys.index_columns ic join sys.columns c on c.object_id=ic.object_id
                 and c.column_id=ic.column_id where ic.object_id=i.object_id and ic.index_id=i.index_id
                 and ic.is_included_column=0 order by ic.key_ordinal for xml path('')),1,1,'') [keys]
        from sys.indexes i where i.object_id=object_id(?) and i.type>0""", (f"[{schema}].[{tbl}]",))
    rows = _meta(server, database, "select sum(rows) n from sys.partitions where object_id=object_id(?) and index_id in (0,1)",
                 (f"[{schema}].[{tbl}]",))
    return {"table": f"[{schema}].[{tbl}]", "approx_rows": rows[0]["n"] if rows else None, "columns": cols, "indexes": idx}


# ---------- shared data sources (.rds on the share) -> server/database ----------
_DS_CACHE = {"t": 0, "map": None}


def _scan_rds():
    found = {}
    for dp, _, fns in os.walk(SSRS_ROOT):
        for f in fns:
            if f.lower().endswith(".rds"):
                try:
                    root = ET.parse(os.path.join(dp, f)).getroot()
                    cs = next((e.text for e in root.iter() if e.tag.rsplit("}", 1)[-1] == "ConnectString"), "") or ""
                    ext = next((e.text for e in root.iter() if e.tag.rsplit("}", 1)[-1] == "Extension"), "") or ""
                except Exception:
                    continue
                m_srv = re.search(r"(?i)data source\s*=\s*([^;]+)", cs)
                m_db = re.search(r"(?i)initial catalog\s*=\s*([^;]+)", cs)
                d = found.setdefault(f[:-4].lower(), {"name": f[:-4], "type": ext, "variants": set()})
                d["variants"].add(((m_srv.group(1).strip() if m_srv else ""), (m_db.group(1).strip() if m_db else "")))
    return found


def datasource_map(refresh=False):
    """name -> {host (as written), database, resolved server(s) we can query}."""
    if _DS_CACHE["map"] is not None and not refresh and time.time() - _DS_CACHE["t"] < 86400:
        return _DS_CACHE["map"]
    dbs = {}
    try:
        for s, names in list_databases().items():
            for n in names:
                dbs.setdefault(n.lower(), []).append(s)
    except Exception:
        pass
    m = _scan_rds()
    for d in m.values():
        variants = sorted(d.pop("variants"))
        d["definitions_on_share"] = [f"{h} / {db}" for h, db in variants]
        guess = re.sub(r"(?i)_?ds$", "", d["name"])
        # candidates: every (host, db) written in the .rds copies, then the name without _DS
        cands = [(h.lower().split(".")[0].split("\\")[0], db) for h, db in variants] + [("", guess)]
        d.update(database=None, servers=[])
        for host, dbname in cands:
            on = dbs.get((dbname or "").lower(), [])
            if on:
                d["database"] = next(n for s in on for n in [dbname])
                d["servers"] = [s for s in on if s == host] or on   # prefer the server the .rds names
                break
        d["queryable"] = bool(d["servers"]) and d["type"].upper() in ("SQL", "")
        if not d["queryable"]:
            d["note"] = ("Analysis Services cube - not queryable here" if d["type"].upper() == "OLEDB-MD"
                         else "database not found on " + "/".join(SERVERS))
    _DS_CACHE.update(t=time.time(), map=m)
    return m


def resolve_datasource(name):
    m = datasource_map()
    key = name.lower().removesuffix(".rds")
    if key in m:
        return m[key]
    near = [v for k, v in m.items() if key in k][:10]
    if near:
        return {"not_exact": True, "candidates": near}
    raise SqlError(f"No shared data source named '{name}' on the share")
