"""RDL parsing + static validation (namespace-agnostic, works for 2005..2016 schemas).
No report server needed. This is a static check, not a render."""
import re
import xml.etree.ElementTree as ET
from collections import Counter

EXPR_FIELD = re.compile(r"Fields!(\w+)\.(?:Value|IsMissing|Label)", re.I)
EXPR_FIELD2 = re.compile(r'Fields\("(\w+)"\)', re.I)
EXPR_PARAM = re.compile(r"Parameters!(\w+)\.", re.I)
EXPR_RI = re.compile(r"ReportItems!(\w+)\.", re.I)
SQL_PARAM = re.compile(r"(?<![@\w])@(\w+)")
_PART = r"(?:\[[^\]\r\n]+\]|[#\w$]+)"          # [CO$Item Budget Entry] or dbo or #tmp
SQL_TABLE = re.compile(rf"\b(?:FROM|JOIN|APPLY)\s+({_PART}(?:\s*\.\s*{_PART}){{0,3}})", re.I)
SQL_DECLARED = re.compile(r"@(\w+)\s+(?:as\s+)?(?:int|bigint|smallint|tinyint|bit|decimal|numeric|money|smallmoney|"
                          r"float|real|date|datetime|datetime2|smalldatetime|datetimeoffset|time|char|varchar|nchar|"
                          r"nvarchar|text|ntext|uniqueidentifier|table|sql_variant|xml|varbinary|binary|cursor)\b", re.I)
EXPR_SCOPED = re.compile(r"Fields!(\w+)\.Value\s*,\s*\"([^\"]+)\"", re.I)
REGIONS = {"Tablix", "Chart", "Gauge", "GaugePanel", "Map", "Table", "Matrix", "List", "CustomReportItem", "DataBar",
           "Sparkline"}
SQL_COMMENT = re.compile(r"--[^\n]*|/\*.*?\*/", re.S)
SQL_KEYWORDS = {"select", "where", "on", "with", "as", "values", "openquery", "openrowset", "dual", "inserted", "deleted"}


def _ln(tag):
    return tag.rsplit("}", 1)[-1]


def _child(el, name):
    for c in el:
        if _ln(c.tag) == name:
            return c
    return None


def _text(el, name, default=""):
    c = _child(el, name)
    return (c.text or "").strip() if c is not None and c.text else default


def _all(root, name):
    return [e for e in root.iter() if _ln(e.tag) == name]


def tables_in_sql(sql):
    sql = SQL_COMMENT.sub(" ", sql or "")
    out = []
    for t in SQL_TABLE.findall(sql):
        clean = re.sub(r"\s*\.\s*", ".", t).replace("[", "").replace("]", "")
        last = clean.split(".")[-1].lower()
        if last in SQL_KEYWORDS or last.startswith("@"):
            continue
        out.append(clean)
    return sorted(set(out), key=str.lower)


