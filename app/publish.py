"""Publishing workflow (report server writes). Hard rules enforced HERE, whatever an agent asks:
  1. publish_test: only a validated .rdl from the workspace, only INTO the server's test folder, never overwriting.
  2. go_live (only after a human approval): MOVE a test item out of the test folder to its final folder (new report),
     or, for a change to an existing live report, back up the live definition first, then replace it.
  3. remove_test: delete only items inside the test folder.
  smoke(): after every test publish/update the test copy is run once per test parameter set (read-only, CSV).
  update_test(): replace a TEST copy with a fixed file (test folder only).
Numbers come from numbering.py and are never reused."""
import os
import time
from pathlib import Path

from . import db, numbering, rdl, site, ssrs, sqldata
from .config import BACKUPS, PUBLISH_SERVER, REPORT_SERVERS, WORKSPACE


class PublishError(Exception):
    pass


def _cfg(server):
    return REPORT_SERVERS[server]


def _in_test(server, path):
    tf = _cfg(server)["test_folder"]
    return bool(tf) and path.lower().startswith(tf.lower() + "/") and "/" not in path[len(tf) + 1:]


def _manager_id():
    r = db.one("select id from agents where can_delegate=1 order by id limit 1")
    return r["id"] if r else None


def get(pid):
    return db.one("select * from publications where id=?", (pid,))


def link(p):
    path = p["final_path"] if p["status"] == "live" else p["test_path"]
    return ssrs.portal_link(p["server"], path) if path else None


# ---------- readiness ----------
NEED_TEST = {"Create Report", "Read Properties"}


def readiness(server=PUBLISH_SERVER):
    """What this Windows account may do in the test folder (read-only check)."""
    tf = _cfg(server)["test_folder"]
    out = {"server": server, "label": _cfg(server)["label"], "test_folder": tf, "account": os.environ.get("USERDOMAIN", "") +
           "\\" + os.environ.get("USERNAME", ""), "folder_link": ssrs.portal_link(server, tf, folder=True) if tf else None}
    try:
        perms = ssrs.permissions(server, tf)
        out["permissions"] = perms
        out["can_publish"] = NEED_TEST.issubset(perms)
        out["can_move_out"] = {"Delete", "Update Properties"}.issubset(perms)
    except ssrs.RSError as e:
        out.update(permissions=[], can_publish=False, can_move_out=False, error=str(e))
    return out


# ---------- data sources ----------
_ds_cache = {}


def _shared_datasources(server):
    c = _ds_cache.get(server)
    if c and time.time() - c[0] < 3600:
        return c[1]
    found = {}
    for f in _cfg(server)["ds_folders"]:
        try:
            for it in ssrs.list_children(server, f):
                if it["type"] == "DataSource":
                    found.setdefault(it["name"].lower(), it["path"])     # first folder wins (/Datasource = house standard)
        except ssrs.RSError:
            pass
    _ds_cache[server] = (time.time(), found)
    return found


def _map_datasources(server, summary):
    shared = _shared_datasources(server)
    mapping, problems = {}, []
    for d in summary["datasources"]:
        ref = d.get("shared_ref")
        if not ref:
            problems.append(f"Data source '{d['name']}' is embedded (connection string inside the report); "
                            "house standard is a shared data source such as " + site.fill("{@MAIN_DS}") + ".")
            continue
        base = ref.rsplit("/", 1)[-1]
        hit = shared.get(base.lower()) or shared.get((base + "_DS").lower())
        if hit:
            mapping[d["name"]] = hit
        else:
            problems.append(f"Shared data source '{ref}' not found in {', '.join(_cfg(server)['ds_folders'])}.")
    return mapping, problems


# ---------- 1. publish to the test folder ----------
def _validate_file(file, new_report=False):
    p = Path(os.path.realpath(str(file).replace("/", os.sep)))
    try:
        p.relative_to(Path(os.path.realpath(WORKSPACE)))
    except ValueError:
        raise PublishError(f"Only files in the workspace can be published (got {file}).")
    if p.suffix.lower() != ".rdl" or not p.is_file():
        raise PublishError(f"Not an existing .rdl file: {p}")
    try:
        summary = rdl.summary(rdl.parse(str(p)))
    except Exception as e:
        raise PublishError(f"RDL cannot be parsed: {e}")
    issues = rdl.lint(str(p))
    errs = [i["msg"] for i in issues if i["level"] == "error"]
    if errs:
        raise PublishError("Validator errors, fix before publishing:\n- " + "\n- ".join(errs[:10]))
    if new_report:   # house style is mandatory for NEW reports (STYLE.md); edits to old reports only warn
        style = [i["msg"] for i in issues if i["code"].startswith("style-") or i["code"] == "page-overflow"]
        if style:
            raise PublishError("House style (library/STYLE.md) not met. New reports must pass it before publishing; "
                               "start from templates/AllCompanies_Skeleton.rdl or the reference in examples/:\n- " +
                               "\n- ".join(style[:12]))
    return p, summary


