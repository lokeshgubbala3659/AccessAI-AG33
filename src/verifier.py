"""Verify a remediation: did the fix work, and did anything else move?

Compares *properties per element*, not pixels per page: geometry,
visibility, computed colour, contrast, and coverage, matched by the
`data-aai-id` stamped on every element before any fixer ran.
"""

import io
import re
from dataclasses import dataclass, field

import numpy as np
from PIL import Image

from .color_checker import measure_contrast_ratio

SCREEN_DIMENSIONS = {"width": 1280, "height": 720}
SIZE_TOLERANCE_PX = 1.0         # px; sub-pixel font rendering is not a layout break
PIXEL_DIFF_THRESHOLD = 1.0      # % mean absolute difference per element
MIN_CROP_AREA = 400             # px^2; below this a crop is too small to judge
MAX_EVALUATED_NODES = 300       # cap the per-crop pass on huge pages
BROWSER_TIMEOUT_MS = 20000      # ms

LARGE_FONT_PX = 24.0            # WCAG "large text": >=24px, or >=18.66px at weight >=700
LARGE_BOLD_FONT_PX = 18.66
WCAG_NORMAL_THRESHOLD = 4.5
WCAG_LARGE_THRESHOLD = 3.0

# Disables animation so two captures of the same markup are identical.
FREEZE_ANIMATIONS_CSS = (
    "*,*::before,*::after{animation:none!important;"
    "transition:none!important;caret-color:transparent!important}"
)

DOM_INSPECT_SCRIPT = """
() => {
  const effectiveBg = el => {
    for (let n = el; n; n = n.parentElement) {
      const c = getComputedStyle(n).backgroundColor;
      if (c && c !== 'rgba(0, 0, 0, 0)' && c !== 'transparent') return c;
    }
    return 'rgb(255, 255, 255)';          // the browser's canvas default
  };
  const hasDirectText = el =>
    [...el.childNodes].some(n => n.nodeType === 3 && n.textContent.trim());
  const stampedParent = el => {
    for (let n = el.parentElement; n; n = n.parentElement) {
      if (n.dataset.aaiId !== undefined) return n.dataset.aaiId;
    }
    return null;
  };

  return [...document.querySelectorAll('*')].map(el => {
    const r = el.getBoundingClientRect();
    const s = getComputedStyle(el);
    return {
      id: el.dataset.aaiId ?? null,
      parent_id: stampedParent(el),
      is_new: el.dataset.aaiNew === '1',
      tag: el.tagName,
      x: r.x + scrollX, y: r.y + scrollY, w: r.width, h: r.height,
      fg: s.color, bg: effectiveBg(el),
      font_size: parseFloat(s.fontSize) || 0,
      font_weight: parseInt(s.fontWeight) || 400,
      visible: s.display !== 'none' && s.visibility !== 'hidden'
               && parseFloat(s.opacity) > 0 && r.width > 0 && r.height > 0,
      has_text: hasDirectText(el)
    };
  });
}
"""


class RenderFailure(RuntimeError):
    """Raised when the browser could not render both versions."""


@dataclass
class NodeMetrics:
    id: str
    parent_id: str
    is_new: bool
    tag: str
    x: float
    y: float
    w: float
    h: float
    fg: str
    bg: str
    font_size: float
    font_weight: int
    visible: bool
    has_text: bool

    @classmethod
    def from_payload(cls, data):
        return cls(**data)


@dataclass
class AuditStepResult:
    name: str
    passed: bool
    summary: str
    details: list = field(default_factory=list)
    tier: str = "blocking"  # blocking | objective | advisory


