# PURPOSE: build an HTML report (optional report type): the data it needs, the page settings file, the checks

An HTML report = an ordinary report (RDL) + one settings file `<Title>.page.json`. The platform turns the settings into
an interactive page on the report server: filters, headline, key figures, charts, table, dark mode, print, phone layout.
You never write HTML. The page reads its rows live from the report, with the reader's own permissions.
Complete example: `templates/HtmlReport_Example.page.json` (sales, year against year). Copy it and change it.

## The data (sql_dev + designer)
- **One row per item** (category, customer, brand...), figures that **add up**: amounts, quantities, counts.
  No percentages or averages: the page calculates them from the totals, so they stay right when people filter.
- Comparing with last year? Give `now` and `before` their own columns, over the **same days**. Optional third column: the
  whole previous period (the headline bar then shows how far along we are).
- Every figure the page uses must be a column of the report's table: a detail cell `=Fields!X.Value` and a total cell
  `=Sum(Fields!X.Value)`. The page proves itself against those totals. Text and code columns need no total.
- The item needs a code (unique) and a name. A combined code with `|` ("100|124") stays hidden from readers. Rows with the same code are added up in the charts.
- A chart over time needs a **second table** in the RDL with its own small dataset: one row per month with a real
  date (first day of the month). Put it below the main table; it is useful in the classic view too. Give its detail
  group its own name (e.g. `MonthDetails`).
- Up to about 5,000 rows. Longer lists: summarise, or build a classic report.
- **The classic view is tables only.** The page has all the charts and key figures, so the RDL keeps just the header,
  the parameters, the detail table with its totals (and the month table for a trend). No charts, gauges or maps in the
  RDL: it stays clean for Excel, PDF and printing. The checker warns when the RDL has a chart.
- Parameters are normal report parameters. The page shows every visible one as a filter, with the report's own lists and
  defaults. Short prompts look best ("Company", "As of date").

## The settings file
```json
{
 "title": "Stock Ageing by Brand",
 "context": "{P_Company}   ·   {P_Location}",
 "data": {"main": {"table": "tblMain", "columns": {
    "code":  {"from": "BrandCode", "type": "text"},
    "brand": {"from": "BrandName", "type": "text"},
    "qty":   "Quantity",
    "d90":   {"from": "Value_0_90", "type": "money"},
    "d180":  {"from": "Value_91_180", "type": "money"},
    "old":   {"from": "Value_Over_180", "type": "money"},
    "value": {"from": "StockValue", "type": "money"}}}},
 "item": {"id": "code", "name": "brand", "one": "brand", "many": "brands"},
 "measures": [{"label": "Value over 180 days", "now": "old", "whole": "value", "wholeText": "all stock", "goodWhen": "down"}],
 "headline": {"share": "old/value", "text": "of the stock is older than 180 days"},
 "tiles": [{"label": "Stock value", "value": "value", "type": "money"},
           {"label": "91 to 180 days", "value": "d180", "type": "money", "of": "value", "ofText": "of all stock"},
           {"label": "Pieces", "value": "qty"}, {"label": "Brands", "value": "count"}],
 "blocks": [{"type": "bridge"},
            {"type": "ageing", "sort": "total", "show": "share", "buckets": [{"value": "d90", "label": "0 to 90 days"},
               {"value": "d180", "label": "91 to 180 days"}, {"value": "old", "label": "Over 180 days"}]},
            {"type": "scatter", "title": "Where big and old meet", "x": {"value": "value", "label": "Stock value", "type": "money"},
               "y": {"value": "old/value", "label": "Share over 180 days", "type": "percent", "goodWhen": "down"},
               "size": "old", "sizeLabel": "value over 180 days"},
            {"type": "table", "groups": [{"label": "Stock value", "columns": [{"value": "value", "label": "Total"},
               {"value": "old", "label": "Over 180 days"}, {"calc": "old/value", "label": "Share", "type": "percent", "bar": true}]}]}]
}
```
- **Texts** may contain visible parameters: `{P_Company}` = the chosen label, `{P_Year:yy}` = last two digits,
  `{P_Company:code}` = the raw value.
- **type**: `text`, `date`, `number` (default), `money` (no decimals), `decimal` (2 decimals), `percent` (0.25 = 25%).
- **Calculations** (`value` of tiles, lines and scatter; `calc` of table columns): column names, numbers, `+ - * / ( )`,
  `change(now, before)`, and `count` (tiles only: number of items). `a/b` is always total a divided by total b.

