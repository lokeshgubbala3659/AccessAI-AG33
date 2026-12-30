# 🌐 AccessAI-AG33

![Accessibility Engine Tests](https://github.com/lokeshgubbala3659/AccessAI-AG33/actions/workflows/tests.yml/badge.svg)
![Python](https://img.shields.io/badge/Python-3.11-blue.svg)
![Playwright](https://img.shields.io/badge/Verified-Playwright%206--Point%20Audit-brightgreen.svg)

Automated **WCAG 2.1 AA** web accessibility remediation engine combining batched Gemini API semantic analysis, deterministic CSS color-contrast optimization, and a 6-point Playwright regression verifier.

---

## 📖 Overview

**AccessAI-AG33** audits live web pages and HTML documents, repairs common WCAG 2.1 accessibility failures, and verifies every patch in a real headless Chromium browser to guarantee zero layout or visual regressions before returning the remediated output.

### Key Engineering Highlights
* **Deterministic Computed-Style Contrast Engine:** Resolves actual rendered foreground/background colors across inline styles, legacy attributes, `<style>` blocks, and external stylesheets, computing minimal luminance-adjusted hex values that meet WCAG 2.1 thresholds (`4.5:1` normal text, `3:1` large/bold text) without LLM guesswork.
* **Batched Gemini Remediation:** Groups missing image `alt` attributes and unlabeled form inputs into batched prompts (~3 API calls per page instead of 1 call per element), cutting latency and token overhead.
* **6-Point Playwright Regression Verifier:** Renders original and patched DOMs side-by-side in headless Chromium across **Layout**, **Visibility**, **Contrast**, **Color**, **Coverage**, and **Pixel Diff** checks—emitting structured `PASS`, `REVIEW`, `INCOMPLETE`, `BROKEN`, or `ERROR` verdicts rather than blended scores.
* **Modular Architecture & CI/CD:** Structured into a clean `src/` package with `.env`-based secret management, automated unit tests (`tests/test_contrast.py`), Playwright integration assertions (`tests/test_audit.py` — 42/42 passing), and GitHub Actions CI.

---

## ✨ Key Features

* 🖼️ **Batched Alt Text Generation:** Detects images missing descriptive `alt` attributes and generates context-aware descriptions via Gemini.
* 📝 **Accessible Form Label Repair:** Identifies unlabeled `<input>`, `<select>`, and `<textarea>` elements and binds semantic `<label>` / ARIA attributes.
* 🎨 **Deterministic WCAG Color Contrast Solver:** Extracts computed browser colors, calculates exact WCAG relative luminance ratios, and repairs failing text/background pairs while preserving brand hue.
* 🛡️ **6-Check Visual & DOM Regression Verifier:**
  1. **Layout:** Confirms non-modified elements maintain identical bounding boxes.
  2. **Visibility:** Ensures no visible elements are accidentally hidden or removed.
  3. **Contrast:** Re-verifies all text elements against `4.5:1` / `3:1` WCAG thresholds post-patch.
  4. **Color:** Flags any unattributed color mutations outside the planned contrast patch.
  5. **Coverage:** Tracks before-and-after remediation counts for `alt` text and form labels.
  6. **Pixels:** Measures pixel-level visual drift outside modified element bounding boxes.

---

## 🛠️ Tech Stack

* **Backend & Engine:** Python 3.11, Flask, BeautifulSoup4
* **AI Remediation:** Google Gemini API (batched structured prompting)
* **Verification & Browser Rendering:** Playwright (Headless Chromium)
* **Frontend:** HTML5, CSS3, Bootstrap
* **Testing & CI/CD:** Automated Unit & Integration Suites (`42` Playwright assertions + `10` contrast suites), GitHub Actions

---

## 🧩 Architecture & Pipeline

```text
Target URL / HTML
       │
       ▼
┌──────────────────────────────┐
│  1. DOM & Computed Extraction│  ──► Headless Chromium resolves real CSS & cascade
└──────────────┬───────────────┘
               │
       ┌───────┴───────┐
       ▼               ▼
┌─────────────┐ ┌─────────────────────────┐
│ 2a. Gemini  │ │ 2b. Deterministic WCAG  │
│ Batched API │ │ Contrast Math Solver    │
│ (Alt/Labels)│ │ (4.5:1 / 3:1 Luminance) │
└──────┬──────┘ └────────────┬────────────┘
       └───────┬─────────────┘
               ▼
┌──────────────────────────────┐
│  3. 6-Point Playwright Audit │  ──► Layout · Visibility · Contrast · Color · Coverage · Pixels
└──────────────┬───────────────┘
               │
               ▼
   Remediated HTML + Audit Report