@dataclass
class VerificationSummary:
    checks: list = field(default_factory=list)
    error: str = None

    @property
    def verdict(self):
        if self.error:
            return "ERROR"
        for tier_name, status_label in (("blocking", "BROKEN"),
                                        ("objective", "INCOMPLETE"),
                                        ("advisory", "REVIEW")):
            if any(not item.passed for item in self.checks if item.tier == tier_name):
                return status_label
        return "PASS"

    def as_text(self):
        header = f"VERDICT: {self.verdict}"
        if self.error:
            return f"{header}\n{self.error}"
        lines = "\n".join(
            f"{'PASS' if item.passed else 'FAIL'}  {item.name:<12} {item.summary}"
            for item in self.checks
        )
        return f"{header}\n\n{lines}"

    def as_dict(self):
        return {
            "verdict": self.verdict,
            "error": self.error,
            "checks": [
                {"name": item.name, "passed": item.passed, "summary": item.summary,
                 "details": item.details, "tier": item.tier}
                for item in self.checks
            ],
        }


# --- Phase 2: capture -------------------------------------------------------

def render_and_snapshot(page_url, initial_html, fixed_html):
    """Render both versions and snapshot them."""
    try:
        from playwright.sync_api import sync_playwright
    except ImportError as err:
        raise RenderFailure(f"Playwright is not installed: {err}") from err

    try:
        with sync_playwright() as pw:
            browser = pw.chromium.launch(headless=True)
            try:
                ctx = browser.new_context(
                    viewport=SCREEN_DIMENSIONS,
                    device_scale_factor=1,
                )
                tab = ctx.new_page()
                tab.set_default_timeout(BROWSER_TIMEOUT_MS)

                try:
                    tab.goto(page_url, wait_until="domcontentloaded", timeout=BROWSER_TIMEOUT_MS)
                except Exception:
                    pass  # only needed to establish a base URL; content is replaced

                def capture_state(markup):
                    tab.set_content(markup, wait_until="load", timeout=BROWSER_TIMEOUT_MS)
                    tab.add_style_tag(content=FREEZE_ANIMATIONS_CSS)
                    metrics = [NodeMetrics.from_payload(d) for d in tab.evaluate(DOM_INSPECT_SCRIPT)]
                    png_bytes = tab.screenshot(type="png", full_page=True)
                    return metrics, png_bytes

                metrics_before, img_before = capture_state(initial_html)
                metrics_after, img_after = capture_state(fixed_html)
            finally:
                browser.close()
    except RenderFailure:
        raise
    except Exception as err:
        raise RenderFailure(f"could not render the page: {err}") from err

    return metrics_before, metrics_after, img_before, img_after


# --- helpers ----------------------------------------------------------------

def _index_by_id(metrics_list):
    return {m.id: m for m in metrics_list if m.id is not None}


def _build_parent_lookup(metrics_list):
    return {m.id: m.parent_id for m in metrics_list if m.id is not None}


def _find_inserted_ancestors(metrics_after):
    parent_lookup = _build_parent_lookup(metrics_after)
    ancestor_set = set()
    for item in metrics_after:
        if not item.is_new:
            continue
        curr = item.parent_id
        while curr is not None and curr not in ancestor_set:
            ancestor_set.add(curr)
            curr = parent_lookup.get(curr)
    return ancestor_set


def _collect_ancestors(node_ids, metrics_list):
    parent_lookup = _build_parent_lookup(metrics_list)
    collected = set()
    for start_id in node_ids:
        curr = parent_lookup.get(start_id)
        while curr is not None and curr not in collected:
            collected.add(curr)
            curr = parent_lookup.get(curr)
    return collected


def _expand_with_children(node_ids, metrics_list):
    parent_lookup = _build_parent_lookup(metrics_list)
    expanded_set = set(node_ids)
    for item in metrics_list:
        branch, curr = [], item.id
        while curr is not None and curr not in expanded_set:
            branch.append(curr)
            curr = parent_lookup.get(curr)
        if curr is not None:
            expanded_set.update(branch)
    return expanded_set


_RGB_PATTERN = re.compile(r"rgba?\(([^)]*)\)")


def _required_contrast_for_node(node):
    is_bold_large = node.font_size >= LARGE_BOLD_FONT_PX and node.font_weight >= 700
    return WCAG_LARGE_THRESHOLD if (node.font_size >= LARGE_FONT_PX or is_bold_large) else WCAG_NORMAL_THRESHOLD