def publish_test(file, title=None, final_folder=None, replaces=None, agent_id=None, server=PUBLISH_SERVER):
    cfg = _cfg(server)
    tf = cfg["test_folder"]
    if not tf:
        raise PublishError(f"{cfg['label']} has no test folder configured.")
    p, summary = _validate_file(file, new_report=not replaces)
    number = None
    if replaces:
        replaces = "/" + replaces.strip().strip("/")
        if _in_test(server, replaces) or ssrs.item_type(server, replaces) != "Report":
            raise PublishError(f"'{replaces}' is not an existing live report on {cfg['label']}.")
        name = replaces.rsplit("/", 1)[-1]
        title = numbering.split_name(name)[1]
        final_folder = replaces.rsplit("/", 1)[0]
    else:
        chk = numbering.check_title(title or "")
        if not chk["ok"]:
            raise PublishError("Title doesn't follow the naming rules:\n- " + "\n- ".join(chk["issues"]) +
                               f"\nSuggested: {chk['suggested_title']}")
        title = numbering.clean_title(title)
        if final_folder:
            final_folder = "/" + final_folder.strip().strip("/")
            if ssrs.item_type(server, final_folder) != "Folder":
                raise PublishError(f"Final folder '{final_folder}' does not exist on {cfg['label']}. Ask the human.")
            sug = numbering.suggest(final_folder)
            if not sug["ok"]:
                raise PublishError(sug["error"])
            number = sug["number"]
    mapping, ds_problems = _map_datasources(server, summary)
    pid = db.x("""insert into publications(server,file,title,number,final_folder,replaces,status,agent_id,created)
                  values(?,?,?,?,?,?,'publishing',?,?)""",
               (server, str(p), title, number, final_folder, replaces, agent_id, db.now()))
    if replaces:
        test_name = f"{name} (TEST {pid})"
    elif number:
        test_name = f"{number}_{title}"
        numbering.reserve(number, test_name, final_folder, pid)
    else:
        test_name = f"TEST {pid}_{title}"     # number assigned when the final folder is chosen
    test_path = f"{tf}/{test_name}"
    try:
        if ssrs.item_type(server, test_path) != "Unknown":
            raise PublishError(f"'{test_path}' already exists; refusing to overwrite.")
        warns = ssrs.create_report(server, tf, test_name, p.read_bytes())
        if mapping:
            ssrs.set_shared_datasources(server, test_path, mapping)
    except (ssrs.RSError, PublishError) as e:
        db.x("update publications set status='failed', warnings=? where id=?", (str(e), pid))
        if "permission" in str(e).lower() or "rsAccessDenied" in str(e) or "HTTP 401" in str(e):
            e = PublishError(f"{e}\nThe platform account may lack the Publisher role on {tf} ({cfg['label']}).")
        raise PublishError(str(e))
    notes = [w for w in warns if "rsDataSourceReferenceNotPublished" not in w] + ds_problems
    db.x("update publications set status='testing', name=?, test_path=?, warnings=? where id=?",
         (test_name if number or replaces else None, test_path, "\n".join(notes), pid))
    pub = get(pid)
    return {"publication_id": pid, "test_path": test_path, "test_link": link(pub), "number": number,
            "final_name": test_name if number else None, "final_folder": final_folder, "warnings": notes,
            "next": ("Human tests the link. Then raise a report_live approval with this publication_id"
                     + ("" if final_folder else " and the final_folder (ask the human where it belongs)") + ".")}


# ---------- 1b. automatic test run (read-only render of the TEST copy) ----------
def _norm_params(test_params):
    if not test_params:
        return [{}]
    if isinstance(test_params, dict):
        return [test_params]
    return [p for p in test_params if isinstance(p, dict)][:4] or [{}]


def smoke(pid, test_params=None):
    """Run the test copy once per parameter set (CSV, this account). Read-only. Stores and returns the results."""
    p = get(pid)
    if not p or not p["test_path"] or not _in_test(p["server"], p["test_path"]):
        raise PublishError("Automatic test runs only work on a report in the test folder.")
    if test_params is None and p.get("test_params"):
        import json
        test_params = json.loads(p["test_params"])
    results = []
    for params in _norm_params(test_params):
        t0 = time.time()
        ok, detail = ssrs.render(p["server"], p["test_path"], params)
        results.append({"params": params, "ok": ok, "detail": detail, "secs": round(time.time() - t0, 1)})
    import json
    db.x("update publications set smoke=?, test_params=? where id=?",
         (json.dumps(results), json.dumps(test_params) if test_params else p.get("test_params"), pid))
    return results


