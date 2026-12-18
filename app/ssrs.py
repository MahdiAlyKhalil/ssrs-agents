"""SSRS native-mode SOAP client (ReportService2010) using this Windows account via a fixed PowerShell helper.
Only the operations the publishing workflow needs. All writes go through publish.py, never through agents."""
import base64
import re
import os
import subprocess
import uuid
import xml.etree.ElementTree as ET
from pathlib import Path
from urllib.parse import quote
from xml.sax.saxutils import escape

from .config import DATA, REPORT_SERVERS

NS = "http://schemas.microsoft.com/sqlserver/reporting/2010/03/01/ReportServer"
HELPER = Path(__file__).with_name("rs_call.ps1")
TMP = DATA / "tmp"
TMP.mkdir(exist_ok=True)


class RSError(Exception):
    pass


def _srv(server):
    s = REPORT_SERVERS.get(server)
    if not s:
        raise RSError(f"Unknown report server '{server}'")
    return s


def portal_link(server, path, folder=False):
    page = "Folder.aspx" if folder else "Report.aspx"
    return f"{_srv(server)['base']}/Reports/Pages/{page}?ItemPath={quote(path, safe='')}"


def page_link(server, path):
    """Direct address of an HTML report page (the portal would wrap it in an old frame)."""
    return f"{_srv(server)['base']}/ReportServer?{quote(path, safe='')}"


def _call(server, op, inner):
    env = (f'<?xml version="1.0" encoding="utf-8"?><soap:Envelope xmlns:soap="http://schemas.xmlsoap.org/soap/envelope/" '
           f'xmlns:xsi="http://www.w3.org/2001/XMLSchema-instance"><soap:Body><{op} xmlns="{NS}">{inner}</{op}>'
           f'</soap:Body></soap:Envelope>')
    tid = uuid.uuid4().hex
    fin, fout = TMP / f"{tid}.in.xml", TMP / f"{tid}.out.xml"
    fin.write_bytes(env.encode("utf-8"))
    try:
        p = subprocess.run(["powershell", "-NoProfile", "-NonInteractive", "-ExecutionPolicy", "Bypass", "-File", str(HELPER),
                            "-Url", f"{_srv(server)['base']}/ReportServer/ReportService2010.asmx",
                            "-Action", f"{NS}/{op}", "-In", str(fin), "-Out", str(fout)],
                           capture_output=True, text=True, timeout=180, creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0))
        code = (p.stdout or "").strip().splitlines()[-1:] or ["0"]
        body = fout.read_bytes() if fout.exists() else b""
    finally:
        for f in (fin, fout):
            try:
                os.remove(f)
            except OSError:
                pass
    try:
        root = ET.fromstring(body)
    except ET.ParseError:
        raise RSError(f"{op}: HTTP {code[0]} {_fault_text(body)}")
    fault = root.find(".//faultstring")
    if fault is not None:
        msg = " ".join((fault.text or "").split())
        raise RSError(f"{op}: {msg[:2000] if msg else 'SOAP fault'}")
    return root.find(".//{%s}%sResponse" % (NS, op))


def _fault_text(body):
    """The whole readable error of a reply that isn't clean XML (the reason the server gives comes after 'Details:')."""
    text = body.decode("utf-8", "replace")
    text = re.sub(r"<[^>]+>", " ", text)
    return " ".join(text.split())[:2000]


def _t(el, name):
    x = el.find("{%s}%s" % (NS, name))
    return x.text if x is not None else None


def _warnings(resp):
    return [(_t(w, "Code") or "") + ": " + (_t(w, "Message") or "") for w in resp.iter("{%s}Warning" % NS)]


# ---------- read ----------
def item_type(server, path):
    """'Report', 'Folder', 'DataSource', ... or 'Unknown' when the item does not exist (or is invisible to us)."""
    return _t(_call(server, "GetItemType", f"<ItemPath>{escape(path)}</ItemPath>"), "Type") or "Unknown"


def list_children(server, path, recursive=False):
    r = _call(server, "ListChildren", f"<ItemPath>{escape(path)}</ItemPath><Recursive>{str(recursive).lower()}</Recursive>")
    return [{"path": _t(c, "Path"), "name": _t(c, "Name"), "type": _t(c, "TypeName")}
            for c in r.iter("{%s}CatalogItem" % NS)]


def permissions(server, path):
    return [o.text for o in _call(server, "GetPermissions", f"<ItemPath>{escape(path)}</ItemPath>").iter("{%s}Operation" % NS)]


def item_datasources(server, path):
    out = []
    for d in _call(server, "GetItemDataSources", f"<ItemPath>{escape(path)}</ItemPath>").iter("{%s}DataSource" % NS):
        item = next((c for c in d if c.tag.split("}")[-1] in
                     ("DataSourceReference", "DataSourceDefinition", "InvalidDataSourceReference")), None)
        kind = item.tag.split("}")[-1] if item is not None else ""
        out.append({"name": _t(d, "Name"), "kind": kind, "reference": _t(item, "Reference") if item is not None else None})
    return out


def get_definition(server, path):
    r = _call(server, "GetItemDefinition", f"<ItemPath>{escape(path)}</ItemPath>")
    return base64.b64decode(_t(r, "Definition") or "")


