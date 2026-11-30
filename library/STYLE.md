# PURPOSE: house design standard for NEW and redesigned reports (designer). Professional, calm, readable.

Measured from the live sales reports on {@RS_MAIN}. Kept from the house look: Tahoma, 8pt body, A4 landscape, 0.6cm margins,
n0/n2 formats, user and run time shown. Dropped: bright fills (Red, YellowGreen, Yellow, Orange) as backgrounds.

## Page
- A4 landscape: PageWidth 29.7cm, PageHeight 21cm. All margins 0.6cm. Usable width is **28.5cm**: Body width plus
  margins must fit, or every page spills onto an extra blank page.
- InteractiveHeight 0 only if the user wants a single scrolling page. Otherwise keep paging.

## Type and colour (use exactly these)
| Use | Font | Colour | Background |
|---|---|---|---|
| Report title | Tahoma 14pt Bold | #1F3864 | none |
| Parameter line (Company · Location · FY · As of) | Tahoma 8pt | #404040 (labels Bold) | none |
| Note line (definitions) | Tahoma 7pt Italic | #595959 | none |
| Column band (group of columns: Sales, Cost, Margin, Qty) | Tahoma 8pt Bold | White | #1F3864 |
| Column heading | Tahoma 8pt Bold | White | #2F5496 |
| Detail row | Tahoma 8pt | #262626 | zebra: `=IIf(RowNumber(Nothing) Mod 2 = 0, "#F2F5FA", "White")` |
| Total row | Tahoma 8pt Bold | #1F3864 | #D9E1F2, top border 1pt #1F3864 |
| Negative numbers | same | `=IIf(Me.Value < 0, "#C00000", "#262626")` | |
| Footer | Tahoma 7pt | #7F7F7F | none |
Borders: only a bottom border on detail cells, 0.5pt **#D9D9D9**. No full grid, no black borders, no bright fills.
Use status colours only for meaning (e.g. a red/green arrow for down/up), never for decoration.

## Columns
- Width rule (Tahoma 8pt): about **0.17cm per character** of the widest formatted value, + 0.3cm padding.
  Examples:
  - 40,380,926 is 10 chars → 2.0cm.
  - -2,388,142 → 2.0cm.
  - 100.0% → 1.3cm.
  - A code like 00320 → 1.1cm.
  Numbers must NEVER wrap. In amount cells set `<CanGrow>false</CanGrow>`.
- Headings: short, and only break between words. Never let a word break mid-word: the column must be at least as
  wide as the longest word of its heading. Shorten the heading instead:
  - "FY2025 Amount" → band "Sales" + heading "FY25";
  - "% Change vs LFL" → "Δ % LFL";
  - "Margin %" → "Mgn %".
- Too many columns for 28.5cm? In this order:
  1. Group them under bands.
  2. Drop the weakest columns (usually quantities and LFL duplicates).
  3. Make secondary groups toggleable (Visibility hidden + ToggleItem on the band textbox).
  4. Split into two tables.
  Never shrink the font below 7pt.
- Text left-aligned; numbers, % and dates right-aligned; headings aligned like their column. Padding 2pt on all sides.

## Formats
- Money: `#,0;-#,0;0`, or `n0`. Thousands: `#,0,` (the trailing comma divides by 1000), and say "in thousands" in the
  note line. {@BIG_CURRENCY} companies ({@CO_LOCAL} etc.) have huge values: prefer thousands.
- Percent: compute as a fraction and use `0.0%`. If the field is already ×100, use `0.0"%"`. Show blank (`Nothing`)
  for division by zero, never #Error or Infinity.
- Quantities: `#,0`. Dates: `dd/MM/yyyy`.

## Structure (top to bottom)
1. Title, then the parameter line, then the note line. Keep the header compact, with no empty space under it.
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
2. Body width + margins ≤ 29.7cm. Sum the TablixColumn widths.
3. Every amount column passes the width rule for the biggest realistic value. Use {@BIG_CURRENCY}-sized values for {@CO_LOCAL}.
4. `preview_report` for at least one {@CO_LOCAL} and one {@CO_LINKED} case. LOOK at the PNG:
   - nothing wraps;
   - no heading breaks mid-word;
   - the header repeats on page 2;
   - the totals are visible;
   - no blank pages.
   Fix the file and preview again until it is clean (2-3 rounds is normal).
5. Say what you changed in one short list.
