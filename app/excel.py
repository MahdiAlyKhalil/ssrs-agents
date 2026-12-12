"""Read an attached .xlsx with the standard library and describe it in a few hundred words.

People report a wrong report by exporting it, filtering it and typing the right figures in a column beside the
wrong ones. Sending the whole file to a model costs hundreds of thousands of tokens, so this module works out
what matters (filters, columns somebody added or coloured, rows that differ and what they have in common) and
agents look up single rows with `rows()`. Nothing is executed: formulas are shown as text, with their saved values.
"""
import collections
import datetime
import io
import re
import xml.etree.ElementTree as ET
import zipfile

MAX_UNPACKED = 200 * 1024 * 1024      # a small zip can unpack to gigabytes
MAX_CELLS = 600_000                   # per sheet; the rest is ignored and the summary says so
MAX_SHEETS = 3                        # described in full; others are only named
DIGEST_CHARS = 7000
LIST_ROWS = 15


class ExcelError(ValueError):
    pass


# ---------- reading ----------
def _tag(e):
    return e.tag.rsplit("}", 1)[-1]


def _col(ref):
    n = 0
    for ch in re.match(r"[A-Z]*", ref or "")[0]:
        n = n * 26 + ord(ch) - 64
    return n


def letter(n):
    s = ""
    while n:
        n, r = divmod(n - 1, 26)
        s = chr(65 + r) + s
    return s


def _open(src):
    try:
        z = zipfile.ZipFile(io.BytesIO(src) if isinstance(src, bytes) else src)
        names = set(z.namelist())
    except (zipfile.BadZipFile, OSError) as e:
        raise ExcelError("not a readable Excel file") from e
    if "xl/workbook.xml" not in names:
        raise ExcelError("not an Excel .xlsx workbook")
    if sum(i.file_size for i in z.infolist()) > MAX_UNPACKED:
        raise ExcelError("the workbook is too large once unpacked")
    return z


def _xml(z, name):
    data = z.read(name)
    if b"<!DOCTYPE" in data[:4096] or b"<!ENTITY" in data[:4096]:      # Excel never writes these
        raise ExcelError("the workbook contains unexpected XML")
    try:
        return ET.fromstring(data)
    except ET.ParseError as e:
        raise ExcelError("the workbook is damaged") from e


def _text(e):
    return "".join(x.text or "" for x in e.iter() if _tag(x) == "t")


def _styles(z):
    """(fill, is_date) for each cell style."""
    if "xl/styles.xml" not in z.namelist():
        return []
    fills, fmts, out = [], {}, []
    for part in _xml(z, "xl/styles.xml"):
        if _tag(part) == "numFmts":
            fmts = {x.get("numFmtId"): x.get("formatCode") or "" for x in part}
        elif _tag(part) == "fills":
            for f in part:
                solid = any(_tag(x) == "patternFill" and x.get("patternType") == "solid" for x in f.iter())
                fg = next((x for x in f.iter() if _tag(x) == "fgColor"), None)
                fills.append(tuple(sorted(fg.attrib.items())) if solid and fg is not None else None)
        elif _tag(part) == "cellXfs":
            for x in part:
                i, fmt = int(x.get("fillId") or 0), x.get("numFmtId") or "0"
                code = re.sub(r'"[^"]*"|\[[^\]]*\]|\\.', "", fmts.get(fmt, ""))
                out.append((fills[i] if i < len(fills) else None,
                            14 <= int(fmt) <= 22 or bool(re.search(r"[dy]", code, re.I))))
    return out


class Sheet:
    def __init__(self, name, hidden):
        self.name, self.hidden = name, hidden
        self.rows = []              # [(row number, is hidden, {column: (value, style, formula)})]
        self.filters, self.hidden_cols, self.truncated = {}, set(), False