def parse(data):
    """data: bytes or path. Returns a dict summary. Raises ET.ParseError on malformed XML."""
    root = ET.parse(data).getroot() if isinstance(data, str) else ET.fromstring(data)
    ns = root.tag[1:].split("}")[0] if root.tag.startswith("{") else ""
    out = {"schema": ns.rsplit("/", 2)[-2] if ns else "", "datasources": [], "datasets": [], "parameters": [],
           "tables": [], "_root": root}
    for ds in _all(root, "DataSource"):
        ref = _text(ds, "DataSourceReference")
        cp = _child(ds, "ConnectionProperties")
        out["datasources"].append({"name": ds.get("Name", ""), "shared_ref": ref,
                                   "provider": _text(cp, "DataProvider") if cp is not None else "",
                                   "connect": _text(cp, "ConnectString") if cp is not None else ""})
    tables = set()
    for d in _all(root, "DataSet"):
        q = _child(d, "Query")
        if q is None:          # shared dataset reference
            sref = _child(d, "SharedDataSet")
            out["datasets"].append({"name": d.get("Name", ""), "shared_dataset": _text(sref, "SharedDataSetReference") if sref is not None else "",
                                    "datasource": "", "command_type": "", "command_text": "", "fields": [], "query_params": []})
            continue
        cmd = _text(q, "CommandText")
        qps = [{"name": qp.get("Name", "").lstrip("@"), "value": _text(qp, "Value")} for qp in _all(q, "QueryParameter")]
        fields = []
        fl = _child(d, "Fields")
        for f in (fl if fl is not None else []):
            fields.append({"name": f.get("Name", ""), "source": _text(f, "DataField") or _text(f, "Value")})
        ctype = _text(q, "CommandType", "Text")
        t = tables_in_sql(cmd) if ctype.lower() == "text" else ([cmd] if cmd else [])
        tables.update(t)
        out["datasets"].append({"name": d.get("Name", ""), "datasource": _text(q, "DataSourceName"),
                                "command_type": ctype, "command_text": cmd, "fields": fields, "query_params": qps,
                                "tables": t})
    for p in _all(root, "ReportParameter"):
        out["parameters"].append({"name": p.get("Name", ""), "type": _text(p, "DataType"), "prompt": _text(p, "Prompt"),
                                  "multi": _text(p, "MultiValue") == "true", "hidden": _text(p, "Hidden") == "true"})
    out["tables"] = sorted(tables, key=str.lower)
    return out


def summary(parsed, max_sql=4000):
    """JSON-safe summary for agents / the index."""
    p = {k: v for k, v in parsed.items() if k != "_root"}
    for d in p["datasets"]:
        if len(d["command_text"]) > max_sql:
            d["command_text"] = d["command_text"][:max_sql] + f"\n-- ... truncated ({len(d['command_text'])} chars)"
    return p


