"""Offline tests for the colour-contrast remediation.

Gemini is stubbed out, so the suite is deterministic, free, and needs no API
key or network. Run with:  python tests/test_contrast.py
"""

import os
import sys
import types

# Tests live in tests/ but import the package from the project root, so put the
# root on sys.path before anything else. Works no matter where you run from.
PROJECT_DIR = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
sys.path.insert(0, PROJECT_DIR)


# --- stub ai_helper before color_checker imports it -------------------------
_ai_stub = types.ModuleType("ai_helper")
_ai_stub.recorded_calls = []
_ai_stub.mock_reply = None  # what the fake model "returns"


def _propose_accessible_color(fg_hex, bg_hex):
    _ai_stub.recorded_calls.append((fg_hex, bg_hex))
    return _ai_stub.mock_reply


_ai_stub.propose_accessible_color = _propose_accessible_color
# color_checker does `from .ai_helper import ...`, which resolves to the
# absolute name src.ai_helper -- so that is the key to stub.
sys.modules["src.ai_helper"] = _ai_stub
sys.modules["ai_helper"] = _ai_stub

from bs4 import BeautifulSoup                     # noqa: E402
from src import color_checker as cc             # noqa: E402

PASS_COUNT, FAIL_COUNT = 0, 0


def assert_case(label, condition, info=""):
    global PASS_COUNT, FAIL_COUNT
    if condition:
        PASS_COUNT += 1
        print(f"  PASS  {label}")
    else:
        FAIL_COUNT += 1
        print(f"  FAIL  {label}   {info}")


def make_soup(markup):
    return BeautifulSoup(markup, "html.parser")


def get_ratio(fg_color, bg_color):
    return cc.measure_contrast_ratio(fg_color, bg_color)


# ---------------------------------------------------------------------------
print("\n[1] colour parsing — named colours were the hidden blocker")

assert_case("named colour resolves", cc.parse_css_color("cadetblue") == (95, 158, 160),
            cc.parse_css_color("cadetblue"))
assert_case("short hex resolves", cc.parse_css_color("#00f") == (0, 0, 255))
assert_case("rgb() resolves", cc.parse_css_color("rgb(255, 0, 0)") == (255, 0, 0))
assert_case("!important stripped", cc.parse_css_color("black !important") == (0, 0, 0))
assert_case("transparent -> None", cc.parse_css_color("transparent") is None)
assert_case("inherit -> None", cc.parse_css_color("inherit") is None)
assert_case("currentColor -> None", cc.parse_css_color("currentColor") is None)
assert_case("zero-alpha rgba -> None", cc.parse_css_color("rgba(0,0,0,0)") is None)
assert_case("garbage -> None", cc.parse_css_color("no-repeat") is None)
assert_case("None -> None", cc.parse_css_color(None) is None)

print("\n[2] contrast maths")

assert_case("black on white is 21:1", abs(cc.measure_contrast_ratio("black", "white") - 21.0) < 0.01,
            cc.measure_contrast_ratio("black", "white"))
assert_case("identical colours are 1:1", abs(cc.measure_contrast_ratio("#123456", "#123456") - 1.0) < 0.01)
aqua_cadet_ratio = cc.measure_contrast_ratio("cadetblue", "aqua")
assert_case("demo #low_contrast_box pair is ~2.4:1 (was 1.0 before the fix)",
            2.3 < aqua_cadet_ratio < 2.5, f"got {aqua_cadet_ratio}")
assert_case("unresolvable returns None (not a fake 0.5)",
            cc.measure_contrast_ratio("transparent", "white") is None)

print("\n[3] deterministic fallback always clears 4.5:1")

lowest_ratio = 99.0
for red in range(0, 256, 15):
    for green in range(0, 256, 15):
        for blue in range(0, 256, 15):
            bg_tuple = (red, green, blue)
            fixed_hex = cc._fallback_accessible_color((128, 128, 128), bg_tuple, cc.CONTRAST_AA_STANDARD)
            measured = cc.measure_contrast_ratio(fixed_hex, cc._rgb_to_hex(bg_tuple))
            lowest_ratio = min(lowest_ratio, measured)
assert_case("every background reaches >= 4.5:1", lowest_ratio >= cc.CONTRAST_AA_STANDARD,
            f"worst was {lowest_ratio:.3f}")
