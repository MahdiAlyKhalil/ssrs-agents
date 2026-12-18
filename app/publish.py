"""Publishing workflow (report server writes). Hard rules enforced HERE, whatever an agent asks:
  1. publish_test: only a validated .rdl from the workspace, only INTO the server's test folder, never overwriting.
  2. go_live (only after a human approval): MOVE a test item out of the test folder to its final folder (new report),
     or, for a change to an existing live report, back up the live definition first, then replace it.
  3. remove_test: delete only items inside the test folder.
  smoke(): after every test publish/update the test copy is run once per test parameter set (read-only, CSV).
  update_test(): replace a TEST copy with a fixed file (test folder only).
Numbers come from numbering.py and are never reused.
Every server's test folder is /AI_Test (settings). A report is tested on the server it belongs to.
Share side (Reports_AI_Backup): the previous live version of a replaced report is kept in Replaced/, a new report's
source in New/ and in its project folder; a fix's working copy (in Working/) replaces the share file at go-live.
HTML reports (optional, `page`): the same report plus one page item beside it, named "<report>.html" (htmlreport.py).
The page always follows its report: tested, replaced, moved and removed with it. Classic reports never touch that code."""
import json
import os
import time
from pathlib import Path

from . import db, htmlreport, numbering, pagecheck, rdl, reports, site, ssrs, sqldata
from .config import AI_REPLACED, AI_WORKING, PUBLISH_SERVER, REPORT_SERVERS, WORKSPACE


class PublishError(Exception):
    pass


class NumberTaken(PublishError):
    """The human's number is used by a different report: only the human may allow sharing it."""
    def __init__(self, msg, number, title, used_by):
        super().__init__(msg)
        self.number, self.title, self.used_by = number, title, used_by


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
    if path and p.get("page_file"):
        return ssrs.page_link(p["server"], path + PAGE)
    return ssrs.portal_link(p["server"], path) if path else None


# ---------- HTML pages ----------
PAGE = ".html"


def _page_file(page, rdl_file):
    """Validated page settings file. Raises with every mistake, before anything is sent to the server."""
    p = Path(os.path.realpath(str(page).replace("/", os.sep)))
    if not any(reports._inside(p, root) for root in (WORKSPACE, AI_WORKING)) or not p.name.lower().endswith(".page.json"):
        raise PublishError(f"page must be a .page.json file in the workspace (got {page}).")
    _build(p, rdl_file, "/")
    return p


def _build(page_file, rdl_file, report_path):
    try:
        return htmlreport.build(page_file, rdl_file, report_path)
    except htmlreport.PageError as e:
        raise PublishError(str(e))


def _put_page(server, report_path, page):
    """Create or replace the page beside a report. Never overwrites anything that isn't an HTML report page of ours."""
    path, kind = report_path + PAGE, ssrs.item_type(server, report_path + PAGE)
    if kind not in ("Unknown", "Resource") or (kind == "Resource" and not htmlreport.spec_of(ssrs.get_definition(server, path))):
        raise PublishError(f"'{path}' already exists and is not an HTML report page; refusing to overwrite.")
    try:
        ssrs.put_page(server, path, page, create=kind == "Unknown")
    except ssrs.RSError as e:
        raise PublishError(f"The HTML page could not be saved on {_cfg(server)['label']}: {e}. The server may not accept "
                           "HTML files; the classic report is not affected.")


def _live_page_settings(server, live, rdl_file):
    """A live report that already has an HTML page: its settings, saved next to the fixed file, so the page follows."""
    if ssrs.item_type(server, live + PAGE) != "Resource":
        return None
    spec = htmlreport.spec_of(ssrs.get_definition(server, live + PAGE))
    if not spec:
        return None
    f = Path(rdl_file).with_suffix(".page.json")
    if not f.exists():
        f.write_text(json.dumps(spec, indent=1, ensure_ascii=False), encoding="utf-8")
    return f


