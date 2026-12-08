"""Colour-contrast detection and remediation.

Covers all four places colour can live in an HTML document:

1. inline ``style="..."`` attributes
2. legacy presentational attributes (``bgcolor``, ``<font color>``, ...)
3. ``<style>`` blocks embedded in the page
4. external stylesheets referenced by ``<link rel="stylesheet">``

Every pair is measured against the WCAG AA threshold (4.5:1) *before* any fix
is attempted, and every replacement colour is re-measured *before* it is
written back -- so nothing is ever emitted that still fails.
"""

import logging
import re
from urllib.parse import urljoin

import cssutils
import requests
from PIL import ImageColor

from .ai_helper import propose_accessible_color

cssutils.log.setLevel(logging.CRITICAL)  # cssutils is extremely noisy on real-world CSS

# --- tunables ---------------------------------------------------------------

CONTRAST_AA_STANDARD = 4.5      # contrast ratio required for normal-size text
MAX_AI_REQUESTS = 25            # per page; past this we go straight to the deterministic fix
MAX_CSS_SIZE_BYTES = 500_000    # skip stylesheets larger than this
CSS_FETCH_TIMEOUT = 10          # seconds

DEFAULT_BG_RGB = (255, 255, 255)  # what a browser paints behind an unstyled page
DEFAULT_FG_RGB = (0, 0, 0)        # a browser's default text colour

_TRANSPARENT_KEYWORDS = {
    "transparent", "inherit", "initial", "unset", "revert",
    "currentcolor", "none", "auto", "",
}

_URL_PATTERN = re.compile(r"url\([^)]*\)", re.I)
_COLOR_FUNC_PATTERN = re.compile(r"(?:rgba?|hsla?)\([^)]*\)", re.I)


# --- colour parsing ---------------------------------------------------------

def parse_css_color(raw_val):
    """Parse any CSS colour into an ``(r, g, b)`` tuple.

    Returns ``None`` when the value is missing, is a keyword that carries no
    colour of its own (``transparent``, ``inherit``, ...), is effectively
    see-through, or simply cannot be parsed. ``None`` means *skip this
    element* -- it is never silently treated as a real colour.
    """
    if raw_val is None:
        return None
    cleaned = str(raw_val).strip().strip("'\"").replace("!important", "").strip().lower()
    if cleaned in _TRANSPARENT_KEYWORDS:
        return None
    try:
        rgb_tuple = ImageColor.getrgb(cleaned)
    except (ValueError, AttributeError):
        return None
    if len(rgb_tuple) == 4:
        red, green, blue, alpha = rgb_tuple
        if alpha < 128:  # mostly see-through: the real backdrop is behind it
            return None
        return (red, green, blue)
    return rgb_tuple[:3]


def _linearize_channel(val):
    norm = val / 255
    return norm / 12.92 if norm <= 0.03928 else ((norm + 0.055) / 1.055) ** 2.4


def _calc_relative_luminance(rgb):
    red, green, blue = (_linearize_channel(c) for c in rgb)
    return 0.2126 * red + 0.7152 * green + 0.0722 * blue


def get_luminance(color_str):
    """WCAG relative luminance for a CSS colour string, or None if unparseable."""
    rgb = parse_css_color(color_str)
    return None if rgb is None else _calc_relative_luminance(rgb)


def _contrast_formula(lum1, lum2):
    return (max(lum1, lum2) + 0.05) / (min(lum1, lum2) + 0.05)


def measure_contrast_ratio(fg_color, bg_color):
    """WCAG contrast ratio between two CSS colours, from 1.0 to 21.0.

    Returns ``None`` if either colour cannot be resolved -- callers must check
    for that before comparing against a threshold, rather than scoring an
    unknown colour as if it were mid-grey.
    """
    fg_lum = get_luminance(fg_color)
    bg_lum = get_luminance(bg_color)
    if fg_lum is None or bg_lum is None:
        return None
    return _contrast_formula(fg_lum, bg_lum)


