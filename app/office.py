"""The team office on the dashboard: draws the room, and says what everyone is really doing right now."""
import re
from markupsafe import Markup, escape
from . import chats, db, runner
from .people import bust, look, rect

SEATS = ("scout", "manager", "analyst", "sql_dev", "designer", "tester")   # anyone else sits behind them
DOING = {"scout": "Searching the reports", "manager": "Planning the work", "analyst": "Studying the data",
         "sql_dev": "Working on a query", "designer": "Building a report", "tester": "Checking a report"}
STAY = 60                 # seconds a finished desk keeps its lamp on
RECENT = 40               # seconds of handovers sent to the page (it asks every few seconds)
FAILED = re.compile(r"verdict\W{0,8}fail", re.I)


def seated(agents):
    return sorted(agents, key=lambda a: (SEATS.index(a["key"]) if a["key"] in SEATS else len(SEATS), a["id"]))


# ---------- what is happening ----------
def snapshot(user):
    """State per desk, recent handovers, and what waits for a human. Never shows whose work it is or what it is about,
    except the technical activity line, which only admins get."""
    now, admin = db.now(), chats.is_admin(user)
    agents = db.q("select id, key, can_delegate from agents where enabled=1")
    boss = next((a["id"] for a in agents if a["can_delegate"]), None)
    tasks = db.q("""select id, from_agent, to_agent, status, substr(result,1,200) result, created, finished from tasks
                    where status in ('queued','running') or created>=? or finished>=? order by id""", (now - STAY, now - STAY))
    waiting = db.q("select id, created from approvals where status='pending'")
    questions = db.one("select count(*) n from decisions where kind='question' and status='open'")["n"]
    team_busy = any(t["status"] in ("queued", "running") for t in tasks)
    desks = {}
    for a in agents:
        st = runner.state(a["id"])
        ended = [t for t in tasks if t["to_agent"] == a["id"] and t["finished"] and now - t["finished"] < STAY]
        last = max(ended, key=lambda t: t["finished"], default=None)
        if st["status"] == "working":
            s, text = "working", (admin and st["activity"]) or DOING.get(a["key"], "Working")
        elif st["status"] == "queued":
            s, text = "queued", "Waiting for a turn"
        elif last and last["result"] == runner.STOPPED:
            s, text = "idle", "Stopped"
        elif last and last["status"] == "error":
            s, text = "error", "Something went wrong"
        elif last and a["key"] == "tester" and FAILED.search(last["result"] or ""):
            s, text = "error", "Found a problem"
        elif last:
            s, text = "done", "Finished"
        else:
            s, text = "idle", "Waiting for the team" if a["id"] == boss and team_busy else "Idle"
        desks[a["id"]] = {"state": s, "text": text[:43] + "…" if len(text) > 44 else text}
    moves = [{"id": f"t{t['id']}", "from": t["from_agent"], "to": t["to_agent"], "ts": t["created"]}
             for t in tasks if t["from_agent"] and now - t["created"] < RECENT]
    moves += [{"id": f"r{t['id']}", "from": t["to_agent"], "to": t["from_agent"], "ts": t["finished"]}
              for t in tasks if t["from_agent"] and t["finished"] and now - t["finished"] < RECENT and t["result"] != runner.STOPPED]
    if boss:
        moves += [{"id": f"m{m['id']}", "from": 0, "to": boss, "ts": m["ts"]} for m in
                  db.q("select id, ts from messages where agent_id=? and role='user' and user is not null and ts>? order by id desc limit 5",
                       (boss, now - RECENT))]
        moves += [{"id": f"a{w['id']}", "from": boss, "to": 0, "ts": w["created"]} for w in waiting if now - w["created"] < RECENT]
    n = len(waiting) + questions
    return {"desks": desks, "moves": sorted(moves, key=lambda m: m["ts"]), "waiting": n,
            "card": f"{n} thing{'s' if n != 1 else ''} waiting for you" if n else ""}