| Setting | What it does |
|---|---|
| `context` | Small line above the headline: who and which period |
| `measures` (1 to 4) | Main figures; the reader switches between them. `label`, `now`, optional `before`, `whole` + `wholeText` (what it is a part of: "all stock", "everything invoiced"; with `before`: the whole previous period), `verb` ("are" for plurals), `goodWhen` ("down" when less is better: the page then draws it in orange, the colour for "needs attention") |
| `now`, `before`, `beforeText` | Needed with a `before` column: "FY{P_Year2:yy}", "FY{P_Year1:yy} to date", "at this point last year". The headline writes itself: "Sales are 4.2% higher than at this point last year" |
| `headline` | Only without a comparison: `share` (a calculation) + `text` → "23% of the stock is older than 180 days" |
| `tiles` (3 to 5) | `label`, `value`, `type`; optional `before` (shows the change), `of` + `ofText` (shows "12% of all stock" with a small bar), `target`, `goodWhen`, `note`; `only`: a column; rows where it is empty are left out (budgets); `none`: text when there is nothing |
| `item` | What one row is about: `id`, `name`, `one`, `many`. Clicking an item focuses the whole page on it |
| `currency`, `notes` | Currency name after the big number; one short line at the bottom (definitions) |

## Blocks: pick by the question, in reading order
**Three different shapes, not three lists.** The layout that works, with or without a comparison:
1. full width: `bridge` (or `trend` when time is the story)
2. side by side: `compare` or `ageing` on the left, `scatter` on the right
3. `table`

| Question | Block |
|---|---|
| What caused the change? Or, without `before`: what is it made of? | `bridge`: steps from last year to now, or from the biggest item up to the total with the few that make up half of it in a strong colour |
| Who is ahead or behind last year? Or: how much of each item's whole is this? | `compare` (needs `before`, or a measure with `whole`: paid of invoiced, returned of sold) |
| Who is biggest? | `bridge` answers it better. `rank` only when the page has no `bridge`, `compare` or `ageing` |
| How old is it? | `ageing`: 2 to 6 `buckets`, newest first; `sort`: "total" for the largest first; `show`: "share" makes every bar 100% and prints the oldest share (usually the better choice next to `bridge`). With more than one measure give each bucket a list, one column per measure: `"value": ["v_old", "q_old"]` |
| How does it develop? | `trend`: `data` (e.g. "months"), `x` (date column), `lines` (1 to 4 of `value`, `label`; `role`: "before" for last year), `step`: "day" for daily |
| Is big also good? Where is the problem? | `scatter`: `x`, `y` (`value`, `label`, `type`), `size`, `sizeLabel`. `x` = an amount or a change, `y` = a share. `goodWhen`: "down" in `y` colours the items above the overall share orange. Items with a `size` of zero or less are left out, and the chart says so. One giant item? The scale then goes in steps of ten by itself. `value`, `label`, `type`, `size` and `sizeLabel` can be lists with one entry per measure, so the chart follows the switch: `"size": ["v_old", "q_old"]` |
| The exact figures | `table` (always, once, last): `groups` of `columns` (`value` or `calc`, `label`; `bar`: true for a change or share column; `open`: false to start hidden) |

`compare`, `ageing`, `rank` and `scatter` are half width: put two of them next to each other, or one gets stretched over the page. `bridge` and
`trend` are full width.

## What makes it good
- The headline answers the reader's first question in one sentence. Say it aloud: is it a sentence a manager would say?
- The same chart twice (value and quantity) is one question, not two: keep the one that matters, show the other in the table.
- No figure twice: tiles add to the headline, they don't repeat it. 3 charts, each with its own shape and its own question.
- Plain words, no field names or codes. Short labels: "Share", not "% of Total Stock Value".
- Titles and captions: leave them out unless the automatic one is unclear. The page writes findings itself ("3 of 39 categories make up 50% of it").
- Names like "Bedding · DECORATION" are shortened to "Bedding" in the charts when that is unique.
- Less is better? (`stock`, `overdue`, `returns`): set `goodWhen`: "down", or good news turns red.

## Checks
1. `validate_page(page, file)`: 0 errors, and no warning about the charts unless you can say why.
2. Publish with `"page"`. The platform opens the page in a browser: script errors, totals against the report, cut-off texts.
3. `preview_page(publication_id, params)`: Read the desktop and the phone picture. Look for empty cards, labels that say
   nothing, two charts that look alike or tell the same story, a chart with one bar, numbers without a unit, red and green the wrong way round.
4. Do the same for a company with few rows.