# --- picking a replacement colour -------------------------------------------

def _rgb_to_hex(rgb):
    return "#%02x%02x%02x" % tuple(rgb)


def _fallback_accessible_color(fg_rgb, bg_rgb, min_ratio):
    """Walk the foreground toward black or white until the ratio clears.

    Whichever extreme contrasts better with a given background always reaches
    at least 4.58:1, so this cannot fail for the AA threshold. Stepping from
    the original colour rather than jumping straight to the extreme keeps as
    much of the original hue as the threshold allows.
    """
    bg_lum = _calc_relative_luminance(bg_rgb)
    extreme = (0, 0, 0) if _contrast_formula(0.0, bg_lum) >= _contrast_formula(1.0, bg_lum) else (255, 255, 255)

    for idx in range(1, 21):
        factor = idx / 20
        trial_rgb = tuple(
            round(fg_rgb[i] + (extreme[i] - fg_rgb[i]) * factor) for i in range(3)
        )
        if _contrast_formula(_calc_relative_luminance(trial_rgb), bg_lum) >= min_ratio:
            return _rgb_to_hex(trial_rgb)
    return _rgb_to_hex(extreme)


_color_cache = {}
_api_calls_count = 0


def clear_color_budget():
    """Clear the per-page suggestion cache and the Gemini call counter."""
    global _api_calls_count
    _color_cache.clear()
    _api_calls_count = 0


def find_compliant_text_color(fg_raw, bg_raw, min_ratio=CONTRAST_AA_STANDARD):
    """Return a text colour that is guaranteed to pass `min_ratio` against `bg_raw`.

    Asks Gemini first, **verifies its answer** with measure_contrast_ratio, and falls
    back to a deterministic lightness walk when the suggestion still fails or
    the per-page API budget is spent. Results are cached on the resolved
    colour pair, so a page that reuses one bad pair 30 times costs one call.
    Returns None only when the inputs themselves cannot be resolved.
    """
    global _api_calls_count

    fg_rgb = parse_css_color(fg_raw)
    bg_rgb = parse_css_color(bg_raw)
    if fg_rgb is None or bg_rgb is None:
        return None

    cache_key = (fg_rgb, bg_rgb, min_ratio)
    if cache_key in _color_cache:
        return _color_cache[cache_key]

    selected_hex = None
    if _api_calls_count < MAX_AI_REQUESTS:
        _api_calls_count += 1
        ai_pick = propose_accessible_color(_rgb_to_hex(fg_rgb), _rgb_to_hex(bg_rgb))
        if ai_pick:
            checked_ratio = measure_contrast_ratio(ai_pick, _rgb_to_hex(bg_rgb))
            if checked_ratio is not None and checked_ratio >= min_ratio:
                selected_hex = ai_pick

    if selected_hex is None:
        selected_hex = _fallback_accessible_color(fg_rgb, bg_rgb, min_ratio)

    _color_cache[cache_key] = selected_hex
    return selected_hex


# --- reading colours off the document ---------------------------------------

def _extract_shorthand_bg(bg_val):
    """Pull the colour out of a ``background:`` shorthand, if it has one.

    cssutils does not expand shorthands, so ``background: black`` would
    otherwise look like no background at all.
    """
    if not bg_val:
        return None
    stripped = _URL_PATTERN.sub(" ", bg_val)
    for match in _COLOR_FUNC_PATTERN.finditer(stripped):
        if parse_css_color(match.group(0)):
            return match.group(0)
    for part in _COLOR_FUNC_PATTERN.sub(" ", stripped).split():
        if parse_css_color(part):
            return part
    return None


def _get_declared_bg(style_decl):
    return style_decl.getPropertyValue("background-color") or _extract_shorthand_bg(
        style_decl.getPropertyValue("background")
    )


def _parse_inline_style(tag_node):
    raw_style = tag_node.get("style") if hasattr(tag_node, "get") else None
    if not raw_style:
        return None
    try:
        return cssutils.parseStyle(raw_style)
    except Exception:
        return None


