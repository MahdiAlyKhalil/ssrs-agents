"""Minimal stdio MCP server exposing READ-ONLY report tools to the agents.
Launched by the Claude CLI per agent run (see runner.py). No third-party deps."""
import json
import os
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))
from app import index, rdl, site  # noqa: E402
from app.config import SSRS_ROOT, WORKSPACE, REPORT_SERVERS, SQL_SERVERS  # noqa: E402

TOOLS = [
    {"name": "search_reports",
     "description": "Full-text search over the index of ALL SSRS reports on the share (name, company, parameters, "
                    "tables, dataset names/fields, SQL text). Much faster and cheaper than Glob/Grep over the share. "
                    "'- Copy' folders are excluded unless include_copies=true. Returns paths, tables, parameters, "
                    "and 'dupes' = number of byte-identical copies elsewhere.",
     "inputSchema": {"type": "object", "properties": {
         "query": {"type": "string", "description": "words, e.g. 'vendor aging' or a table name"},
         "company": {"type": "string", "description": "company code e.g. {@CO_EXAMPLES} (optional)"},
         "include_copies": {"type": "boolean"},
         "limit": {"type": "integer", "default": 15}}, "required": ["query"]}},
    {"name": "report_details",
     "description": "Parsed structure of one report: data sources, parameters, datasets with fields and full SQL "
                    "(truncated at 4000 chars each), tables, and duplicate copies. Works on share paths and on "
                    "working copies in the workspace.",
     "inputSchema": {"type": "object", "properties": {"path": {"type": "string"}}, "required": ["path"]}},
    {"name": "reports_using_table",
     "description": "List reports (non-copy folders) whose SQL references a table/view name (substring match).",
     "inputSchema": {"type": "object", "properties": {"table": {"type": "string"}, "limit": {"type": "integer"}},
                     "required": ["table"]}},
    {"name": "report_usage",
     "description": "Real usage of a report from the SSRS execution logs (both report servers): runs, users, top users, "
                    "errors, average/max duration, last run, subscriptions. Accepts a deployed report name, a deployed "
                    "path (/2000_Retail/...), or a share .rdl path. For a share file it also tells you whether that exact "
                    "file is what's deployed, or whether the deployed version DIFFERS (then don't assume the share file "
                    "is the live source).",
     "inputSchema": {"type": "object", "properties": {"name_or_path": {"type": "string"},
                                                      "days": {"type": "integer", "default": 60}},
                     "required": ["name_or_path"]}},
    {"name": "usage_overview",
     "description": "Ranked lists of deployed reports: kind = top (most run) | unused (never run in the period) | "
                    "slowest (avg duration) | errors (failing runs) | recent (recently changed on the server). "
                    "share_copies=0 means the deployed version is not on the share.",
     "inputSchema": {"type": "object", "properties": {
         "kind": {"type": "string", "enum": ["top", "unused", "slowest", "errors", "recent"]},
         "days": {"type": "integer", "default": 60}, "server": {"type": "string"},
         "folder": {"type": "string", "description": "substring of the deployed path, e.g. {@CO_LINKED} or 2000_Retail"},
         "limit": {"type": "integer", "default": 25}}, "required": ["kind"]}},
    {"name": "list_report_folders",
     "description": "Deployed folders on the report server ({@RS_MAIN} by default) with report counts and number range, "
                    "e.g. /2000_Retail/21xx_Stock_Analysis/All Companies (2100-2199). Use it to pick the final folder of "
                    "a new report. Give `under` (e.g. /3000_Accounting) to also see empty folders (asked live from the server).",
     "inputSchema": {"type": "object", "properties": {"under": {"type": "string", "description": "path prefix, e.g. /2000_Retail"},
                                                      "server": {"type": "string", "enum": list(REPORT_SERVERS)}}}},
    {"name": "suggest_report_number",
     "description": "Next free report number for a final folder: never used before on either server, the share, or by "
                    "this platform. The platform reserves it when the report is published.",
     "inputSchema": {"type": "object", "properties": {"final_folder": {"type": "string"}}, "required": ["final_folder"]}},
    {"name": "check_report_name",
     "description": "Check a NEW report name against the naming rules: no Copy/Test/v2 words, no special characters, "
                    "<=70 chars, not a duplicate. A company suffix (_CO1) is fine for a one-company report; set "
                    "all_companies only for an All Companies report. A number at the start (3206_...) is one the "
                    "human chose: it is checked as free (or shared only by company variants of this title). "
                    "Returns issues and a suggested title.",
     "inputSchema": {"type": "object", "properties": {"title": {"type": "string"}, "all_companies": {"type": "boolean"}},
                     "required": ["title"]}},
    {"name": "publication_status",
     "description": "Status of a publication (test link, test runs/errors/users seen in the server's execution log, "
                    "final path).",
     "inputSchema": {"type": "object", "properties": {"publication_id": {"type": "integer"}}, "required": ["publication_id"]}},
    {"name": "rdl_outline",
     "description": "CHEAP structure of one RDL with LINE NUMBERS: datasets (datasource, query params, field count, SQL "
                    "start), parameters, tablix/chart/rectangle items with their dataset and groups, sections. Use this "
                    "instead of reading a whole RDL, then Read(offset, limit) only the lines you need.",
     "inputSchema": {"type": "object", "properties": {"path": {"type": "string"}}, "required": ["path"]}},
    {"name": "rdl_dataset",
     "description": "One dataset of an RDL in full: SQL (unescaped), query parameters with their expressions, fields "
                    "(name -> DataField), and its line range.",
     "inputSchema": {"type": "object", "properties": {"path": {"type": "string"}, "name": {"type": "string"}},
                     "required": ["path", "name"]}},
    {"name": "rdl_find",
     "description": "Lines of an RDL containing a text (case-insensitive), with line numbers: e.g. a field name, "
                    "'Parameters!P_Location', 'TODO'. Then Read(offset, limit) around the hit to edit it.",
     "inputSchema": {"type": "object", "properties": {"path": {"type": "string"}, "text": {"type": "string"},
                                                      "context": {"type": "integer", "default": 0}},
                     "required": ["path", "text"]}},
    {"name": "list_library",
     "description": "The team's tested building blocks: RDL templates (e.g. the All Companies skeleton), SQL snippets "
                    "and recipes. Start from these instead of copying from old reports.",
     "inputSchema": {"type": "object", "properties": {}}},
    {"name": "new_report_from_template",
     "description": "Copy a library template into the workspace as a NEW report file (never overwrites). Returns the "
                    "path to edit. Only for NEW reports; existing reports are changed via working copies.",
     "inputSchema": {"type": "object", "properties": {
         "template": {"type": "string", "description": "e.g. templates/AllCompanies_Skeleton.rdl"},
         "file_name": {"type": "string", "description": "e.g. 'Stock Ageing by Location.rdl'"}},
         "required": ["template", "file_name"]}},
    {"name": "search_knowledge",
     "description": "Search the team wiki (data quirks, business rules, SQL patterns, house rules, past corrections), "
                    "the core lessons and the humans' earlier decisions (answered questions, confirmed or rejected "
                    "assumptions, each scoped to a topic). Use it before assuming or asking anything. Wiki hits show "
                    "page and section: read them in full with read_wiki.",
     "inputSchema": {"type": "object", "properties": {"query": {"type": "string"}}, "required": ["query"]}},
    {"name": "read_wiki",
     "description": "Read the team wiki: one section (page + section) or a whole page (page only). Your instructions "
                    "list the pages and their sections (TEAM WIKI) and point to the ones related to the task. Read "
                    "the sections a task touches BEFORE working on it; they hold what the team already learned.",
     "inputSchema": {"type": "object", "properties": {
         "page": {"type": "string", "description": "page slug from the TEAM WIKI index, e.g. sql-performance"},
         "section": {"type": "string", "description": "section title (optional: omit to read the whole page)"}},
         "required": ["page"]}},
    {"name": "propose_lesson",
     "description": "Propose a REUSABLE lesson for the team knowledge (a human approves it first). Only for things that "
                    "will save time or prevent a mistake next time: a data quirk, the right table/filter, a business "
                    "rule, a house pattern, or a correction from a human. One or two concrete sentences, no task "
                    "details. Not for one-off facts.",
     "inputSchema": {"type": "object", "properties": {
         "text": {"type": "string"},
         "for_agents": {"type": "array", "items": {"type": "string"},
                        "description": "agent keys it applies to (manager, scout, sql_dev, designer, tester, analyst) or ['*']"},
         "tags": {"type": "array", "items": {"type": "string"}},
         "report": {"type": "string", "description": "only when it matters for ONE report: its number or title"},
         "replaces": {"type": "integer", "description": "id of a core lesson or report note this improves"},
         "page": {"type": "string", "description": "wiki page it belongs to (slug from TEAM WIKI). Every general "
                                                   "lesson goes to a page; only one-report notes use 'report' instead"},
         "section": {"type": "string", "description": "section title on that page (a new title with action new_section)"},
         "action": {"type": "string", "enum": ["add", "replace", "new_section"],
                    "description": "add a line (default), replace outdated wording, or start a new section"},
         "old_text": {"type": "string", "description": "replace only: the exact wording being replaced (copy it from read_wiki)"}},
         "required": ["text"]}},
    {"name": "preview_report",
     "description": "SEE a report: renders one page of a publication's TEST copy on the report server as a PNG in "
                    "workspace/previews and returns its path. Then Read that PNG to look at it. Optional `file`: a fixed "
                    "workspace RDL to load into that test copy first (test folder only, validated). Use it to check "
                    "the layout: wrapping, widths, headings, totals and page breaks. Pass realistic params, e.g. "
                    "{\"P_Company\":\"{@CO_LOCAL}\",\"P_Location\":\"{@CO_LOCAL_LOC}\",\"P_FiscalYear1\":2025,\"P_FiscalYear2\":2026}.",
     "inputSchema": {"type": "object", "properties": {
         "publication_id": {"type": "integer"},
         "params": {"type": "object"},
         "page": {"type": "integer", "default": 1},
         "file": {"type": "string", "description": "optional fixed workspace .rdl to upload into the TEST copy first"}},
         "required": ["publication_id", "params"]}},
    {"name": "validate_page",
     "description": "HTML reports only: check a page settings file (<Title>.page.json) against its RDL. Finds unknown settings, "
                    "fields the report doesn't export, wrong parameter names, missing totals. See library/HTML_REPORTS.md. "
                    "Errors block publishing.",
     "inputSchema": {"type": "object", "properties": {
         "page": {"type": "string", "description": "workspace .page.json"}, "file": {"type": "string", "description": "the report's .rdl"}},
         "required": ["page", "file"]}},
    {"name": "preview_page",
     "description": "HTML reports only: open the TEST page in a real browser with live data. Returns problems and warnings (script "
                    "errors, totals that don't match, cut-off or overlapping texts) and two screenshots, desktop and phone: "
                    "Read both to look at them. Optional `page` and `file`: fixed workspace files to load into the test copy first.",
     "inputSchema": {"type": "object", "properties": {
         "publication_id": {"type": "integer"}, "params": {"type": "object"},
         "page": {"type": "string", "description": "optional fixed .page.json"},
         "file": {"type": "string", "description": "optional fixed .rdl"}}, "required": ["publication_id", "params"]}},
    {"name": "validate_rdl",
     "description": "Static validation of an RDL file: XML well-formedness, dataset/datasource references, "
                    "QueryParameter <-> @param mapping, Parameters!/Fields!/ReportItems! references, duplicate names. "
                    "If compare_to (the original) is given, also returns a structural diff and the issues NEWLY "
                    "introduced by the working copy. Also checks the HOUSE STYLE (codes style-*: page header strip, header band, "
                    "title font, notes below the table, fonts >= 10.5pt, house colours, repeating headings, charts). "
                    "style-* issues BLOCK publishing a NEW report; for edits to existing reports, and copies of one for another "
                    "company (same number and title, other suffix), they are advice: keep the original's look. "
                    "Not a render: use preview_report to look at the layout.",
     "inputSchema": {"type": "object", "properties": {"path": {"type": "string"}, "compare_to": {"type": "string"}},
                     "required": ["path"]}},
]