def _format_issue_list(entries, max_items=3):
    preview = ", ".join(entries[:max_items])
    overflow = len(entries) - max_items
    return f"{preview}, ... (+{overflow} more)" if overflow > 0 else preview


# --- Phase 3: checks A, B, E ------------------------------------------------

def verify_layout_stability(metrics_before, metrics_after, modified_ids=()):
    """Compare width, height and x. Never y."""
    before_map, after_map = _index_by_id(metrics_before), _index_by_id(metrics_after)
    touched = set(modified_ids or ())
    height_exempt = _find_inserted_ancestors(metrics_after) | _collect_ancestors(touched, metrics_after)

    evaluated, errors, notices = 0, [], []
    for nid, prev in before_map.items():
        curr = after_map.get(nid)
        if curr is None or not (prev.visible and curr.visible) or nid in touched:
            continue
        evaluated += 1
        if abs(curr.w - prev.w) > SIZE_TOLERANCE_PX:
            errors.append(f"{prev.tag.lower()}#{nid} width {prev.w:.0f}->{curr.w:.0f}px")
        elif abs(curr.h - prev.h) > SIZE_TOLERANCE_PX and nid not in height_exempt:
            errors.append(f"{prev.tag.lower()}#{nid} height {prev.h:.0f}->{curr.h:.0f}px")
        elif abs(curr.x - prev.x) > SIZE_TOLERANCE_PX:
            notices.append(f"{prev.tag.lower()}#{nid} x {prev.x:.0f}->{curr.x:.0f}px")

    ok = not errors
    if ok:
        desc = f"{evaluated}/{evaluated} elements unchanged in size"
        if notices:
            desc += f" ({len(notices)} shifted horizontally)"
    else:
        desc = f"{len(errors)} of {evaluated} elements changed size  -> {_format_issue_list(errors)}"
    return AuditStepResult("Layout", ok, desc, errors + notices, "blocking")


def verify_element_visibility(metrics_before, metrics_after):
    """Nothing that was visible may disappear."""
    after_map = _index_by_id(metrics_after)
    missing = []
    for prev in metrics_before:
        if prev.id is None or not prev.visible:
            continue
        curr = after_map.get(prev.id)
        if curr is None:
            missing.append(f"{prev.tag.lower()}#{prev.id} removed")
        elif not curr.visible:
            missing.append(f"{prev.tag.lower()}#{prev.id} hidden")
    ok = not missing
    desc = "no elements lost" if ok else f"{len(missing)} lost  -> {_format_issue_list(missing)}"
    return AuditStepResult("Visibility", ok, desc, missing, "blocking")


def _count_labelled_inputs(doc_soup):
    form_inputs = [
        inp for inp in doc_soup.find_all("input")
        if (inp.get("type") or "text").lower() not in
        ("hidden", "submit", "button", "reset", "image")
    ]
    labelled_count = 0
    for inp in form_inputs:
        if inp.find_parent("label") is not None:
            labelled_count += 1
        elif inp.get("aria-label") or inp.get("aria-labelledby"):
            labelled_count += 1
        elif inp.get("id"):
            lbl_match = doc_soup.find("label", attrs={"for": inp["id"]})
            if lbl_match is not None and lbl_match.get_text(strip=True):
                labelled_count += 1
    return labelled_count, len(form_inputs)


def _count_alt_images(doc_soup):
    all_imgs = doc_soup.find_all("img")
    return sum(1 for img in all_imgs if (img.get("alt") or "").strip()), len(all_imgs)


