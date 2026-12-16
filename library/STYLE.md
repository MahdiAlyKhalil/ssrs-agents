# PURPOSE: house design standard for NEW and redesigned reports (designer). Professional, calm, EASY TO READ.

Kept from the house look on {@RS_MAIN}: Tahoma, landscape pages, user and run time shown. Text is LARGE (10.5pt body,
12pt headings): people read these reports on screen and asked for bigger text. Dropped: bright fills (Red,
YellowGreen, Yellow, Orange) as backgrounds.

**REFERENCE REPORT (copy its look):** `examples/REFERENCE - Sales Year vs Year by Item Category.rdl`, with pictures
`examples/REFERENCE - Sales Year vs Year - page 1.png` / `page 2.png`. Open the PNGs first to see the target.
**Enforced:** `validate_rdl` checks this standard (codes `style-*`). A NEW report cannot be published until every
`style-*` issue is fixed. For changes to EXISTING reports, and copies of an existing report (e.g. for another company), they are advice
only: keep the original's look, don't restyle unless asked.

## Page
- Narrow reports (body ≤ 28.9cm): A4 landscape, PageWidth 29.7cm, PageHeight 21cm, margins 0.4cm.
- Wide reports (most financial grids, > 28.9cm): **A3 landscape**, PageWidth 42cm, PageHeight 29.7cm, left/right
  margins 0.4cm, top/bottom 0.6cm. Usable width **41.2cm**.
- Body width plus margins must fit the page, or every page spills onto an extra blank page.
- InteractiveHeight 0 only if the user wants a single scrolling page. Otherwise keep paging.

## Type and colour (use exactly these)
| Use | Font | Colour | Background / border |
|---|---|---|---|
| Report title (header band, right) | Eras Demi ITC 22pt | #1F3864 | none |
| Parameters (header band, left) | Tahoma 12pt; labels regular, values Bold | labels #595959, values #1F3864 | none |
| Page header strip (Report / Date / User) | Tahoma 10.5pt; values Bold | labels #595959, values #262626 | none |
| Notes (below the table) | Tahoma 10.5pt Italic, "Notes:" Bold | #595959 | none |
| Column band (group of columns: Sales, Cost, Margin, Qty) | Tahoma 12pt Bold | White | #1F3864; 2pt White left border between bands |
| Column heading | Tahoma 10.5pt Bold | **#1F3864** | **#E4EAF4**; bottom border 1.5pt #1F3864; 2pt White left border at each band start |
| Detail row | Tahoma 10.5pt | #262626 | zebra: `=IIf(RowNumber(Nothing) Mod 2 = 0, "#F2F5FA", "White")`; bottom border 0.5pt #D9D9D9; 1pt #D5DDEA left border at each band start |
| Total row | Tahoma 10.5pt, label "Total" Bold, numbers **regular** | #1F3864 | #D9E1F2; top border 1.5pt #1F3864; 1pt #AFC0DC left border at each band start |
| Negative numbers | same | `=IIf(Me.Value < 0, "#C00000", "#262626")` | |
| Toggle link ("[+] Show / hide …") | Tahoma 10.5pt | #1F3864 | none |
| Footer | Tahoma 10.5pt | #7F7F7F | none |
No full grid, no black borders, no bright fills. Use status colours only for meaning, never for decoration.
Why totals are regular weight: bold digits are ~10% wider and get clipped in tight number columns.

## Cells
- Padding: left/right 3pt, top/bottom 2pt. `<VerticalAlign>Middle</VerticalAlign>` on every table cell.
- Row heights: band 0.8cm, heading 0.75cm, detail and total 0.7cm.
- Numbers and codes: `<CanGrow>false</CanGrow>`. Long text columns (descriptions): `<CanGrow>true</CanGrow>`, so a
  long name wraps to a second line instead of being cut off. Never truncate data.

## Columns
- Width rule (Tahoma 10.5pt): about **0.21cm per character** of the widest formatted value, + 0.25cm padding.
  Examples:
  - 23,858,636 (10 chars) → 2.38cm.
  - -100.0% or 100.0% → 1.8cm.
  - A 5-digit code like 00320 → 1.6cm.
  - Description → 3.8cm (about 20 characters per line).
  Numbers must NEVER wrap or clip: check the TOTAL row, it holds the biggest values.
- Headings: short, and only break between words. Never let a word break mid-word: the column must be at least as
  wide as the longest word of its heading. Shorten the heading instead:
  - "FY2025 Amount" → band "Sales" + heading "FY25";
  - "% Change vs LFL" → "Δ %";
  - "Margin %" → band "Margin %" + headings "FY25 / FY26 / LFL".
- Too many columns for the page? In this order:
  1. Group them under bands.
  2. Move to A3 landscape.
  3. Make secondary groups toggleable (Visibility hidden + ToggleItem on the toggle textbox), e.g. quantities.
  4. Drop the weakest columns (usually LFL duplicates).
  5. Split into two tables.
  Never shrink the body font below 10.5pt.
- Text left-aligned; numbers, % and dates right-aligned; headings aligned like their column.