SQL_TOOLS = [
    {"name": "run_query",
     "description": "Run a READ-ONLY T-SQL query on SQL Server ({@SQL_A} = {@SQL_A_VER}, {@SQL_B} = {@SQL_B_VER}). "
                    "SELECT only (DECLARE/SET @vars, CTEs, #temp allowed; EXEC/DML/DDL refused). Runs READ UNCOMMITTED "
                    "with a 60s timeout; returns at most max_rows (default 50, cap 1000). Pass report parameters via "
                    "`params` (they become DECLARE @name NVARCHAR(4000)). Use TOP/aggregates to keep results small. "
                    "These are PRODUCTION NAV databases: never scan huge tables without a selective WHERE.",
     "inputSchema": {"type": "object", "properties": {
         "server": {"type": "string", "enum": list(SQL_SERVERS)},
         "database": {"type": "string"}, "sql": {"type": "string"},
         "params": {"type": "object", "description": "e.g. {\"P_StartDate\": \"2026-01-01\"}"},
         "max_rows": {"type": "integer", "default": 50}}, "required": ["server", "database", "sql"]}},
    {"name": "list_databases", "description": "Databases this login can read, per server.",
     "inputSchema": {"type": "object", "properties": {"server": {"type": "string"}}}},
    {"name": "list_tables",
     "description": "Tables/views in a database with approximate row counts. NAV tables look like 'COMPANY$Sales Header'.",
     "inputSchema": {"type": "object", "properties": {"server": {"type": "string"}, "database": {"type": "string"},
                                                      "filter": {"type": "string", "description": "substring of the name"},
                                                      "limit": {"type": "integer"}}, "required": ["server", "database"]}},
    {"name": "describe_table", "description": "Columns, types, indexes and approx row count of one table/view.",
     "inputSchema": {"type": "object", "properties": {"server": {"type": "string"}, "database": {"type": "string"},
                                                      "table": {"type": "string"}}, "required": ["server", "database", "table"]}},
    {"name": "resolve_datasource",
     "description": "Map a report's shared data source name (e.g. {@DS_EXAMPLES}) to the server+database you "
                    "can query. Cube data sources (Analysis Services, e.g. *Cube_DS) are not queryable.",
     "inputSchema": {"type": "object", "properties": {"name": {"type": "string"}}, "required": ["name"]}},
]


