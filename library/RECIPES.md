# PURPOSE: step-by-step recipes for the common jobs (fewest tool calls)

## New All Companies report (designer + sql_dev)
Only when all companies were asked for. One company, or one report per company: same steps, but the query reads that
company's own database directly (no company parameter), and the name is the one the human gave (number and _CO suffix kept).
1. `suggest_report_number(final_folder)` and `check_report_name(title)`. The platform assigns the number on publish.
2. sql_dev: write ONLY the main query, starting from `library/snippets/all_companies.sql`, blocks 4 and 6.
   CAST every number output column to decimal(19,2); NAV's decimal(38,20) overflows the report server.
   Test the inner SELECT for 2 companies ({@CO_LOCAL} local, {@CO_LINKED} linked). Save it as `<Title>.sql` in the workspace.
3. designer: `new_report_from_template("templates/AllCompanies_Skeleton.rdl", "<Title>.rdl")`,
   then `rdl_find(file, "TODO")`. Replace only those parts:
   - the title,
   - the DataSet_Main CommandText and Fields (escape `<`, `>` and `&` in XML),
   - the table columns: header, detail and total cells, plus one `<TablixColumn>` and one `<TablixMember />` per column.
   Use `Read` with offset/limit around each TODO, never the whole file.
4. Add extra parameters if needed: a ReportParameter, a QueryParameter, and an `@param` in the sp_executesql list.
5. `validate_rdl`. You must get 0 errors. Follow `library/STYLE.md`: column widths, bands, formats.
   Once a test copy exists, `preview_report` it ({@CO_LOCAL} and {@CO_LINKED}) and LOOK at the PNG before saying done.
6. tester: `rdl_outline` + `rdl_dataset("DataSet_Main")`, then run the inner SELECT for 2 companies with the
   path filled in. PASS or FAIL.
7. Manager: publish to the test folder with `test_params` ({@CO_LOCAL} and {@CO_LINKED}; current and previous fiscal year).
   The platform runs the report on the server and only hands the link to the human if every run passes.

## Add a chart (designer), only when the human asks for one
1. Pick the form (STYLE.md > Charts): ranking → `charts/bar_ranked_top10.xml`; year vs year per category →
   `charts/column_year_vs_year.xml`; trend over months → `charts/line_trend_year_vs_year.xml`.
2. Read the fragment, paste its `<Chart>` into the Body `<ReportItems>` below the table/Notes, and replace every
   `TODO_` (dataset, fields, parameters, title, Top). If the dataset lacks a needed field (e.g. month), ask sql_dev to
   add it. Don't fake it.
3. Give each chart a unique Name; its group becomes `<Name>_Category`.
4. `validate_rdl` (0 errors, 0 style-*), then `preview_report` the chart's page and compare it with
   `examples/REFERENCE - charts - *.png`.

## Change an existing report (working copy)
- `rdl_outline` the copy, then `rdl_dataset` or `rdl_find` for the part to change, then `Read` (offset/limit), then `Edit`.
- Never `Read` the whole file. Never reformat the XML. Run `validate_rdl` with `compare_to` the original.

## "How does report X do Y?"
- `search_knowledge` first. Then `report_details` (parsed) or `rdl_find`.
- When the answer is a reusable pattern, `propose_lesson` it.