def lint(path_or_bytes):
    """Returns list of {level: error|warning, code, msg}."""
    issues = []

    def add(level, code, msg):
        issues.append({"level": level, "code": code, "msg": msg})

    try:
        p = parse(path_or_bytes)
    except ET.ParseError as e:
        return [{"level": "error", "code": "xml", "msg": f"Malformed XML: {e}"}]
    root = p["_root"]
    ds_names = {d["name"] for d in p["datasources"]}
    datasets = {d["name"]: d for d in p["datasets"]}
    params = {x["name"].lower() for x in p["parameters"]}
    all_fields = {f["name"].lower() for d in p["datasets"] for f in d["fields"]}

    # page fit: body width + left/right margins must fit the page width, or every page spills onto a blank one
    def _cm(v):
        m = re.fullmatch(r"\s*([\d.]+)\s*(in|cm|mm|pt)\s*", v or "")
        return float(m.group(1)) * {"in": 2.54, "cm": 1, "mm": 0.1, "pt": 2.54 / 72}[m.group(2)] if m else None
    def _child(el, name):
        return next((c.text for c in el if _ln(c.tag) == name), None) if el is not None else None
    page = next((c for c in root if _ln(c.tag) == "Page"), None)
    sec = next((c for c in root.iter() if _ln(c.tag) == "ReportSection"), None)
    if page is None and sec is not None:
        page = next((c for c in sec if _ln(c.tag) == "Page"), None)
    width = _cm(_child(root, "Width") or _child(sec, "Width"))
    pw, lm, rm = (_cm(_child(page, n)) for n in ("PageWidth", "LeftMargin", "RightMargin"))
    if width and pw and lm is not None and rm is not None and width + lm + rm > pw + 0.01:
        add("warning", "page-overflow", f"Body width {width:.2f}cm + margins {lm + rm:.2f}cm > page width {pw:.2f}cm: "
            f"pages will spill onto extra blank pages. Reduce widths to fit {pw - lm - rm:.2f}cm.")

    # schema version mix: the report servers reject 2010+ layout (ReportSections) in a 2008/01 file
    if "/2008/01/" in root.tag and any(_ln(c.tag) == "ReportSections" for c in root):
        add("error", "schema-mix", "2008/01 report uses the 2010 <ReportSections> wrapper; the server rejects it "
            "('not valid or supported by this version'). Put Body, Width and Page directly under <Report>.")

    # duplicate style properties (e.g. two <VerticalAlign> in one <Style>): the server rejects the whole report
    dup_styles = Counter()
    for st in (e for e in root.iter() if _ln(e.tag) == "Style"):
        for tag, c in Counter(_ln(ch.tag) for ch in st).items():
            if c > 1:
                dup_styles[tag] += 1
    for tag, c in dup_styles.items():
        add("error", "dup-style", f"<{tag}> appears more than once inside a <Style> ({c} places); keep only one")

    # duplicate names (SSRS requires unique names across report items, datasets, etc.)
    named = [e.get("Name") for e in root.iter() if e.get("Name") and _ln(e.tag) in
             {"Textbox", "Tablix", "Chart", "Image", "Rectangle", "Subreport", "Line", "Gauge", "Map", "List",
              "Matrix", "Table"}]
    for n, c in Counter(named).items():
        if c > 1:
            add("error", "dup-name", f"Report item name '{n}' is used {c} times")
    for n, c in Counter(d["name"] for d in p["datasets"]).items():
        if c > 1:
            add("error", "dup-dataset", f"DataSet '{n}' defined {c} times")

    for d in p["datasets"]:
        if d.get("shared_dataset"):
            continue
        if d["datasource"] and d["datasource"] not in ds_names:
            add("error", "datasource", f"DataSet '{d['name']}' uses unknown DataSource '{d['datasource']}'")
        if d["command_type"].lower() == "text":
            sql = SQL_COMMENT.sub(" ", d["command_text"])
            # declarations inside string literals (e.g. sp_executesql's N'@Location varchar(10)' list) don't count
            declared = {x.lower() for x in SQL_DECLARED.findall(re.sub(r"N?'(?:[^']|'')*'", "''", sql))}
            used = {x.lower() for x in SQL_PARAM.findall(sql)} - declared
            used = {u for u in used if not u.startswith("@")}  # @@ROWCOUNT etc.
            mapped = {q["name"].lower() for q in d["query_params"]}
            for u in sorted(used - mapped):
                add("error", "query-param", f"DataSet '{d['name']}': @{u} used in SQL but has no QueryParameter mapping")
            for m in sorted(mapped - used):
                add("warning", "query-param-unused", f"DataSet '{d['name']}': QueryParameter @{m} not used in SQL")
        for q in d["query_params"]:
            for ref in EXPR_PARAM.findall(q["value"]):
                if ref.lower() not in params:
                    add("error", "param-ref", f"DataSet '{d['name']}': QueryParameter @{q['name']} references missing "
                                              f"report parameter '{ref}'")
        if d["command_type"].lower() == "text" and re.search(r"\b(insert|update|delete|drop|alter|truncate|merge)\s",
                                                              SQL_COMMENT.sub(" ", d["command_text"]), re.I):
            add("warning", "sql-write", f"DataSet '{d['name']}' SQL contains a data-modifying keyword")

    ds_fields = {n.lower(): {f["name"].lower() for f in d["fields"]} for n, d in datasets.items()}
    ds_lower = {n.lower() for n in datasets}

    # explicitly scoped aggregates: Sum(Fields!X.Value, "DataSetName")
    for el in root.iter():
        if el.text and "Fields!" in el.text:
            for f, scope in set(EXPR_SCOPED.findall(el.text)):
                s = scope.lower()
                if s in ds_lower and ds_fields[s] and f.lower() not in ds_fields[s]:
                    add("error", "field-ref", f"Fields!{f} not in DataSet '{scope}' (scoped aggregate)")

    # data regions bound to datasets: check unscoped field refs, not descending into nested regions with their own binding
    def walk(el, region_name, region_kind, fields, dsn):
        for c in el:
            if _ln(c.tag) in REGIONS and _text(c, "DataSetName"):
                continue  # nested region; checked on its own
            t = c.text
            if t and "Fields" in t and t.lstrip().startswith("=") and "lookup" not in t.lower():
                bare = EXPR_SCOPED.sub("", t)
                for f in set(EXPR_FIELD.findall(bare) + EXPR_FIELD2.findall(bare)):
                    if f.lower() not in fields:
                        add("error", "field-ref", f"{region_kind} '{region_name}': Fields!{f} not in DataSet '{dsn}'")
            walk(c, region_name, region_kind, fields, dsn)

    for region in root.iter():
        if _ln(region.tag) not in REGIONS:
            continue
        dsn = _text(region, "DataSetName")
        if not dsn:
            continue
        if dsn not in datasets:
            add("error", "dataset-ref", f"{_ln(region.tag)} '{region.get('Name')}' bound to missing DataSet '{dsn}'")
            continue
        if ds_fields[dsn.lower()]:
            walk(region, region.get("Name"), _ln(region.tag), ds_fields[dsn.lower()], dsn)

    # every expression in the report
    for el in root.iter():
        t = el.text
        if not t or "!" not in t:
            continue
        for ref in set(EXPR_PARAM.findall(t)):
            if ref.lower() not in params:
                add("error", "param-ref", f"Expression references missing parameter '{ref}' ({_ln(el.tag)})")
        for ref in set(EXPR_RI.findall(t)):
            if ref not in named:
                add("error", "reportitem-ref", f"Expression references missing report item '{ref}'")
        if all_fields:
            for f in set(EXPR_FIELD.findall(t)):
                if f.lower() not in all_fields:
                    add("warning", "field-unknown", f"Fields!{f} not defined in any DataSet ({_ln(el.tag)})")

    # de-duplicate identical messages
    seen, uniq = set(), []
    for i in issues:
        k = (i["level"], i["msg"])
        if k not in seen:
            seen.add(k)
            uniq.append(i)
    return uniq