print(f"        (worst case across 5,832 backgrounds: {lowest_ratio:.2f}:1)")

print("\n[4] find_compliant_text_color — verify the model, then fall back")

cc.clear_color_budget()
_ai_stub.recorded_calls.clear()
_ai_stub.mock_reply = "#ffffff"  # a good suggestion
picked = cc.find_compliant_text_color("#00f", "#000")
assert_case("accepts a passing suggestion", picked == "#ffffff", picked)

cc.clear_color_budget()
_ai_stub.mock_reply = "#0000ee"  # still fails on black
picked = cc.find_compliant_text_color("#00f", "#000")
assert_case("rejects a failing suggestion", picked != "#0000ee", picked)
assert_case("...and the fallback passes", cc.measure_contrast_ratio(picked, "#000") >= 4.5)

cc.clear_color_budget()
_ai_stub.mock_reply = "not a colour at all"
picked = cc.find_compliant_text_color("#00f", "#000")
assert_case("survives an unparseable suggestion", cc.measure_contrast_ratio(picked, "#000") >= 4.5)

cc.clear_color_budget()
_ai_stub.mock_reply = None  # API failure
picked = cc.find_compliant_text_color("#00f", "#000")
assert_case("survives a total API failure", cc.measure_contrast_ratio(picked, "#000") >= 4.5)

cc.clear_color_budget()
_ai_stub.mock_reply = "#ffffff"
_ai_stub.recorded_calls.clear()
for _ in range(30):
    cc.find_compliant_text_color("#00f", "#000")
assert_case("cache collapses 30 identical pairs to 1 call",
            len(_ai_stub.recorded_calls) == 1, f"{len(_ai_stub.recorded_calls)} calls")

cc.clear_color_budget()
_ai_stub.recorded_calls.clear()
for idx in range(40):  # 40 distinct pairs
    cc.find_compliant_text_color(f"#0000{idx:02x}", "#000")
assert_case(f"call budget caps at {cc.MAX_AI_REQUESTS}",
            len(_ai_stub.recorded_calls) == cc.MAX_AI_REQUESTS, f"{len(_ai_stub.recorded_calls)} calls")

print("\n[5] inline styles")

cc.clear_color_budget()
_ai_stub.mock_reply = None  # force deterministic everywhere
audit_log = []
doc = make_soup('<h2 style="background-color: #000; color: #00f; padding: 2em">line-1</h2>')
cc.remediate_inline_styles(doc, audit_log)
heading = doc.find("h2")
assert_case("blue-on-black was fixed", "#00f" not in heading["style"].lower(), heading["style"])
assert_case("...to a passing colour",
            cc.measure_contrast_ratio(cc.cssutils.parseStyle(heading["style"]).getPropertyValue("color"),
                                      "#000") >= 4.5)
assert_case("padding survived (whole-attribute bug fixed)", "padding" in heading["style"], heading["style"])
assert_case("report has one entry", len(audit_log) == 1, audit_log)

audit_log = []
doc = make_soup('<h2 style="background-color: black">line-2</h2>')
cc.remediate_inline_styles(doc, audit_log)
heading = doc.find("h2")
updated_fg = cc.cssutils.parseStyle(heading["style"]).getPropertyValue("color")
assert_case("line-2 (bg only, inherited black text) was fixed", bool(updated_fg), heading["style"])
assert_case("...to a passing colour", cc.measure_contrast_ratio(updated_fg, "black") >= 4.5)

audit_log = []
doc = make_soup('<div style="background:black"><h2 style="color:#111">deep</h2></div>')
cc.remediate_inline_styles(doc, audit_log)
updated_fg = cc.cssutils.parseStyle(doc.find("h2")["style"]).getPropertyValue("color")
assert_case("ancestor background walk works", cc.measure_contrast_ratio(updated_fg, "black") >= 4.5, updated_fg)
assert_case("`background:` shorthand was understood", len(audit_log) >= 1)

audit_log = []
doc = make_soup('<p style="color:#000; background:#fff">fine</p>')
cc.remediate_inline_styles(doc, audit_log)
assert_case("passing pair is left alone", audit_log == [], audit_log)

audit_log = []
doc = make_soup('<p style="padding:4px">no colours</p>')
cc.remediate_inline_styles(doc, audit_log)
assert_case("element with no colour declarations is skipped", audit_log == [])

