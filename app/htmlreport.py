"""HTML reports: an optional presentation page for an SSRS report, hosted on the report server next to it.

The page is one fixed engine (app/report_page/) plus a small settings file the designer writes: "<Title>.page.json".
Agents never write HTML or JavaScript, so every page looks and behaves the same. The data comes live from the ordinary
report (RDL) through the server's own XML output, with the reader's own sign-in and permissions.

check()  finds mistakes in the settings against the RDL and resolves dataset fields to report cells.
build()  returns the finished page for one report path. spec_of() reads the settings back out of a published page.
"""
import html
import json
import re
from pathlib import Path

from . import rdl

ENGINE = Path(__file__).with_name("report_page")
TYPES = ("text", "date", "number", "money", "percent", "decimal")
BLOCKS = {  # allowed keys per block ("type" is implied)
    "bridge": {"title"}, "compare": {"title", "top"}, "rank": {"title", "top"},
    "ageing": {"title", "top", "sort", "show", "buckets"}, "trend": {"title", "subtitle", "data", "x", "step", "lines"},
    "scatter": {"title", "x", "y", "size", "sizeLabel"}, "table": {"title", "groups"},
}
TOP = {"title", "context", "now", "before", "beforeText", "currency", "notes", "headline", "data", "item", "measures",
       "tiles", "blocks"}
_TOKEN = re.compile(r"\{(\w+)(?::(\w+))?\}")
_EXPR = re.compile(r"^[\w\s.+\-*/(),]+$")


class PageError(Exception):
    pass


def load(path):
    try:
        spec = json.loads(Path(path).read_text(encoding="utf-8-sig"))
    except OSError as e:
        raise PageError(f"The page settings cannot be read: {e}")
    except ValueError as e:
        raise PageError(f"The page settings are not valid JSON: {e}")
    if not isinstance(spec, dict):
        raise PageError("The page settings must be one JSON object.")
    return spec


# ---------- the report side: which cells does a table export? ----------
def _expr(textbox):
    return " ".join((e.text or "") for e in textbox.iter() if rdl._ln(e.tag) == "Value").strip()


def _leaf_group(tablix):
    """Element name of the detail rows in the XML export: the group without a group expression."""
    h = rdl._child(tablix, "TablixRowHierarchy")
    for m in (e for e in h.iter() if rdl._ln(e.tag) == "Group") if h is not None else ():
        if rdl._child(m, "GroupExpressions") is None:
            return rdl._text(m, "DataElementName") or m.get("Name")
    return None


def tables(rdl_path):
    """{table name: {element, row, cells: {cell: expression}}} for every tablix of the report."""
    out = {}
    for t in rdl._all(rdl.parse(str(rdl_path))["_root"], "Tablix"):
        cells = {}
        for b in rdl._all(t, "Textbox"):
            if rdl._text(b, "DataElementOutput") != "NoOutput":
                cells[rdl._text(b, "DataElementName") or b.get("Name")] = _expr(b)
        out[t.get("Name")] = {"element": rdl._text(t, "DataElementName") or t.get("Name"), "row": _leaf_group(t), "cells": cells}
    return out


def _resolve(field, cells):
    """The detail cell showing a dataset field: a plain =Fields!X.Value wins over an expression using it."""
    if field in cells:
        return field
    want = f"fields!{field}.value".lower()
    flat = {c: re.sub(r"\s+", "", e).lower() for c, e in cells.items()}
    exact = [c for c, e in flat.items() if e == "=" + want]
    if exact:
        return exact[0]
    using = [c for c, e in flat.items() if want in e and not re.search(r"\b(sum|count|avg|min|max|first|last|countrows)\(", e)]
    return using[0] if len(using) == 1 else None


def _total(field, cell, cells):
    """The total cell of a column (=Sum(Fields!X.Value)), used to prove the page's figures."""
    m = re.search(r"fields!(\w+)\.value", re.sub(r"\s+", "", cells.get(cell, "")), re.I)
    want = f"=sum(fields!{m.group(1) if m else field}.value)".lower()
    return next((c for c, e in cells.items() if re.sub(r"\s+", "", e).lower() == want), None)