def compare(original, working):
    """Structural diff + issues introduced by the working copy."""
    try:
        a, b = parse(original), parse(working)
    except ET.ParseError as e:
        return {"error": f"Malformed XML: {e}"}
    out = {}

    def setdiff(key, xa, xb):
        add, rem = sorted(xb - xa), sorted(xa - xb)
        if add or rem:
            out[key] = {"added": add, "removed": rem}

    setdiff("datasets", {d["name"] for d in a["datasets"]}, {d["name"] for d in b["datasets"]})
    setdiff("parameters", {p["name"] for p in a["parameters"]}, {p["name"] for p in b["parameters"]})
    setdiff("tables", set(a["tables"]), set(b["tables"]))
    qa = {d["name"]: d["command_text"] for d in a["datasets"]}
    changed = [d["name"] for d in b["datasets"] if d["name"] in qa and qa[d["name"]] != d["command_text"]]
    if changed:
        out["queries_changed"] = changed
    fa = {(d["name"], f["name"]) for d in a["datasets"] for f in d["fields"]}
    fb = {(d["name"], f["name"]) for d in b["datasets"] for f in d["fields"]}
    setdiff("fields", {f"{x}.{y}" for x, y in fa}, {f"{x}.{y}" for x, y in fb})
    la, lb = lint(original), lint(working)
    before = {(i["level"], i["msg"]) for i in la}
    out["new_issues"] = [i for i in lb if (i["level"], i["msg"]) not in before]
    out["fixed_issues"] = [i for i in la if (i["level"], i["msg"]) not in {(j["level"], j["msg"]) for j in lb}]
    out["working_issue_count"] = {"error": sum(i["level"] == "error" for i in lb),
                                  "warning": sum(i["level"] == "warning" for i in lb)}
    return out
