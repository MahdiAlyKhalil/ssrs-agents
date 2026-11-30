"""Report usage from the SSRS ReportServer catalogs (read-only), kept locally beyond SSRS's 60-day log retention.
Also links each deployed report to the share file(s) with identical content (sha1)."""
import hashlib
import threading
import time

from . import index, sqldata

SERVERS = sqldata.SERVERS
SCHEMA = """
create table if not exists deployed(
  server text, item_id text, path text, name text, folder text, created text, modified text, size int,
  sha1 text, created_by text, modified_by text, hidden int, seen real, primary key(server,item_id));
create index if not exists ix_dep_sha on deployed(sha1);
create index if not exists ix_dep_name on deployed(name collate nocase);
create index if not exists ix_files_name on files(name collate nocase);
create table if not exists usage_day(
  server text, item_id text, day text, runs int, users int, errors int, subs int, avg_ms int, max_ms int,
  last_run text, primary key(server,item_id,day));
create table if not exists usage_user_day(
  server text, item_id text, user text, day text, runs int, primary key(server,item_id,user,day));
"""
status = {"running": False, "phase": "idle", "message": "", "finished": None}
_lock = threading.Lock()


def init():
    c = index.conn()
    try:
        c.executescript(SCHEMA)
    finally:
        c.close()


def _q(server, sql, params=()):
    """Internal catalog queries (fixed SQL written here, not by agents). Read-only connection, rolled back."""
    cn = sqldata._connect(server, "ReportServer")
    try:
        cur = cn.cursor()
        cur.execute(sql, params)
        cols = [d[0] for d in cur.description]
        return [dict(zip(cols, r)) for r in cur.fetchall()]
    finally:
        cn.rollback()
        cn.close()


def _iso(v):
    return v.isoformat(sep=" ", timespec="seconds") if hasattr(v, "isoformat") else v


def sync():
    if not _lock.acquire(blocking=False):
        return False
    status.update(running=True, phase="starting", message="")
    t0 = time.time()
    try:
        init()
        c = index.conn()
        notes = []
        # (lower name, size) of every share file, loaded once: O(1) candidate checks instead of a table scan per report
        share_keys = {(n.lower(), s) for n, s in c.execute("select name, size from files")}
        for srv in SERVERS:
            # 1. catalog of deployed reports (metadata only)
            status["phase"] = f"{srv}: reading catalog"
            rows = _q(srv, """select cast(c.ItemID as varchar(36)) item_id, c.Path, c.Name, c.CreationDate, c.ModifiedDate,
                                     datalength(c.Content) size, c.Hidden, cu.UserName created_by, mu.UserName modified_by
                              from dbo.Catalog c left join dbo.Users cu on cu.UserID=c.CreatedByID
                              left join dbo.Users mu on mu.UserID=c.ModifiedByID where c.Type=2""")
            known = {r["item_id"]: (r["modified"], r["sha1"]) for r in
                     c.execute("select item_id, modified, sha1 from deployed where server=?", (srv,))}
            now = time.time()
            need_content = []
            for r in rows:
                mod = _iso(r["ModifiedDate"])
                prev = known.get(r["item_id"])
                sha = prev[1] if prev and prev[0] == mod else None
                c.execute("""insert or replace into deployed(server,item_id,path,name,folder,created,modified,size,sha1,
                             created_by,modified_by,hidden,seen) values(?,?,?,?,?,?,?,?,?,?,?,?,?)""",
                          (srv, r["item_id"], r["Path"], r["Name"], r["Path"].rsplit("/", 1)[0], _iso(r["CreationDate"]),
                           mod, r["size"] or 0, sha, r["created_by"], r["modified_by"], int(bool(r["Hidden"])), now))
                if sha is None and r["size"]:
                    # only download content when a share file has the same name AND size (likely identical)
                    if (r["Name"].lower() + ".rdl", r["size"]) in share_keys:
                        need_content.append(r["item_id"])
            c.execute("delete from deployed where server=? and seen<?", (srv, now - 1))   # removed from server
            c.commit()
            # 2. content hashes for likely matches, in small throttled batches
            for i in range(0, len(need_content), 25):
                status["phase"] = f"{srv}: matching content {i}/{len(need_content)}"
                batch = need_content[i:i + 25]
                ph = ",".join("?" * len(batch))
                for r in _q(srv, f"select cast(ItemID as varchar(36)) item_id, Content from dbo.Catalog where ItemID in ({ph})",
                            batch):
                    if r["Content"] is not None:
                        c.execute("update deployed set sha1=? where server=? and item_id=?",
                                  (hashlib.sha1(bytes(r["Content"])).hexdigest(), srv, r["item_id"]))
                c.commit()
                time.sleep(0.2)
            # 3. execution log, aggregated per report per day, incremental (re-pull from the last synced day)
            status["phase"] = f"{srv}: reading execution log"
            wm = c.execute("select max(day) from usage_day where server=?", (srv,)).fetchone()[0] or "1900-01-01"
            days = _q(srv, """select cast(ReportID as varchar(36)) item_id, convert(char(10), TimeStart, 120) day,
                                count(*) runs, count(distinct UserName) users,
                                sum(case when Status<>'rsSuccess' then 1 else 0 end) errors,
                                sum(case when RequestType=1 then 1 else 0 end) subs,
                                avg(cast(TimeDataRetrieval+TimeProcessing+TimeRendering as bigint)) avg_ms,
                                max(TimeDataRetrieval+TimeProcessing+TimeRendering) max_ms, max(TimeStart) last_run
                              from dbo.ExecutionLogStorage where TimeStart >= ? and ReportID is not null
                              group by ReportID, convert(char(10), TimeStart, 120)""", (wm,))
            users = _q(srv, """select cast(ReportID as varchar(36)) item_id, UserName, convert(char(10), TimeStart, 120) day,
                                 count(*) runs from dbo.ExecutionLogStorage where TimeStart >= ? and ReportID is not null
                               group by ReportID, UserName, convert(char(10), TimeStart, 120)""", (wm,))
            c.execute("delete from usage_day where server=? and day>=?", (srv, wm))
            c.execute("delete from usage_user_day where server=? and day>=?", (srv, wm))
            c.executemany("insert into usage_day values(?,?,?,?,?,?,?,?,?,?)",
                          [(srv, d["item_id"], d["day"], d["runs"], d["users"], d["errors"], d["subs"], d["avg_ms"],
                            d["max_ms"], _iso(d["last_run"])) for d in days])
            c.executemany("insert into usage_user_day values(?,?,?,?,?)",
                          [(srv, u["item_id"], u["UserName"] or "?", u["day"], u["runs"]) for u in users])
            c.commit()
            notes.append(f"{srv}: {len(rows)} reports, {len(need_content)} hashed, {len(days)} report-days")
        c.execute("insert or replace into meta values('usage_sync', ?)", (str(time.time()),))
        c.commit()
        c.close()
        status.update(phase="idle", finished=time.time(), message="; ".join(notes) + f" ({time.time() - t0:.0f}s)")
        return True
    except Exception as e:
        status.update(phase="failed", message=str(e)[:300])
        return False
    finally:
        status["running"] = False
        _lock.release()


