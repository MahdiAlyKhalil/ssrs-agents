"""A small, safe Markdown renderer for agent text in the UI (no dependencies, no build step).

Safety: all text is HTML-escaped FIRST; the only tags produced are the ones below. Links are kept only for http(s)
and site-relative URLs, so `javascript:` and similar never become clickable.

Supported: paragraphs (single newlines kept), # headings, **bold**, *italic*, ~~strike~~, `code`, ``` fenced code,
- / * / 1. lists (nested by indentation), | tables |, > quotes, --- rules, [links](https://...), bare URLs.
"""
import re

from markupsafe import Markup, escape

_FENCE = re.compile(r"^\s*(```|~~~)\s*([\w+.-]*)\s*$")
_HEAD = re.compile(r"^\s{0,3}(#{1,6})\s+(.*?)\s*#*\s*$")
_UL = re.compile(r"^(\s*)[-*+•]\s+(.*)$")
_OL = re.compile(r"^(\s*)(\d{1,4})[.)]\s+(.*)$")
_HR = re.compile(r"^\s{0,3}([-*_])(\s*\1){2,}\s*$")
_TROW = re.compile(r"^\s*\|.*\|\s*$")
_TSEP = re.compile(r"^\s*\|?\s*:?-{2,}:?\s*(\|\s*:?-{2,}:?\s*)*\|?\s*$")
_QUOTE = re.compile(r"^\s*>\s?(.*)$")
_NUM = re.compile(r"^[-+(]?[\d.,]+%?\)?[kKmMbB]?$|^[-+]?\d[\d,]*(\.\d+)?\s?(%|k|K|M|B|days?)$")
_PH = re.compile("\x00(\\d+)\x00")


def inline(text):
    """One line of text -> safe HTML with inline formatting."""
    s = str(escape(text))
    keep = []

    def stash(html):
        keep.append(html)
        return f"\x00{len(keep) - 1}\x00"

    s = re.sub(r"`([^`\n]+)`", lambda m: stash(f"<code>{m.group(1)}</code>"), s)

    def link(m):
        url = m.group(2)
        if not re.match(r"^(https?://|/(?!/))", url):
            return m.group(0)
        return stash(f'<a href="{url}" target="_blank" rel="noopener">{m.group(1)}</a>')

    s = re.sub(r"\[([^\]\n]+)\]\(([^)\s]+)\)", link, s)
    s = re.sub(r"(?<![\w/\"=])https?://[^\s<\x00]+[^\s<\x00.,;:!?)\]'\"&]",
               lambda m: stash(f'<a href="{m.group(0)}" target="_blank" rel="noopener">{m.group(0)}</a>'), s)
    s = re.sub(r"\*\*(?=\S)(.+?)(?<=\S)\*\*", r"<strong>\1</strong>", s)
    s = re.sub(r"(?<!\w)__(?=\S)(.+?)(?<=\S)__(?!\w)", r"<strong>\1</strong>", s)
    s = re.sub(r"(?<![\w*])\*(?=[^\s*])(.+?)(?<=[^\s*])\*(?![\w*])", r"<em>\1</em>", s)
    s = re.sub(r"(?<![\w_])_(?=[^\s_])(.+?)(?<=[^\s_])_(?![\w_])", r"<em>\1</em>", s)
    s = re.sub(r"~~(?=\S)(.+?)(?<=\S)~~", r"<del>\1</del>", s)
    for _ in range(3):                      # placeholders can nest (code inside a link text)
        if "\x00" not in s:
            break
        s = _PH.sub(lambda m: keep[int(m.group(1))], s)
    return s


def _cells(line):
    line = line.strip()
    if line.startswith("|"):
        line = line[1:]
    if line.endswith("|") and not line.endswith("\\|"):
        line = line[:-1]
    return [c.strip().replace("\\|", "|") for c in re.split(r"(?<!\\)\|", line)]


def _table(header, rows, aligns):
    def cell(tag, c, k):
        a = aligns[k] if k < len(aligns) else ""
        if not a and tag == "td" and _NUM.match(c or ""):
            a = "right"
        style = f' style="text-align:{a}"' if a else ""
        return f"<{tag}{style}>{inline(c)}</{tag}>"

    width = len(header)
    head = "".join(cell("th", c, k) for k, c in enumerate(header))
    body = "".join("<tr>" + "".join(cell("td", (r + [""] * width)[k], k) for k in range(width)) + "</tr>"
                   for r in rows)
    return f'<div class="tbl"><table><thead><tr>{head}</tr></thead><tbody>{body}</tbody></table></div>'