def check_page(pid, params=None, shots=True):
    """Open the test page in a real browser; stores and returns pagecheck's result."""
    p = get(pid)
    if not p or not p.get("page_file") or not p["test_path"] or not _in_test(p["server"], p["test_path"]):
        raise PublishError("Page checks only work on an HTML report in the test folder.")
    out_dir = Path(WORKSPACE) / "previews"
    out_dir.mkdir(exist_ok=True)
    start = time.strftime("%Y-%m-%d %H:%M:%S", time.localtime(time.time() - 60))
    res = pagecheck.run(ssrs.page_link(p["server"], p["test_path"] + PAGE), params or {},
                        str(out_dir / f"pub{pid} page") if shots else None)
    was = json.loads(p.get("page_check") or "{}")
    res["looked"] = was.get("looked", False)
    res["runs"] = [*was.get("runs", []), [start, time.strftime("%Y-%m-%d %H:%M:%S", time.localtime(time.time() + 60))]][-40:]
    db.x("update publications set page_check=? where id=?", (json.dumps(res), pid))
    return res


def first_look(pid):
    """True once per publication: the designer still has to look at this page before the human gets the link."""
    res = json.loads(get(pid).get("page_check") or "{}")
    if res.get("looked"):
        return False
    db.x("update publications set page_check=? where id=?", (json.dumps({**res, "looked": True}), pid))
    return True


def page_text(res):
    shots = "".join(f"\n  - {s}" for s in res["shots"])
    return (f"{'✅' if res['ok'] else '❌'} HTML page opened in a browser: {res['rows']} rows, {res['seconds']}s"
            + (f", {len(res['checked'])} totals match the report" if res["ok"] and res["checked"] else "")
            + "".join(f"\n❌ {x}" for x in res["problems"]) + "".join(f"\n⚠ {x}" for x in res["warnings"])
            + (f"\nScreenshots:{shots}" if shots else ""))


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
    if not any(reports._inside(p, root) for root in (WORKSPACE, AI_WORKING)):
        raise PublishError(f"Only files in the workspace or {AI_WORKING} can be published (got {file}).")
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
    if new_report:
        _style_gate(p, issues)
    return p, summary


def _style_gate(p, issues=None, export_only=False):
    """House style is mandatory for NEW reports (STYLE.md). Edits to existing reports, and copies of an existing
    report for another company, only get advice: they keep the original's look unless the human asks otherwise."""
    issues = rdl.lint(str(p)) if issues is None else issues
    style = [i["msg"] for i in issues if i["code"].startswith("style-") or (i["code"] == "page-overflow" and not export_only)]
    if style:
        raise PublishError("House style (library/STYLE.md) not met. New reports must pass it before publishing; "
                           "start from templates/AllCompanies_Skeleton.rdl or the reference in examples/. (A copy of an "
                           "existing report for another company keeps the original's look: publish it with the same "
                           "number and title plus the company suffix.)\n- " + "\n- ".join(style[:12]))


def _copy_of(number, title):
    """The existing report this new one copies (another company's version), or None."""
    return (numbering.existing_versions(number, title) or [None])[0]


def pick_server(server=None, replaces=None, final_folder=None):
    """The report server a publication belongs on: the one named, else the one holding the live report (`replaces`)
    or the final folder, else the default publish server. Refuses when it can't tell."""
    if server:
        if server not in REPORT_SERVERS:
            raise PublishError(f"Unknown report server '{server}'. Use one of: {', '.join(REPORT_SERVERS)}.")
        return server
    path, kind = (replaces, "Report") if replaces else (final_folder, "Folder") if final_folder else (None, None)
    if not path:
        return PUBLISH_SERVER
    path = "/" + path.strip().strip("/")
    hits = [s for s in REPORT_SERVERS if ssrs.item_type(s, path) == kind]
    if len(hits) == 1:
        return hits[0]
    if not hits:
        raise PublishError(f"'{path}' does not exist as a {'live report' if replaces else 'folder'} on any report server "
                           f"({', '.join(c['label'] for c in REPORT_SERVERS.values())}).")
    raise PublishError(f"'{path}' exists on {' and '.join(_cfg(s)['label'] for s in hits)}: say which with "
                       f"\"server\": one of {', '.join(hits)}.")


