"""Tests for the remediation verifier.

Runs a real headless browser but stubs Gemini, so it is deterministic and
free. Includes deliberate-break cases -- a verifier that never fails isn't a
verifier.

    python tests/test_audit.py
"""

import os
import subprocess
import sys
import time
import types

# Tests live in tests/ but import the package from the project root, so put the
# root on sys.path before anything else. Works no matter where you run from.
PROJECT_DIR = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
sys.path.insert(0, PROJECT_DIR)


_ai_stub = types.ModuleType("ai_helper")
_ai_stub.propose_accessible_color = lambda fg, bg: None  # force the deterministic path
_ai_stub.generate_alt_text = lambda src: "a stubbed description"
_ai_stub.generate_field_label = lambda inp, label="": "Stub Label"
sys.modules["src.ai_helper"] = _ai_stub
sys.modules["ai_helper"] = _ai_stub

from bs4 import BeautifulSoup                                                           # noqa: E402
from src import runstore, verifier                                                      # noqa: E402
from src.page_fixer import PageRemediator, assign_element_ids, clean_element_ids        # noqa: E402

SERVER_PORT = 8791
# Served from the project root, not templates/: the fixture's images live at
# ../DemoImages, so serving templates/ would 404 them -- and a broken image
# renders at 16px without alt text but expands to fit it once alt is added,
# which is a real (but fixture-induced) layout change.
TEMPLATES_BASE_URL = f"http://localhost:{SERVER_PORT}/templates"
PASS_COUNT, FAIL_COUNT = 0, 0


def assert_case(label, condition, info=""):
    global PASS_COUNT, FAIL_COUNT
    if condition:
        PASS_COUNT += 1
        print(f"  PASS  {label}")
    else:
        FAIL_COUNT += 1
        print(f"  FAIL  {label}   {info}")


def build_stamped_soup(markup):
    doc = BeautifulSoup(markup, "html.parser")
    assign_element_ids(doc)
    return doc


def run_audit(before_doc, after_doc, modified_ids=()):
    return verifier.execute_verification(
        f"{TEMPLATES_BASE_URL}/sample_page.html", str(before_doc), str(after_doc), modified_ids
    )


def find_check(summary_obj, check_name):
    return next(c for c in summary_obj.checks if c.name == check_name)


# ---------------------------------------------------------------------------
print("\n[1] run store")

sid = runstore.create_session_id()
runstore.persist_session(sid, "<p>before</p>", "<p>after</p>",
                         {"url": "http://x/", "modified_ids": ["3", "7"]})
restored = runstore.fetch_session(sid)
assert_case("round-trips a run", restored is not None and restored[0] == "<p>before</p>")
assert_case("meta survives", restored[2]["modified_ids"] == ["3", "7"], restored[2])
assert_case("unknown id returns None", runstore.fetch_session("deadbeef") is None)
assert_case("empty id returns None", runstore.fetch_session("") is None)
assert_case("path traversal refused on load", runstore.fetch_session("../../etc") is None)
try:
    runstore.persist_session("../evil", "a", "b", {})
    _blocked = False
except ValueError:
    _blocked = True
assert_case("path traversal refused on save", _blocked)

print("\n[2] identity stamping")

doc = build_stamped_soup("<html><body><div><p>hi</p></div></body></html>")
stamped_ids = [el.get("data-aai-id") for el in doc.find_all(True)]
assert_case("every element stamped", all(i is not None for i in stamped_ids), stamped_ids)
assert_case("ids are unique", len(set(stamped_ids)) == len(stamped_ids))
clean_element_ids(doc)
assert_case("clean_element_ids removes them",
            all(el.get("data-aai-id") is None for el in doc.find_all(True)))

print("\n[3] helpers")