def start_background():
    if status["running"]:
        return False
    threading.Thread(target=sync, daemon=True, name="usage-sync").start()
    return True


def last_sync():
    init()
    c = index.conn()
    try:
        r = c.execute("select v from meta where k='usage_sync'").fetchone()
        return float(r[0]) if r else None
    finally:
        c.close()


# ---------------- queries ----------------
def _since(days):
    return time.strftime("%Y-%m-%d", time.localtime(time.time() - days * 86400))


STATS_SQL = """
  select d.server, d.item_id, d.path, d.name, d.modified, d.size, d.sha1, d.hidden, d.modified_by,
    coalesce(sum(u.runs),0) runs, coalesce(sum(u.errors),0) errors, coalesce(sum(u.subs),0) subs,
    max(u.last_run) last_run, cast(sum(u.avg_ms*u.runs)*1.0/nullif(sum(u.runs),0) as int) avg_ms, max(u.max_ms) max_ms,
    (select count(distinct user) from usage_user_day x where x.server=d.server and x.item_id=d.item_id and x.day>=?) users,
    (select count(*) from files f where f.sha1=d.sha1) share_copies
  from deployed d left join usage_day u on u.server=d.server and u.item_id=d.item_id and u.day>=?
"""


def overview(kind="top", days=60, server="", folder="", limit=100):
    init()
    c = index.conn()
    try:
        since = _since(days)
        where, args = [], [since, since]
        if server:
            where.append("d.server=?")
            args.append(server)
        if folder:
            where.append("d.path like ?")
            args.append(f"%{folder}%")
        w = (" where " + " and ".join(where)) if where else ""
        having, order = {
            "top": ("", "runs desc"),
            "unused": (" having coalesce(sum(u.runs),0)=0", "d.modified asc"),
            "slowest": (" having sum(u.runs)>=3", "avg_ms desc"),
            "errors": (" having sum(u.errors)>0", "errors desc"),
            "recent": ("", "d.modified desc"),
        }.get(kind, ("", "runs desc"))
        rows = c.execute(STATS_SQL + w + " group by d.server, d.item_id" + having + f" order by {order} limit ?",
                         args + [limit]).fetchall()
        return [dict(r) for r in rows]
    finally:
        c.close()