def verify_attribute_coverage(soup_before, soup_after):
    """Did the alt-text and label fixes actually apply? No browser needed."""
    alt_prev, alt_total_prev = _count_alt_images(soup_before)
    alt_curr, alt_total_curr = _count_alt_images(soup_after)
    lbl_prev, lbl_total_prev = _count_labelled_inputs(soup_before)
    lbl_curr, lbl_total_curr = _count_labelled_inputs(soup_after)

    notes = []
    if alt_curr < alt_prev:
        notes.append(f"alt coverage fell {alt_prev}->{alt_curr}")
    if lbl_curr < lbl_prev:
        notes.append(f"label coverage fell {lbl_prev}->{lbl_curr}")

    desc = (f"alt {alt_prev}/{alt_total_prev} -> {alt_curr}/{alt_total_curr},  "
            f"labels {lbl_prev}/{lbl_total_prev} -> {lbl_curr}/{lbl_total_curr}")
    return AuditStepResult("Coverage", not notes, desc, notes, "objective")


# --- Phase 4: check C -------------------------------------------------------

def verify_contrast_compliance(metrics_before, metrics_after):
    """Did the remediation reach its objective?"""
    before_map = _index_by_id(metrics_before)
    evaluated, below_min, worsened = 0, [], []

    for curr in metrics_after:
        if curr.id is None or not curr.visible or not curr.has_text:
            continue
        post_ratio = measure_contrast_ratio(curr.fg, curr.bg)
        if post_ratio is None:
            continue
        evaluated += 1
        min_req = _required_contrast_for_node(curr)

        prev = before_map.get(curr.id)
        pre_ratio = measure_contrast_ratio(prev.fg, prev.bg) if prev else None

        if post_ratio < min_req:
            old_val = f"{pre_ratio:.1f}" if pre_ratio is not None else "?"
            below_min.append(
                f"{curr.tag.lower()}#{curr.id} ({old_val}->{post_ratio:.1f}, "
                f"needs {min_req})"
            )
        elif pre_ratio is not None and post_ratio < pre_ratio - 0.05:
            worsened.append(
                f"{curr.tag.lower()}#{curr.id} got worse "
                f"({pre_ratio:.1f}->{post_ratio:.1f})"
            )

    all_issues = below_min + worsened
    ok = not all_issues
    if ok:
        desc = f"all {evaluated} text elements meet their threshold"
    else:
        segments = []
        if below_min:
            segments.append(f"{len(below_min)} still below threshold")
        if worsened:
            segments.append(f"{len(worsened)} got worse")
        desc = f"{' and '.join(segments)}  -> {_format_issue_list(all_issues)}"
    return AuditStepResult("Contrast", ok, desc, all_issues, "objective")


# --- Phase 5: check D -------------------------------------------------------

def verify_color_isolation(metrics_before, metrics_after, modified_ids):
    """Colour must not leak onto elements the fixer never touched."""
    ignored_ids = _expand_with_children(set(modified_ids or ()), metrics_after)
    before_map = _index_by_id(metrics_before)
    evaluated, leaks = 0, []

    for curr in metrics_after:
        if curr.id is None or curr.id in ignored_ids or curr.is_new:
            continue
        prev = before_map.get(curr.id)
        if prev is None or not (prev.visible and curr.visible):
            continue
        evaluated += 1
        if prev.fg != curr.fg:
            leaks.append(f"{curr.tag.lower()}#{curr.id} colour {prev.fg}->{curr.fg}")
        elif prev.bg != curr.bg:
            leaks.append(f"{curr.tag.lower()}#{curr.id} background {prev.bg}->{curr.bg}")

    ok = not leaks
    desc = ("no unintended colour changes" if ok
            else f"{len(leaks)} of {evaluated} untouched elements changed  "
                 f"-> {_format_issue_list(leaks)}")
    return AuditStepResult("Colour", ok, desc, leaks, "blocking")


# --- Phase 6: check F -------------------------------------------------------

def _extract_crop(pil_img, node):
    x1 = max(0, int(round(node.x)))
    y1 = max(0, int(round(node.y)))
    x2 = min(pil_img.width, int(round(node.x + node.w)))
    y2 = min(pil_img.height, int(round(node.y + node.h)))
    if x2 <= x1 or y2 <= y1:
        return None
    return pil_img.crop((x1, y1, x2, y2))


