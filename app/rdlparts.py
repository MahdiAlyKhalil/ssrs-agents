"""Cheap, targeted views of an RDL file so agents never have to read a whole 50-200 KB report:
outline (sections with line numbers), one dataset, and text search with line numbers."""
import html
import re
import shutil
from pathlib import Path

from .config import LIBRARY, WORKSPACE

_OPEN = re.compile(r"<(DataSource|DataSet|ReportParameter|Tablix|Chart|Textbox|Rectangle|Subreport|Image|Code|"
                   r"EmbeddedImage|Group|Map|GaugePanel|List)\s+Name=\"([^\"]+)\"|<(Code|Body|PageHeader|PageFooter|"
                   r"ReportParameters|DataSets|DataSources|EmbeddedImages|Page)>")


def _lines(path):
    return Path(path).read_text(encoding="utf-8-sig", errors="replace").splitlines()


def _end(lines, start, tag):
    """Index of the line that closes the <tag> element opened on lines[start] (nesting-aware)."""
    op = re.compile(rf"<{tag}(?=[\s>/])")
    selfclosing = re.compile(rf"<{tag}(?=[\s/])[^>]*/>")
    cl = f"</{tag}>"
    depth = 0
    for i in range(start, len(lines)):
        l = lines[i]
        depth += len(op.findall(l)) - len(selfclosing.findall(l)) - l.count(cl)
        if depth <= 0:
            return i
    return len(lines) - 1


def outline(path):
    lines = _lines(path)
    out = {"file": str(path), "lines": len(lines), "bytes": Path(path).stat().st_size,
           "sections": [], "datasets": [], "parameters": [], "items": []}
    for i, l in enumerate(lines):
        for m in _OPEN.finditer(l):
            kind, name, sec = m.group(1), m.group(2), m.group(3)
            if sec:
                out["sections"].append({"section": sec, "line": i + 1, "end": _end(lines, i, sec) + 1})
            elif kind == "DataSet":
                e = _end(lines, i, "DataSet")
                body = "\n".join(lines[i:e + 1])
                ds = re.search(r"<DataSourceName>([^<]+)", body)
                sql = re.search(r"<CommandText>(.*?)</CommandText>", body, re.S)
                out["datasets"].append({
                    "name": name, "line": i + 1, "end": e + 1, "datasource": ds.group(1) if ds else None,
                    "query_params": re.findall(r"<QueryParameter Name=\"([^\"]+)\"", body),
                    "fields": len(re.findall(r"<Field Name=", body)),
                    "sql_start": html.unescape(sql.group(1))[:160].replace("\n", " ") if sql else None})
            elif kind == "ReportParameter":
                e = _end(lines, i, "ReportParameter")
                body = "\n".join(lines[i:e + 1])
                dt = re.search(r"<DataType>([^<]+)", body)
                out["parameters"].append({"name": name, "line": i + 1, "type": dt.group(1) if dt else None,
                                          "hidden": "<Hidden>true" in body, "multi": "<MultiValue>true" in body})
            elif kind in ("Tablix", "Chart", "Subreport", "Rectangle", "List", "Map", "GaugePanel"):
                e = _end(lines, i, kind)
                body = "\n".join(lines[i:e + 1])
                dsn = re.search(r"<DataSetName>([^<]+)</DataSetName>", body)
                out["items"].append({"type": kind, "name": name, "line": i + 1, "end": e + 1,
                                     "dataset": dsn.group(1) if dsn else None,
                                     "columns": body.count("<TablixColumn>") or None,
                                     "groups": re.findall(r"<Group Name=\"([^\"]+)\"", body)[:12]})
            elif kind == "DataSource":
                out["sections"].append({"section": f"DataSource {name}", "line": i + 1})
    out["textboxes"] = sum(l.count("<Textbox Name=") for l in lines)
    out["hint"] = "Read(file, offset=line-1, limit=end-line+1) for just one part; rdl_dataset for full SQL."
    return out


def dataset(path, name):
    lines = _lines(path)
    for i, l in enumerate(lines):
        if f'<DataSet Name="{name}"' in l:
            e = _end(lines, i, "DataSet")
            body = "\n".join(lines[i:e + 1])
            sql = re.search(r"<CommandText>(.*?)</CommandText>", body, re.S)
            return {"name": name, "line": i + 1, "end": e + 1,
                    "datasource": (re.search(r"<DataSourceName>([^<]+)", body) or [None, None])[1],
                    "command_type": (re.search(r"<CommandType>([^<]+)", body) or [None, "Text"])[1],
                    "query_params": [{"name": n, "value": html.unescape(v)} for n, v in
                                     re.findall(r"<QueryParameter Name=\"([^\"]+)\">\s*<Value>(.*?)</Value>", body, re.S)],
                    "fields": [{"name": n, "data_field": d} for n, d in
                               re.findall(r"<Field Name=\"([^\"]+)\">\s*<DataField>([^<]*)</DataField>", body)],
                    "sql": html.unescape(sql.group(1)) if sql else None,
                    "sql_lines": f"{i + 1 + body[:sql.start()].count(chr(10))}-"
                                 f"{i + 1 + body[:sql.end()].count(chr(10))}" if sql else None}
    names = re.findall(r"<DataSet Name=\"([^\"]+)\"", "\n".join(lines))
    raise ValueError(f"dataset {name!r} not found; datasets: {names}")


def find(path, text, max_hits=30, context=0):
    lines = _lines(path)
    t = text.lower()
    hits = []
    for i, l in enumerate(lines):
        if t in l.lower():
            lo, hi = max(0, i - context), min(len(lines), i + context + 1)
            hits.append({"line": i + 1, "text": "\n".join(x.strip()[:300] for x in lines[lo:hi])})
            if len(hits) >= max_hits:
                break
    return {"file": str(path), "hits": hits, "truncated": len(hits) >= max_hits}


def from_template(template, file_name):
    src = (LIBRARY / template).resolve()
    if not str(src).startswith(str(LIBRARY.resolve())) or not src.is_file():
        raise ValueError(f"unknown template {template!r}; use list_library")
    name = Path(file_name).name
    if not name.lower().endswith(src.suffix.lower()):
        name += src.suffix
    dst = (WORKSPACE / name).resolve()
    if dst.exists():
        raise ValueError(f"{dst} already exists: pick another name")
    shutil.copyfile(src, dst)
    return {"created": str(dst), "from": str(src),
            "next": "Edit the placeholders marked TODO (rdl_find 'TODO' lists them), then validate_rdl."}