print("\n[6] presentational attributes")

audit_log = []
doc = make_soup('<body bgcolor="#000000" text="#0000ff"><p>hi</p></body>')
cc.remediate_legacy_attributes(doc, audit_log)
body_tag = doc.find("body")
assert_case("body text= fixed against bgcolor=", cc.measure_contrast_ratio(body_tag["text"], "#000000") >= 4.5,
            body_tag["text"])
assert_case("bgcolor left untouched", body_tag["bgcolor"] == "#000000")
assert_case("no inline style was introduced (cascade preserved)",
            body_tag.get("style") is None, body_tag.get("style"))

audit_log = []
doc = make_soup('<body bgcolor="black"><font color="#222">dim</font></body>')
cc.remediate_legacy_attributes(doc, audit_log)
assert_case("<font color> fixed against ancestor bgcolor",
            cc.measure_contrast_ratio(doc.find("font")["color"], "black") >= 4.5, doc.find("font")["color"])

audit_log = []
doc = make_soup('<body bgcolor="white" text="black"></body>')
cc.remediate_legacy_attributes(doc, audit_log)
assert_case("passing attribute pair left alone", audit_log == [], audit_log)

print("\n[7] <style> blocks")

cc.clear_color_budget()
audit_log = []
sample_css = "#low_contrast_box{background-color:aqua;color:cadetblue}\n.banner-bg{background:url('img/x.png') no-repeat}"
doc = make_soup(f"<style>{sample_css}</style>")
cc.remediate_embedded_styles(doc, "https://example.com/assets/page.html", audit_log)
rendered_css = doc.find("style").string
assert_case("aqua/cadetblue rule was fixed", "cadetblue" not in rendered_css, rendered_css)
assert_case("report names the selector",
            any(e["target"] == "#low_contrast_box" for e in audit_log), audit_log)
assert_case("ratio_before ~2.4 recorded",
            any(2.3 < (e["ratio_before"] or 0) < 2.5 for e in audit_log), audit_log)
assert_case("ratio_after clears 4.5",
            all((e["ratio_after"] or 0) >= 4.5 for e in audit_log), audit_log)
assert_case("url() absolutised against the page",
            "https://example.com/assets/img/x.png" in rendered_css, rendered_css)
assert_case("selector '>' not HTML-escaped", "&gt;" not in rendered_css)

print("\n[8] external <link> stylesheets")


class MockHttpResponse:
    def __init__(self, body_text):
        self.text = body_text
        self.content = body_text.encode()

    def raise_for_status(self):
        pass


requested_urls = []


def mock_http_get(target_url, timeout=None):
    requested_urls.append(target_url)
    if target_url.endswith("bad.css"):
        return MockHttpResponse("#low_contrast_box{background-color:aqua;color:cadetblue}"
                                ".h{background:url('img/hero.png')}")
    if target_url.endswith("good.css"):
        return MockHttpResponse("p{color:#000;background-color:#fff}")
    raise cc.requests.RequestException("404")


cc.requests.get = mock_http_get

cc.clear_color_budget()
audit_log, requested_urls[:] = [], []
doc = make_soup('<link rel="stylesheet" href="css/bad.css">'
                '<link rel="stylesheet" href="css/good.css">'
                '<link rel="stylesheet" href="css/missing.css">'
                '<link rel="icon" href="favicon.ico">')
cc.remediate_external_stylesheets(doc, "https://example.com/page.html", audit_log)

assert_case("per-sheet URL used for the fetch",
            "https://example.com/css/bad.css" in requested_urls, requested_urls)
assert_case("non-stylesheet <link rel=icon> skipped",
            not any("favicon" in u for u in requested_urls), requested_urls)
assert_case("modified sheet was inlined",
            doc.find("style") is not None and "cadetblue" not in doc.find("style").string)
assert_case("url() resolved against the SHEET, not the page",
            "https://example.com/css/img/hero.png" in doc.find("style").string,
            doc.find("style").string)
assert_case("unmodified sheet stays a <link>",
            any(l.get("href", "").endswith("good.css") for l in doc.find_all("link")),
            [l.get("href") for l in doc.find_all("link")])
assert_case("unreachable sheet leaves its <link> intact",
            any(l.get("href", "").endswith("missing.css") for l in doc.find_all("link")))