# ---------- check ----------
def check(spec, rdl_path):
    """Returns (issues, config). issues: [{level: error|warning, msg}]; config: what the engine needs (None on errors)."""
    issues, err = [], lambda m: issues.append({"level": "error", "msg": m})
    warn = lambda m: issues.append({"level": "warning", "msg": m})  # noqa: E731
    report = rdl.summary(rdl.parse(str(rdl_path)))
    found, params = tables(rdl_path), {p["name"]: p for p in report["parameters"]}
    for k in set(spec) - TOP:
        err(f"Unknown setting '{k}'. Allowed: {', '.join(sorted(TOP))}.")

    def dicts(v, where):
        if v is None:
            return []
        if not isinstance(v, list) or not all(isinstance(x, dict) for x in v):
            err(f"{where} must be a list of objects.")
            return []
        return v

    def keys(d, allowed, where, need=()):
        for k in set(d) - set(allowed):
            err(f"{where}: unknown setting '{k}'. Allowed: {', '.join(sorted(allowed))}.")
        for k in need:
            if d.get(k) in (None, "", []):
                err(f"{where}: '{k}' is missing.")

    def text(v, where, limit=90):
        if v is None:
            return
        if not isinstance(v, str):
            return err(f"{where} must be a text.")
        for m in _TOKEN.finditer(v):
            if m[1] not in params:
                err(f"{where}: {{{m[1]}}} is not a parameter of the report ({', '.join(params) or 'it has none'}).")
            elif params[m[1]].get("hidden"):
                err(f"{where}: {{{m[1]}}} is a hidden parameter; use a visible one.")
            if m[2] not in (None, "yy", "code"):
                err(f"{where}: unknown format ':{m[2]}' in {m[0]} (only :yy and :code).")
        if len(v) > limit:
            err(f"{where} is too long ({len(v)} characters, at most {limit}).")

    def kind(v, where, allowed=TYPES):
        if v not in allowed:
            err(f"{where}: type '{v}' is not one of {', '.join(allowed)}.")

    text(spec.get("title"), "title", 70)
    if not spec.get("title"):
        err("title is missing.")
    for k, n in (("context", 200), ("now", 30), ("before", 40), ("beforeText", 60), ("currency", 30), ("notes", 400)):
        text(spec.get(k), k, n)

    # data: tables and their columns
    data = {}
    if not isinstance(spec.get("data"), dict) or "main" not in spec["data"]:
        err("data.main is missing: name the report's table and its columns.")
    for name, d in (spec.get("data") if isinstance(spec.get("data"), dict) else {}).items():
        where = f"data.{name}"
        if not isinstance(d, dict) or not isinstance(d.get("columns"), dict) or not d["columns"]:
            err(f"{where} needs 'table' and 'columns'.")
            continue
        keys(d, {"table", "columns"}, where, ["table"])
        t = found.get(d.get("table"))
        if not t:
            err(f"{where}: the report has no table '{d.get('table')}' (it has: {', '.join(found) or 'none'}).")
            continue
        if not t["row"]:
            err(f"{where}: table '{d['table']}' has no detail rows, so its data can't be read.")
            continue
        cols = {}
        for key, c in d["columns"].items():
            if isinstance(c, str):
                c = {"from": c}
            if not re.fullmatch(r"[A-Za-z_]\w*", key) or key in ("change", "count") or not isinstance(c, dict):
                err(f"{where}.{key}: use a simple name (letters, digits, _; not 'change' or 'count') and an object.")
                continue
            keys(c, {"from", "type"}, f"{where}.{key}", ["from"])
            typ = c.get("type", "number")
            kind(typ, f"{where}.{key}")
            cell = _resolve(str(c.get("from", "")), t["cells"])
            if not cell:
                fields = sorted({m for e in t["cells"].values() for m in re.findall(r"Fields!(\w+)\.Value", e)})
                err(f"{where}.{key}: no detail cell of '{d['table']}' shows the field '{c.get('from')}' on its own. "
                    f"Fields in the table: {', '.join(fields)}. A field the page needs must have its own column in the report.")
                continue
            cols[key] = {"cell": cell, "type": typ}
            if typ in ("number", "money", "decimal"):
                total = _total(c["from"], cell, t["cells"])
                if total:
                    cols[key]["total"] = total
        data[name] = {"element": t["element"], "row": t["row"], "columns": cols}
    main = data.get("main", {}).get("columns", {})

    def column(v, where, cols=None, numeric=True):
        cols = main if cols is None else cols
        if v not in cols:
            err(f"{where}: '{v}' is not one of the columns ({', '.join(cols) or 'none'}).")
        elif numeric and cols[v]["type"] in ("text", "date"):
            err(f"{where}: '{v}' is a text or date column; a figure is needed.")

    def calc(v, where, cols=None):
        cols = main if cols is None else cols
        if not isinstance(v, str) or not _EXPR.match(v) or v.count("(") != v.count(")"):
            return err(f"{where}: '{v}' is not a calculation. Use column names, numbers, + - * / ( ) and change(now, before).")
        for n in re.findall(r"[A-Za-z_]\w*", v):
            if n not in ("change", "count"):
                column(n, where, cols)

    def per_measure(v, where):
        """A setting is one value, or a list with one value per measure (it follows the reader's switch)."""
        if not isinstance(v, list):
            return [v]
        if len(v) != len(measures):
            err(f"{where}: a list of values needs one per measure ({len(measures)}).")
        return v

    item = spec.get("item")
    if item is not None:
        if not isinstance(item, dict):
            err("item must be an object.")
            item = None
        else:
            keys(item, {"id", "name", "one", "many"}, "item", ["id", "name", "one", "many"])
            for k in ("id", "name"):
                if item.get(k):
                    column(item[k], f"item.{k}", numeric=False)
    measures = dicts(spec.get("measures"), "measures")
    if not measures:
        err("measures is missing: give at least one main figure.")
    if len(measures) > 4:
        err("At most 4 measures.")
    for i, m in enumerate(measures):
        w = f"measures[{i}]"
        keys(m, {"label", "verb", "now", "before", "whole", "wholeText", "type", "goodWhen"}, w, ["label", "now"])
        text(m.get("label"), w + ".label", 24)
        text(m.get("wholeText"), w + ".wholeText", 40)
        for k in ("now", "before", "whole"):
            if m.get(k):
                column(m[k], f"{w}.{k}")
        if m.get("whole") and not m.get("before") and not m.get("wholeText"):
            err(f"{w}: 'whole' also needs 'wholeText', e.g. \"all stock\".")
        kind(m.setdefault("type", main.get(m.get("now"), {}).get("type", "number")), w, ("number", "money", "decimal"))
        if m.get("now") in main and not main[m["now"]].get("total"):
            err(f"{w}: the report has no grand total (=Sum(Fields!...)) for '{m['now']}', so the page can't prove its figures. "
                "Add one to the table's total row.")
    if any(m.get("before") for m in measures) and not (spec.get("now") and spec.get("before") and spec.get("beforeText")):
        err("With a 'before' figure, also give 'now', 'before' and 'beforeText' (e.g. \"FY26\", \"FY25 to date\", "
            "\"at this point last year\").")
    for m in measures:
        if m.get("goodWhen") not in (None, "up", "down"):
            err("goodWhen is \"up\" or \"down\".")
    h = spec.get("headline")
    if h is not None:
        if not isinstance(h, dict):
            err("headline must be an object.")
        else:
            keys(h, {"share", "text"}, "headline", ["share", "text"])
            calc(h.get("share"), "headline.share")
            text(h.get("text"), "headline.text", 60)
    tiles = dicts(spec.get("tiles"), "tiles")
    if len(tiles) > 5:
        err("At most 5 tiles.")
    for i, t in enumerate(tiles):
        w = f"tiles[{i}]"
        keys(t, {"label", "value", "before", "type", "goodWhen", "only", "target", "note", "none", "of", "ofText"}, w, ["label", "value"])
        for k, n in (("label", 30), ("note", 60), ("none", 60), ("ofText", 30)):
            text(t.get(k), f"{w}.{k}", n)
        for k in ("value", "before", "of"):
            if t.get(k):
                calc(t[k], f"{w}.{k}")
        if t.get("only"):
            column(t["only"], f"{w}.only")
        kind(t.setdefault("type", "number"), w, ("number", "money", "percent", "decimal"))

    blocks = dicts(spec.get("blocks"), "blocks")
    compares = any(m.get("before") for m in measures)
    for i, b in enumerate(blocks):
        typ = b.get("type")
        w = f"blocks[{i}] ({typ})"
        if typ not in BLOCKS:
            err(f"blocks[{i}]: type '{typ}' is not one of {', '.join(BLOCKS)}.")
            continue
        keys(b, BLOCKS[typ] | {"type"}, w)
        text(b.get("title"), w + ".title", 60)
        if typ == "compare" and not compares and not any(m.get("whole") for m in measures):
            err(f"{w} needs a measure with 'before' (now against then) or 'whole' (a part against its whole).")
        if typ in ("bridge", "compare", "rank", "ageing", "scatter") and not item:
            err(f"{w} needs 'item' (what one row is about).")
        if typ == "ageing":
            bs = dicts(b.get("buckets"), w + ".buckets")
            if b.get("show") not in (None, "amount", "share"):
                err(f"{w}: show is \"amount\" or \"share\".")
            if not 2 <= len(bs) <= 6:
                err(f"{w}: give 2 to 6 buckets, newest first.")
            for x in bs:
                keys(x, {"value", "label"}, w + ".buckets", ["value", "label"])
                for v in per_measure(x.get("value"), w + ".buckets"):
                    column(v, w + ".buckets")
            if len({isinstance(x.get("value"), list) for x in bs}) > 1:
                err(f"{w}: give either every bucket or no bucket a list of values.")
                text(x.get("label"), w + ".buckets", 24)
        if typ == "trend":
            src = data.get(b.get("data", "main"))
            if not src:
                err(f"{w}: data '{b.get('data')}' is not defined.")
                continue
            column(b.get("x"), w + ".x", src["columns"], numeric=False)
            ls = dicts(b.get("lines"), w + ".lines")
            if not 1 <= len(ls) <= 4:
                err(f"{w}: give 1 to 4 lines.")
            text(b.get("subtitle"), w + ".subtitle", 90)
            for x in ls:
                keys(x, {"value", "label", "role", "type"}, w + ".lines", ["value", "label"])
                calc(x.get("value"), w + ".lines", src["columns"])
                text(x.get("label"), w + ".lines", 30)
        if typ == "scatter":
            for k in ("x", "y"):
                a = b.get(k)
                if not isinstance(a, dict):
                    err(f"{w}.{k} needs value, label and type.")
                    continue
                keys(a, {"value", "label", "type"} | ({"goodWhen"} if k == "y" else set()), f"{w}.{k}", ["value", "label"])
                a.setdefault("type", "number")
                for v in per_measure(a.get("value"), f"{w}.{k}.value"):
                    calc(v, f"{w}.{k}")
                for v in per_measure(a["type"], f"{w}.{k}.type"):
                    kind(v, f"{w}.{k}", ("number", "money", "percent"))
                for v in per_measure(a.get("label"), f"{w}.{k}.label"):
                    text(v, f"{w}.{k}.label", 60)
                if a.get("goodWhen") not in (None, "up", "down"):
                    err(f"{w}.{k}: goodWhen is \"up\" or \"down\".")
            for v in per_measure(b.get("size"), w + ".size"):
                calc(v, w + ".size")
            for v in per_measure(b.get("sizeLabel"), w + ".sizeLabel"):
                text(v, w + ".sizeLabel", 30)
        if typ == "table":
            gs = dicts(b.get("groups"), w + ".groups")
            if not gs:
                err(f"{w}: give at least one group of columns.")
            for g in gs:
                keys(g, {"label", "columns", "open"}, w + ".groups", ["label", "columns"])
                text(g.get("label"), w + ".groups", 30)
                for c in dicts(g.get("columns"), w + ".columns"):
                    keys(c, {"value", "calc", "label", "type", "bar", "total", "only"}, w + ".columns", ["label"])
                    text(c.get("label"), w + ".columns", 30)
                    if bool(c.get("value")) == bool(c.get("calc")):
                        err(f"{w}: column '{c.get('label')}' needs either 'value' or 'calc'.")
                    elif c.get("value"):
                        column(c["value"], w + ".columns", numeric=False)
                        c.setdefault("type", main.get(c["value"], {}).get("type", "number"))
                    else:
                        calc(c["calc"], w + ".columns")
                        c.setdefault("type", "number")
                    kind(c.get("type"), f"{w}: column '{c.get('label')}'")
                    if c.get("only"):
                        column(c["only"], w + ".columns")
    # a page is only as good as its variety: every chart its own shape and its own question
    charts = [b.get("type") for b in blocks if b.get("type") in BLOCKS and b.get("type") != "table"]
    for t in sorted({t for t in charts if t != "trend" and charts.count(t) > 1}):
        err(f"'{t}' is there twice. The charts follow the measure the reader picks, so one is enough.")
    same = {"rank", "ageing"} | (set() if compares else {"bridge", "compare"})
    if "rank" in charts and len(same & set(charts)) > 1 or {"rank", "compare"} <= set(charts):
        err("'rank' lists the same items as another chart here. Leave 'rank' out; 'bridge' shows who is biggest and how it adds up.")
    if not compares and {"ageing", "compare"} <= set(charts):
        err("'ageing' and 'compare' (part against whole) answer the same question. Keep one and add a 'scatter' or 'trend'.")
    if item and len(set(charts)) < 3:
        warn(f"Only {len(set(charts))} kind(s) of chart ({', '.join(charts) or 'none'}). The best pages have three different ones: "
             "'bridge' over the full width, then 'ageing' or 'compare' next to 'scatter'.")
    halves = {"compare", "rank", "ageing", "scatter"}
    i = 0
    while i < len(blocks):
        if blocks[i].get("type") in halves and i + 1 < len(blocks) and blocks[i + 1].get("type") in halves:
            i += 2
            continue
        if blocks[i].get("type") in halves:
            warn(f"'{blocks[i]['type']}' stands alone and gets stretched over the full width. Put it next to another one of: "
                 f"{', '.join(sorted(halves))}.")
        i += 1
    tabs = [b for b in blocks if b.get("type") == "table"]
    if len(tabs) != 1:
        err("blocks must contain exactly one table: it is where readers find every figure.")
    elif measures and not any(c.get("value") == measures[0].get("now") for g in tabs[0].get("groups") or [] if isinstance(g, dict)
                              for c in g.get("columns") or [] if isinstance(c, dict)):
        warn("The table doesn't show the main figure as a column.")
    if len(blocks) < 2:
        err("Add at least one chart block beside the table.")
    if not tiles:
        warn("No tiles: readers usually want 3 to 5 key figures.")
    if re.search(r"<(?:\w+:)?(?:Chart|GaugePanel|Map)[\s>]", Path(rdl_path).read_text(encoding="utf-8", errors="ignore")):
        warn("The report (classic view) has charts. In an HTML report the page has the charts and dashboards; keep the "
             "classic view to the table(s) only: header, parameters, the detail table with totals (and the month table "
             "for a trend). Remove the charts from the RDL.")
    if not spec.get("context"):
        warn("No context line: say which company, location and period the figures are for, e.g. \"{P_Company} · {P_Location}\".")
    if any(i["level"] == "error" for i in issues):
        return issues, None
    cfg = {k: spec[k] for k in TOP if k in spec and k != "data"}
    cfg.update(data=data, tiles=tiles, blocks=blocks, measures=measures)
    return issues, cfg