GET_HELPER = Path(__file__).with_name("rs_get.ps1")


def param_query(params):
    """URL-access query string for report parameters; a list value is a multi-value parameter (key repeated)."""
    return "&".join(f"{quote(str(k))}={quote(str(v))}"
                    for k, vs in (params or {}).items()
                    for v in (vs if isinstance(vs, (list, tuple)) else [vs]))


def render(server, path, params=None, fmt="CSV", timeout=600, device=None, save_to=None):
    """Run a report once via URL access (read-only). Returns (ok, detail): row count text, or the server's error text.
    device: rc: options (e.g. {"OutputFormat": "PNG", "StartPage": 1, "EndPage": 1}); save_to: write the output there."""
    qs = param_query(params)
    dev = "&".join(f"rc:{k}={quote(str(v))}" for k, v in (device or {}).items())
    url = (f"{_srv(server)['base']}/ReportServer?{quote(path, safe='/')}&rs:Command=Render&rs:Format={fmt}"
           + (f"&{dev}" if dev else "") + (f"&{qs}" if qs else ""))
    fout = TMP / f"{uuid.uuid4().hex}.render"
    try:
        p = subprocess.run(["powershell", "-NoProfile", "-NonInteractive", "-ExecutionPolicy", "Bypass", "-File",
                            str(GET_HELPER), "-Url", url, "-Out", str(fout)],
                           capture_output=True, text=True, timeout=timeout + 30,
                           creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0))
        code = ((p.stdout or "").strip().splitlines()[-1:] or ["0"])[0]
        body = fout.read_bytes() if fout.exists() else b""
    except subprocess.TimeoutExpired:
        return False, f"no answer within {timeout}s"
    finally:
        try:
            os.remove(fout)
        except OSError:
            pass
    if code == "200" and save_to and not body[:500].lower().lstrip().startswith((b"<html", b"<!doctype")):
        Path(save_to).write_bytes(body)
        return True, f"saved {len(body)} bytes to {save_to}"
    text = body.decode("utf-8-sig", "replace")
    if code == "200" and "<html" not in text[:500].lower():
        lines = [l for l in text.splitlines() if l.strip()]
        return True, f"{max(len(lines) - 1, 0)} rows"
    import html, re
    i = text.rfind("Reporting Services Error")
    part = text[i + len("Reporting Services Error"):] if i >= 0 else text
    part = re.sub(r"(?is)<(style|script|head)\b.*?</\1>", " ", part)
    part = re.sub(r"(?is)<a\b.*?</a>", " ", part)           # "Get Online Help" links
    plain = re.sub(r"\s+", " ", html.unescape(re.sub(r"<[^>]+>", " ", part)))
    plain = plain.split("SQL Server Reporting Services")[0].replace("Get Online Help", "").strip()
    plain = re.sub(r"\s+", " ", plain)
    return False, f"HTTP {code}: {(plain or text.strip())[:1500]}"


# ---------- write (called only from publish.py, after the checks there) ----------
def create_report(server, folder, name, definition: bytes):
    """Never overwrites (Overwrite=false)."""
    inner = (f"<ItemType>Report</ItemType><Name>{escape(name)}</Name><Parent>{escape(folder)}</Parent>"
             f"<Overwrite>false</Overwrite><Definition>{base64.b64encode(definition).decode()}</Definition>")
    return _warnings(_call(server, "CreateCatalogItem", inner))


def set_shared_datasources(server, path, mapping):
    """mapping: {report data source name: shared data source path}"""
    # on the wire the 'Item' choice is the element itself (DataSourceReference / DataSourceDefinition), not <Item>
    ds = "".join(f'<DataSource><Name>{escape(n)}</Name><DataSourceReference>'
                 f'<Reference>{escape(ref)}</Reference></DataSourceReference></DataSource>' for n, ref in mapping.items())
    _call(server, "SetItemDataSources", f"<ItemPath>{escape(path)}</ItemPath><DataSources>{ds}</DataSources>")


def set_definition(server, path, definition: bytes):
    inner = f"<ItemPath>{escape(path)}</ItemPath><Definition>{base64.b64encode(definition).decode()}</Definition>"
    return _warnings(_call(server, "SetItemDefinition", inner))


_HTML = "<Properties><Property><Name>MimeType</Name><Value>text/html</Value></Property></Properties>"


def put_page(server, path, page: bytes, create):
    """An HTML report page (a catalog resource). create=True never overwrites; create=False replaces the content."""
    body = f"<Definition>{base64.b64encode(page).decode()}</Definition>{_HTML}"      # the type must be sent every time
    if create:
        folder, name = path.rsplit("/", 1)
        _call(server, "CreateCatalogItem", f"<ItemType>Resource</ItemType><Name>{escape(name)}</Name>"
                                           f"<Parent>{escape(folder)}</Parent><Overwrite>false</Overwrite>{body}")
    else:
        _call(server, "SetItemDefinition", f"<ItemPath>{escape(path)}</ItemPath>{body}")


def move(server, path, target):
    _call(server, "MoveItem", f"<ItemPath>{escape(path)}</ItemPath><Target>{escape(target)}</Target>")


def delete(server, path):
    _call(server, "DeleteItem", f"<ItemPath>{escape(path)}</ItemPath>")