def publish_test(file, title=None, final_folder=None, replaces=None, agent_id=None, server=None, page=None, number=None,
                 export_only=False):
    server = pick_server(server, replaces, final_folder)
    cfg = _cfg(server)
    tf = cfg["test_folder"]
    if not tf:
        raise PublishError(f"{cfg['label']} has no test folder configured.")
    p, summary = _validate_file(file)
    asked, number = number, None
    copied = None
    if replaces:
        replaces = "/" + replaces.strip().strip("/")
        if _in_test(server, replaces) or ssrs.item_type(server, replaces) != "Report":
            raise PublishError(f"'{replaces}' is not an existing live report on {cfg['label']}.")
        name = replaces.rsplit("/", 1)[-1]
        title = numbering.split_name(name)[1]
        final_folder = replaces.rsplit("/", 1)[0]
        page = page or _live_page_settings(server, replaces, p)
    else:
        in_name, title = numbering.take_number(title or "")
        if asked and in_name and str(asked) != in_name:
            raise PublishError(f"The title says number {in_name} but \"number\" is {asked}: which one?")
        given = str(asked or in_name or "").strip() or None
        chk = numbering.check_title(title)
        if not chk["ok"]:
            raise PublishError("Title doesn't follow the naming rules:\n- " + "\n- ".join(chk["issues"]) +
                               f"\nSuggested: {chk['suggested_title']}")
        title = numbering.clean_title(title)
        if given:   # the human chose the number: free, or shared only by company variants of this title
            n = numbering.check_number(given, title)
            if not n["ok"]:
                if n.get("used_by"):
                    raise NumberTaken(n["error"], given, title, n["used_by"])
                raise PublishError(n["error"])
            number = given
        if final_folder:
            final_folder = "/" + final_folder.strip().strip("/")
            if ssrs.item_type(server, final_folder) != "Folder":
                raise PublishError(f"Final folder '{final_folder}' does not exist on {cfg['label']}. Ask the human.")
            if not number:
                sug = numbering.suggest(final_folder)
                if not sug["ok"]:
                    raise PublishError(sug["error"])
                number = sug["number"]
        copied = _copy_of(number, title)
        if not copied:
            _style_gate(p, export_only=export_only)
    page = _page_file(page, p) if page else None
    mapping, ds_problems = _map_datasources(server, summary)
    copy = reports.open_copy_for(p)
    pid = db.x("""insert into publications(server,file,title,number,final_folder,replaces,status,agent_id,created,copy_id,conv_id,
                                           page_file,export_only)
                  values(?,?,?,?,?,?,'publishing',?,?,?,?,?,?)""",
               (server, str(p), title, number, final_folder, replaces, agent_id, db.now(), copy and copy["id"],
                db.CONV.get(), page and str(page), int(bool(export_only))))
    if replaces:
        test_name = f"{name} (TEST {pid})"
    elif number:
        test_name = f"{number}_{title}"
        numbering.reserve(number, test_name, final_folder, pid, variants_ok=bool(given))
    else:
        test_name = f"TEST {pid}_{title}"     # number assigned when the final folder is chosen
    test_path = f"{tf}/{test_name}"
    try:
        if ssrs.item_type(server, test_path) != "Unknown":
            raise PublishError(f"'{test_path}' already exists; refusing to overwrite.")
        warns = ssrs.create_report(server, tf, test_name, p.read_bytes())
        if mapping:
            ssrs.set_shared_datasources(server, test_path, mapping)
        if page:
            try:
                if ssrs.item_type(server, test_path + PAGE) != "Unknown":
                    raise PublishError(f"'{test_path}{PAGE}' already exists; refusing to overwrite.")
                _put_page(server, test_path, _build(page, p, test_path))
            except (ssrs.RSError, PublishError):
                ssrs.delete(server, test_path)            # the report created a moment ago: leave nothing half done
                raise
    except (ssrs.RSError, PublishError) as e:
        db.x("update publications set status='failed', warnings=? where id=?", (str(e), pid))
        if "permission" in str(e).lower() or "rsAccessDenied" in str(e) or "HTTP 401" in str(e):
            e = PublishError(f"{e}\nThe platform account may lack the Publisher role on {tf} ({cfg['label']}).")
        raise PublishError(str(e))
    notes = [w for w in warns if "rsDataSourceReferenceNotPublished" not in w] + ds_problems
    if copied:
        notes.append(f"Copy of the existing report {copied}: it keeps the original's look (house style is advice "
                     "only, don't restyle unless the human asks).")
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
        test_params = json.loads(p["test_params"])
    results = []
    for params in _norm_params(test_params):
        t0 = time.time()
        ok, detail = ssrs.render(p["server"], p["test_path"], params)
        results.append({"params": params, "ok": ok, "detail": detail, "secs": round(time.time() - t0, 1)})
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