def _load_sheet(z, part, sh, strings):
    root, cells = _xml(z, part), 0
    for e in root:
        t = _tag(e)
        if t == "cols":
            for c in e:
                if c.get("hidden") in ("1", "true"):
                    sh.hidden_cols.update(range(int(c.get("min")), min(int(c.get("max")), int(c.get("min")) + 500) + 1))
        elif t == "autoFilter":
            first = _col(e.get("ref"))
            for fc in e:
                if _tag(fc) == "filterColumn":
                    vals = [x.get("val") for x in fc.iter() if x.get("val") is not None]
                    sh.filters[first + int(fc.get("colId") or 0)] = vals or ["(custom)"]
        elif t == "sheetData":
            for r in e:
                row = {}
                for i, c in enumerate(r, 1):
                    v = f = None
                    for x in c:
                        xt = _tag(x)
                        if xt == "v":
                            v = x.text
                        elif xt == "f":
                            f = x.text or "(shared formula)"
                        elif xt == "is":
                            v = _text(x)
                    kind, style = c.get("t") or "n", int(c.get("s") or 0)
                    if v is not None:
                        try:
                            if kind == "s":
                                v = strings[int(v)]
                            elif kind == "b":
                                v = "TRUE" if v == "1" else "FALSE"
                            elif kind == "n":
                                v = float(v)
                        except (ValueError, IndexError):
                            pass
                    if isinstance(v, str):
                        v = v.strip() or None
                    row[_col(c.get("r")) or i] = (v, style, f)
                cells += len(row)
                if cells > MAX_CELLS:
                    sh.truncated = True
                    break
                if any(v is not None for v, _, _ in row.values()):
                    sh.rows.append((int(r.get("r") or len(sh.rows) + 1), r.get("hidden") in ("1", "true"), row))


def _target(base, target):
    return target.lstrip("/") if target.startswith("/") else base + target


class Book:
    def __init__(self, src, only=None):
        with _open(src) as z:
            names = z.namelist()
            self.styles = _styles(z)
            strings = [_text(si) for si in _xml(z, "xl/sharedStrings.xml")] if "xl/sharedStrings.xml" in names else []
            rels = {r.get("Id"): r.get("Target") for r in _xml(z, "xl/_rels/workbook.xml.rels")}
            self.sheets = []
            for s in (x for x in _xml(z, "xl/workbook.xml").iter() if _tag(x) == "sheet"):
                sh = Sheet(s.get("name") or "", s.get("state") in ("hidden", "veryHidden"))
                part = _target("xl/", rels.get(next((v for k, v in s.attrib.items() if k.endswith("}id")), ""), "") or "")
                self.sheets.append(sh)
                wanted = sh.name.lower() == only.lower() if only else len([x for x in self.sheets if x.rows]) < MAX_SHEETS
                if part in names and "worksheets/" in part and wanted:
                    _load_sheet(z, part, sh, strings)
            self.comments = []
            for n in names:
                if re.match(r"xl/(comments|threadedComments/)", n) and n.endswith(".xml"):
                    for c in _xml(z, n).iter():
                        if _tag(c) in ("comment", "threadedComment") and c.get("ref"):
                            t = " ".join((_text(c) or "".join(x.text or "" for x in c.iter() if _tag(x) == "text")).split())
                            if t:
                                self.comments.append((c.get("ref"), t))


# ---------- understanding ----------
def num(v):
    if isinstance(v, float):
        return v
    if isinstance(v, str) and re.fullmatch(r"\(?-?[\d,]*\.?\d+\)?", v):
        try:
            x = float(v.strip("()").replace(",", ""))
            return -x if v.startswith("(") else x
        except ValueError:
            return None
    return None


def _date(v):
    try:
        return (datetime.datetime(1899, 12, 30) + datetime.timedelta(days=v)).date().isoformat()
    except (OverflowError, TypeError, ValueError):
        return None