# ---------- the drawing ----------
def _screen(key):
    """(kind, svg) of the work on this person's monitor, 150 x 94. office.js moves the parts."""
    if key == "scout":
        folders = "".join(f'<path class="fo" d="M{12 + i % 4 * 33} {19 + i // 4 * 36}a3 3 0 0 1 3-3h7l3 4h9a3 3 0 0 1 3 3v13a3 3 0 0 1-3 3h-19a3 3 0 0 1-3-3z" '
                          'fill="#4b6796"/>' for i in range(8))
        return "scout", folders + ('<g class="lens"><circle r="12" fill="#8fb8ff" fill-opacity=".22" stroke="#e6e9ef" stroke-width="3"/>'
                                   '<path d="M9 9l9 9" stroke="#e6e9ef" stroke-width="4.5" stroke-linecap="round"/></g>')
    if key == "designer":
        bars = "".join(rect(16 + i * 25, 83 - h, 16, h, "#d0567f", 2, f'class="bar" data-h="{h}"') for i, h in enumerate((26, 44, 34, 54, 42)))
        return "designer", (rect(10, 9, 62, 7, "#e6e9ef", 3) + rect(10, 21, 38, 5, "#5f6f8f")
                            + '<path d="M10 84h130" stroke="#5f6f8f" stroke-width="2"/>' + bars + '<path class="ptr" d="M0 0v14l4-4h6z" fill="#fff"/>')
    if key == "tester":
        return "tester", "".join(rect(12, 10 + i * 16, 11, 11, "#26334d", 3) + rect(32, 13 + i * 16, w, 5, "#5f6f8f")
                                 + f'<path class="ck" d="M14.5 {15.5 + i * 16}l3 3 5-7" stroke="#3ecf8e" stroke-width="3" fill="none" '
                                 'stroke-linecap="round" stroke-linejoin="round"/>' for i, w in enumerate((70, 88, 58, 80, 66)))
    if key == "analyst":
        return "analyst", ('<path d="M14 10v70h124" stroke="#5f6f8f" stroke-width="2" fill="none"/><path d="M16 60h120M16 40h120M16 20h120" stroke="#22304a"/>'
                           '<polyline class="gl" fill="none" stroke="#f5b84b" stroke-width="3.5" stroke-linejoin="round" stroke-linecap="round"/>'
                           '<circle class="gd" r="5" fill="#fff"/>')
    if key == "manager":
        return "manager", ("".join(rect(9 + i * 46, 9, 40, 76, "#1b2a47", 4) + rect(14 + i * 46, 14, 20, 4, "#5f6f8f") for i in range(3))
                           + rect(13, 24, 32, 13, "#f5b84b", 3) + rect(13, 42, 32, 13, "#5b9dff", 3) + rect(105, 24, 32, 13, "#3ecf8e", 3)
                           + rect(0, 0, 32, 13, "#d0567f", 3, 'class="kc"'))
    lines = (("#c792ea", 10, 44), ("#8fb8ff", 20, 88), ("#8fb8ff", 20, 66), ("#c792ea", 10, 74), ("#f5b84b", 20, 102), ("#3ecf8e", 10, 56))
    return "typing", ("".join(rect(x, 11 + i * 13, w, 6, c, 3, f'class="ln" data-w="{w}" data-x="{x}"') for i, (c, x, w) in enumerate(lines))
                      + rect(0, 0, 3, 10, "#e6e9ef", 0, 'class="cur"'))


def _desk(a, x, y, href):
    f, (kind, screen) = look(a["key"]), _screen(a["key"])
    name, title = escape(a["name"]), escape(a["title"])
    tag, link = ("a", f'href="{href}"') if href else ("g", "")
    sleeve = f'stroke="{f["top"]}" stroke-width="15" stroke-linecap="round" fill="none"'
    return f'''<{tag} class="st face idle" {link} data-id="{a['id']}" data-kind="{kind}" data-x="{x}" data-y="{y}" data-name="{name}, {title}" transform="translate({x} {y})">
<title>{name} · {title} · {escape(a['model'])}, {escape(a['effort'])} effort</title>
<ellipse class="glow" cx="180" cy="150" rx="215" ry="135" fill="url(#lamp)"/><ellipse cx="180" cy="256" rx="172" ry="11" fill="#0a0e16" opacity=".55"/>
{rect(64, 112, 82, 78, "#26314a", 14)}<g transform="translate(105 99)">{bust(a["key"])}</g>
{rect(252, 170, 18, 18, "#4a5870")}{rect(234, 184, 54, 6, "#5a6a86", 3)}{rect(178, 70, 166, 108, "#3a4760", 9)}<rect class="scr" x="186" y="77" width="150" height="94" rx="4"/>
<circle class="standby" cx="261" cy="124" r="4"/>
<g transform="translate(186 77)" clip-path="url(#sc)"><g class="work">{screen}</g><path class="tick" d="M52 48l16 17 32-36" fill="none" stroke="#3ecf8e" stroke-width="10" stroke-linecap="round" stroke-linejoin="round"/><path class="bang" d="M75 22v32M75 71v1" stroke="#ff6b6b" stroke-width="11" stroke-linecap="round"/><g class="wait" fill="#f5b84b"><circle cx="55" cy="47" r="6"/><circle cx="75" cy="47" r="6"/><circle cx="95" cy="47" r="6"/></g></g>
{rect(16, 190, 334, 12, "#8a6748", 4)}{rect(28, 202, 310, 52, "#5c4433", 3, 'class="plate"')}
<path d="M34 189V152l16-14" stroke="#7d8aa3" stroke-width="4" fill="none" stroke-linecap="round" stroke-linejoin="round"/><path d="M42 128l18 10-6 14-22-10z" fill="#9aa8c2"/><circle class="bulb" cx="45" cy="150" r="4.5"/>{rect(24, 186, 22, 5, "#7d8aa3")}{rect(88, 184, 68, 6, "#aeb9cd")}
<path d="M69 160L82 179" {sleeve}/><path class="arm-r" d="M141 160L142 179" {sleeve}/><path class="arm-up" d="M141 162L158 140" {sleeve}/>
<circle class="hl" cx="99" cy="182" r="7.5" fill="{f["skin"]}"/><circle class="hr arm-r" cx="138" cy="182" r="7.5" fill="{f["skin"]}"/>
<g class="arm-up"><rect x="150" y="116" width="18" height="17" rx="6" fill="{f["skin"]}"/><path d="M155 118v-10" stroke="{f["skin"]}" stroke-width="7" stroke-linecap="round"/></g>
<text x="44" y="224" font-size="15" font-weight="600" fill="#f3ece4">{name}<tspan dx="8" font-size="12.5" font-weight="400" fill="#cdbba9">{title}</tspan></text>
{rect(40, 230, 286, 18, "#1a1f2b", 4)}<text class="act" x="48" y="243.5" font-size="12.5">Idle</text>
<g class="bub"><rect y="8" height="30" rx="10" fill="#f4f6fb"/><path d="M98 36l8 13 8-13z" fill="#f4f6fb"/><text y="28" font-size="14" font-weight="600" fill="#1b2230"></text></g></{tag}>'''