def update_test(pid, file, test_params=None, page=None):
    """Replace the TEST copy of a publication with a fixed workspace file (test folder only; never a live report)."""
    p = get(pid)
    if not p or p["status"] not in ("testing", "failed") or not p["test_path"]:
        raise PublishError(f"Publication #{pid} has no test copy to update.")
    if not _in_test(p["server"], p["test_path"]):
        raise PublishError("Refused: only reports inside the test folder can be updated this way.")
    if ssrs.item_type(p["server"], p["test_path"]) != "Report":
        raise PublishError(f"The test copy {p['test_path']} no longer exists; publish again instead.")
    f, summary = _validate_file(file or p["file"])
    if not p["replaces"] and not _copy_of(p["number"], p["title"]):
        _style_gate(f, export_only=bool(p.get("export_only")))
    page = page or p.get("page_file")
    page = _page_file(page, f) if page else None
    mapping, problems = _map_datasources(p["server"], summary)
    warns = ssrs.set_definition(p["server"], p["test_path"], f.read_bytes())
    if mapping:
        ssrs.set_shared_datasources(p["server"], p["test_path"], mapping)
    notes = [w for w in warns if "rsDataSourceReferenceNotPublished" not in w] + problems
    if page:
        _put_page(p["server"], p["test_path"], _build(page, f, p["test_path"]))
    db.x("update publications set status='testing', file=?, page_file=?, warnings=? where id=?",
         (str(f), page and str(page), "\n".join(notes), pid))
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
        copy = reports.get(pub["copy_id"]) if pub.get("copy_id") else None
        if copy and copy["status"] == "open":
            try:
                reports.check_promotable(copy)        # refuse BEFORE touching the server if the share file can't follow
            except reports.ReportError as e:
                raise PublishError(f"Nothing changed: the share file can't be updated afterwards ({e}).")
        page = _build(pub["page_file"], pub["file"], live) if pub.get("page_file") else None
        old_page = ssrs.get_definition(server, live + PAGE) if page and ssrs.item_type(server, live + PAGE) == "Resource" else None
        backup = reports.stamped(AI_REPLACED, live.rsplit("/", 1)[-1], f"live on {cfg['label']} server, replaced")
        backup.write_bytes(ssrs.get_definition(server, live))                 # 1. backup live definition
        ssrs.set_definition(server, live, ssrs.get_definition(server, pub["test_path"]))   # 2. replace
        if page:
            try:
                if old_page:
                    backup.with_suffix(PAGE).write_bytes(old_page)
                _put_page(server, live, page)
            except (ssrs.RSError, PublishError, OSError) as e:
                ssrs.set_definition(server, live, backup.read_bytes())        # both or neither
                raise PublishError(f"Nothing changed: the live report was put back because its HTML page failed. {e}")
        _delete_test(pub)                                                     # 3. remove test copy
        db.x("""update publications set status='live', final_path=?, moved=?, moved_by=?, live_backup=? where id=?""",
             (live, db.now(), by, str(backup), pid))
        msg = (f"Live report {live} replaced on {cfg['label']} (subscriptions/permissions kept). Previous version kept "
               f"in {backup}.")
        if copy and copy["status"] == "open":
            try:
                prev = reports.promote(copy["id"])                            # 4. share file follows
                msg += f" Share file {copy['original']} updated too; its previous version is in {prev}."
            except reports.ReportError as e:
                msg += f" ⚠ The share file was NOT updated: {e}"
        else:
            msg += " The share file was not changed (no working copy is linked to this publication)."
        return msg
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
    if pub.get("page_file"):
        if ssrs.item_type(server, target + PAGE) != "Unknown":
            raise PublishError(f"'{target}{PAGE}' already exists; refusing to overwrite.")
        _put_page(server, target, _build(pub["page_file"], pub["file"], target))
    try:
        ssrs.move(server, pub["test_path"], target)
    except ssrs.RSError:
        if pub.get("page_file"):
            ssrs.delete(server, target + PAGE)            # the page created a moment ago
        raise
    _delete_test(pub, report=False)
    db.x("""update publications set status='live', number=?, name=?, final_folder=?, final_path=?, moved=?, moved_by=?
            where id=?""", (number, name, folder, target, db.now(), by, pid))
    try:
        kept = reports.keep_new(pub["file"], name, folder, pub.get("page_file"))
    except OSError as e:
        kept = [f"⚠ The source file could not be copied to the share: {e}"]
    return f"Moved to {target}. Link: {link(get(pid))} " + " ".join(kept)