FILE_TOOLS = [
    {"name": "excel_rows",
     "description": "Rows of an Excel file a human attached in the chat (its summary is in the conversation). Filter with "
                    "`where`; ask only for the columns you need.",
     "inputSchema": {"type": "object", "properties": {
         "path": {"type": "string", "description": "the full path given with the attachment"},
         "where": {"type": "object", "description": "{column header or letter: text}, all must match, e.g. {\"Item\": \"1000123\"}"},
         "columns": {"type": "array", "items": {"type": "string"}, "description": "headers or letters (default: all)"},
         "sheet": {"type": "string"}, "visible_only": {"type": "boolean", "description": "skip rows the sender filtered out"},
         "limit": {"type": "integer", "default": 30, "maximum": 100}}, "required": ["path"]}},
]


def _fill_tree(x):
    """Fill {@KEY} site tokens (settings.json terms) in every string of a tool definition."""
    if isinstance(x, str):
        return site.fill(x)
    if isinstance(x, list):
        return [_fill_tree(v) for v in x]
    if isinstance(x, dict):
        return {k: _fill_tree(v) for k, v in x.items()}
    return x


TOOLS, SQL_TOOLS = _fill_tree(TOOLS), _fill_tree(SQL_TOOLS)


def call_sql(name, a):
    from app import sqldata
    agent = os.environ.get("AGENT_KEY")
    if name == "run_query":
        return sqldata.run_query(a["server"], a["database"], a["sql"], a.get("params"), a.get("max_rows", 50), agent)
    if name == "list_databases":
        return sqldata.list_databases(a.get("server"))
    if name == "list_tables":
        return sqldata.list_tables(a["server"], a["database"], a.get("filter", ""), int(a.get("limit", 200)))
    if name == "describe_table":
        return sqldata.describe_table(a["server"], a["database"], a["table"])
    if name == "resolve_datasource":
        return sqldata.resolve_datasource(a["name"])
    raise ValueError(f"unknown tool {name}")


