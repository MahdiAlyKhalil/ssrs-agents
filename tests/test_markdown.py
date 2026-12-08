"""app/markdown.py: agent text renders as formatted HTML and can never inject markup or script links."""
import pytest

from app.markdown import render


def test_the_reported_case_renders_bold():
    html = render("- **Division:** it comes from the item category, so a Division and an Item Category filter "
                  "will work together.")
    assert "<ul><li><strong>Division:</strong> it comes from the item category" in html
    assert "**" not in html


@pytest.mark.parametrize("src,needle", [
    ("**bold** and __also bold__", "<strong>bold</strong> and <strong>also bold</strong>"),
    ("*italic* and _italic_", "<em>italic</em> and <em>italic</em>"),
    ("~~gone~~", "<del>gone</del>"),
    ("run `validate_rdl` now", "<code>validate_rdl</code>"),
    ("### What it shows", '<div class="h h3">What it shows</div>'),
    ("1. one\n2. two", "<ol><li>one</li><li>two</li></ol>"),
    ("3. three\n4. four", '<ol start="3">'),
    ("- a\n  - nested\n- b", "<ul><li>a<ul><li>nested</li></ul></li><li>b</li></ul>"),
    ("> quoted", "<blockquote><p>quoted</p></blockquote>"),
    ("line one\nline two", "<p>line one<br>line two</p>"),
    ("a\n\n---\n\nb", "<hr>"),
    ("[report](https://reports.invalid/x)", '<a href="https://reports.invalid/x" target="_blank" rel="noopener">report</a>'),
    ("see https://reports.invalid/a_b_c.", '<a href="https://reports.invalid/a_b_c"'),
    ("```sql\nSELECT 1 * 2\n```", '<pre class="code">SELECT 1 * 2</pre>'),
])
def test_formatting(src, needle):
    assert needle in render(src)


def test_table_with_numbers_right_aligned():
    html = render("| Division | Value |\n|---|---:|\n| Apparel | 12,480,300 |\n| Shoes | 46.1% |")
    assert "<table>" in html and "<th>Division</th>" in html
    assert '<td style="text-align:right">12,480,300</td>' in html
    assert '<td style="text-align:right">46.1%</td>' in html


def test_snake_case_and_maths_are_left_alone():
    html = render("use P_Company_Path and 2 * 3 * 4 = 24")
    assert "<em>" not in html and "P_Company_Path" in html


def test_no_formatting_inside_code():
    assert "<strong>" not in render("`**not bold**`")
    assert "<strong>" not in render("```\n**not bold**\n```")


@pytest.mark.parametrize("evil", [
    "<script>alert(1)</script>",
    "<img src=x onerror=alert(1)>",
    "**<b onmouseover=alert(1)>x</b>**",
    "| <script>x</script> | a |\n|---|---|\n| <iframe> | b |",
    "- <svg onload=alert(1)>",
    "```\n</pre><script>alert(1)</script>\n```",
])
def test_html_is_escaped(evil):
    html = render(evil)
    assert "<script" not in html and "<img" not in html and "<iframe" not in html and "<svg" not in html
    assert "<b " not in html


@pytest.mark.parametrize("url", ["javascript:alert(1)", "data:text/html,x", "vbscript:x", "//evil.example/x"])
def test_only_http_and_site_links(url):
    html = render(f"[click]({url})")
    assert "<a " not in html


def test_quotes_in_links_cannot_break_out():
    html = render('[x](https://a.invalid/"onmouseover="alert(1))')
    assert 'onmouseover="' not in html


def test_empty_and_none():
    assert render("") == "" and render(None) == ""