def _delete_test(pub, report=True):
    """Remove a test report and/or its page. Only ever inside the test folder."""
    path = pub["test_path"]
    if not _in_test(pub["server"], path):
        raise PublishError("Refusing: item is not inside the test folder.")
    if report and ssrs.item_type(pub["server"], path) == "Report":
        ssrs.delete(pub["server"], path)
    if pub.get("page_file") and ssrs.item_type(pub["server"], path + PAGE) == "Resource":
        ssrs.delete(pub["server"], path + PAGE)


def _number_fits(number, folder):
    rng = numbering.folder_range(folder)
    return bool(rng and number.isdigit() and rng[0] <= int(number) <= rng[1])


def remove_test(pid, by=None):
    pub = get(pid)
    if not pub or pub["status"] != "testing":
        raise PublishError("Only a publication still in test can be removed.")
    if not _in_test(pub["server"], pub["test_path"]):
        raise PublishError("Refusing: item is not inside the test folder.")
    _delete_test(pub)
    db.x("update publications set status='removed', moved=?, moved_by=? where id=?", (db.now(), by, pid))
    return f"Test copy {pub['test_path']} removed. Its number (if any) stays retired."


# ---------- 3. watch test runs ----------
def _own_check(p, run):
    """An HTML page reads its data as XML; only the runs made during our own browser checks are ours, not a person's."""
    if not p.get("page_check") or (run[6] or "").upper() != "XML":
        return False
    at = run[2].isoformat(sep=" ", timespec="seconds")
    return any(a <= at <= b for a, b in json.loads(p["page_check"]).get("runs", []))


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
                    and not ((r[1] or "").lower() == me and ((r[6] or "").upper() == "CSV" or _own_check(p, r)))]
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
                db.note(p["agent_id"] or _manager_id(), msg, conv=p["conv_id"])
            db.x("update publications set runs=?, errors=?, users=?, last_run=?, last_check=? where id=?",
                 (len(mine), errors, ", ".join(users),
                  mine[-1][2].isoformat(sep=" ", timespec="seconds") if mine else p["last_run"], db.now(), p["id"]))


def summary_for_agent(pid):
    p = get(pid)
    if not p:
        return {"error": "unknown publication"}
    return {k: p[k] for k in ("id", "status", "title", "number", "name", "test_path", "final_folder", "final_path",
                              "replaces", "runs", "errors", "users", "last_run", "warnings")} | {
        "link": link(p), "type": "HTML report" if p.get("page_file") else "Classic SSRS", "page_file": p.get("page_file")}