def call_files(name, a):
    from app import excel
    if name != "excel_rows":
        raise ValueError(f"unknown tool {name}")
    root = Path(os.path.realpath(os.environ["UPLOADS_DIR"]))
    p = Path(os.path.realpath(a["path"]))
    if p.parent != root or p.suffix.lower() != ".xlsx":
        raise ValueError("Only Excel files attached in the chat can be opened with this tool.")
    if not p.is_file():
        raise ValueError("This file is no longer kept.")
    return excel.rows(str(p), a.get("sheet", ""), a.get("where"), a.get("columns"), bool(a.get("visible_only")), a.get("limit", 30))


def _allowed(p):
    rp = os.path.realpath(p)
    from app.config import LIBRARY
    for root in (SSRS_ROOT, str(WORKSPACE), str(LIBRARY)):
        try:
            Path(rp).relative_to(Path(os.path.realpath(root)))
            return rp
        except ValueError:
            pass
    raise ValueError(f"Path not allowed (only the SSRS share and the workspace): {p}")


def _norm(p):
    return str(Path(p.replace("/", os.sep)))


def call(name, a):
    if name == "search_reports":
        rows, total = index.search(a["query"], a.get("company", ""), bool(a.get("include_copies")),
                                   min(int(a.get("limit", 15)), 50))
        slim = [{"path": r.get("path"), "company": r.get("company"), "tables": (r.get("tables") or "").split("\n")[:12],
                 "parameters": [p["name"] for p in json.loads(r.get("parameters") or "[]")],
                 "datasets": [d["name"] for d in json.loads(r.get("datasets") or "[]")],
                 "dupes": r.get("dupes"), "broken": r.get("error")} for r in rows]
        st = index.stats()
        return {"total_matches": total, "index_files": st.get("files"), "results": slim}
    if name == "report_details":
        p = _allowed(_norm(a["path"]))
        out = rdl.summary(rdl.parse(p))
        d = index.details(p)
        if d:
            out["duplicates_elsewhere"] = d["duplicates"]
        return out
    if name == "reports_using_table":
        return index.by_table(a["table"], min(int(a.get("limit", 50)), 200))
    if name == "report_usage":
        from app import usage
        key = a["name_or_path"]
        if key.lower().endswith(".rdl"):
            key = _norm(key)
        return usage.for_report(key, int(a.get("days", 60)))
    if name == "usage_overview":
        from app import usage
        rows = usage.overview(a.get("kind", "top"), int(a.get("days", 60)), a.get("server", ""), a.get("folder", ""),
                              min(int(a.get("limit", 25)), 200))
        return {"last_sync": usage.last_sync(), "rows": [{k: r[k] for k in ("server", "path", "runs", "users", "errors",
                                                                             "avg_ms", "last_run", "modified", "share_copies")}
                                                         for r in rows]}
    if name == "list_report_folders":
        from app import numbering
        from app.config import REPORT_SERVERS, PUBLISH_SERVER
        srv = REPORT_SERVERS.get(a.get("server") or PUBLISH_SERVER, REPORT_SERVERS[PUBLISH_SERVER])["catalog_sql"]
        c = index.conn()
        try:
            rows = c.execute("""select folder, count(*) n from deployed where server=? and folder like ? || '%'
                                group by folder order by folder""", (srv, a.get("under") or "/")).fetchall()
        finally:
            c.close()
        out = []
        for f, n in rows[:300]:
            rng = numbering.folder_range(f)
            out.append({"folder": f, "reports": n, "range": f"{rng[0]}-{rng[1]}" if rng else None})
        under = "/" + (a.get("under") or "").strip().strip("/")
        if under != "/":      # folders with no reports yet aren't in the index: ask the server for those
            from app import ssrs
            key = a.get("server") if a.get("server") in REPORT_SERVERS else PUBLISH_SERVER
            known = {o["folder"].lower() for o in out}
            try:
                live = [c for c in ssrs.list_children(key, under, recursive=True) if c["type"] == "Folder"]
            except Exception:
                live = []
            for c in live[:300]:
                if c["path"].lower() not in known:
                    rng = numbering.folder_range(c["path"])
                    out.append({"folder": c["path"], "reports": 0, "range": f"{rng[0]}-{rng[1]}" if rng else None})
            out.sort(key=lambda o: o["folder"].lower())
        return {"folders": out, "truncated": len(rows) > 300}
    if name == "suggest_report_number":
        from app import numbering
        return numbering.suggest(a["final_folder"])
    if name == "check_report_name":
        from app import numbering
        return numbering.check_title(a["title"], bool(a.get("all_companies")))
    if name == "publication_status":
        from app import publish
        return publish.summary_for_agent(int(a["publication_id"]))
    if name in ("rdl_outline", "rdl_dataset", "rdl_find"):
        from app import rdlparts
        p = _allowed(_norm(a["path"]))
        if name == "rdl_outline":
            o = rdlparts.outline(p)
            o["items"] = o["items"][:80]
            return o
        if name == "rdl_dataset":
            return rdlparts.dataset(p, a["name"])
        return rdlparts.find(p, a["text"], 30, min(int(a.get("context", 0)), 5))
    if name == "list_library":
        from app import knowledge
        return {"library": knowledge.library_files()}
    if name == "new_report_from_template":
        from app import rdlparts
        return rdlparts.from_template(a["template"], a["file_name"])
    if name == "search_knowledge":
        from app import knowledge
        from app import decisions
        from app import wiki
        return {"wiki": wiki.search(a["query"]), "lessons": knowledge.search(a["query"]),
                "human_decisions": decisions.search(a["query"])}
    if name == "read_wiki":
        from app import wiki
        return wiki.read(a["page"], a.get("section"))
    if name == "propose_lesson":
        from app import db, knowledge
        key = os.environ.get("AGENT_KEY")
        ag = db.one("select * from agents where key=?", (key,))
        if ag and not ag["can_delegate"]:
            from app import orchestrator
            db.CONV.set(int(os.environ.get("AGENT_CONV") or 0) or None)
            return {"status": orchestrator.suggest_lesson(ag, a["text"], a.get("report"), a)}
        lid = knowledge.propose(a["text"], a.get("for_agents") or "*", a.get("tags") or "", "agent",
                                ag["id"] if ag else None, report=a.get("report"), replaces=a.get("replaces"),
                                page=a.get("page"), section=a.get("section"), action=a.get("action"),
                                old_text=a.get("old_text"))
        if ag:
            db.add_message(ag["id"], "system", f"💡 Lesson #{lid} proposed (waiting for a human): {a['text']}",
                           conv=int(os.environ.get("AGENT_CONV") or 0) or None)
        return {"lesson_id": lid, "status": "proposed: a human approves it on the Knowledge page"}
    if name == "preview_report":
        from app import publish
        pid, page = int(a["publication_id"]), max(1, int(a.get("page") or 1))
        out = {}
        if a.get("file"):
            out["updated_test_copy"] = publish.update_test(pid, _allowed(_norm(a["file"])))
        out.update(publish.preview(pid, a.get("params") or {}, page))
        return out
    if name == "validate_page":
        from app import htmlreport
        issues, cfg = htmlreport.check(htmlreport.load(_allowed(_norm(a["page"]))), _allowed(_norm(a["file"])))
        return {"ok": cfg is not None, "issues": issues}
    if name == "preview_page":
        from app import publish
        pid, out = int(a["publication_id"]), {}
        if a.get("file") or a.get("page"):
            out["updated_test_copy"] = publish.update_test(pid, a.get("file") and _allowed(_norm(a["file"])),
                                                           page=a.get("page") and _allowed(_norm(a["page"])))
        res = publish.check_page(pid, a.get("params") or {})
        return {**out, **{k: res[k] for k in ("ok", "problems", "warnings", "rows", "checked", "seconds", "shots")},
                "next": "Read both screenshots and look at them as the reader would."}
    if name == "validate_rdl":
        p = _allowed(_norm(a["path"]))
        res = {"issues": rdl.lint(p)}
        if any(i["code"].startswith("style-") for i in res["issues"]):
            res["note"] = ("style-* issues block publishing a NEW report (fix them: library/STYLE.md, "
                           "examples/REFERENCE - Sales Year vs Year by Item Category.rdl). For a change to an "
                           "existing report they are advice only: don\u0027t restyle unless asked.")
        if a.get("compare_to"):
            res["compare"] = rdl.compare(_allowed(_norm(a["compare_to"])), p)
        return res
    raise ValueError(f"unknown tool {name}")


