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
 "measures": [{"label": "Stock value", "now": "value"}],
 "headline": {"share": "old/value", "text": "of the stock is older than 180 days"},
 "tiles": [{"label": "Older than 180 days", "value": "old", "type": "money"},
           {"label": "Share older than 180 days", "value": "old/value", "type": "percent", "goodWhen": "down"},
           {"label": "Pieces", "value": "qty"}, {"label": "Brands", "value": "count"}],
 "blocks": [{"type": "ageing", "buckets": [{"value": "d90", "label": "0 to 90 days"},
               {"value": "d180", "label": "91 to 180 days"}, {"value": "old", "label": "Over 180 days"}]},
            {"type": "rank"},
            {"type": "scatter", "x": {"value": "value", "label": "Stock value", "type": "money"},
               "y": {"value": "old/value", "label": "Share older than 180 days", "type": "percent"}, "size": "qty", "sizeLabel": "pieces"},
            {"type": "table", "groups": [{"label": "Stock value", "columns": [{"value": "value", "label": "Total"},
               {"value": "old", "label": "Over 180 days"}, {"calc": "old/value", "label": "Share", "type": "percent"}]}]}]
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
| `measures` (1 to 4) | Main figures; the reader switches between them. `label`, `now`, optional `before`, `whole` + `wholeText`, `verb` ("are" for plurals), `goodWhen` ("down" when less is better) |
| `now`, `before`, `beforeText` | Needed with a `before` column: "FY{P_Year2:yy}", "FY{P_Year1:yy} to date", "at this point last year". The headline writes itself: "Sales are 4.2% higher than at this point last year" |
| `headline` | Only without a comparison: `share` (a calculation) + `text` → "23% of the stock is older than 180 days" |
| `tiles` (3 to 5) | `label`, `value`, `type`; optional `before` (shows the change), `target`, `goodWhen`, `note`; `only`: a column; rows where it is empty are left out (budgets); `none`: text when there is nothing |
| `item` | What one row is about: `id`, `name`, `one`, `many`. Clicking an item focuses the whole page on it |
| `currency`, `notes` | Currency name after the big number; one short line at the bottom (definitions) |

## Blocks: pick by the question, in reading order
| Question | Block |
|---|---|
| What caused the change? | `bridge` (needs `before`) |
| Who is ahead or behind last year? | `compare` (needs `before`) |
| Who is biggest? | `rank` (not together with `compare`: same question) |
| How old is it? | `ageing`: 2 to 6 `buckets`, newest first; `sort`: "total" for the largest first; `show`: "share" makes every bar 100% (use it when one item dwarfs the rest) |
| How does it develop? | `trend`: `data` (e.g. "months"), `x` (date column), `lines` (1 to 4 of `value`, `label`; `role`: "before" for last year), `step`: "day" for daily |
| Is big also good? | `scatter`: `x`, `y` (`value`, `label`, `type`), `size`, `sizeLabel` |
| The exact figures | `table` (always, once, last): `groups` of `columns` (`value` or `calc`, `label`; `bar`: true for a change column; `open`: false to start hidden) |

`compare`, `rank` and `scatter` are half width: put two of them next to each other. `bridge`, `ageing` and `trend` are full width.

## What makes it good
- The headline answers the reader's first question in one sentence. Say it aloud: is it a sentence a manager would say?
- The same chart twice (value and quantity) is one question, not two: keep the one that matters, show the other in the table.
- No figure twice: tiles add to the headline, they don't repeat it. 2 or 3 charts, each with its own question.
- Plain words, no field names or codes. Short labels: "Share", not "% of Total Stock Value".
- Titles: leave them out unless the automatic one is unclear.
- Less is better? (`stock`, `overdue`, `returns`): set `goodWhen`: "down", or good news turns red.

## Checks
1. `validate_page(page, file)`: 0 errors.
2. Publish with `"page"`. The platform opens the page in a browser: script errors, totals against the report, cut-off texts.
3. `preview_page(publication_id, params)`: Read the desktop and the phone picture. Look for empty cards, labels that say
   nothing, a chart with one bar, numbers without a unit, red and green the wrong way round.
4. Do the same for a company with few rows.