## Charts (only when the user asks for one)
Start from the chart kit, never from scratch: `charts/column_year_vs_year.xml`, `charts/line_trend_year_vs_year.xml`,
`charts/bar_ranked_top10.xml`. Paste the `<Chart>` into the Body ReportItems, replace every `TODO_`, keep the styling.
They were rendered on the report server; see `examples/REFERENCE - charts - *.png` for how they look.
- **Pick the form by the question:**
  - ranking (which categories are biggest) → horizontal bar, top 10;
  - this year vs last year per category → column, two series;
  - change over time (months, weeks) → line, two series.
  - A single headline number is a textbox in the header band, not a chart. No pies, no 3D, no gauges.
- **Colours:**
  - Previous year `#9DB3D9` (light) and current year `#2E5C9E` (dark).
  - A single series uses `#5B8FD0` with `#262626` value labels.
  - Several categories use, IN THIS ORDER: `#2E75B6`, `#D9702B`, `#2A9D8F`, `#7D55C7`, `#A8860F`. These are checked
    for colour-blind safety on adjacent series. A 6th or later series goes into "Other".
  - Red stays reserved for negatives in tables.
  - Every series gets its colour explicitly; never use a stock palette (BrightPastel etc.).
- **One value scale per chart.** No secondary axis: two measures of different size → two charts.
- **Text and labels:**
  - Tahoma 10.5pt everywhere (axes have Min/MaxFontSize 10.5pt so they don't shrink). Title Tahoma 12pt Bold
    #1F3864, left.
  - Gridlines: light (#E5E5E5), value axis only. Axis lines #BFBFBF.
  - Legend top-right whenever there are 2+ series; none for one series.
  - Value labels only on the ranked bar (and only there): never a number on every point of a line.
- **Formats:** same as the table (`#,0,` for thousands, and say so in the chart title or Notes).
- **Group names:** chart category groups are named `<ChartName>_Category`, and every chart has its own name. Dataset,
  data region and group names must be unique in a report: the server rejects duplicates (`dup-scope-name`).
- **Placement:** below the table and Notes (or on its own page), Left 0, width ≤ the usable page width. Two charts
  side by side: each ≤ half the width minus 0.5cm.
- `preview_report` the page with the chart and LOOK: labels readable, nothing clipped, sensible order.

## Formats
- Money: `#,0;-#,0;0`, or `n0`. Thousands: `#,0,` (the trailing comma divides by 1000), and say "in thousands" in the
  note line. {@BIG_CURRENCY} companies ({@CO_LOCAL} etc.) have huge values: prefer thousands.
- Percent: compute as a fraction and use `0.0%`. If the field is already ×100, use `0.0"%"`. Show blank (`Nothing`)
  for division by zero, never #Error or Infinity.
- Quantities: `#,0`. Dates: `dd/MM/yyyy`.

## Structure (top to bottom)
The header copies the house pattern used by the live reports (checked on 5 of the most-used ones: page strip
"Report / Date", then a band between two lines with parameters left and the title right in Eras Demi ITC),
improved with navy rules, bigger text and the user name.
1. Page header strip (every page, PageHeader 0.8cm, PrintOnFirst/LastPage true):
   - left: "Report:" (grey #595959 10.5pt) + report title (Bold #262626 10.5pt). Write the title as text, not
     Globals!ReportName (that would show the TEST name);
   - right: "Date:" + `=Format(Globals!ExecutionTime, "dd/MM/yyyy HH:mm")` and "User:" + `=User!UserID`, same styling.
2. Header band at the top of the body, between two full-width Lines (top 2pt #1F3864 at 0cm, bottom 1pt #1F3864
   at 1.9cm):
   - left: the selected parameters on 1-2 lines, labels grey #595959 12pt ("Company:", "Location:", "From:"...),
     values Bold #1F3864 12pt;
   - right: the report title in **Eras Demi ITC 22pt #1F3864**, right-aligned;
   - a red warning (#C00000 10.5pt Bold) under the title only when the parameters don't make sense.
3. Optional toggle link right-aligned just under the band, then the table.
4. Table:
   - The band row and heading row repeat on every page (`<RepeatOnNewPage>true</RepeatOnNewPage>` and
     `<KeepWithGroup>After</KeepWithGroup>` on those TablixMembers) and are frozen (`<FixedData>true</FixedData>`).
   - Sort by the main measure, descending.
   - Total row at the bottom.
5. "No data for the selected parameters." (NoRowsMessage), centred and italic.
6. **Notes BELOW the table, never in the header**: definitions, units ("amounts in thousands"), data caveats.
   One textbox under the tablix (CanGrow true): "Notes:" Bold grey + the text Italic #595959 10.5pt. SSRS pushes it
   down as the table grows, so it appears once, after the totals.
7. Page footer: right `="Page " & Globals!PageNumber & " of " & Globals!TotalPages` (#7F7F7F 10.5pt). Run time and
   user are already in the page header strip.

## Before you say "done" (designer checklist)
1. `validate_rdl`: 0 errors.
2. Body width + margins ≤ page width. Sum the visible TablixColumn widths.
3. Every amount column passes the width rule for the biggest realistic TOTAL. Use {@BIG_CURRENCY}-sized values for {@CO_LOCAL}.
4. `preview_report` for at least one {@CO_LOCAL} and one {@CO_LINKED} case, and the LAST page too. LOOK at the PNG:
   - no number is clipped (last digit or % missing) and nothing wraps except long descriptions;
   - no heading breaks mid-word;
   - the header repeats on page 2;
   - the totals are visible;
   - no blank pages.
   Fix the file and preview again until it is clean (2-3 rounds is normal).
5. Say what you changed in one short list.