def _window(x):
    lights = "".join(f'<rect x="{x + a}" y="{b}" width="3" height="3"/>' for a, b in ((26, 62), (56, 56), (62, 64), (84, 68), (41, 80), (100, 80)))
    return (rect(x, 14, 120, 84, "#2b3750", 5) + rect(x + 6, 20, 108, 72, "#142544")
            + f'<path d="M{x + 6} 92V70h14V56h16v18h12V48h18v26h14V62h16v12h12v18z" fill="#0d1729"/><g fill="#f5d58a">{lights}</g>'
            f'<path d="M{x + 60} 20v72" stroke="#2b3750" stroke-width="4"/>')


def _shelf(x):
    books = ("#5b9dff", "#3f6fb5", "#d0567f", "#c9762f", "#4c9a55", "#7a5bd0", "#2f8f83")
    return rect(x, 84, 130, 7, "#6b4f3a") + "".join(rect(x + 8 + i * 16, 40 + i % 3 * 5, 13, 44 - i % 3 * 5, c, 2, 'opacity=".75"') for i, c in enumerate(books))


def room(agents, admin):
    """The whole office as one SVG: three desks to a row, and the human's own desk in front."""
    people = seated(agents)
    rows = max(1, -(-len(people) // 3))
    yours = 64 + rows * 272 + 42                       # top of the human's desk
    desks = "".join(_desk(a, 30 + i % 3 * 390, 64 + i // 3 * 272, "/chat" if a["can_delegate"] else f"/agents/{a['id']}" if admin else "")
                    for i, a in enumerate(people))
    return Markup(f'''<svg id="room" viewBox="0 0 1200 {yours + 56}" data-yours="{yours}" role="group" aria-label="The team's office">
<defs><radialGradient id="lamp"><stop offset="0" stop-color="#ffd48a" stop-opacity=".30"/><stop offset="1" stop-color="#ffd48a" stop-opacity="0"/></radialGradient><clipPath id="sc"><rect width="150" height="94" rx="4"/></clipPath></defs>
{rect(0, 0, 1200, 236, "#1a2336", 0)}{rect(0, 236, 1200, yours - 180, "#141b29", 0)}{rect(0, 232, 1200, 6, "#2a3550", 0)}
<path d="M0 330h1200M0 470h1200M0 620h1200M600 238V{yours}M330 238L150 {yours + 56}M870 238l180 {yours - 182}" stroke="#1b2435" stroke-width="2"/>
{_window(268)}{_window(812)}{_shelf(30)}{_shelf(1040)}
<circle cx="730" cy="52" r="27" fill="#e9edf5" stroke="#4a5870" stroke-width="5"/><path id="hh" d="M730 52V38" stroke="#1b2230" stroke-width="4" stroke-linecap="round"/><path id="mm" d="M730 52V32" stroke="#1b2230" stroke-width="2.5" stroke-linecap="round"/>
{desks}
{rect(400, yours, 400, 12, "#a07a57", 4)}{rect(414, yours + 12, 372, 44, "#6b4f3a", 0)}<text x="600" y="{yours + 40}" text-anchor="middle" font-size="15" font-weight="600" fill="#f3ece4">Your desk</text>
{rect(440, yours - 8, 92, 8, "#7d8aa3")}{rect(440, yours - 20, 4, 14, "#7d8aa3", 1)}{rect(528, yours - 20, 4, 14, "#7d8aa3", 1)}
<a id="deskcard" href="/approvals"><rect x="556" y="{yours - 44}" width="226" height="42" rx="8" fill="#f5b84b"/><text x="669" y="{yours - 18}" text-anchor="middle" font-size="14" font-weight="600" fill="#2b210b"></text></a>
<g id="paper"><rect x="-15" y="-19" width="30" height="38" rx="3" fill="#f4f6fb"/><path d="M-9-10h18M-9-2h18M-9 6h11" stroke="#8b9ab5" stroke-width="2.5"/></g></svg>''')
