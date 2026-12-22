"""Builds docs/sample-report.html: a real HTML report page, made by the platform's own page builder, with invented data.

A published page reads its rows live from the report server. This copy answers those two requests itself, so it opens
anywhere. Run from the project folder: python docs/build_sample_report.py
"""
import json
import random
import sys
import tempfile
from pathlib import Path

DOCS = Path(__file__).resolve().parent
sys.path.insert(0, str(DOCS.parent))
from app import htmlreport  # noqa: E402

COMPANIES = {"NORTH": 1.0, "SOUTH": .72, "EAST": .46, "WEST": .31}
LOCATIONS = {"CITY": ("City store", .5), "MALL": ("Mall store", .32), "ONLINE": ("Online", .18)}
SEASON = (.9, .95, 1.0, .92, .88, 1.0, 1.1, 1.35)          # April to November
#             code, name, yearly sales, price per unit, margin rate, growth
CATEGORIES = [("SOF", "Sofas", 9.4e6, 1450, .44, .09), ("BED", "Beds", 7.1e6, 980, .42, .13), ("DIN", "Dining", 5.2e6, 760, .39, -.06),
              ("MAT", "Mattresses", 4.6e6, 540, .51, .17), ("STO", "Storage", 3.4e6, 310, .36, .02), ("LIG", "Lighting", 2.5e6, 95, .55, .11),
              ("RUG", "Rugs", 2.1e6, 240, .48, -.12), ("KIT", "Kitchenware", 1.8e6, 28, .33, .05), ("BDG", "Bedding", 1.6e6, 62, .46, .08),
              ("OFF", "Office", 1.4e6, 390, .31, -.18), ("OUT", "Outdoor", 1.2e6, 450, .37, .21), ("DEC", "Decoration", 1.1e6, 34, .57, -.03),
              ("CUR", "Curtains", .8e6, 120, .5, .04), ("KID", "Kids", .7e6, 280, .4, .26)]
MAIN = ["ICAT", "ICAT_Description", "FY1_Amount", "FY2_Amount", "LFL_FY1_Amount", "Budget_To_Date", "FY1_Margin", "FY2_Margin",
        "LFL_FY1_Margin", "FY1_Qty", "FY2_Qty", "LFL_FY1_Qty"]
MONTH = ["Month_Start", "FY2_Amount", "FY1_Amount"]


def tablix(name, prefix, fields, first_number):
    def row(cells):
        return "<TablixRow><TablixCells>" + "".join(
            f'<TablixCell><CellContents><Textbox Name="{n}"><Paragraphs><Paragraph><TextRuns><TextRun><Value>{v}</Value></TextRun></TextRuns>'
            "</Paragraph></Paragraphs></Textbox></CellContents></TablixCell>" for n, v in cells) + "</TablixCells></TablixRow>"
    detail = row([(f"{prefix}D{i}", f"=Fields!{f}.Value") for i, f in enumerate(fields)])
    total = row([(f"{prefix}T{i}", f"=Sum(Fields!{f}.Value)") for i, f in enumerate(fields) if i >= first_number])
    return (f'<Tablix Name="{name}"><TablixBody><TablixRows>{detail}{total}</TablixRows></TablixBody><TablixRowHierarchy><TablixMembers>'
            f'<TablixMember><Group Name="{name}_Details"/></TablixMember><TablixMember/></TablixMembers></TablixRowHierarchy></Tablix>')


def invent():
    rnd, main, months = random.Random(7), [], []
    for co, size in COMPANIES.items():
        for loc, (_, part) in LOCATIONS.items():
            by_month = [[0, 0] for _ in SEASON]
            for code, name, yearly, price, rate, growth in CATEGORIES:
                now = before = 0
                g = growth + rnd.uniform(-.07, .07)
                for m, s in enumerate(SEASON):
                    b = round(yearly * size * part * s / 12.4 * rnd.uniform(.9, 1.1))
                    n = round(b * (1 + g) * rnd.uniform(.94, 1.06))
                    by_month[m][0] += n
                    by_month[m][1] += b
                    now, before = now + n, before + b
                whole = round(before * rnd.uniform(1.5, 1.6))
                r0, r1 = rate + rnd.uniform(-.02, .02), rate + rnd.uniform(-.02, .03)
                main.append([co, loc, code, name, whole, now, before, round(before * rnd.uniform(1.0, 1.09)), round(whole * r0),
                             round(now * r1), round(before * r0), round(whole / price), round(now / price / 1.02), round(before / price)])
            months += [[co, loc, f"2026-{m + 4:02}-01T00:00:00", *v] for m, v in enumerate(by_month)]
    return {"main": main, "months": months}