Node = verifier.NodeMetrics
sample_nodes = [
    Node("1", None, False, "DIV", 0, 0, 10, 10, "rgb(0,0,0)", "rgb(255,255,255)", 16, 400, True, False),
    Node("2", "1", False, "P", 0, 0, 10, 10, "rgb(0,0,0)", "rgb(255,255,255)", 16, 400, True, True),
    Node(None, "2", True, "LABEL", 0, 0, 5, 5, "rgb(0,0,0)", "rgb(255,255,255)", 16, 400, True, True),
]
assert_case("insertion ancestors walk up the whole chain",
            verifier._find_inserted_ancestors(sample_nodes) == {"1", "2"},
            verifier._find_inserted_ancestors(sample_nodes))
assert_case("descendants of a modified id are excluded",
            verifier._expand_with_children({"1"}, sample_nodes) == {"1", "2"},
            verifier._expand_with_children({"1"}, sample_nodes))

large_node = Node("9", None, False, "H1", 0, 0, 9, 9, "", "", 30, 400, True, True)
bold_node = Node("9", None, False, "H1", 0, 0, 9, 9, "", "", 19, 700, True, True)
regular_node = Node("9", None, False, "P", 0, 0, 9, 9, "", "", 16, 400, True, True)
assert_case("large text uses the 3:1 threshold", verifier._required_contrast_for_node(large_node) == 3.0)
assert_case("bold 19px uses 3:1", verifier._required_contrast_for_node(bold_node) == 3.0)
assert_case("normal text uses 4.5:1", verifier._required_contrast_for_node(regular_node) == 4.5)

print("\n[4] live capture on the demo fixture (real browser)")

http_proc = subprocess.Popen(
    [sys.executable, "-m", "http.server", str(SERVER_PORT)],
    cwd=PROJECT_DIR,  # serve the project root: the fixture's images are at ../DemoImages
    stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL,
)
time.sleep(2)