class Table:
    """One sheet seen as a header row plus data rows."""

    def __init__(self, sh, styles):
        self.sh, self.styles = sh, styles
        words = [sum(isinstance(v, str) and num(v) is None for v, _, _ in r.values()) for _, _, r in sh.rows[:40]]
        at = next((i for i, n in enumerate(words) if n >= 0.7 * max(words)), 0) if words and max(words) else None
        self.head_row, _, head = sh.rows[at] if at is not None else (0, False, {})
        self.data = sh.rows[at + 1:] if at is not None else sh.rows
        self.head = {c: " ".join(str(v).split())[:40] for c, (v, _, _) in head.items() if v is not None}
        self.head_fill = {c: self.fill(head[c]) for c in self.head}
        self.columns = sorted({c for _, _, r in self.data for c, x in r.items() if x[0] is not None} | set(self.head))
        self.dates = {c for c in self.columns if self._is_date(c)}
        self.codes = set()          # text columns; people often turn part of one into numbers ("convert to number")
        for c in self.columns:
            v = [r[c][0] for _, _, r in self.data if c in r and r[c][0] is not None]
            if v and c not in self.dates and sum(isinstance(x, str) for x in v) > len(v) / 2:
                self.codes.add(c)

    def fill(self, cell):
        return self.styles[cell[1]][0] if cell[1] < len(self.styles) else None

    def _is_date(self, c):
        cells = [r[c] for _, _, r in self.data[:200] if c in r and isinstance(r[c][0], float)]
        if not cells:
            return False
        styled = all(x[1] < len(self.styles) and self.styles[x[1]][1] for x in cells)
        return styled or ("date" in self.head.get(c, "").lower() and all(20000 < x[0] < 80000 for x in cells))

    def label(self, c):
        return f'{letter(c)} "{self.head[c]}"' if c in self.head else letter(c)

    def show(self, c, v):
        if v is None:
            return ""
        if isinstance(v, float):
            return (_date(v) if c in self.dates else None) or f"{v:.10g}"
        return " ".join(v.split())[:60]

    def find(self, name):
        """Column number from a header text or a column letter."""
        n = " ".join(str(name).split()).lower()
        hit = [c for c, h in self.head.items() if h.lower() == n]
        hit = hit or ([_col(n.upper())] if re.fullmatch(r"[a-z]{1,3}", n) and _col(n.upper()) in self.columns else [])
        hit = hit or [c for c, h in self.head.items() if n and n in h.lower()]
        if not hit:
            raise ExcelError(f"no column '{name}'. Columns: " + ", ".join(self.label(c) for c in self.columns))
        return hit[0]


def _values(tb, c):
    return {n: r[c][0] for n, _, r in tb.data if c in r and r[c][0] is not None}