# Stands in for the report server: answers "which filters are there?" and "give me the rows".
SERVER = r"""
(()=>{const D=%DATA%,NS='http://schemas.microsoft.com/sqlserver/reporting/2010/03/01/ReportServer',
esc=s=>String(s).replace(/&/g,'&amp;').replace(/</g,'&lt;').replace(/"/g,'&quot;'),
par=(name,prompt,opts,def,multi)=>`<ItemParameter><Name>${name}</Name><ParameterTypeName>String</ParameterTypeName><Nullable>false</Nullable><AllowBlank>false</AllowBlank><MultiValue>${!!multi}</MultiValue><PromptUser>true</PromptUser><Prompt>${prompt}</Prompt><ValidValues>${opts.map(([v,l])=>`<ValidValue><Label>${esc(l)}</Label><Value>${esc(v)}</Value></ValidValue>`).join('')}</ValidValues><DefaultValues>${def.map(v=>`<Value>${esc(v)}</Value>`).join('')}</DefaultValues></ItemParameter>`,
filters=()=>`<R xmlns="${NS}">`+par('P_Company','Company',D.companies.map(c=>[c,c]),['NORTH'])+par('P_Location','Location',D.locations,D.locations.map(l=>l[0]),true)
 +par('P_FiscalYear1','Compare with',[['2025','2025']],['2025'])+par('P_FiscalYear2','Fiscal year',[['2026','2026']],['2026'])+par('P_AsOfDate','As of date',[['2026-11-30','30 Nov 2026']],['2026-11-30'])+'</R>',
table=(name,p,rows,first)=>{const n=rows[0]?rows[0].length:0,t=[];for(let i=first;i<n;i++)t.push(`${p}T${i}="${rows.reduce((a,r)=>a+r[i],0)}"`);
 return`<${name} ${t.join(' ')}><${name}_Details_Collection>${rows.map(r=>`<${name}_Details ${r.map((v,i)=>`${p}D${i}="${esc(v)}"`).join(' ')}/>`).join('')}</${name}_Details_Collection></${name}>`},
report=q=>{const co=q.get('P_Company'),lo=q.getAll('P_Location'),pick=rows=>rows.filter(r=>r[0]===co&&(!lo.length||lo.includes(r[1]))).map(r=>r.slice(2)),
 add=(rows,k)=>{const m=new Map();for(const r of pick(rows)){const o=m.get(r[0]);if(o)for(let i=k;i<r.length;i++)o[i]+=r[i];else m.set(r[0],r)}return[...m.values()]};
 return`<Report xmlns="x">${table('tblYvsY','m',add(D.main,2),2)}${table('tblMonth','t',add(D.months,1),1)}</Report>`};
window.fetch=async(u,o)=>new Response(String(u).includes('.asmx')?filters():report(new URLSearchParams(String(u).split('&').slice(1).join('&')+'&'+((o&&o.body)||''))),{headers:{'Content-Type':'text/xml'}})})();
"""


def build():
    spec = htmlreport.load(str(DOCS.parent / "library" / "templates" / "HtmlReport_Example.page.json"))
    spec["notes"] = "Demo with invented data. Last year means 1 April to the same day."
    spec["data"]["months"] = {"table": "tblMonth", "columns": {"month": {"from": "Month_Start", "type": "date"},
                              "now": {"from": "FY2_Amount", "type": "money"}, "before": {"from": "FY1_Amount", "type": "money"}}}
    spec["blocks"].insert(3, {"type": "trend", "title": "Sales month by month", "data": "months", "x": "month", "lines": [
        {"value": "now", "label": "FY{P_FiscalYear2:yy}"}, {"value": "before", "label": "FY{P_FiscalYear1:yy}", "role": "before"}]})
    params = "".join(f'<ReportParameter Name="{n}"><DataType>String</DataType><Prompt>{p}</Prompt></ReportParameter>' for n, p in (
        ("P_Company", "Company"), ("P_Location", "Location"), ("P_FiscalYear1", "Compare with"), ("P_FiscalYear2", "Fiscal year"), ("P_AsOfDate", "As of date")))
    rdl = ('<Report xmlns="http://schemas.microsoft.com/sqlserver/reporting/2010/01/reportdefinition"><ReportSections><ReportSection><Body><ReportItems>'
           + tablix("tblYvsY", "m", MAIN, 2) + tablix("tblMonth", "t", MONTH, 1)
           + f"</ReportItems></Body></ReportSection></ReportSections><ReportParameters>{params}</ReportParameters></Report>")
    with tempfile.TemporaryDirectory() as tmp:
        (Path(tmp) / "demo.rdl").write_text(rdl, encoding="utf-8")
        (Path(tmp) / "demo.page.json").write_text(json.dumps(spec), encoding="utf-8")
        page = htmlreport.build(str(Path(tmp) / "demo.page.json"), str(Path(tmp) / "demo.rdl"), "/Demo/Sales Year vs Year").decode("utf-8")
    data = {**invent(), "companies": list(COMPANIES), "locations": [[k, v[0]] for k, v in LOCATIONS.items()]}
    server = SERVER.replace("%DATA%", json.dumps(data, separators=(",", ":")))

    def swap(text, old, new):
        assert text.count(old) == 1, f"the page engine changed: {old}"
        return text.replace(old, new)
    page = swap(page, '<script type="application/json" id="config">', f'<script>{server}</script>\n<script type="application/json" id="config">')
    page = swap(page, "Live from the report server", "Demo data, not a real company")
    # there is no classic report, Excel or PDF behind the demo
    return swap(page, "</head>", "<style>#aClassic,#aXls,#aPdf{display:none}</style>\n</head>")


if __name__ == "__main__":
    (DOCS / "sample-report.html").write_text(build(), encoding="utf-8", newline="\n")
    print("docs/sample-report.html written")
