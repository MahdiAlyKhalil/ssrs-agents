"""The drawn team: one set of faces for the dashboard office and the panel beside the chat (inline SVG, no downloads).

A head is drawn around 0,0 and contains every expression; the page's CSS shows the one that fits (see "faces" in style.css)."""
from markupsafe import Markup, escape

LOOKS = {
    "scout": dict(skin="#f0c3a0", hair="#b5532d", top="#2f8f83", iris="#3f8f6b", freckles=1,
                  back="M-31 45C-37 14-37-37 0-37S37 14 31 45C24 50 18 46 17 38H-17C-18 46-24 50-31 45z",
                  front="M-27 6C-31-45 31-45 27 6C25-6 20-14 9-22C1-11-13-7-22-8C-25-4-26 0-27 6z", shine="M-17-20Q-9-28 2-29"),
    "manager": dict(skin="#e6b08a", hair="#3b2a22", top="#3f6fb5", iris="#5a4030", beard=1, glasses="square", brow=3,
                    front="M-26 0C-31-33-15-38 2-36C19-39 31-28 26 0C25-8 23-13 19-17C8-12-8-13-17-20C-22-14-25-8-26 0z",
                    shine="M-12-28Q0-33 13-28"),
    "analyst": dict(skin="#f3cdb0", hair="#5a3a2a", top="#c9762f", iris="#6b4a2f", ring="#f5d58a",
                    back="M-29 40C-39 30-30 16-32 2C-34-30-18-37 0-37S34-30 32 2C30 16 39 30 29 40C23 45 17 40 17 32H-17C-17 40-23 45-29 40z",
                    front="M-27 8C-31-45 31-45 27 8C26-5 15-10 0-23C-15-10-26-5-27 8z", shine="M8-28Q18-24 21-14"),
    "sql_dev": dict(skin="#8d5a3c", hair="#1d1a1c", top="#7a5bd0", iris="#3a2418", curls=1, phones=1, brow=2.8, lip="#5a2a22",
                    front="M-25-3C-28-39 28-39 25-3C23-11 18-17 0-18C-18-17-23-11-25-3z"),
    "designer": dict(skin="#e9b48f", hair="#d9a441", top="#d0567f", iris="#4a86c5", bun=1, ring="#8fe0d0",
                     front="M-26 3C-30-43 30-43 26 3C24-10 17-17 5-21C-3-14-15-11-22-9C-25-5-25-1-26 3z", shine="M-15-22Q-6-29 5-29"),
    "tester": dict(skin="#c98d66", hair="#2a2230", top="#4c9a55", iris="#4a3122", glasses="round",
                   back="M-32 21C-37-14-31-38 0-38S37-14 32 21C29 28 20 27 18 21H-18C-20 27-29 28-32 21z",
                   front="M-28 9C-33-47 33-47 28 9C27 0 26-6 23-12Q12-9 0-12Q-12-9-23-12C-26-6-27 0-28 9z", shine="M-16-24Q0-32 16-24"),
}
# agents added later have no look of their own: a plain one, in different colours
_SKIN, _HAIR = ("#f0c3a0", "#c98d66", "#8d5a3c", "#e6b08a"), ("#4a4f5c", "#7a4a2a", "#1d1a1c", "#a8703a", "#8a8f9c")
_TOP = ("#5b7fa8", "#8f6bb0", "#4f9a94", "#b0763f", "#a85b6b")