def summary(days=60):
    init()
    c = index.conn()
    try:
        since = _since(days)
        out = {}
        for srv in SERVERS:
            dep = c.execute("select count(*) from deployed where server=?", (srv,)).fetchone()[0]
            used = c.execute("select count(distinct item_id) from usage_day where server=? and day>=? and "
                             "item_id in (select item_id from deployed where server=?)", (srv, since, srv)).fetchone()[0]
            runs = c.execute("select coalesce(sum(runs),0), coalesce(sum(errors),0) from usage_day where server=? and day>=?",
                             (srv, since)).fetchone()
            users = c.execute("select count(distinct user) from usage_user_day where server=? and day>=?",
                              (srv, since)).fetchone()[0]
            matched = c.execute("select count(*) from deployed d where server=? and exists(select 1 from files f where f.sha1=d.sha1)",
                                (srv,)).fetchone()[0]
            first = c.execute("select min(day) from usage_day where server=?", (srv,)).fetchone()[0]
            out[srv] = {"deployed": dep, "used": used, "unused": dep - used, "runs": runs[0], "errors": runs[1],
                        "users": users, "matched_to_share": matched, "history_from": first}
        out["share_files"] = c.execute("select count(*) from files").fetchone()[0]
        out["share_files_deployed"] = c.execute(
            "select count(*) from files f where f.sha1 in (select sha1 from deployed where sha1 is not null)").fetchone()[0]
        return out
    finally:
        c.close()


def daily(days=60):
    init()
    c = index.conn()
    try:
        return [dict(r) for r in c.execute("""select day, sum(runs) runs, sum(errors) errors from usage_day where day>=?
                                              group by day order by day""", (_since(days),))]
    finally:
        c.close()


def for_report(name_or_path, days=60):
    """Usage of a deployed report by name/path, or of a share file path (via identical content)."""
    init()
    c = index.conn()
    try:
        key = name_or_path.strip()
        since = _since(days)
        if key.lower().endswith(".rdl"):     # share file -> sha1 -> deployed items; else by name
            f = c.execute("select sha1, name from files where path=?", (key,)).fetchone()
            if f:
                rows = c.execute(STATS_SQL + " where d.sha1=? group by d.server,d.item_id", (since, since, f["sha1"])).fetchall()
                same_name = c.execute(STATS_SQL + " where d.name=? collate nocase and coalesce(d.sha1,'')!=? "
                                      "group by d.server,d.item_id", (since, since, f["name"][:-4], f["sha1"])).fetchall()
                return {"share_file": key, "deployed_identical": [dict(r) for r in rows],
                        "deployed_same_name_but_different_content": [dict(r) for r in same_name]}
            key = key.replace("\\", "/").rsplit("/", 1)[-1][:-4]
        rows = c.execute(STATS_SQL + " where d.name=? collate nocase or d.path=? group by d.server,d.item_id",
                         (since, since, key, key)).fetchall()
        res = []
        for r in rows:
            d = dict(r)
            d["top_users"] = [dict(u) for u in c.execute(
                """select user, sum(runs) runs, max(day) last_day from usage_user_day where server=? and item_id=? and day>=?
                   group by user order by runs desc limit 10""", (d["server"], d["item_id"], since))]
            d["share_files_identical"] = [x[0] for x in c.execute("select path from files where sha1=? limit 20", (d["sha1"],))] \
                if d["sha1"] else []
            res.append(d)
        return res or {"not_deployed": key}
    finally:
        c.close()


def status_for_files(rows, days=60):
    """For library rows: {path: {'state': live|drift|none, 'runs': n, 'last_run': ...}}."""
    if not rows:
        return {}
    init()
    c = index.conn()
    try:
        since = _since(days)
        out = {}
        for r in rows:
            live = c.execute("""select d.server, d.path, coalesce(sum(u.runs),0) runs, max(u.last_run) last_run from deployed d
                                left join usage_day u on u.server=d.server and u.item_id=d.item_id and u.day>=?
                                where d.sha1=? group by d.server, d.item_id""", (since, r.get("sha1") or "-")).fetchall()
            if live:
                out[r["path"]] = {"state": "live", "runs": sum(x["runs"] for x in live),
                                  "last_run": max((x["last_run"] or "") for x in live), "where": [x["path"] for x in live]}
                continue
            name = (r.get("name") or "")[:-4]
            drift = c.execute("select path from deployed where name=? collate nocase limit 3", (name,)).fetchall()
            out[r["path"]] = {"state": "drift", "where": [x[0] for x in drift]} if drift else {"state": "none"}
        return out
    finally:
        c.close()
