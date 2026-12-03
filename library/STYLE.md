# PURPOSE: house design standard for NEW and redesigned reports (designer). Professional, calm, EASY TO READ.

Kept from the house look on {@RS_MAIN}: Tahoma, landscape pages, user and run time shown. Text is LARGE (10.5pt body,
12pt headings): people read these reports on screen and asked for bigger text. Dropped: bright fills (Red,
YellowGreen, Yellow, Orange) as backgrounds. Reference report: "Sales Year vs Year by Item Category" (TEST 3).

## Page
- Narrow reports (body ≤ 28.9cm): A4 landscape, PageWidth 29.7cm, PageHeight 21cm, margins 0.4cm.
- Wide reports (most financial grids, > 28.9cm): **A3 landscape**, PageWidth 42cm, PageHeight 29.7cm, left/right
  margins 0.4cm, top/bottom 0.6cm. Usable width **41.2cm**.
- Body width plus margins must fit the page, or every page spills onto an extra blank page.
- InteractiveHeight 0 only if the user wants a single scrolling page. Otherwise keep paging.

## Type and colour (use exactly these)
| Use | Font | Colour | Background / border |
|---|---|---|---|
| Report title | Tahoma 20pt Bold | #1F3864 | none |
| Parameter line (Company · Location · FY · As of) | Tahoma 12pt | #404040 (labels Bold) | none |
| Note line (definitions) | Tahoma 10.5pt Italic | #595959 | none |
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

## Formats
- Money: `#,0;-#,0;0`, or `n0`. Thousands: `#,0,` (the trailing comma divides by 1000), and say "in thousands" in the
  note line. {@BIG_CURRENCY} companies ({@CO_LOCAL} etc.) have huge values: prefer thousands.
- Percent: compute as a fraction and use `0.0%`. If the field is already ×100, use `0.0"%"`. Show blank (`Nothing`)
  for division by zero, never #Error or Infinity.
- Quantities: `#,0`. Dates: `dd/MM/yyyy`.

## Structure (top to bottom)
1. Title, then the parameter line, then the note line (toggle link on its right). No empty space under the header.
2. Table:
   - The band row and heading row repeat on every page (`<RepeatOnNewPage>true</RepeatOnNewPage>` and
     `<KeepWithGroup>After</KeepWithGroup>` on those TablixMembers) and are frozen (`<FixedData>true</FixedData>`).
   - Sort by the main measure, descending.
   - Total row at the bottom.
3. "No data for the selected parameters." (NoRowsMessage), centred and italic.
4. Page footer:
   - left: `="Run " & Format(Globals!ExecutionTime, "dd/MM/yyyy HH:mm") & " by " & User!UserID`;
   - right: `="Page " & Globals!PageNumber & " of " & Globals!TotalPages`;
   - the report name in the middle is optional. Don't show the TEST/publication name.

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