def _standouts(tb, vals):
    """{column: [why it looks added or marked by a person]} and the columns that look typed in."""
    why, typed = collections.defaultdict(list), set()
    visible = {n for n, hid, _ in tb.data if not hid}
    fills = collections.Counter(tb.head_fill.values())
    usual = fills.most_common(1)[0][0] if fills else None
    for c, f in tb.head_fill.items():
        if f and f != usual and fills[f] <= max(2, len(tb.head) // 8):
            why[c].append("coloured header")
    formulas = {c: [r[c][2] for _, _, r in tb.data if c in r and r[c][2]] for c in tb.columns}
    with_f = [c for c in tb.columns if formulas[c]]
    for c in with_f:
        if len(with_f) <= max(2, len(tb.columns) // 4):
            why[c].append(f"formula, e.g. ={formulas[c][0][:80]}")
            typed.add(c)
    for c in tb.columns:
        filled = set(vals[c])
        if len(visible) < len(tb.data) and filled and len(filled) < len(tb.data) / 2 and len(filled & visible) >= 0.9 * len(filled):
            why[c].append("filled in only for the filtered rows")
            typed.add(c)
    if tb.head:
        last = max(tb.columns)
        gap = max((c for c in range(min(tb.columns), last) if c not in tb.columns and c not in tb.sh.hidden_cols), default=0)
        if gap and last - gap <= 3:
            for c in tb.columns:
                if c > gap:
                    why[c].append("set apart by an empty column")
                    typed.add(c)
    return dict(why), typed, formulas


def _partner(tb, vals, c, why):
    """The column somebody's figures in `c` should be compared with."""
    mine = {n: num(v) for n, v in vals[c].items() if num(v) is not None}
    if len(mine) < 2 or len(mine) < 0.8 * len(vals[c]) or c in tb.dates:
        return None
    words = lambda x: set(re.findall(r"[a-z]{3,}", tb.head.get(x, "").lower()))
    best = (0, None)
    for o in tb.columns:
        if o == c or o in tb.dates:
            continue
        both = [(a, num(vals[o].get(n))) for n, a in mine.items()]
        if sum(b is not None for _, b in both) < 0.8 * len(both):
            continue
        same = sum(b is not None and abs(a - b) <= 0.005 for a, b in both) / len(both)
        score = same + 0.3 * (o in why) + 0.3 * bool(words(o) & words(c))
        if score > best[0]:
            best = (score, o)
    return best[1] if best[0] >= 0.4 else None


def _keys(tb, vals, skip, rows):
    """Up to 3 text columns that identify these rows best, in sheet order."""
    c = [(len({tb.show(x, vals[x].get(n)) for n in rows} - {""}), x) for x in tb.codes if x not in skip and x in tb.head]
    return sorted(x for _, x in sorted(c, key=lambda t: (-t[0], t[1]))[:3])


def _common(tb, vals, bad, good, skip):
    """What the differing rows share that the matching rows mostly don't."""
    out = []
    if len(bad) < 3 or len(good) < 3:
        return out
    for c in tb.columns:
        v = vals[c]
        if c in skip or any(n not in v for n in bad):
            continue
        if c in tb.dates:
            lo, hi = min(v[n] for n in bad), max(v[n] for n in bad)
            leak = sum(n in v and lo <= v[n] <= hi for n in good)
            say = f"{tb.label(c)} between {tb.show(c, lo)} and {tb.show(c, hi)}"
        else:
            if c not in tb.codes:
                continue
            v = {n: tb.show(c, x) for n, x in v.items()}
            kinds = sorted({v[n] for n in bad})
            if len(kinds) > 5 or len(kinds) == len(bad):
                continue
            leak = sum(v.get(n) in kinds for n in good)
            say = f"{tb.label(c)} = " + " / ".join(kinds)
        if leak <= 0.25 * len(good):
            out.append((leak, f"- all {len(bad)} have {say}; only {leak} of the {len(good)} matching rows do"))
    return [s for _, s in sorted(out, key=lambda t: t[0])[:4]]


def _compare(tb, vals, c, o):
    """Lines comparing somebody's column `c` with the report's column `o`."""
    rows = {n: (num(vals[o].get(n)) or 0.0, num(v)) for n, v in vals[c].items() if num(v) is not None}
    bad = [n for n, (a, b) in rows.items() if abs(a - b) > 0.005]
    good = [n for n in rows if n not in set(bad)]
    out = [f"COMPARISON {tb.label(o)} against {tb.label(c)}: {len(rows)} rows have both, {len(good)} match, {len(bad)} differ."]
    if not bad:
        return out
    low = sum(rows[n][0] < rows[n][1] for n in bad)
    out.append(f"In the differing rows {tb.label(o)} is lower {low} times and higher {len(bad) - low} times.")
    keys = _keys(tb, vals, {c, o}, rows)
    out.append("Differing rows (row: " + ", ".join(tb.head[k] for k in keys) + f" | {tb.head.get(o, letter(o))} | {tb.head.get(c, letter(c))}):")
    for n in sorted(bad, key=lambda n: -abs(rows[n][0] - rows[n][1]))[:LIST_ROWS]:
        out.append(f"- {n}: " + ", ".join(tb.show(k, vals[k].get(n)) for k in keys) + f" | {rows[n][0]:.10g} | {rows[n][1]:.10g}")
    if len(bad) > LIST_ROWS:
        out.append(f"- … and {len(bad) - LIST_ROWS} more (largest differences shown)")
    same = _common(tb, vals, bad, good, {c, o})
    if same:
        out += ["What the differing rows have in common (a lead to check, not a proven cause):"] + same
    return out


def _marked(tb, vals, why):
    """Data cells a person coloured: a fill that is rare in its column."""
    out = []
    for c in tb.columns:
        f = {n: tb.fill(r[c]) for n, _, r in tb.data if c in r}
        count = collections.Counter(f.values())
        usual = count.most_common(1)[0][0] if count else None
        out += [(n, c) for n, x in f.items() if x and x != usual and count[x] <= max(3, len(f) * 0.1)]
    rows = collections.defaultdict(list)
    for n, c in out:
        rows[n].append(c)
    keys = _keys(tb, vals, set(why), rows)
    lines = []
    for n, cs in sorted(rows.items())[:LIST_ROWS]:
        what = "whole row" if len(cs) > 0.6 * len(tb.columns) else "; ".join(f"{tb.label(c)}={tb.show(c, vals[c].get(n))}" for c in cs[:4])
        lines.append(f"- {n}: " + ", ".join(tb.show(k, vals[k].get(n)) for k in keys) + f" → {what}")
    if len(rows) > LIST_ROWS:
        lines.append(f"- … and {len(rows) - LIST_ROWS} more rows")
    return lines


def _describe(tb):
    sh = tb.sh
    if not tb.data:
        return ["(no data rows)"]
    vals = {c: _values(tb, c) for c in tb.columns}
    why, typed, formulas = _standouts(tb, vals)
    shown = [n for n, hid, _ in tb.data if not hid]
    out = [f"{len(tb.data)} data rows, headers in row {tb.head_row}."]
    if sh.truncated:
        out.append("The sheet is very large: only its first part was read.")
    if sh.filters:
        out.append("Filtered by the sender: " + "; ".join(
            f"{tb.label(c)} = {', '.join(v[:6])}" for c, v in sh.filters.items()))
    if len(shown) < len(tb.data):
        out.append(f"{len(shown)} rows are visible, the rest are hidden or filtered out.")
    if why:
        out.append("Columns that look added or marked by the sender:")
        for c, reasons in why.items():
            neg = sum((num(v) or 0) < 0 for v in vals[c].values()) if c not in tb.dates else 0
            out.append(f"- {tb.label(c)}: {', '.join(reasons)}; filled in {len(vals[c])} rows"
                       + (f", {neg} of them below zero" if neg else ""))
    pairs = set()
    plain = [c for c in typed if not formulas[c]]
    for c in sorted(plain or [x for x in why if not formulas[x]]):
        o = _partner(tb, vals, c, why)
        if o and frozenset((c, o)) not in pairs and len(pairs) < 2:
            pairs.add(frozenset((c, o)))
            out += _compare(tb, vals, c, o)
    marked = _marked(tb, vals, why)
    if marked:
        out += ["Coloured cells:"] + marked
    if not why and not marked:
        out.append("Nothing stands out: no added column, coloured cell or filter shows what is wrong.")
    out.append("Columns: " + ", ".join(tb.label(c) for c in tb.columns[:80]))
    return out


def digest(src, filename=""):
    """A short plain-text description of the workbook for an agent."""
    b = Book(src)
    m = re.match(r"\s*(\d{3,5})[\s_-]", filename) or next(
        (x for x in (re.match(r"\s*(\d{3,5})[\s_-]", s.name) for s in b.sheets) if x), None)
    out = [f"Looks like an export of report {m[1]}."] if m else []
    for sh in b.sheets:
        if sh.rows:
            out += [f'Sheet "{sh.name}"' + (" (hidden)" if sh.hidden else "") + ":"] + _describe(Table(sh, b.styles))
    rest = [s.name for s in b.sheets if not s.rows]
    if rest:
        out.append("Empty or not described: " + ", ".join(f'"{n}"' for n in rest[:20]))
    if b.comments:
        out += ["Comments:"] + [f"- {ref}: {t[:300]}" for ref, t in b.comments[:20]]
    text = "\n".join(out)
    return text if len(text) <= DIGEST_CHARS else text[:DIGEST_CHARS] + "\n… (shortened)"


def rows(src, sheet="", where=None, columns=None, visible_only=False, limit=30):
    """Rows of one sheet. where = {column: text}: all must match (equal, or contained when nothing is equal)."""
    b = Book(src, sheet or None)
    sh = next((s for s in b.sheets if s.rows), None)
    if not sh:
        raise ExcelError("no such sheet with data. Sheets: " + ", ".join(s.name for s in b.sheets))
    tb = Table(sh, b.styles)
    hits = [(n, r) for n, hid, r in tb.data if not (visible_only and hid)]
    for name, want in (where or {}).items():
        c, want = tb.find(name), " ".join(str(want).split()).lower()
        text = lambda r: tb.show(c, r[c][0]).lower() if c in r else ""
        hits = [h for h in hits if text(h[1]) == want] or [h for h in hits if want and want in text(h[1])]
    cols = [tb.find(x) for x in columns] if columns else tb.columns
    limit = max(1, min(int(limit or 30), 100))
    return {"sheet": sh.name, "matching_rows": len(hits), "columns": ["row"] + [tb.label(c) for c in cols],
            "rows": [[n] + [tb.show(c, r[c][0]) if c in r else "" for c in cols] for n, r in hits[:limit]]}
