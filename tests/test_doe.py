import doe

PAGE = """<td><p><strong>2026</strong></p></td><td><ul><li>December</li><li><ul>
<li><a href="https://x.test/a.pdf?p=1&amp;q=2" target="_blank">December 1 to 7</a></li>
<li><a href="https://x.test/b.pdf">December 8 to 14</a></li></ul></li><li>November</li><li><ul>
<li><a href="https://x.test/c.pdf">October 27 to November 2</a></li></ul></li></ul></td>
<td><p><strong>2025</strong></p></td><td><ul><li><a href="https://x.test/d.pdf">December 29 to January 4</a></li></ul></td>"""

TEXT = """RON 91 65.10 71.20 70.20 70.40 60.10 - 71.20 65.10
DIESEL 81.20 84.00 84.25 85.30 81.20 - 85.30 85.30
DIESEL PLUS 86.20 86.20 86.20 - 86.20 #N/A
KEROSENE #N/A
RON 91 66.00 68.00 66.00 - 68.00 #N/A
DIESEL 80.00 82.00 80.00 - 82.00 82.00
Price Monitoring of Liquid Fuels
(For the week of December 8-14, 2026)
Date of Monitoring: December 8-11, 2026
"""


def test_list_reports_newest_first_with_years():
    r = doe.list_reports(PAGE)
    assert [x["start"] for x in r] == ["2026-12-08", "2026-12-01", "2026-10-27", "2024-12-29"]
    assert r[1]["url"] == "https://x.test/a.pdf?p=1&q=2"
    assert r[0]["end"] == "2026-12-14" and r[2]["end"] == "2026-11-02"


def test_parse_report_averages_brand_prices_across_cities():
    p = doe.parse_report(TEXT)
    assert p["week_label"] == "December 8-14, 2026" and p["monitored"] == "December 8-11, 2026"
    d = p["products"]["DIESEL"]
    assert d["average"] == 82.79 and d["low"] == 80.0 and d["high"] == 85.3
    assert d["common"] == 83.65 and d["cities"] == 2
    g = p["products"]["RON 91"]
    assert g["average"] == 68.48 and g["common"] == 65.10
    assert "KEROSENE" not in p["products"]