def smoke_text(results):
    lines = []
    for r in results:
        ps = ", ".join(f"{k}={v}" for k, v in r["params"].items()) or "default values"
        lines.append(f"{'✅' if r['ok'] else '❌'} {ps}: {r['detail']} ({r['secs']}s)")
    return "\n".join(lines)


def preview(pid, params, page=1):
    """Render ONE page of the TEST copy as PNG into workspace/previews (read-only on the server)."""
    import re
    p = get(pid)
    if not p or not p["test_path"] or not _in_test(p["server"], p["test_path"]):
        raise PublishError("Preview works only for a publication whose copy is in the test folder.")
    out_dir = Path(WORKSPACE) / "previews"
    out_dir.mkdir(exist_ok=True)
    tag = re.sub(r"[^\w-]+", "_", "_".join(str(v) for v in params.values()))[:60]
    dest = out_dir / f"pub{pid}_{tag}_p{page}.png"
    ok, detail = ssrs.render(p["server"], p["test_path"], params, fmt="IMAGE",
                             device={"OutputFormat": "PNG", "StartPage": page, "EndPage": page}, save_to=str(dest))
    if not ok:
        return {"ok": False, "error": detail}
    return {"ok": True, "png": str(dest), "page": page,
            "next": "Read the png to look at it. If the page is blank or past the end, the report has fewer pages."}


def update_test(pid, file, test_params=None):
    """Replace the TEST copy of a publication with a fixed workspace file (test folder only; never a live report)."""
    p = get(pid)
    if not p or p["status"] not in ("testing", "failed") or not p["test_path"]:
        raise PublishError(f"Publication #{pid} has no test copy to update.")
    if not _in_test(p["server"], p["test_path"]):
        raise PublishError("Refused: only reports inside the test folder can be updated this way.")
    if ssrs.item_type(p["server"], p["test_path"]) != "Report":
        raise PublishError(f"The test copy {p['test_path']} no longer exists; publish again instead.")
    f, summary = _validate_file(file, new_report=not p["replaces"])
    mapping, problems = _map_datasources(p["server"], summary)
    warns = ssrs.set_definition(p["server"], p["test_path"], f.read_bytes())
    if mapping:
        ssrs.set_shared_datasources(p["server"], p["test_path"], mapping)
    notes = [w for w in warns if "rsDataSourceReferenceNotPublished" not in w] + problems
    db.x("update publications set status='testing', file=?, warnings=? where id=?", (str(f), "\n".join(notes), pid))
    return {"publication_id": pid, "test_path": p["test_path"], "test_link": link(get(pid)), "warnings": notes}


# ---------- 2. go live (approval only) ----------
def go_live(pid, final_folder=None, by=None):
    pub = get(pid)
    if not pub or pub["status"] != "testing":
        raise PublishError(f"Publication #{pid} is not waiting in test (status {pub and pub['status']}).")
    server, cfg = pub["server"], _cfg(pub["server"])
    if not _in_test(server, pub["test_path"]):
        raise PublishError("Test item is not inside the test folder; refusing.")
    if ssrs.item_type(server, pub["test_path"]) != "Report":
        raise PublishError(f"Test item {pub['test_path']} no longer exists on the server.")
    if pub["replaces"]:
        live = pub["replaces"]
        backup = BACKUPS / f"{time.strftime('%Y%m%d-%H%M%S')}_LIVE_{server}_{live.rsplit('/', 1)[-1]}.rdl"
        backup.write_bytes(ssrs.get_definition(server, live))                 # 1. backup live definition
        ssrs.set_definition(server, live, ssrs.get_definition(server, pub["test_path"]))   # 2. replace
        ssrs.delete(server, pub["test_path"])                                 # 3. remove test copy
        db.x("""update publications set status='live', final_path=?, moved=?, moved_by=?, live_backup=? where id=?""",
             (live, db.now(), by, str(backup), pid))
        return f"Live report {live} replaced (subscriptions/permissions kept). Previous version backed up to {backup}."
    folder = "/" + (final_folder or pub["final_folder"] or "").strip().strip("/")
    if folder == "/":
        raise PublishError("No final folder given. Ask the human where the report belongs.")
    if ssrs.item_type(server, folder) != "Folder":
        raise PublishError(f"Final folder '{folder}' does not exist on {cfg['label']}.")
    number, name = pub["number"], pub["name"]
    if not number or (pub["final_folder"] and folder.lower() != pub["final_folder"].lower()
                      and not _number_fits(number, folder)):
        sug = numbering.suggest(folder)
        if not sug["ok"]:
            raise PublishError(sug["error"])
        number = sug["number"]
        name = f"{number}_{pub['title']}"
        numbering.reserve(number, name, folder, pid)
    target = f"{folder}/{name}"
    if ssrs.item_type(server, target) != "Unknown":
        raise PublishError(f"'{target}' already exists; refusing to overwrite.")
    ssrs.move(server, pub["test_path"], target)
    db.x("""update publications set status='live', number=?, name=?, final_folder=?, final_path=?, moved=?, moved_by=?
            where id=?""", (number, name, folder, target, db.now(), by, pid))
    return f"Moved to {target}. Link: {ssrs.portal_link(server, target)}"


