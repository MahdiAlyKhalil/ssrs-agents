"""app/rdl.py validator: the committed template lints clean; each mutation triggers exactly the rule it breaks."""
import pytest

from app import rdl, site
from conftest import CHARTS


def codes(xml, level=None):
    return {i["code"] for i in rdl.lint(xml.encode("utf-8")) if level is None or i["level"] == level}


def mutate(xml, old, new, count=1):
    assert old in xml, f"template anchor not found: {old!r}"
    return xml.replace(old, new, count)


def test_template_has_no_errors_and_meets_house_style(template_xml):
    issues = rdl.lint(template_xml.encode("utf-8"))
    assert [i for i in issues if i["level"] == "error"] == []
    assert [i["code"] for i in issues if i["code"].startswith("style-") or i["code"] == "page-overflow"] == []


def test_malformed_xml(template_xml):
    assert codes(template_xml[: len(template_xml) // 2]) == {"xml"}


MUTATIONS = {
    "dup-style": ('<Style><Border><Color>#1F3864</Color>',
                  '<Style><TextAlign>Left</TextAlign><TextAlign>Left</TextAlign><Border><Color>#1F3864</Color>'),
    "dup-name": ('Line Name="lineBandBottom"', 'Line Name="lineBandTop"'),
    "dup-scope-name": ('<Group Name="Details" />', '<Group Name="DataSet_Main" />'),
    "dataset-ref": ("<DataSetName>DataSet_Main</DataSetName>", "<DataSetName>DataSet_Missing</DataSetName>"),
    "field-ref": ("Fields!Item_No.Value", "Fields!Item_Nope.Value"),
    "param-ref": ("<Value>=Parameters!P_StartDate.Value</Value>", "<Value>=Parameters!P_Nope.Value</Value>"),
    "query-param": ('<QueryParameter Name="@EndDate"><Value>=Parameters!P_EndDate.Value</Value></QueryParameter>', ""),
    "datasource": ("<DataSourceName>" + site.fill("{@MAIN_DS}") + "</DataSourceName>",
                   "<DataSourceName>Unknown_DS</DataSourceName>"),
    "schema-mix": ("</Report>", "<ReportSections /></Report>"),
}


@pytest.mark.parametrize("code", sorted(MUTATIONS))
def test_each_error_rule_fires(template_xml, code):
    old, new = MUTATIONS[code]
    assert code in codes(mutate(template_xml, old, new), "error")


def test_page_overflow(template_xml):
    xml = mutate(template_xml, "<PageWidth>29.7cm</PageWidth>", "<PageWidth>15cm</PageWidth>")
    assert "page-overflow" in codes(xml)


def test_data_modifying_sql_in_dataset_warns(template_xml):
    xml = mutate(template_xml, "<CommandText>select fullpath", "<CommandText>delete from t; select fullpath")
    assert "sql-write" in codes(xml, "warning")


@pytest.mark.parametrize("old,new,code", [
    ("Tahoma", "Comic Sans MS", "style-font"),
    ("<FontSize>10.5pt</FontSize>", "<FontSize>8pt</FontSize>", "style-font-size"),
    ("<Color>#1F3864</Color>", "<Color>#FF00FF</Color>", "style-colour"),
])
def test_house_style_rules_fire(template_xml, old, new, code):
    assert code in codes(mutate(template_xml, old, new))


def _with_chart(xml, chart_file, **fill):
    chart = (CHARTS / chart_file).read_text(encoding="utf-8")
    chart = chart[chart.index("<Chart "):]                     # drop the leading XML comment
    for k, v in fill.items():
        chart = chart.replace(k, v)
    return mutate(xml, "<ReportItems>", "<ReportItems>" + chart)


def test_chart_kit_with_missing_dataset_is_an_error(template_xml):
    xml = _with_chart(template_xml, "bar_ranked_top10.xml", TODO_DATASET="DataSet_Nope", TODO_TOP="8cm")
    assert "chart-dataset" in codes(xml, "error")


def test_chart_kit_filled_in_is_clean(template_xml):
    xml = _with_chart(template_xml, "bar_ranked_top10.xml", TODO_DATASET="DataSet_Main", TODO_TOP="8cm",
                      TODO_CATEGORY_FIELD="Item_No", TODO_VALUE_FIELD="Sales_Amount", TODO_SERIES_LABEL="Sales")
    found = codes(xml)
    assert not {"chart-dataset", "chart-empty", "dup-scope-name", "style-chart-colours", "style-dual-axis"} & found
    assert codes(xml, "error") == set()


def test_two_charts_from_the_kit_need_unique_names(template_xml):
    fill = dict(TODO_DATASET="DataSet_Main", TODO_TOP="8cm", TODO_CATEGORY_FIELD="Item_No",
                TODO_VALUE_FIELD="Sales_Amount", TODO_SERIES_LABEL="Sales")
    xml = _with_chart(_with_chart(template_xml, "bar_ranked_top10.xml", **fill), "bar_ranked_top10.xml", **fill)
    assert {"dup-name", "dup-scope-name"} <= codes(xml, "error")


def test_compare_reports_issues_introduced_by_the_copy(template_xml, tmp_path):
    a, b = tmp_path / "original.rdl", tmp_path / "working.rdl"
    a.write_text(template_xml, encoding="utf-8")
    b.write_text(mutate(template_xml, "Fields!Item_No.Value", "Fields!Item_Nope.Value"), encoding="utf-8")
    res = rdl.compare(str(a), str(b))
    assert "field-ref" in str(res)


def test_a_sysname_variable_is_declared_not_a_missing_parameter():
    from app import rdl
    sql = "DECLARE @db sysname = N'NAVX'; DECLARE @ver rowversion; SELECT @db, @ver, @P_Start"
    declared = {x.lower() for x in rdl.SQL_DECLARED.findall(sql)}
    assert {"db", "ver"} <= declared and "p_start" not in declared


def test_a_parameter_cast_inside_a_declare_is_used_not_declared():
    from app import rdl
    sql = ("DECLARE @List nvarchar(max) = ',' + CAST(@P_X AS nvarchar(max)) + ','; "
           "DECLARE @d AS date = TRY_CAST( @P_Day as date); SELECT * FROM T WHERE CHARINDEX(',' + Code + ',', @List) > 0")
    assert rdl.declared_vars(sql) == {"list", "d"}