def _resolve_ancestor_bg(el):
    """Nearest painted background on the element or one of its ancestors.

    ``background-color`` does not inherit, so an element with no background of
    its own shows whatever its nearest painted ancestor paints. Without this
    walk, ``<div style="background:black"><h2>x</h2></div>`` is unjudgeable.
    Returns ``(raw_value, rgb)``, falling back to the browser's white canvas.
    """
    curr = el
    while curr is not None:
        decl = _parse_inline_style(curr)
        if decl is not None:
            raw = _get_declared_bg(decl)
            rgb = parse_css_color(raw)
            if rgb:
                return raw, rgb
        raw = curr.get("bgcolor") if hasattr(curr, "get") else None
        rgb = parse_css_color(raw)
        if rgb:
            return raw, rgb
        curr = curr.parent
    return None, DEFAULT_BG_RGB


def _resolve_inherited_fg(el):
    """Nearest inherited text colour; a browser's default is black."""
    curr = el
    while curr is not None:
        decl = _parse_inline_style(curr)
        if decl is not None:
            raw = decl.getPropertyValue("color")
            rgb = parse_css_color(raw)
            if rgb:
                return raw, rgb
        curr = curr.parent
    return None, DEFAULT_FG_RGB


NODE_ID_ATTR = "data-aai-id"


def _log_fix(audit_log, origin, target_desc, prev_color, next_color, ratio_prev, ratio_next, node_ids=()):
    audit_log.append({
        "type": "contrast",
        "source": origin,
        "target": target_desc,
        "old": prev_color,
        "new": next_color,
        "ratio_before": round(ratio_prev, 2) if ratio_prev is not None else None,
        "ratio_after": round(ratio_next, 2) if ratio_next is not None else None,
        "ids": [nid for nid in node_ids if nid],
    })


def _matching_node_ids(doc_soup, css_selector):
    """Which stamped elements a CSS rule actually applies to.

    The verifier needs this to exclude deliberately-recoloured elements from
    its "nothing else changed colour" check. Complex selectors soupsieve
    cannot handle simply yield nothing, which errs toward reporting a change
    rather than hiding one.
    """
    if doc_soup is None or not css_selector:
        return []
    try:
        return [el.get(NODE_ID_ATTR) for el in doc_soup.select(css_selector)]
    except Exception:
        return []


# --- the four fixers --------------------------------------------------------

def remediate_inline_styles(doc_soup, audit_log, min_ratio=CONTRAST_AA_STANDARD):
    """Fix failing colour pairs declared in ``style="..."`` attributes.

    Only the ``color`` property is touched; every other declaration on the
    element is preserved exactly as written.
    """
    for el in doc_soup.find_all(style=True):
        decl = _parse_inline_style(el)
        if decl is None:
            continue

        direct_fg = decl.getPropertyValue("color")
        direct_bg = _get_declared_bg(decl)
        if not direct_fg and not direct_bg:
            continue  # element takes no part in the colour decision

        if parse_css_color(direct_fg):
            fg_raw, fg_rgb = direct_fg, parse_css_color(direct_fg)
        else:
            fg_raw, fg_rgb = _resolve_inherited_fg(el)

        if parse_css_color(direct_bg):
            bg_raw, bg_rgb = direct_bg, parse_css_color(direct_bg)
        else:
            bg_raw, bg_rgb = _resolve_ancestor_bg(el)

        ratio_prev = _contrast_formula(_calc_relative_luminance(fg_rgb), _calc_relative_luminance(bg_rgb))
        if ratio_prev >= min_ratio:
            continue

        fg_key = fg_raw or _rgb_to_hex(fg_rgb)
        bg_key = bg_raw or _rgb_to_hex(bg_rgb)
        updated_color = find_compliant_text_color(fg_key, bg_key, min_ratio)
        if updated_color is None:
            continue

        decl.setProperty("color", updated_color, priority=decl.getPropertyPriority("color"))
        el["style"] = decl.getCssText(separator=" ")
        _log_fix(
            audit_log, "inline", el.name, fg_key, updated_color,
            ratio_prev, measure_contrast_ratio(updated_color, bg_key), node_ids=[el.get(NODE_ID_ATTR)]
        )