def main():
    sys.stdout.reconfigure(encoding="utf-8")
    name, tools, caller = (("sql", SQL_TOOLS, call_sql) if "--sql" in sys.argv else
                           ("files", FILE_TOOLS, call_files) if "--files" in sys.argv else ("ssrs", TOOLS, call))
    for line in sys.stdin.buffer:
        try:
            msg = json.loads(line)
        except Exception:
            continue
        mid, method = msg.get("id"), msg.get("method")
        if mid is None:
            continue  # notification
        if method == "initialize":
            res = {"protocolVersion": msg.get("params", {}).get("protocolVersion", "2025-06-18"),
                   "capabilities": {"tools": {}}, "serverInfo": {"name": name, "version": "1.0"}}
        elif method == "tools/list":
            res = {"tools": tools}
        elif method == "tools/call":
            p = msg.get("params", {})
            try:
                out = caller(p.get("name"), p.get("arguments") or {})
                res = {"content": [{"type": "text", "text": json.dumps(out, ensure_ascii=False, default=str)[:60000]}]}
            except Exception as e:
                res = {"content": [{"type": "text", "text": f"Error: {e}"}], "isError": True}
        elif method == "ping":
            res = {}
        else:
            sys.stdout.write(json.dumps({"jsonrpc": "2.0", "id": mid,
                                         "error": {"code": -32601, "message": "method not found"}}) + "\n")
            sys.stdout.flush()
            continue
        sys.stdout.write(json.dumps({"jsonrpc": "2.0", "id": mid, "result": res}) + "\n")
        sys.stdout.flush()


if __name__ == "__main__":
    main()