try:
    outcome = PageRemediator().process_url(f"{TEMPLATES_BASE_URL}/sample_page.html")
    fixed_markup = str(outcome.soup)
    summary = verifier.execute_verification(
        outcome.url, outcome.html_before, fixed_markup, outcome.modified_ids
    )

    print("\n" + summary.as_text() + "\n")

    assert_case("capture succeeded", summary.error is None, summary.error)
    assert_case("all six checks ran", len(summary.checks) == 6,
                [c.name for c in summary.checks])

    cov_step = find_check(summary, "Coverage")
    assert_case("coverage: alt 0/4 -> 4/4", "alt 0/4 -> 4/4" in cov_step.summary, cov_step.summary)
    assert_case("coverage: labels 2/4 -> 4/4", "labels 2/4 -> 4/4" in cov_step.summary, cov_step.summary)
    assert_case("coverage passes", cov_step.passed)

    assert_case("visibility passes (nothing lost)", find_check(summary, "Visibility").passed,
                find_check(summary, "Visibility").summary)
    assert_case("layout passes (insertion ancestors exempt from height)",
                find_check(summary, "Layout").passed, find_check(summary, "Layout").summary)
    assert_case("colour passes (no unintended changes)", find_check(summary, "Colour").passed,
                find_check(summary, "Colour").summary)
    assert_case("contrast passes now that COLOR_FIX_PLAN landed",
                find_check(summary, "Contrast").passed, find_check(summary, "Contrast").summary)
    assert_case("pixels within tolerance", find_check(summary, "Pixels").passed,
                find_check(summary, "Pixels").summary)
    assert_case("overall verdict is PASS", summary.verdict == "PASS", summary.verdict)

    print("\n[5] deliberate breaks — a verifier that never fails isn't a verifier")

    baseline_html = outcome.html_before

    # B: hide an element
    tampered = build_stamped_soup(baseline_html)
    tampered.find("h1")["style"] = "display:none"
    res = run_audit(build_stamped_soup(baseline_html), tampered)
    assert_case("B fails when an element is hidden", not find_check(res, "Visibility").passed,
                find_check(res, "Visibility").summary)
    assert_case("...and the verdict is BROKEN", res.verdict == "BROKEN", res.verdict)

    # B: remove an element outright
    tampered = build_stamped_soup(baseline_html)
    tampered.find("h1").decompose()
    res = run_audit(build_stamped_soup(baseline_html), tampered)
    assert_case("B fails when an element is removed", not find_check(res, "Visibility").passed)

    # A: change a width
    tampered = build_stamped_soup(baseline_html)
    tampered.find("h1")["style"] = "width:80px;display:block"
    res = run_audit(build_stamped_soup(baseline_html), tampered)
    assert_case("A fails when a width changes", not find_check(res, "Layout").passed,
                find_check(res, "Layout").summary)

    # D: recolour something not in modified_ids
    tampered = build_stamped_soup(baseline_html)
    target_h1 = tampered.find("h1")
    target_h1["style"] = "color:#c0ffee"
    res = run_audit(build_stamped_soup(baseline_html), tampered, modified_ids=[])
    assert_case("D fails on an unattributed colour change", not find_check(res, "Colour").passed,
                find_check(res, "Colour").summary)

    # D: same change, but declared -> must pass
    res = run_audit(build_stamped_soup(baseline_html), tampered, modified_ids=[target_h1.get("data-aai-id")])
    assert_case("D passes when the change is declared", find_check(res, "Colour").passed,
                find_check(res, "Colour").summary)

    # C: introduce a contrast failure
    tampered = build_stamped_soup(baseline_html)
    tampered.find("h1")["style"] = "color:#777;background:#888"
    res = run_audit(build_stamped_soup(baseline_html), tampered, modified_ids=[])
    assert_case("C fails on a contrast regression", not find_check(res, "Contrast").passed,
                find_check(res, "Contrast").summary)

    # E: strip an alt attribute
    prev_doc = build_stamped_soup(baseline_html)
    for img in prev_doc.find_all("img"):
        img["alt"] = "described"
    next_doc = build_stamped_soup(str(prev_doc))
    del next_doc.find("img")["alt"]
    res = run_audit(prev_doc, next_doc)
    assert_case("E fails when alt coverage drops", not find_check(res, "Coverage").passed,
                find_check(res, "Coverage").summary)

    print("\n[6] verdict tiering")

    def build_summary(**flags):
        s = verifier.VerificationSummary()
        s.checks = [
            verifier.AuditStepResult("Layout", flags.get("layout", True), "", [], "blocking"),
            verifier.AuditStepResult("Contrast", flags.get("contrast", True), "", [], "objective"),
            verifier.AuditStepResult("Pixels", flags.get("pixels", True), "", [], "advisory"),
        ]
        return s

    assert_case("all pass -> PASS", build_summary().verdict == "PASS")
    assert_case("advisory only -> REVIEW", build_summary(pixels=False).verdict == "REVIEW")
    assert_case("objective -> INCOMPLETE", build_summary(contrast=False).verdict == "INCOMPLETE")
    assert_case("blocking -> BROKEN", build_summary(layout=False).verdict == "BROKEN")
    assert_case("blocking outranks objective",
                build_summary(layout=False, contrast=False).verdict == "BROKEN")
    assert_case("no blended score: one good check can't mask a fatal one",
                build_summary(layout=False, contrast=True, pixels=True).verdict == "BROKEN")

    print("\n[7] graceful degradation")

    original_render = verifier.render_and_snapshot
    verifier.render_and_snapshot = lambda *a, **k: (_ for _ in ()).throw(
        verifier.RenderFailure("no browser"))
    res = run_audit(build_stamped_soup(baseline_html), build_stamped_soup(baseline_html))
    verifier.render_and_snapshot = original_render
    assert_case("capture failure yields ERROR, not a false PASS", res.verdict == "ERROR", res.verdict)
    assert_case("...but coverage still reported", any(c.name == "Coverage" for c in res.checks))
    assert_case("...and the error is surfaced", bool(res.error), res.error)

finally:
    http_proc.terminate()
    http_proc.wait(timeout=5)

print("\n" + "=" * 62)
print(f"  {PASS_COUNT} passed, {FAIL_COUNT} failed")
print("=" * 62)
sys.exit(1 if FAIL_COUNT else 0)