def look(key):
    if key in LOOKS:
        return LOOKS[key]
    n = sum(ord(c) * (i + 3) for i, c in enumerate(key or ""))
    return dict(skin=_SKIN[n % 4], hair=_HAIR[n % 5], top=_TOP[n // 7 % 5], iris="#4a3a2a",
                front=LOOKS["manager"]["front"], shine=LOOKS["manager"]["shine"])


def _mix(colour, to, t):
    """The colour, part of the way to black (0) or white (255)."""
    return "#" + "".join(f"{round(int(colour[i:i + 2], 16) * (1 - t) + to * t):02x}" for i in (1, 3, 5))


def rect(x, y, w, h, fill, r=2, extra=""):
    return f'<rect x="{x}" y="{y}" width="{w}" height="{h}" rx="{r}" fill="{fill}" {extra}/>'


def _eye(x, iris, skin):
    ink = 'stroke="#2a2024" stroke-width="1.7" fill="none" stroke-linecap="round"'
    return (f'<ellipse cx="{x}" cy="0" rx="5.4" ry="5.6" fill="#fff"/><g class="pup"><circle cx="{x}" cy=".4" r="3.7" fill="{iris}"/>'
            f'<circle cx="{x}" cy=".4" r="2" fill="#15161b"/><circle cx="{x + 1.3}" cy="-1.1" r="1.15" fill="#fff"/></g>'
            f'<g class="lid"><ellipse cx="{x}" cy="0" rx="6.2" ry="6.4" fill="{skin}"/><path d="M{x - 5.5} 1.5q5.5 3.5 11 0" {ink}/></g>'
            f'<path class="lash" d="M{x - 5.8} -1.8Q{x} -8.2 {x + 5.8} -1.8" {ink}/>')


def head(key):
    f = look(key)
    skin, hair = f["skin"], f["hair"]
    shade, dark, light = _mix(skin, 30, .2), _mix(hair, 0, .28), _mix(hair, 255, .28)
    o = ['<g class="head">']
    if f.get("bun"):
        o.append(f'<circle cx="0" cy="-39" r="13" fill="{hair}"/><path d="M-7-43q7-6 13 0M-8-37q8-5 15 1" stroke="{dark}" '
                 'stroke-width="1.7" fill="none" stroke-linecap="round"/>')
    if f.get("back"):
        o.append(f'<path d="{f["back"]}" fill="{dark}"/>')
    o.append(f'<path d="M-9 18h18v14q-9 11-18 0z" fill="{shade}"/><path d="M-15 33L0 44L15 33L10 30Q0 40-10 30z" fill="{_mix(f["top"], 255, .72)}"/>'
             f'<circle cx="-24.5" cy="3" r="5.5" fill="{skin}"/><circle cx="24.5" cy="3" r="5.5" fill="{skin}"/>'
             f'<path d="M-26 1q3 2 1 5M26 1q-3 2-1 5" stroke="{shade}" stroke-width="1.5" fill="none" stroke-linecap="round"/>')
    if f.get("ring"):
        o += [f'<circle cx="{x}" cy="10.5" r="2.3" fill="{f["ring"]}"/>' for x in (-25.5, 25.5)]
    o.append(f'<path d="M-24.5-6C-24.5-32 24.5-32 24.5-6C24.5 13 14 28 0 28S-24.5 13-24.5-6z" fill="{skin}"/>'
             '<g fill="#e2574c" opacity=".2"><ellipse cx="-15" cy="10" rx="5" ry="3.2"/><ellipse cx="15" cy="10" rx="5" ry="3.2"/></g>')
    if f.get("freckles"):
        o += [f'<circle cx="{x}" cy="{y}" r=".9" fill="{shade}"/>' for x, y in ((-16, 7), (-12.5, 8.5), (-9, 7), (9, 7), (12.5, 8.5), (16, 7))]
    if f.get("beard"):
        o.append('<path d="M-24.5 0C-25 19-14 32 0 32S25 19 24.5 0C22 8 18 12 11 11.5C6 9.5 3 10 0 11C-3 10-6 9.5-11 11.5C-18 12-22 8-24.5 0z" '
                 f'fill="{hair}"/>')
    o.append(_eye(-10, f["iris"], skin) + _eye(10, f["iris"], skin)
             + f'<path d="M-1 3.5q-3 5 1.5 5.5" stroke="{shade}" stroke-width="2" fill="none" stroke-linecap="round"/>')
    if f.get("curls"):
        o += [f'<circle cx="{x}" cy="{y}" r="6.5" fill="{hair}"/>'
              for x, y in ((-22, -13), (-19, -21), (-12, -27), (-4, -30), (5, -30), (13, -27), (19, -21), (22, -13))]
    o.append(f'<path d="{f["front"]}" fill="{hair}"/>')
    if f.get("curls"):
        o.append(f'<path d="M-13-24q3-4 6 0M-2-26q3-4 6 0M9-23q3-4 6 0" stroke="{light}" stroke-width="1.5" fill="none" stroke-linecap="round"/>')
    if f.get("shine"):
        o.append(f'<path d="{f["shine"]}" stroke="{light}" stroke-width="2.6" fill="none" stroke-linecap="round" opacity=".7"/>')
    o.append(f'<g class="brows" stroke="{_mix(hair, 0, .2)}" stroke-width="{f.get("brow", 2.2)}" fill="none" stroke-linecap="round">'
             '<path d="M-15-9.5Q-10-12.8-5-10"/><path d="M5-10Q10-12.8 15-9.5"/></g>')
    if f.get("glasses") == "square":
        o.append('<g fill="#fff" fill-opacity=".07" stroke="#1d2330" stroke-width="2"><rect x="-18" y="-7.5" width="15.5" height="14.5" rx="4.5"/>'
                 '<rect x="2.5" y="-7.5" width="15.5" height="14.5" rx="4.5"/><path d="M-2.5-1q2.5-2 5 0M-18-2l-6-1M18-2l6-1" fill="none"/></g>')
    elif f.get("glasses"):
        o.append('<g fill="#fff" fill-opacity=".07" stroke="#d9b25f" stroke-width="1.7"><circle cx="-10" cy="0" r="8.3"/><circle cx="10" cy="0" r="8.3"/>'
                 '<path d="M-1.7-1q1.7-1.5 3.4 0M-18.3-1l-6-1M18.3-1l6-1" fill="none"/></g>')
    if f.get("phones"):
        o.append('<path d="M-27 2C-32-46 32-46 27 2" fill="none" stroke="#dfe6f2" stroke-width="4"/>'
                 + rect(-33, -6, 10, 19, "#dfe6f2", 5) + rect(23, -6, 10, 19, "#dfe6f2", 5)
                 + rect(-33, -1, 4, 9, f["top"]) + rect(29, -1, 4, 9, f["top"]))
    lip = "#e9b69c" if f.get("beard") else f.get("lip", "#a8483f")
    o.append(f'<g fill="none" stroke="{lip}" stroke-width="2.2" stroke-linecap="round"><path class="mouth m-smile" d="M-6.5 15.5q6.5 5.5 13 0"/>'
             '<path class="mouth m-flat" d="M-4.5 17q4.5 2 9 0"/><path class="mouth m-sad" d="M-5.5 19q5.5-5 11 0"/>'
             '<g class="mouth m-open" stroke="none"><path d="M-8.5 13.5q8.5 3 17 0q-1.5 10.5-8.5 10.5t-8.5-10.5z" fill="#7a2630"/>'
             '<path d="M-7.5 14.2q7.5 2.2 15 0l-.8 3q-6.7 1.6-13.4 0z" fill="#fff"/></g></g></g>')
    return "".join(o)


def bust(key):
    """Head and shoulders, around the centre of the face."""
    return f'<path d="M-45 96V57c0-19 20-27 45-27s45 8 45 27v39z" fill="{look(key)["top"]}"/>' + head(key)


def mate(key, name=""):
    """Round portrait for lists."""
    return Markup(f'<svg class="mface face" viewBox="0 0 96 96" aria-hidden="true"><rect width="96" height="96" fill="#263757"/>'
                  f'<g transform="translate(48 53) scale(.98)">{bust(key)}</g></svg>')


def marcus(name, key="manager"):
    """The manager beside the chat. data-mood on a parent picks the arm, the face and the props."""
    top, skin = look(key)["top"], look(key)["skin"]
    sleeve = f'stroke="{_mix(top, 0, .15)}" stroke-width="18" stroke-linecap="round"'
    return Markup(f'''<svg class="mk face" viewBox="0 0 240 200" role="img" aria-label="{escape(name)}">
<circle cx="120" cy="100" r="92" fill="#22304a"/>
<rect x="40" y="46" width="32" height="42" rx="4" fill="#31456b"/><path d="M46 78l8-9 6 5 7-13" stroke="#5b9dff" stroke-width="2.5" fill="none" stroke-linecap="round"/>
<g class="mk-body"><path d="M60 184C60 146 88 130 120 130s60 16 60 54z" fill="{top}"/><g transform="translate(120 88) scale(1.3)">{head(key)}</g></g>
<g class="arm arm-l"><path d="M70 160L84 178" {sleeve}/></g>
<g class="arm rest"><path d="M170 160L156 178" {sleeve}/></g>
<g class="arm wave"><path d="M170 164L194 136" {sleeve}/><circle cx="200" cy="122" r="10" fill="{skin}"/><path d="M194 116l-3-10M200 113v-11M206 116l4-9" stroke="{skin}" stroke-width="5" stroke-linecap="round"/></g>
<g class="arm chin"><path d="M170 168L146 148" {sleeve}/><circle cx="137" cy="136" r="9" fill="{skin}"/><path d="M131 130h-8" stroke="{skin}" stroke-width="6" stroke-linecap="round"/></g>
<g class="arm thumb"><path d="M170 164L190 146" {sleeve}/><rect x="186" y="122" width="22" height="19" rx="8" fill="{skin}"/><path d="M191 124v-12" stroke="{skin}" stroke-width="8" stroke-linecap="round"/></g>
<g class="arm card"><path d="M170 164L186 144" {sleeve}/><g class="sheet"><rect x="168" y="76" width="48" height="60" rx="6" fill="#f4f6fb"/><path d="M177 91h30M177 101h30M177 111h18" stroke="#aab5c9" stroke-width="3.5" stroke-linecap="round"/><circle cx="206" cy="124" r="9" fill="#f5b84b"/><path d="M206 119v6M206 128.5v.5" stroke="#3a2f12" stroke-width="3" stroke-linecap="round"/></g><circle cx="186" cy="134" r="8" fill="{skin}"/></g>
<rect x="22" y="180" width="196" height="9" rx="4.5" fill="#46587a"/>
<g class="laptop"><path d="M84 148h72a5 5 0 0 1 5 5v27H79v-27a5 5 0 0 1 5-5z" fill="#93a4c3"/><circle cx="120" cy="165" r="5" fill="#dfe6f2"/></g>
<g class="thoughts" fill="#8fb8ff"><circle cx="172" cy="54" r="4"/><circle cx="184" cy="42" r="5.5"/><circle cx="199" cy="30" r="7"/></g>
</svg>''')