# ---------- build ----------
def _json(x):
    """JSON that is safe inside a <script> element."""
    return json.dumps(x, ensure_ascii=False).replace("<", "\\u003c").replace("\u2028", "\\u2028").replace("\u2029", "\\u2029")


def build(page_path, rdl_path, report_path):
    """The finished page (bytes) that shows the report at `report_path`. Raises PageError listing every mistake."""
    spec = load(page_path)
    original = json.loads(json.dumps(spec))
    issues, cfg = check(spec, rdl_path)
    if cfg is None:
        raise PageError("The page settings have mistakes:\n- " + "\n- ".join(i["msg"] for i in issues if i["level"] == "error"))
    cfg.update(reportPath=report_path, source=original)
    parts = {"TITLE": html.escape(spec["title"]), "CSS": (ENGINE / "page.css").read_text(encoding="utf-8"),
             "JS": (ENGINE / "page.js").read_text(encoding="utf-8"), "CONFIG": _json(cfg)}
    return re.sub(r"%%(TITLE|CSS|JS|CONFIG)%%", lambda m: parts[m[1]],
                  (ENGINE / "page.html").read_text(encoding="utf-8")).encode("utf-8")


def spec_of(page: bytes):
    """The designer's settings inside a published page, or None when it isn't one of ours."""
    m = re.search(r'<script type="application/json" id="config">(.*?)</script>', page.decode("utf-8", "replace"), re.S)
    try:
        return json.loads(m.group(1)).get("source") if m else None
    except ValueError:
        return None