assert_case("<link rel=icon> untouched",
            any(l.get("href") == "favicon.ico" for l in doc.find_all("link")))

print("\n[9] fix_page_contrast end-to-end on the demo fixture")

cc.clear_color_budget()


def mock_fixture_get(target_url, timeout=None):
    return MockHttpResponse("#low_contrast_box{background-color:aqua;color:cadetblue}")


cc.requests.get = mock_fixture_get

sample_markup = """<html><head>
<link rel="stylesheet" href="test_styles.css">
</head><body>
<div><h2 style="background-color: #000; color: #00f;">line-1</h2></div>
<div><h2 style="background-color: black;">line-2</h2></div>
<div><h2 id="low_contrast_box">line-3</h2></div>
<div><h2 id="sample_heading_4">line-4</h2></div>
</body></html>"""

doc = make_soup(sample_markup)
found_issues = cc.fix_page_contrast("http://localhost:8000/sample_page.html", doc)
issue_sources = {e["source"] for e in found_issues}

assert_case("returned a real report (was always [] before)", len(found_issues) >= 3, len(found_issues))
assert_case("inline failures detected", "inline" in issue_sources, issue_sources)
assert_case("stylesheet failure detected", "stylesheet" in issue_sources, issue_sources)
assert_case("every emitted colour passes 4.5:1",
            all((e["ratio_after"] or 0) >= 4.5 for e in found_issues),
            [(e["target"], e["ratio_after"]) for e in found_issues])
assert_case("every fix was a genuine improvement",
            all(e["ratio_after"] > e["ratio_before"] for e in found_issues))
assert_case("#low_contrast_box (2.4:1, stylesheet-only) is now fixed — the case the old code could never see",
            any(e["target"] == "#low_contrast_box" for e in found_issues), [e["target"] for e in found_issues])


print("")
print("[10] the four-source fixture (templates/sample_sources.html)")

SAMPLE_FIXTURE_URL = "http://example.com/templates/sample_sources.html"
_sample_css_text = open(os.path.join(PROJECT_DIR, "templates", "sample_theme.css"), encoding="utf-8").read()


def mock_sample_fetch(target_url, timeout=None):
    if target_url.endswith("sample_theme.css"):
        return MockHttpResponse(_sample_css_text)
    raise cc.requests.RequestException("404")


cc.requests.get = mock_sample_fetch
cc.clear_color_budget()
_ai_stub.mock_reply = None  # deterministic path only

with open(os.path.join(PROJECT_DIR, "templates", "sample_sources.html"), encoding="utf-8") as fh:
    sample_doc = make_soup(fh.read())
sample_issues = cc.fix_page_contrast(SAMPLE_FIXTURE_URL, sample_doc)
grouped_by_source = {}
for e in sample_issues:
    grouped_by_source.setdefault(e["source"], []).append(e)

for src_key, desc_label in (("inline", "1. inline style"), ("attribute", "2. legacy attribute"),
                            ("style-block", "3. <style> block"), ("stylesheet", "4. external sheet")):
    assert_case("fixture exercises " + desc_label, src_key in grouped_by_source, sorted(grouped_by_source))

assert_case("fixture: every emitted colour passes 4.5:1",
            all(e["ratio_after"] >= 4.5 for e in sample_issues),
            [(e["target"], e["ratio_after"]) for e in sample_issues])
assert_case("fixture: every fix is a genuine improvement",
            all(e["ratio_after"] > e["ratio_before"] for e in sample_issues))
assert_case("fixture: inline padding survived",
            "padding" in sample_doc.find("h2")["style"], sample_doc.find("h2")["style"])
assert_case("fixture: bgcolor left untouched",
            sample_doc.find("body")["bgcolor"] == "#000000")
assert_case("fixture: no inline style added to <body> (cascade preserved)",
            sample_doc.find("body").get("style") is None)
assert_case("fixture: external sheet inlined",
            sample_doc.find("link", rel="stylesheet") is None)
assert_case("fixture: url() absolutised against the SHEET",
            "http://example.com/templates/img/hero.png" in str(sample_doc),
            "url() not rewritten")

print("\n" + "=" * 62)
print(f"  {PASS_COUNT} passed, {FAIL_COUNT} failed")
print("=" * 62)
sys.exit(1 if FAIL_COUNT else 0)