def _aligns(sep):
    out = []
    for c in _cells(sep):
        c = c.strip()
        out.append("center" if c.startswith(":") and c.endswith(":") else "right" if c.endswith(":") else "")
    return out


def _indent(ws):
    return len(ws.expandtabs(4))


def _list(lines, i):
    items = []                      # [indent, ordered, text, start]
    while i < len(lines):
        line = lines[i]
        if _HR.match(line):
            break
        mu, mo = _UL.match(line), _OL.match(line)
        if mo:
            items.append([_indent(mo.group(1)), True, mo.group(3), int(mo.group(2))])
        elif mu:
            items.append([_indent(mu.group(1)), False, mu.group(2), None])
        elif line.strip() and items and line[:1] in (" ", "\t"):
            items[-1][2] += "\n" + line.strip()          # continuation of the item above
        elif not line.strip() and i + 1 < len(lines) and (_UL.match(lines[i + 1]) or _OL.match(lines[i + 1])):
            pass                                          # blank line between items
        else:
            break
        i += 1
    html, stack = [], []            # stack of (indent, tag)
    for ind, ordered, text, start in items:
        tag = "ol" if ordered else "ul"
        while stack and ind < stack[-1][0]:
            html.append(f"</li></{stack.pop()[1]}>")
        attr = f' start="{start}"' if ordered and start not in (None, 1) else ""
        if not stack or ind > stack[-1][0]:
            html.append(f"<{tag}{attr}><li>")
            stack.append((ind, tag))
        elif stack[-1][1] != tag:
            html.append(f"</li></{stack.pop()[1]}><{tag}{attr}><li>")
            stack.append((ind, tag))
        else:
            html.append("</li><li>")
        html.append("<br>".join(inline(t) for t in text.split("\n")))
    while stack:
        html.append(f"</li></{stack.pop()[1]}>")
    return "".join(html), i


def _blocks(lines):
    out, para, i = [], [], 0

    def flush():
        if para:
            out.append("<p>" + "<br>".join(inline(p) for p in para) + "</p>")
            para.clear()

    while i < len(lines):
        line = lines[i]
        f = _FENCE.match(line)
        if f:
            flush()
            buf, i = [], i + 1
            while i < len(lines) and not lines[i].strip().startswith(f.group(1)):
                buf.append(lines[i])
                i += 1
            i += 1
            out.append(f'<pre class="code">{escape(chr(10).join(buf))}</pre>')
            continue
        if not line.strip():
            flush()
            i += 1
            continue
        h = _HEAD.match(line)
        if h:
            flush()
            out.append(f'<div class="h h{min(len(h.group(1)), 4)}">{inline(h.group(2))}</div>')
            i += 1
            continue
        if _HR.match(line):
            flush()
            out.append("<hr>")
            i += 1
            continue
        if _TROW.match(line) and i + 1 < len(lines) and _TSEP.match(lines[i + 1]):
            flush()
            header, aligns, i = _cells(line), _aligns(lines[i + 1]), i + 2
            rows = []
            while i < len(lines) and _TROW.match(lines[i]):
                rows.append(_cells(lines[i]))
                i += 1
            out.append(_table(header, rows, aligns))
            continue
        if _QUOTE.match(line):
            flush()
            inner = []
            while i < len(lines) and _QUOTE.match(lines[i]):
                inner.append(_QUOTE.match(lines[i]).group(1))
                i += 1
            out.append("<blockquote>" + _blocks(inner) + "</blockquote>")
            continue
        if _UL.match(line) or _OL.match(line):
            flush()
            html, i = _list(lines, i)
            out.append(html)
            continue
        para.append(line)
        i += 1
    flush()
    return "".join(out)


def render(text):
    """Markdown text -> safe HTML (a Markup string Jinja won't escape again)."""
    lines = str(text or "").replace("\r\n", "\n").replace("\x00", "").split("\n")
    return Markup(_blocks(lines))