# Legacy pre-CSS colour attributes. Only the foreground-bearing ones are
# listed: an element that carries `bgcolor` alone (a <td>, say) has no
# presentational attribute for text colour, and adding an inline style
# instead would promote it above any stylesheet that overrides it.
_LEGACY_COLOR_ATTRS = {
    "body": ("text", "link", "vlink", "alink"),
    "font": ("color",),
    "hr": ("color",),
    "basefont": ("color",),
}


def remediate_legacy_attributes(doc_soup, audit_log, min_ratio=CONTRAST_AA_STANDARD):
    """Fix legacy colour attributes **in place**.

    Deliberately does not convert these to inline styles: presentational
    attributes sit at the bottom of the cascade and inline styles at the top,
    so converting would silently promote them above any stylesheet that was
    overriding them, visibly changing the page.
    """
    for tag_name, attr_list in _LEGACY_COLOR_ATTRS.items():
        for el in doc_soup.find_all(tag_name):
            bg_raw, bg_rgb = _resolve_ancestor_bg(el)
            bg_key = bg_raw or _rgb_to_hex(bg_rgb)
            for attr in attr_list:
                fg_raw = el.get(attr)
                fg_rgb = parse_css_color(fg_raw)
                if fg_rgb is None:
                    continue
                ratio_prev = _contrast_formula(_calc_relative_luminance(fg_rgb), _calc_relative_luminance(bg_rgb))
                if ratio_prev >= min_ratio:
                    continue
                updated_color = find_compliant_text_color(fg_raw, bg_key, min_ratio)
                if updated_color is None:
                    continue
                el[attr] = updated_color
                _log_fix(
                    audit_log, "attribute", f"{tag_name}[{attr}]", fg_raw, updated_color,
                    ratio_prev, measure_contrast_ratio(updated_color, bg_key), node_ids=[el.get(NODE_ID_ATTR)]
                )


def remediate_css_text(raw_css, base_sheet_url, audit_log, origin, min_ratio=CONTRAST_AA_STANDARD,
                       doc_soup=None):
    """Absolutise every ``url()`` and rewrite failing colour pairs.

    Returns ``(css, contrast_changed)``. The returned CSS *always* has its
    url() references rewritten against `base_sheet_url`; `contrast_changed` says
    only whether a colour was actually replaced.
    """
    try:
        parsed_sheet = cssutils.parseString(raw_css)
    except Exception as err:
        print(f"could not parse {origin} at {base_sheet_url}: {err}")
        return raw_css, False

    # Relative url()s resolve against THE STYLESHEET, not the document. Once
    # this CSS is inlined into a <style> block they would resolve against the
    # page instead, so background images and @font-face fonts would 404.
    try:
        cssutils.replaceUrls(parsed_sheet, lambda u: urljoin(base_sheet_url, u), ignoreImportRules=False)
    except Exception as err:
        print(f"could not rewrite urls in {origin} at {base_sheet_url}: {err}")

    modified = False
    for rule in parsed_sheet:
        if rule.type != rule.STYLE_RULE:
            continue
        fg_raw = rule.style.getPropertyValue("color")
        bg_raw = _get_declared_bg(rule.style)
        if not fg_raw or not bg_raw:
            continue  # only one half declared here; resolving the rest
                      # of the cascade needs a browser, not a parser
        ratio_prev = measure_contrast_ratio(fg_raw, bg_raw)
        if ratio_prev is None or ratio_prev >= min_ratio:
            continue
        updated_color = find_compliant_text_color(fg_raw, bg_raw, min_ratio)
        if updated_color is None:
            continue
        rule.style.setProperty(
            "color", updated_color, priority=rule.style.getPropertyPriority("color")
        )
        modified = True
        _log_fix(
            audit_log, origin, rule.selectorText, fg_raw, updated_color,
            ratio_prev, measure_contrast_ratio(updated_color, bg_raw),
            node_ids=_matching_node_ids(doc_soup, rule.selectorText)
        )

    output_css = parsed_sheet.cssText
    if isinstance(output_css, bytes):  # CSSStyleSheet.cssText returns bytes
        output_css = output_css.decode("utf-8", "replace")
    return output_css, modified