def verify_pixel_integrity(metrics_before, metrics_after, img_before_bytes, img_after_bytes,
                           modified_ids, layout_failed_ids=()):
    """Per-element crop comparison for everything we did not deliberately change."""
    try:
        pil_before = Image.open(io.BytesIO(img_before_bytes)).convert("RGB")
        pil_after = Image.open(io.BytesIO(img_after_bytes)).convert("RGB")
    except Exception as err:
        return AuditStepResult("Pixels", True, f"skipped ({err})", [], "advisory")

    touched = set(modified_ids or ())
    ignored_ids = _expand_with_children(touched, metrics_after)
    ignored_ids |= _collect_ancestors(touched, metrics_after)
    ignored_ids |= _find_inserted_ancestors(metrics_after)
    ignored_ids.update(layout_failed_ids)
    before_map = _index_by_id(metrics_before)

    targets = [
        m for m in metrics_after
        if m.id is not None and m.id not in ignored_ids and not m.is_new
        and m.visible and m.w * m.h >= MIN_CROP_AREA and m.id in before_map
        and before_map[m.id].visible
    ]
    targets.sort(key=lambda m: m.w * m.h, reverse=True)
    targets = targets[:MAX_EVALUATED_NODES]

    area_sum, weighted_diff, spikes = 0.0, 0.0, []
    for curr in targets:
        crop_curr = _extract_crop(pil_after, curr)
        crop_prev = _extract_crop(pil_before, before_map[curr.id])
        if crop_curr is None or crop_prev is None:
            continue
        if crop_curr.size != crop_prev.size:
            crop_curr = crop_curr.resize(crop_prev.size)

        arr_prev = np.asarray(crop_prev, dtype=np.float32)
        arr_curr = np.asarray(crop_curr, dtype=np.float32)
        pct_diff = float(np.abs(arr_curr - arr_prev).mean()) / 255 * 100

        box_area = crop_prev.size[0] * crop_prev.size[1]
        area_sum += box_area
        weighted_diff += pct_diff * box_area
        if pct_diff > PIXEL_DIFF_THRESHOLD:
            spikes.append(f"{curr.tag.lower()}#{curr.id} {pct_diff:.1f}%")

    if not area_sum:
        return AuditStepResult("Pixels", True, "no comparable regions", [], "advisory")

    avg_diff = weighted_diff / area_sum
    ok = avg_diff <= PIXEL_DIFF_THRESHOLD
    desc = f"{avg_diff:.1f}% difference outside modified regions"
    if spikes:
        desc += f"  -> {_format_issue_list(spikes)}"
    return AuditStepResult("Pixels", ok, desc, spikes, "advisory")


# --- Phase 7: orchestration -------------------------------------------------

def execute_verification(page_url, initial_html, fixed_html, modified_ids=()):
    """Run every check and return a VerificationSummary."""
    from bs4 import BeautifulSoup

    summary = VerificationSummary()
    soup_prev = BeautifulSoup(initial_html, "html.parser")
    soup_curr = BeautifulSoup(fixed_html, "html.parser")
    coverage_res = verify_attribute_coverage(soup_prev, soup_curr)

    try:
        metrics_before, metrics_after, img_before, img_after = render_and_snapshot(
            page_url, initial_html, fixed_html
        )
    except RenderFailure as err:
        summary.error = f"Could not render the page for verification: {err}"
        summary.checks = [coverage_res]
        return summary

    layout_res = verify_layout_stability(metrics_before, metrics_after, modified_ids)
    failed_layout_ids = {
        entry.split("#")[1].split(" ")[0]
        for entry in layout_res.details if "#" in entry
    }

    summary.checks = [
        layout_res,
        verify_element_visibility(metrics_before, metrics_after),
        verify_contrast_compliance(metrics_before, metrics_after),
        verify_color_isolation(metrics_before, metrics_after, modified_ids),
        coverage_res,
        verify_pixel_integrity(
            metrics_before, metrics_after, img_before, img_after,
            modified_ids, failed_layout_ids
        ),
    ]
    return summary