def _number_fits(number, folder):
    rng = numbering.folder_range(folder)
    return bool(rng and number.isdigit() and rng[0] <= int(number) <= rng[1])


def remove_test(pid, by=None):
    pub = get(pid)
    if not pub or pub["status"] != "testing":
        raise PublishError("Only a publication still in test can be removed.")
    if not _in_test(pub["server"], pub["test_path"]):
        raise PublishError("Refusing: item is not inside the test folder.")
    if ssrs.item_type(pub["server"], pub["test_path"]) == "Report":
        ssrs.delete(pub["server"], pub["test_path"])
    db.x("update publications set status='removed', moved=?, moved_by=? where id=?", (db.now(), by, pid))
    return f"Test copy {pub['test_path']} removed. Its number (if any) stays retired."


# ---------- 3. watch test runs ----------
def watch():
    pubs = db.q("select * from publications where status='testing' and test_path is not null")
    by_server = {}
    for p in pubs:
        by_server.setdefault(p["server"], []).append(p)
    for server, items in by_server.items():
        sql_server = _cfg(server)["catalog_sql"]
        paths = [p["test_path"] for p in items]
        ph = ",".join("?" * len(paths))
        cn = sqldata._connect(sql_server, "ReportServer")
        try:
            cur = cn.cursor()
            cur.execute(f"""select c.Path, e.UserName, e.TimeStart, e.Status,
                                   e.TimeDataRetrieval + e.TimeProcessing + e.TimeRendering ms, e.[RowCount] rc, e.Format
                            from dbo.ExecutionLogStorage e join dbo.Catalog c on c.ItemID = e.ReportID
                            where c.Path in ({ph}) order by e.TimeStart""", paths)
            runs = cur.fetchall()
        finally:
            cn.rollback()
            cn.close()
        for p in items:
            # skip the platform's own automatic test runs (CSV by this account); humans view in RPL/HTML
            me = (os.environ.get("USERDOMAIN", "") + "\\" + os.environ.get("USERNAME", "")).lower()
            mine = [r for r in runs if r[0].lower() == p["test_path"].lower()
                    and not ((r[6] or "").upper() == "CSV" and (r[1] or "").lower() == me)]
            last = p["last_run"] or ""
            new = [r for r in mine if r[2].isoformat(sep=" ", timespec="seconds") > last]
            users = sorted({r[1] for r in mine if r[1]})
            errors = sum(1 for r in mine if r[3] != "rsSuccess")
            if new:
                lines = []
                for r in new[-5:]:
                    ok = r[3] == "rsSuccess"
                    lines.append(f"{'✅' if ok else '❌'} {r[2]:%d %b %H:%M} {r[1]} — "
                                 f"{'ok' if ok else r[3]}, {r[4] / 1000:.1f}s, {r[5] or 0} rows")
                msg = (f"🧪 Test link of publication #{p['id']} ({p['title']}) was run {len(new)} time(s):\n" +
                       "\n".join(lines))
                if any(r[3] != "rsSuccess" for r in new):
                    msg += ("\nFailing runs: the report server only logs the status code. Ask the tester for the "
                            "on-screen error text, or have the team re-check the dataset SQL for that company.")
                db.note(p["agent_id"] or _manager_id(), msg)
            db.x("update publications set runs=?, errors=?, users=?, last_run=?, last_check=? where id=?",
                 (len(mine), errors, ", ".join(users),
                  mine[-1][2].isoformat(sep=" ", timespec="seconds") if mine else p["last_run"], db.now(), p["id"]))


def summary_for_agent(pid):
    p = get(pid)
    if not p:
        return {"error": "unknown publication"}
    return {k: p[k] for k in ("id", "status", "title", "number", "name", "test_path", "final_folder", "final_path",
                              "replaces", "runs", "errors", "users", "last_run", "warnings")} | {"link": link(p)}