def remediate_embedded_styles(doc_soup, target_url, audit_log, min_ratio=CONTRAST_AA_STANDARD):
    """Handle ``<style>`` blocks -- already downloaded, so no network needed."""
    for style_tag in doc_soup.find_all("style"):
        raw_css = style_tag.string if style_tag.string is not None else style_tag.get_text()
        if not raw_css or not raw_css.strip():
            continue
        updated_css, _ = remediate_css_text(
            raw_css, target_url, audit_log, "style-block", min_ratio, doc_soup=doc_soup
        )
        # Always written back: the url() rewrite matters even when no colour
        # changed, because this CSS gets rendered from a different base URL.
        style_tag.string = updated_css


def remediate_external_stylesheets(doc_soup, target_url, audit_log, min_ratio=CONTRAST_AA_STANDARD):
    """Fetch each linked stylesheet; inline it only if a colour actually changed."""
    for link_tag in list(doc_soup.find_all("link")):
        rel_vals = link_tag.get("rel") or []
        if isinstance(rel_vals, str):
            rel_vals = rel_vals.split()
        if "stylesheet" not in [str(r).lower() for r in rel_vals]:
            continue
        href = link_tag.get("href")
        if not href:
            continue

        full_sheet_url = urljoin(target_url, href)  # the per-sheet base
        try:
            res = requests.get(full_sheet_url, timeout=CSS_FETCH_TIMEOUT)
            res.raise_for_status()
        except requests.RequestException as err:
            print(f"skipping stylesheet {full_sheet_url}: {err}")
            continue  # leave the <link> intact
        if len(res.content) > MAX_CSS_SIZE_BYTES:
            continue

        updated_css, modified = remediate_css_text(
            res.text, full_sheet_url, audit_log, "stylesheet", min_ratio, doc_soup=doc_soup
        )
        if not modified:
            continue  # nothing to fix, so don't inline it and don't
                      # pay the bloat -- the browser fetches it as-is

        inline_style_tag = doc_soup.new_tag("style")
        inline_style_tag.string = updated_css
        inline_style_tag["data-aai-new"] = "1"
        link_tag.replace_with(inline_style_tag)  # preserves position, so cascade order survives


def fix_page_contrast(target_url, doc_soup):
    """Detect and remediate contrast failures across all four colour sources.

    Mutates `doc_soup` in place and returns a list of what changed, each entry
    carrying the selector/element, the old and new colour, and the contrast
    ratio before and after.
    """
    clear_color_budget()
    audit_log = []
    remediate_inline_styles(doc_soup, audit_log)
    remediate_legacy_attributes(doc_soup, audit_log)
    remediate_embedded_styles(doc_soup, target_url, audit_log)      # before the linked pass, so freshly
    remediate_external_stylesheets(doc_soup, target_url, audit_log)  # inlined sheets aren't re-processed
    return audit_log


# Run as a module so the relative import of ai_helper resolves:
#     python -m src.color_checker
if __name__ == "__main__":
    for fg, bg in [("cadetblue", "aqua"), ("#00f", "#000"),
                   ("black", "white"), ("black", "black")]:
        ratio = measure_contrast_ratio(fg, bg)
        status = "PASS" if ratio >= CONTRAST_AA_STANDARD else "FAIL"
        print(f"{fg:>12} on {bg:<8} {ratio:6.2f}:1  {status}")