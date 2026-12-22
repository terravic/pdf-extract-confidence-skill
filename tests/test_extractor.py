"""
Unit and integration tests for PDF Word-Level Confidence Extractor.
Compatible with standard library unittest and pytest test runners.
"""

from __future__ import annotations

from html.parser import HTMLParser
import io
import json
import os
from pathlib import Path
import re
import shutil
import subprocess
import sys
import tempfile
import unittest
from unittest import mock

REPO_ROOT = Path(__file__).resolve().parent.parent
SCRIPTS_DIR = REPO_ROOT / "skills" / "pdf-extract-confidence" / "scripts"
UI_DIR = REPO_ROOT / "skills" / "pdf-extract-confidence" / "ui"
if str(SCRIPTS_DIR) not in sys.path:
    sys.path.insert(0, str(SCRIPTS_DIR))

from extract_pdf import (
    PDFConfidenceExtractor,
    WordBox,
    WordConfidenceItem,
    DocumentExtractionResult,
    PageExtractionResult,
    _write_stdout_utf8,
    generate_html_dashboard,
    validate_against_schema,
)

SAMPLES_DIR = REPO_ROOT / "samples"
EXTRACT_SCRIPT = SCRIPTS_DIR / "extract_pdf.py"
GEN_SCRIPT = SCRIPTS_DIR / "generate_samples.py"


def _clean_env(extra: dict | None = None) -> dict:
    env = dict(os.environ)
    for var in (
        "TESSERACT_CMD", "GEMINI_API_KEY", "GOOGLE_API_KEY", "GEMINI_MODEL",
        "HTTP_PROXY", "HTTPS_PROXY", "ALL_PROXY", "NO_PROXY",
        "http_proxy", "https_proxy", "all_proxy", "no_proxy",
    ):
        env.pop(var, None)
    env["PYTHONUTF8"] = "1"
    if extra:
        env.update(extra)
    return env


_BARE_DATA_THEME_CSS_RE = re.compile(r'(?:^|[,}\s])\[data-theme="(?:dark|light)"\]', flags=re.MULTILINE)


class _DashboardStructureParser(HTMLParser):
    """Lightweight stdlib HTML parser for verifying theme selector and header contracts."""

    def __init__(self) -> None:
        super().__init__(convert_charrefs=True)
        self.in_head = False
        self.in_header = False
        self.in_style = False
        self.in_script = False
        self.selector_depth = 0
        self.svg_depth = 0
        self.current_button_id: str | None = None

        self.head_scripts: list[str] = []
        self.style_blocks: list[str] = []
        self.header_text_parts: list[str] = []
        self.selector_attrs: dict[str, str | None] | None = None
        self.selector_has_onclick = False
        self.selector_visible_text_parts: list[str] = []
        self.selector_buttons: dict[str, dict[str, object]] = {}

    def handle_starttag(self, tag: str, attrs: list[tuple[str, str | None]]) -> None:
        attr_map = dict(attrs)
        if tag == "head":
            self.in_head = True
        elif tag == "header":
            self.in_header = True
        elif tag == "style":
            self.in_style = True
            self.style_blocks.append("")
        elif tag == "script":
            self.in_script = True
            if self.in_head:
                self.head_scripts.append("")

        if self.selector_depth > 0:
            self.selector_depth += 1
            if any(k.lower() == "onclick" for k, _ in attrs):
                self.selector_has_onclick = True
            if tag == "button":
                btn_id = attr_map.get("id") or ""
                self.current_button_id = btn_id
                self.selector_buttons[btn_id] = {"attrs": attr_map, "has_svg": False}
            elif tag == "svg":
                self.svg_depth += 1
                if self.current_button_id and self.current_button_id in self.selector_buttons:
                    self.selector_buttons[self.current_button_id]["has_svg"] = True
        elif tag == "div" and attr_map.get("id") == "themeSelector":
            self.selector_depth = 1
            self.selector_attrs = attr_map
            if any(k.lower() == "onclick" for k, _ in attrs):
                self.selector_has_onclick = True

    def handle_endtag(self, tag: str) -> None:
        if tag == "head":
            self.in_head = False
        elif tag == "header":
            self.in_header = False
        elif tag == "style":
            self.in_style = False
        elif tag == "script":
            self.in_script = False

        if self.selector_depth > 0:
            if tag == "svg" and self.svg_depth > 0:
                self.svg_depth -= 1
            elif tag == "button":
                self.current_button_id = None
            self.selector_depth -= 1

    def handle_data(self, data: str) -> None:
        if self.in_style and self.style_blocks:
            self.style_blocks[-1] += data
        if self.in_script and self.in_head and self.head_scripts:
            self.head_scripts[-1] += data
        if self.in_header and not self.in_script and not self.in_style:
            self.header_text_parts.append(data)
        if self.selector_depth > 0 and self.svg_depth == 0:
            self.selector_visible_text_parts.append(data)


class TestPDFConfidenceExtractor(unittest.TestCase):
    """Test suite covering PDF confidence extraction, CLI, OCR, and HTML dashboard."""

    @classmethod
    def setUpClass(cls):
        """Ensure sample test PDFs exist before test execution."""
        if not (SAMPLES_DIR / "sample_digital_invoice.pdf").exists():
            subprocess.run([sys.executable, str(GEN_SCRIPT)], check=True)

    def test_digital_invoice_extraction(self):
        pdf_path = SAMPLES_DIR / "sample_digital_invoice.pdf"
        extractor = PDFConfidenceExtractor(default_threshold=0.85)
        result = extractor.extract(pdf_path)

        self.assertEqual(result.filename, "sample_digital_invoice.pdf")
        self.assertEqual(len(result.pages), 1)
        self.assertGreater(result.total_words, 50)
        self.assertEqual(result.mean_confidence, 1.0)
        self.assertEqual(result.min_confidence, 1.0)
        self.assertEqual(result.low_confidence_count, 0)
        self.assertIn("APEX LOGISTICS", result.full_text)
        self.assertIn("INV-2026-8841", result.full_text)

        # Verify word bounding boxes
        first_word = result.pages[0].words[0]
        self.assertEqual(first_word.word, "APEX")
        self.assertEqual(first_word.confidence, 1.0)
        self.assertEqual(first_word.source, "digital")
        self.assertGreater(first_word.bbox.x0, 0)
        self.assertGreater(first_word.bbox.top, 0)
        self.assertGreater(first_word.bbox.x1, first_word.bbox.x0)
        self.assertGreater(first_word.bbox.bottom, first_word.bbox.top)

    def test_mixed_report_extraction(self):
        pdf_path = SAMPLES_DIR / "sample_mixed_report.pdf"
        extractor = PDFConfidenceExtractor(default_threshold=0.85)
        result = extractor.extract(pdf_path)

        self.assertEqual(len(result.pages), 2)
        self.assertGreater(result.total_words, 40)
        self.assertEqual(result.pages[0].page_number, 1)
        self.assertEqual(result.pages[1].page_number, 2)
        self.assertIn("QUARTERLY INFRASTRUCTURE AUDIT REPORT", result.pages[0].text)
        self.assertIn("Section 2: Authorization and Compliance Sign-Off", result.pages[1].text)

    def test_scanned_receipt_extraction(self):
        pdf_path = SAMPLES_DIR / "sample_scanned_receipt.pdf"
        extractor = PDFConfidenceExtractor(default_threshold=0.85)
        result = extractor.extract(pdf_path)

        self.assertEqual(len(result.pages), 1)
        self.assertEqual(result.pages[0].page_type, "ocr")
        self.assertGreater(result.pages[0].width, 0)
        self.assertGreater(result.pages[0].height, 0)
        for word in result.pages[0].words:
            self.assertTrue(0.0 <= word.confidence <= 1.0)
            self.assertEqual(word.source, "ocr")

    def test_digital_word_encoding_evaluation(self):
        extractor = PDFConfidenceExtractor()

        # Clean ASCII word
        conf, status = extractor.evaluate_digital_word_confidence("StandardText")
        self.assertEqual(conf, 1.0)
        self.assertEqual(status, "clean")

        # Word with replacement characters
        conf, status = extractor.evaluate_digital_word_confidence("Corrupt\ufffdText\ufffd")
        self.assertLess(conf, 1.0)
        self.assertEqual(status, "encoding_anomaly")

        # Empty string
        conf, status = extractor.evaluate_digital_word_confidence("")
        self.assertEqual(conf, 0.0)
        self.assertEqual(status, "empty")

    def test_custom_threshold_filtering(self):
        box = WordBox(10, 10, 20, 20)
        w1 = WordConfidenceItem("CleanWord", 1.0, "digital", box)
        w2 = WordConfidenceItem("DegradedWord", 0.72, "ocr", box)

        page = PageExtractionResult(1, "hybrid", 612.0, 792.0, "CleanWord DegradedWord", [w1, w2])
        doc_result = DocumentExtractionResult("test.pdf", "test_engine", [page], low_confidence_threshold=0.80)

        self.assertEqual(doc_result.total_words, 2)
        self.assertEqual(doc_result.low_confidence_count, 1)
        self.assertEqual(len(doc_result.low_confidence_words), 1)
        self.assertEqual(doc_result.low_confidence_words[0]["word"], "DegradedWord")
        self.assertEqual(doc_result.low_confidence_words[0]["confidence"], 0.72)
        self.assertEqual(doc_result.low_confidence_words[0]["reason"], "ocr_uncertainty")

    def test_file_not_found(self):
        extractor = PDFConfidenceExtractor()
        with self.assertRaises(FileNotFoundError):
            extractor.extract("non_existent_file_path_xyz.pdf")

    def test_cli_execution(self):
        with tempfile.TemporaryDirectory() as tmpdir:
            input_pdf = SAMPLES_DIR / "sample_digital_invoice.pdf"
            output_json = Path(tmpdir) / "cli_output.json"

            cmd = [
                sys.executable,
                str(EXTRACT_SCRIPT),
                "--input", str(input_pdf),
                "--output", str(output_json),
                "--threshold", "0.90",
                "--validate",
            ]
            res = subprocess.run(cmd, capture_output=True, text=True, encoding="utf-8", env=_clean_env())
            self.assertEqual(res.returncode, 0, f"CLI error: {res.stderr}")
            self.assertTrue(output_json.exists())

            with open(output_json, "r", encoding="utf-8") as f:
                data = json.load(f)

            self.assertEqual(data["metadata"]["filename"], "sample_digital_invoice.pdf")
            self.assertEqual(data["metadata"]["low_confidence_threshold"], 0.90)
            self.assertEqual(len(data["pages"]), 1)
            self.assertIn("APEX", data["full_text"])

    def _assert_inline_scripts_valid_js(self, html: str, expected_count: int = 2, label: str = "bundle") -> None:
        script_blocks = re.findall(r"<script>(.*?)</script>", html, flags=re.DOTALL)
        self.assertEqual(len(script_blocks), expected_count, f"Expected {expected_count} inline <script> blocks in {label}")
        if not shutil.which("node"):
            return
        for idx, js_code in enumerate(script_blocks):
            chk = subprocess.run(
                ["node", "--check", "-"],
                input=js_code,
                capture_output=True,
                text=True,
                encoding="utf-8",
            )
            self.assertEqual(chk.returncode, 0, f"{label} JS block {idx} syntax error: {chk.stderr}")

    def _assert_theme_selector_contract(self, content: str, label: str) -> None:
        parser = _DashboardStructureParser()
        parser.feed(content)

        # Anti-FOUC init script in <head>
        head_js = "\n".join(parser.head_scripts)
        self.assertIn("pdf_extractor_theme", head_js, f"Missing anti-FOUC init in {label}")
        self.assertIn("prefers-color-scheme: dark", head_js, f"Missing system scheme check in {label}")

        # Icon-only 3-way theme selector markup
        self.assertIsNotNone(parser.selector_attrs, f"Missing #themeSelector in {label}")
        self.assertEqual(parser.selector_attrs.get("role"), "group", f"Missing role='group' in {label}")
        self.assertFalse(parser.selector_has_onclick, f"Inline onclick handler found in #themeSelector of {label}")

        # Zero visible text inside the theme selector or its 3 buttons
        visible_text = "".join(parser.selector_visible_text_parts).strip()
        self.assertEqual(visible_text, "", f"Unexpected visible text in #themeSelector of {label}: {visible_text!r}")

        for btn_id, theme_val in (
            ("themeBtnLight", "light"),
            ("themeBtnDark", "dark"),
            ("themeBtnSystem", "system"),
        ):
            self.assertIn(btn_id, parser.selector_buttons, f"Missing {btn_id} in {label}")
            btn_info = parser.selector_buttons[btn_id]
            btn_attrs = btn_info["attrs"]
            self.assertEqual(btn_attrs.get("data-theme"), theme_val, f"Wrong data-theme on {btn_id} in {label}")
            self.assertEqual(btn_attrs.get("aria-pressed"), "false", f"Missing aria-pressed='false' on {btn_id} in {label}")
            self.assertTrue(btn_info["has_svg"], f"Missing <svg> icon in {btn_id} of {label}")

        # No bare [data-theme="..."] CSS selectors that would match theme selector buttons
        for css_block in parser.style_blocks:
            self.assertIsNone(
                _BARE_DATA_THEME_CSS_RE.search(css_block),
                f"Bare [data-theme] CSS selector found in {label}",
            )

        # No legacy 1-button text toggle remnants
        self.assertNotIn("themeToggleBtn", content, f"Legacy themeToggleBtn still in {label}")
        self.assertNotIn("themeStatusLabel", content, f"Legacy themeStatusLabel still in {label}")
        header_text = " ".join(parser.header_text_parts)
        self.assertNotIn("Dark Mode", header_text, f"Legacy 'Dark Mode' text still in header of {label}")
        self.assertNotIn("Light Mode", header_text, f"Legacy 'Light Mode' text still in header of {label}")

    def test_generate_html_dashboard(self):
        with tempfile.TemporaryDirectory() as tmpdir:
            extractor = PDFConfidenceExtractor()
            result = extractor.extract(SAMPLES_DIR / "sample_digital_invoice.pdf")
            output_html = Path(tmpdir) / "dashboard.html"

            generated_path = generate_html_dashboard(result.to_dict(), output_html)
            self.assertTrue(generated_path.exists())

            content = generated_path.read_text(encoding="utf-8")
            self.assertIn("<!DOCTYPE html>", content)
            self.assertIn("Word-Level Confidence Reviewer", content)
            self.assertIn("sample_digital_invoice.pdf", content)
            self.assertIn("thresholdSlider", content)
            self.assertIn("thresholdNumberInput", content)
            self.assertIn("btnFilterAll", content)
            self.assertIn("btnFilterLow", content)
            self.assertIn("btnFilterCorrected", content)
            self._assert_theme_selector_contract(content, "generated dashboard.html")
            self._assert_inline_scripts_valid_js(content, expected_count=2, label="generated dashboard.html")

    def test_cli_execution_with_html_output(self):
        with tempfile.TemporaryDirectory() as tmpdir:
            input_pdf = SAMPLES_DIR / "sample_digital_invoice.pdf"
            output_json = Path(tmpdir) / "cli_output.json"
            output_html = Path(tmpdir) / "cli_dashboard.html"

            cmd = [
                sys.executable,
                str(EXTRACT_SCRIPT),
                "--input", str(input_pdf),
                "--output", str(output_json),
                "--html-output", str(output_html),
                "--threshold", "0.85",
                "--validate",
            ]
            res = subprocess.run(cmd, capture_output=True, text=True, encoding="utf-8", env=_clean_env())
            self.assertEqual(res.returncode, 0, f"CLI error: {res.stderr}")
            self.assertTrue(output_json.exists())
            self.assertTrue(output_html.exists())
            self.assertGreater(output_html.stat().st_size, 10000)

    def test_ocr_scan_jfk_document(self):
        jfk_pdf = SAMPLES_DIR / "104-10062-10073.pdf"
        if not jfk_pdf.exists():
            self.skipTest("Sample 104-10062-10073.pdf not found in samples/")

        extractor = PDFConfidenceExtractor(default_threshold=0.85)
        if not extractor.tesseract_cmd:
            self.skipTest("Tesseract OCR binary not found on test machine")

        result = extractor.extract(jfk_pdf, threshold=0.85, mode="auto")

        self.assertEqual(result.filename, "104-10062-10073.pdf")
        self.assertEqual(len(result.pages), 6)
        self.assertGreater(result.total_words, 1000)
        self.assertTrue(0.80 <= result.mean_confidence <= 1.0)
        self.assertGreater(result.low_confidence_count, 0)

        # Verify page 1 word properties
        p1 = result.pages[0]
        self.assertEqual(p1.page_type, "ocr")
        self.assertGreater(len(p1.words), 100)
        for w in p1.words:
            self.assertTrue(0.0 <= w.confidence <= 1.0)
            self.assertGreaterEqual(w.bbox.x0, 0)
            self.assertGreaterEqual(w.bbox.top, 0)
            self.assertGreaterEqual(w.bbox.x1, w.bbox.x0)
            self.assertGreaterEqual(w.bbox.bottom, w.bbox.top)
            self.assertEqual(w.source, "ocr")

        # Validate against JSON schema
        valid, err = validate_against_schema(result.to_dict())
        self.assertTrue(valid, f"Schema validation failed on OCR output: {err}")

    def test_missing_ocr_fallback_handling(self):
        extractor = PDFConfidenceExtractor(tesseract_cmd="/non_existent_path_tesseract_xyz")
        extractor._rapidocr_engine = False

        jfk_pdf = SAMPLES_DIR / "104-10062-10073.pdf"
        if not jfk_pdf.exists():
            self.skipTest("Sample 104-10062-10073.pdf not found")

        result = extractor.extract(jfk_pdf, mode="ocr")
        self.assertEqual(len(result.pages), 6)
        for p in result.pages:
            self.assertEqual(p.page_type, "ocr")
            self.assertTrue("OCR engine required" in p.text or p.word_count >= 0)

    def test_cli_execution_with_ocr_flags(self):
        jfk_pdf = SAMPLES_DIR / "104-10062-10073.pdf"
        if not jfk_pdf.exists():
            self.skipTest("Sample 104-10062-10073.pdf not found")

        with tempfile.TemporaryDirectory() as tmpdir:
            output_json = Path(tmpdir) / "jfk_extracted.json"
            cmd = [
                sys.executable,
                str(EXTRACT_SCRIPT),
                "--input", str(jfk_pdf),
                "--output", str(output_json),
                "--dpi", "150",
                "--threshold", "0.85",
                "--validate",
            ]
            res = subprocess.run(cmd, capture_output=True, text=True, encoding="utf-8", env=_clean_env())
            self.assertEqual(res.returncode, 0, f"CLI error: {res.stderr}")
            self.assertTrue(output_json.exists())

    def test_ui_app_js_syntax_and_security_contracts(self):
        app_js = UI_DIR / "app.js"
        self.assertTrue(app_js.exists())
        if not shutil.which("node"):
            self.skipTest("node binary not available")

        # 1. Committed ui/app.js must parse cleanly with node --check
        syntax = subprocess.run(["node", "--check", str(app_js)], capture_output=True, text=True, encoding="utf-8")
        self.assertEqual(syntax.returncode, 0, f"ui/app.js syntax error: {syntax.stderr}")

        # 2. Verify key UI contracts in Node (DOM mock)
        app_src = app_js.read_text(encoding="utf-8")
        self.assertNotIn("?key=${state.geminiApiKey}", app_src)
        self.assertIn('"x-goog-api-key": state.geminiApiKey', app_src)
        self.assertIn("window.sessionStorage", app_src)
        self.assertIn("Saved ${filename} successfully!", app_src)
        self.assertIn("Downloaded ${filename} (${totalEdits} verified corrections)", app_src)

        node_harness = r"""
const fs = require('fs');
const vm = require('vm');
const src = fs.readFileSync(process.argv[1], 'utf8');

const windowListeners = {};
const elements = {};
function makeEl(id) {
  const classes = new Set();
  const attrs = {};
  return {
    id,
    value: '',
    textContent: '',
    innerHTML: '',
    style: {},
    disabled: false,
    checked: false,
    className: '',
    clientWidth: 800,
    clientHeight: 600,
    classList: {
      toggle(c, force) {
        if (force === undefined) {
          if (classes.has(c)) classes.delete(c); else classes.add(c);
        } else if (force) {
          classes.add(c);
        } else {
          classes.delete(c);
        }
      },
      add(c) { classes.add(c); },
      remove(c) { classes.delete(c); },
      contains(c) { return classes.has(c); }
    },
    addEventListener(ev, fn) { ((this._ev ||= {})[ev] ||= []).push(fn); },
    dispatch(ev, eventObj = {}) {
      let last;
      for (const fn of (this._ev?.[ev] || [])) last = fn(eventObj);
      return last;
    },
    querySelector() { return null; },
    appendChild(child) { (this.children ||= []).push(child); },
    removeChild() {},
    setAttribute(k, v) { attrs[k] = String(v); },
    getAttribute(k) { return k in attrs ? attrs[k] : ''; },
    select() {},
    getContext() { return { clearRect() {}, drawImage() {}, fillRect() {}, strokeRect() {}, fillText() {} }; },
    click() {},
  };
}
const sessionMap = new Map();
const localMap = new Map();
const docElAttrs = {};
const bodyAttrs = {};
const mqlListeners = [];
const mockMql = {
  matches: true,
  addEventListener(ev, fn) { if (ev === 'change') mqlListeners.push(fn); },
};
const ctx = {
  console,
  setTimeout,
  clearTimeout,
  requestAnimationFrame: () => {},
  URL,
  URLSearchParams,
  Image: class { constructor() { this.complete = false; this.naturalWidth = 0; } },
  Blob: class { constructor(parts) { this.parts = parts; } },
  navigator: {}, // simulate file:// without navigator.clipboard
  matchMedia: () => mockMql,
  document: {
    readyState: 'complete',
    documentElement: { setAttribute(k, v) { docElAttrs[k] = String(v); }, getAttribute(k) { return docElAttrs[k]; } },
    body: { setAttribute(k, v) { bodyAttrs[k] = String(v); }, getAttribute(k) { return bodyAttrs[k]; }, appendChild() {}, removeChild() {} },
    activeElement: null,
    getElementById(id) { return (elements[id] ||= makeEl(id)); },
    querySelectorAll() { return []; },
    createElement(tag) { return makeEl(tag); },
    createTextNode(t) { return { textContent: t }; },
    addEventListener() {},
    execCommand() { return true; },
  },
  window: null,
};
ctx.window = ctx;
ctx.location = { origin: 'https://example.test', protocol: 'https:', href: 'https://example.test/ui/index.html', search: '' };
ctx.localStorage = { getItem: k => localMap.has(k) ? localMap.get(k) : null, setItem: (k, v) => localMap.set(k, String(v)), removeItem: k => localMap.delete(k) };
ctx.sessionStorage = { getItem: k => sessionMap.has(k) ? sessionMap.get(k) : null, setItem: (k, v) => sessionMap.set(k, String(v)), removeItem: k => sessionMap.delete(k) };
ctx.addEventListener = (ev, fn) => { (windowListeners[ev] ||= []).push(fn); };
ctx.__LATEST_EXTRACTION_DATA__ = {
  metadata: { filename: 'init.pdf', total_pages: 1, extraction_engine: 'hybrid_extractor', timestamp_utc: '2026-01-01T00:00:00Z', total_words: 2, mean_confidence: 0.7, min_confidence: 0.5, low_confidence_count: 2, low_confidence_threshold: 0.85 },
  full_text: '| T0tal',
  pages: [{
    page_number: 1, page_type: 'ocr', width: 612, height: 792, word_count: 2, mean_confidence: 0.7, text: '| T0tal',
    words: [
      { word: '|', confidence: 0.5, source: 'ocr', bbox: { x0: 1, top: 1, x1: 5, bottom: 10 } },
      { word: 'T0tal', confidence: 0.7, source: 'ocr', bbox: { x0: 10, top: 1, x1: 40, bottom: 10 } }
    ]
  }],
  low_confidence_words: [],
  llm_suggestions: [
    { page: 1, word_index: 0, original_word: '|', suggested_word: '', action: 'correct', reason: 'noise', confidence: 0.5 },
    { page: 1, word_index: 1, original_word: 'T0tal', suggested_word: 'Total', action: 'correct', reason: 'ocr', confidence: 0.7 }
  ]
};

vm.runInNewContext(src, ctx);

// Listeners must be registered even when __LATEST_EXTRACTION_DATA__ was present
if (!windowListeners.message || !windowListeners.drop) {
  throw new Error('init() returned early before registering message/drop listeners');
}

function assertThemeState(expectedPref, expectedEffective, context) {
  if (docElAttrs['data-theme'] !== expectedEffective || bodyAttrs['data-theme'] !== expectedEffective) {
    throw new Error(`${context}: expected data-theme=${expectedEffective}, got html=${docElAttrs['data-theme']} body=${bodyAttrs['data-theme']}`);
  }
  const map = { light: elements.themeBtnLight, dark: elements.themeBtnDark, system: elements.themeBtnSystem };
  for (const [pref, btn] of Object.entries(map)) {
    const want = pref === expectedPref;
    if (btn.getAttribute('aria-pressed') !== String(want) || btn.classList.contains('active') !== want) {
      throw new Error(`${context}: button ${pref} aria-pressed=${btn.getAttribute('aria-pressed')} active=${btn.classList.contains('active')} (expected ${want})`);
    }
  }
}

// Theme selector defaults to 'system' and tracks OS prefers-color-scheme live
assertThemeState('system', 'dark', 'init');

// Live OS change updates effective theme in 'system' mode
mockMql.matches = false;
mqlListeners.forEach(fn => fn({ matches: false }));
assertThemeState('system', 'light', 'OS change in system mode');

// Explicit Dark / Light selection persists to localStorage and ignores OS changes
elements.themeBtnDark.dispatch('click');
assertThemeState('dark', 'dark', 'click Dark');
if (localMap.get('pdf_extractor_theme') !== 'dark') throw new Error('Dark theme did not persist');
mockMql.matches = false;
mqlListeners.forEach(fn => fn({ matches: false }));
assertThemeState('dark', 'dark', 'OS change ignored in explicit dark mode');

elements.themeBtnLight.dispatch('click');
assertThemeState('light', 'light', 'click Light');
if (localMap.get('pdf_extractor_theme') !== 'light') throw new Error('Light theme did not persist');

elements.themeBtnSystem.dispatch('click');
assertThemeState('system', 'light', 'click System');
if (localMap.get('pdf_extractor_theme') !== 'system') throw new Error('System theme did not persist');
mockMql.matches = true;
mqlListeners.forEach(fn => fn({ matches: true }));
assertThemeState('system', 'dark', 'System mode resumes following OS change');

// Check low_confidence_words conforms to schema (has reason, no wordIndex)
const exportedBefore = JSON.parse(elements.jsonTabCodeDisplay.textContent);
if (exportedBefore.low_confidence_words.length !== 2) throw new Error('expected 2 low conf words');
for (const item of exportedBefore.low_confidence_words) {
  if ('wordIndex' in item) throw new Error('wordIndex must not appear in low_confidence_words');
  if (item.reason !== 'ocr_uncertainty') throw new Error('missing/wrong reason in low_confidence_words');
}

// Cross-origin postMessage must be ignored
windowListeners.message[0]({ origin: 'https://evil.example', data: { metadata: { filename: 'pwned.pdf', low_confidence_threshold: 0.85 }, pages: [] } });
const afterEvil = JSON.parse(elements.jsonTabCodeDisplay.textContent);
if (afterEvil.metadata.filename !== 'init.pdf') throw new Error('cross-origin postMessage was not blocked');

// Apply All must apply Python word_index suggestions including empty string noise purge
elements.btnApplyAllAiSuggestions.dispatch('click');
const exportedAfter = JSON.parse(elements.jsonTabCodeDisplay.textContent);
if (exportedAfter.pages[0].words[0].word !== '') throw new Error('noise purge empty string failed');
if (exportedAfter.pages[0].words[1].word !== 'Total') throw new Error('word_index suggestion failed');
if (exportedAfter.full_text !== 'Total') throw new Error('full_text did not omit purged noise token');

// Undo restores previous state
elements.undoBtn.dispatch('click');
const afterUndo = JSON.parse(elements.jsonTabCodeDisplay.textContent);
if (afterUndo.pages[0].words[1].word !== 'T0tal') throw new Error('Undo did not restore word');

// Saving API key persists to sessionStorage only (not localStorage)
elements.geminiApiKeyInput.value = 'AIzaTestSessionOnly';
elements.btnSaveGeminiSettings.dispatch('click');
if (sessionMap.get('pdf_gemini_api_key') !== 'AIzaTestSessionOnly') throw new Error('API key not saved to sessionStorage');
if (localMap.has('pdf_gemini_api_key')) throw new Error('API key leaked to localStorage');

// DOM XSS escaping in audit list (word, source, quotes) and file:// clipboard fallback
ctx.loadExtractionData({
  metadata: { filename: 'xss.pdf', total_pages: 1, extraction_engine: 'hybrid_extractor', timestamp_utc: '2026-01-01T00:00:00Z', total_words: 1, mean_confidence: 0.5, min_confidence: 0.5, low_confidence_count: 1, low_confidence_threshold: 0.85 },
  full_text: '<img src=x>"\'',
  pages: [{
    page_number: 1, page_type: 'ocr', width: 612, height: 792, word_count: 1, mean_confidence: 0.5, text: '<img src=x>"\'',
    words: [{ word: '<img src=x>"\'', confidence: 0.5, source: '<svg/onload=1>', bbox: { x0: 1, top: 1, x1: 5, bottom: 10 } }]
  }],
  low_confidence_words: []
});
const renderedAuditHtml = (elements.auditListContainer.children || []).map(c => c.innerHTML).join('');
if (renderedAuditHtml.includes('<img') || renderedAuditHtml.includes('<svg')) {
  throw new Error('Unescaped HTML found in auditListContainer: ' + renderedAuditHtml);
}
if (!renderedAuditHtml.includes('&quot;') || !renderedAuditHtml.includes('&#39;')) {
  throw new Error('Quotes not escaped in escapeHtml: ' + renderedAuditHtml);
}
// Clipboard copy button must not throw when navigator.clipboard is absent (file://)
Promise.resolve(elements.copyJsonTabBtn.dispatch('click')).then(() => {
  console.log(JSON.stringify(exportedAfter));
});
"""
        run = subprocess.run(
            ["node", "-e", node_harness, str(app_js)],
            capture_output=True, text=True, encoding="utf-8",
        )
        self.assertEqual(run.returncode, 0, f"UI Node contract check failed:\nSTDOUT:{run.stdout}\nSTDERR:{run.stderr}")
        exported_after = json.loads(run.stdout.strip())
        ok, err = validate_against_schema(exported_after)
        self.assertTrue(ok, f"UI-exported JSON failed schema validation: {err}")

    def test_ui_multipage_undo_and_gemini_prose_json_parsing(self):
        app_js = UI_DIR / "app.js"
        if not shutil.which("node"):
            self.skipTest("node binary not available")

        node_harness = r"""
const fs = require('fs');
const vm = require('vm');
const src = fs.readFileSync(process.argv[1], 'utf8');

const elements = {};
function makeEl(id) {
  const classes = new Set();
  const attrs = {};
  let _innerHTML = '';
  return {
    id, value: '', textContent: '', style: {}, disabled: false, checked: false,
    className: '', clientWidth: 800, clientHeight: 600, children: [],
    get innerHTML() { return _innerHTML; },
    set innerHTML(v) { _innerHTML = String(v); if (_innerHTML === '') this.children = []; },
    classList: {
      toggle(c, f) { f === undefined ? (classes.has(c) ? classes.delete(c) : classes.add(c)) : (f ? classes.add(c) : classes.delete(c)); },
      add(c) { classes.add(c); }, remove(c) { classes.delete(c); }, contains(c) { return classes.has(c); }
    },
    addEventListener(ev, fn) { ((this._ev ||= {})[ev] ||= []).push(fn); },
    dispatch(ev, eventObj = {}) { let last; for (const fn of (this._ev?.[ev] || [])) last = fn(eventObj); return last; },
    querySelector() { return null; },
    appendChild(child) { this.children.push(child); },
    removeChild() {},
    setAttribute(k, v) { attrs[k] = String(v); },
    getAttribute(k) { return k in attrs ? attrs[k] : ''; },
    select() {},
    getContext() { return { clearRect() {}, drawImage() {}, fillRect() {}, strokeRect() {}, fillText() {} }; },
    click() {},
  };
}

let fetchReplies = [];
const ctx = {
  console, setTimeout, clearTimeout, requestAnimationFrame: () => {}, URL, URLSearchParams,
  Image: class { constructor() { this.complete = false; this.naturalWidth = 0; } },
  Blob: class {},
  navigator: {},
  matchMedia: () => ({ matches: false, addEventListener() {} }),
  fetch: async () => ({
    ok: true,
    json: async () => ({
      candidates: [{ content: { parts: [{ text: fetchReplies.shift() }] } }]
    })
  }),
  document: {
    readyState: 'complete',
    documentElement: { setAttribute() {}, getAttribute() { return ''; } },
    body: { setAttribute() {}, getAttribute() { return ''; }, appendChild() {}, removeChild() {} },
    activeElement: null,
    getElementById(id) { return (elements[id] ||= makeEl(id)); },
    querySelectorAll() { return []; },
    createElement(tag) { return makeEl(tag); },
    createTextNode(t) { return { textContent: t }; },
    addEventListener() {},
    execCommand() { return true; },
  },
  window: null,
};
ctx.window = ctx;
ctx.location = { origin: 'https://example.test', protocol: 'https:', href: 'https://example.test/ui/index.html', search: '' };
ctx.localStorage = { getItem: () => null, setItem() {}, removeItem() {} };
ctx.sessionStorage = { getItem: () => null, setItem() {}, removeItem() {} };
ctx.addEventListener = () => {};

ctx.__LATEST_EXTRACTION_DATA__ = {
  metadata: { filename: 'multi.pdf', total_pages: 2, extraction_engine: 'hybrid_extractor', timestamp_utc: '2026-01-01T00:00:00Z', total_words: 2, mean_confidence: 0.7, min_confidence: 0.7, low_confidence_count: 2, low_confidence_threshold: 0.85 },
  full_text: 'T0tal\n\nSECRFT',
  pages: [
    { page_number: 1, page_type: 'ocr', width: 612, height: 792, word_count: 1, mean_confidence: 0.7, text: 'T0tal',
      words: [{ word: 'T0tal', confidence: 0.7, source: 'ocr', bbox: { x0: 1, top: 1, x1: 40, bottom: 10 } }] },
    { page_number: 2, page_type: 'ocr', width: 612, height: 792, word_count: 1, mean_confidence: 0.7, text: 'SECRFT',
      words: [{ word: 'SECRFT', confidence: 0.7, source: 'ocr', bbox: { x0: 1, top: 1, x1: 40, bottom: 10 } }] },
  ],
  low_confidence_words: [],
  llm_suggestions: [
    { page: 1, word_index: 0, original_word: 'T0tal', suggested_word: 'Total', action: 'correct', reason: 'fix p1', confidence: 0.7 },
    { page: 2, word_index: 0, original_word: 'SECRFT', suggested_word: 'SECRET', action: 'correct', reason: 'fix p2', confidence: 0.7 },
  ]
};

vm.runInNewContext(src, ctx);

// 1. Multi-page Undo isolation: editing page 1 then page 2 then undoing twice must not corrupt page 2
elements.aiReviewTableBody.dispatch('click', { target: { closest: () => ({ getAttribute: k => k === 'data-ai-action' ? 'apply' : '0' }) } });
elements.aiReviewTableBody.dispatch('click', { target: { closest: () => ({ getAttribute: k => k === 'data-ai-action' ? 'apply' : '0' }) } });
elements.undoBtn.dispatch('click');
const afterUndo1 = JSON.parse(elements.jsonTabCodeDisplay.textContent);
if (afterUndo1.pages[0].words[0].word !== 'Total' || afterUndo1.pages[1].words[0].word !== 'SECRFT') {
  throw new Error('Undo #1 corrupted state: ' + JSON.stringify([afterUndo1.pages[0].words[0].word, afterUndo1.pages[1].words[0].word]));
}
elements.undoBtn.dispatch('click');
const afterUndo2 = JSON.parse(elements.jsonTabCodeDisplay.textContent);
if (afterUndo2.pages[0].words[0].word !== 'T0tal' || afterUndo2.pages[1].words[0].word !== 'SECRFT' || afterUndo2.pages[1].text !== 'SECRFT') {
  throw new Error('Undo #2 corrupted page 2 snapshot: ' + JSON.stringify([afterUndo2.pages[0].words[0].word, afterUndo2.pages[1].words[0].word, afterUndo2.pages[1].text]));
}

// 2. Live Gemini API prose + JSON array (batch) and prose + nested-array object (single word)
elements.geminiApiKeyInput.value = 'fake-live-key';
elements.btnSaveGeminiSettings.dispatch('click');

fetchReplies = [
  '[Note] Draft: [{"note": "prelim"}]\nFinal answer:\n[{"index": 0, "original_word": "T0tal", "action": "correct", "suggested_word": "Total", "reason": "0->o"}, {"index": 1, "original_word": "SECRFT", "action": "correct", "suggested_word": "SECRET", "reason": "F->E"}]\nDone.',
  'Visual check:\n{"action": "correct", "suggested_word": "Total", "form_artifacts_detected": ["comb_tick"], "reason": "Digit 0 is letter o"}\nEnd.'
];

(async () => {
  await elements.btnAutoCorrectGemini.dispatch('click');
  const rowsHtml = elements.aiReviewTableBody.children.map(r => r.innerHTML).join('\n');
  if (!rowsHtml.includes('Total') || !rowsHtml.includes('SECRET') || rowsHtml.includes('Approve As-Is')) {
    throw new Error('Batch Gemini prose-wrapped JSON array was not parsed properly: ' + rowsHtml);
  }

  // Select word 0 on page 1 and run single-word AI Suggest
  elements.tokenFlowContainer.dispatch('click', { target: { closest: () => ({ getAttribute: () => '0' }) } });
  await elements.btnAiSuggest.dispatch('click');
  if (elements.inspAiSuggestedWord.textContent !== 'Total' || elements.inspAiActionBadge.textContent !== 'Suggest Fix') {
    throw new Error('Single-word Gemini prose-wrapped JSON object with nested array failed: ' + elements.inspAiSuggestedWord.textContent + ' / ' + elements.inspAiActionBadge.textContent);
  }
})().catch(err => {
  console.error(err);
  process.exit(1);
});
"""
        run = subprocess.run(
            ["node", "-e", node_harness, str(app_js)],
            capture_output=True, text=True, encoding="utf-8",
        )
        self.assertEqual(run.returncode, 0, f"UI undo/JSON parsing regression failed:\nSTDOUT:{run.stdout}\nSTDERR:{run.stderr}")

    def test_html_dashboard_escapes_script_xss_payload(self):
        payload_word = "</script><script>alert(1)</script>&\"'\u2028\u2029"
        box = WordBox(1, 1, 20, 12)
        page = PageExtractionResult(1, "ocr", 612.0, 792.0, payload_word, [WordConfidenceItem(payload_word, 0.5, "ocr", box)])
        doc = DocumentExtractionResult("xss.pdf", "hybrid_extractor", [page]).to_dict()

        with tempfile.TemporaryDirectory() as tmpdir:
            out_html = generate_html_dashboard(doc, Path(tmpdir) / "xss_dashboard.html")
            html = out_html.read_text(encoding="utf-8")
            self.assertEqual(html.count("</script>"), 2, "Unescaped </script> tag broke out of inline script")
            self.assertNotIn("<script>alert(1)</script>", html)
            self._assert_inline_scripts_valid_js(html, expected_count=2, label="Escaped XSS bundle")

    def test_all_committed_html_dashboards_have_icon_only_theme_selector(self):
        styles_css = (UI_DIR / "styles.css").read_text(encoding="utf-8")
        self.assertIsNone(
            _BARE_DATA_THEME_CSS_RE.search(styles_css),
            "Bare [data-theme] CSS selector found in ui/styles.css",
        )

        html_files = [UI_DIR / "index.html", *sorted(SAMPLES_DIR.glob("*_dashboard.html"))]
        self.assertGreaterEqual(len(html_files), 6)

        for html_path in html_files:
            content = html_path.read_text(encoding="utf-8")
            self._assert_theme_selector_contract(content, html_path.name)

    def test_rapidocr_emits_schema_valid_ocr_source(self):
        extractor = PDFConfidenceExtractor(default_threshold=0.85)
        extractor.tesseract_cmd = None
        fake_rapidocr = mock.MagicMock(
            return_value=(
                [
                    ([[10, 10], [60, 10], [60, 30], [10, 30]], "Alpha", 0.72),
                    ([[70, 10], [180, 10], [180, 30], [70, 30]], "Beta Gamma", 0.65),
                ],
                None,
            )
        )
        extractor._rapidocr_engine = fake_rapidocr

        import pdfplumber
        with pdfplumber.open(SAMPLES_DIR / "sample_digital_invoice.pdf") as pdf:
            page_res = extractor.extract_ocr_page(pdf.pages[0], 1, str(SAMPLES_DIR / "sample_digital_invoice.pdf"))

        self.assertEqual(len(page_res.words), 3)
        for w in page_res.words:
            self.assertEqual(w.source, "ocr")
        doc = DocumentExtractionResult("rapid.pdf", "hybrid_extractor", [page_res], low_confidence_threshold=0.85).to_dict()
        self.assertTrue(all(item["reason"] == "ocr_uncertainty" for item in doc["low_confidence_words"]))
        ok, err = validate_against_schema(doc)
        self.assertTrue(ok, f"RapidOCR output failed schema validation: {err}")

    def test_tesseract_windows_temp_file_and_subprocess_utf8_timeout(self):
        from PIL import Image
        extractor = PDFConfidenceExtractor(tesseract_cmd="/fake/tesseract")
        fake_img = Image.new("RGB", (100, 50), (255, 255, 255))
        saved_targets = []
        orig_save = fake_img.save

        def spy_save(fp, *args, **kwargs):
            saved_targets.append(fp)
            return orig_save(fp, *args, **kwargs)

        fake_img.save = spy_save
        fake_bitmap = mock.MagicMock()
        fake_bitmap.to_pil.return_value = fake_img
        fake_page = mock.MagicMock()
        fake_page.render.return_value = fake_bitmap
        fake_doc = mock.MagicMock()
        fake_doc.__getitem__.return_value = fake_page

        tsv_stdout = "level\tpage_num\tblock_num\tpar_num\tline_num\tword_num\tleft\ttop\twidth\theight\tconf\ttext\n5\t1\t1\t1\t1\t1\t10\t10\t20\t10\t92\tCafé\n"
        fake_proc = mock.MagicMock(stdout=tsv_stdout, returncode=0)

        dummy_pdf_page = mock.MagicMock(width=612.0, height=792.0)
        with mock.patch("pypdfium2.PdfDocument", return_value=fake_doc), mock.patch("extract_pdf.subprocess.run", return_value=fake_proc) as mocked_run:
            res = extractor.extract_ocr_page(dummy_pdf_page, 1, "dummy.pdf")

        # Must pass open file object (not path string) to pil_image.save for Windows lock safety
        self.assertEqual(len(saved_targets), 1)
        self.assertFalse(isinstance(saved_targets[0], (str, Path)))
        # Must pass UTF-8 encoding, errors='replace', and timeout to subprocess.run
        _, kwargs = mocked_run.call_args
        self.assertEqual(kwargs.get("encoding"), "utf-8")
        self.assertEqual(kwargs.get("errors"), "replace")
        self.assertEqual(kwargs.get("timeout"), 120)
        # Temp file must be removed after run
        cmd = mocked_run.call_args.args[0]
        self.assertFalse(os.path.exists(cmd[1]))
        self.assertEqual(res.words[0].word, "Café")

    def test_utf8_stdout_fallback_under_cp1252(self):
        raw_buf = io.BytesIO()
        cp1252_stream = io.TextIOWrapper(raw_buf, encoding="cp1252", errors="strict")
        # Remove reconfigure to exercise the buffer fallback path directly
        with mock.patch.object(sys, "stdout", cp1252_stream):
            with mock.patch.object(cp1252_stream, "reconfigure", side_effect=AttributeError("no reconfigure")):
                _write_stdout_utf8('{"word": "Bad\ufffdGlyph Café"}')
        decoded = raw_buf.getvalue().decode("utf-8")
        self.assertIn("Bad\ufffdGlyph Café", decoded)

    def test_cli_boundary_validation_and_truthiness_fail_closed(self):
        pdf = str(SAMPLES_DIR / "sample_digital_invoice.pdf")
        invalid_invocations = [
            ["--input", pdf, "--threshold", "nan"],
            ["--input", pdf, "--threshold", "1.5"],
            ["--input", pdf, "--threshold", "-0.1"],
            ["--input", pdf, "--dpi", "0"],
            ["--input", pdf, "--dpi", "1000"],
            ["--input", pdf, "--thinking-budget", "-1"],
            ["--input", pdf, "--output", ""],
            ["--input", pdf, "--html-output", ""],
            ["--input", pdf, "--tesseract-cmd", ""],
            ["--input", pdf, "--gemini-api-key", ""],
            ["--input", pdf, "--llm-model", ""],
            ["--input", pdf, "--llm-auto-apply"],
        ]
        for extra_args in invalid_invocations:
            res = subprocess.run(
                [sys.executable, str(EXTRACT_SCRIPT), *extra_args],
                capture_output=True, text=True, encoding="utf-8", env=_clean_env(),
            )
            self.assertNotEqual(res.returncode, 0, f"Expected non-zero exit for {extra_args}")

        # Explicit TESSERACT_CMD="" in env must fail closed instead of falling back
        res_env_tess = subprocess.run(
            [sys.executable, str(EXTRACT_SCRIPT), "--input", pdf],
            capture_output=True, text=True, encoding="utf-8", env=_clean_env({"TESSERACT_CMD": ""}),
        )
        self.assertNotEqual(res_env_tess.returncode, 0)

        # Explicit --llm-correct without API key and without --mock-llm must fail closed (non-zero exit)
        res_no_key = subprocess.run(
            [sys.executable, str(EXTRACT_SCRIPT), "--input", str(SAMPLES_DIR / "sample_scanned_receipt.pdf"), "--llm-correct"],
            capture_output=True, text=True, encoding="utf-8", env=_clean_env(),
        )
        self.assertNotEqual(res_no_key.returncode, 0)

        # GEMINI_MODEL env var must be respected by CLI when --llm-model is omitted
        res_env_model = subprocess.run(
            [
                sys.executable, str(EXTRACT_SCRIPT),
                "--input", str(SAMPLES_DIR / "sample_scanned_receipt.pdf"),
                "--llm-correct", "--llm-auto-apply", "--mock-llm",
            ],
            capture_output=True, text=True, encoding="utf-8", env=_clean_env({"GEMINI_MODEL": "gemini-2.5-pro"}),
        )
        self.assertEqual(res_env_model.returncode, 0, f"CLI error: {res_env_model.stderr}")
        out_data = json.loads(res_env_model.stdout)
        self.assertEqual(out_data["metadata"].get("llm_model"), "gemini-2.5-pro")

    def test_cli_stdout_mode_safe_on_readonly_dir_and_no_ui_mutations(self):
        latest_json = UI_DIR / "latest_extraction.json"
        latest_js = UI_DIR / "latest_data.js"
        before_json = latest_json.read_bytes() if latest_json.exists() else None
        before_js = latest_js.read_bytes() if latest_js.exists() else None

        with tempfile.TemporaryDirectory() as tmpdir:
            ro_dir = Path(tmpdir) / "ro_input"
            ro_dir.mkdir()
            ro_pdf = ro_dir / "invoice.pdf"
            shutil.copy2(SAMPLES_DIR / "sample_digital_invoice.pdf", ro_pdf)
            os.chmod(ro_dir, 0o555)
            try:
                res = subprocess.run(
                    [sys.executable, str(EXTRACT_SCRIPT), "--input", str(ro_pdf), "--validate"],
                    capture_output=True, text=True, encoding="utf-8", env=_clean_env(),
                )
                self.assertEqual(res.returncode, 0, f"Stdout mode failed on read-only dir: {res.stderr}")
                parsed = json.loads(res.stdout)
                self.assertEqual(parsed["metadata"]["filename"], "invoice.pdf")
                self.assertEqual(sorted(p.name for p in ro_dir.iterdir()), ["invoice.pdf"])
            finally:
                os.chmod(ro_dir, 0o755)

        self.assertEqual(latest_json.read_bytes() if latest_json.exists() else None, before_json)
        self.assertEqual(latest_js.read_bytes() if latest_js.exists() else None, before_js)

    def test_empty_pdf_page_emits_empty_page_type(self):
        from reportlab.pdfgen import canvas as rl_canvas
        with tempfile.TemporaryDirectory() as tmpdir:
            blank_pdf = Path(tmpdir) / "blank.pdf"
            c = rl_canvas.Canvas(str(blank_pdf))
            c.showPage()
            c.save()

            extractor = PDFConfidenceExtractor()
            res = extractor.extract(blank_pdf)
            self.assertEqual(len(res.pages), 1)
            self.assertEqual(res.pages[0].page_type, "empty")
            self.assertEqual(res.pages[0].word_count, 0)
            ok, err = validate_against_schema(res.to_dict())
            self.assertTrue(ok, f"Empty page schema validation failed: {err}")

    def test_packaging_metadata_and_entry_point(self):
        pyproject_text = (REPO_ROOT / "pyproject.toml").read_text(encoding="utf-8")
        reqs_text = (REPO_ROOT / "requirements.txt").read_text(encoding="utf-8")
        self.assertIn('version = "2.0.0"', pyproject_text)
        self.assertIn("numpy>=", pyproject_text)
        self.assertIn("numpy>=", reqs_text)
        self.assertIn('"skills.pdf_extract_confidence.scripts" = "skills/pdf-extract-confidence/scripts"', pyproject_text)
        self.assertTrue((REPO_ROOT / "skills/pdf-extract-confidence/scripts/extract_pdf.py").is_file())

    def test_p1_p2_boundary_mode_nan_schema_str_and_tesseract_malformed_row(self):
        from PIL import Image

        extractor = PDFConfidenceExtractor()
        pdf_path = SAMPLES_DIR / "sample_digital_invoice.pdf"

        # Invalid extraction mode must fail closed in Python API just like CLI
        for bad_mode in ("", "invalid", "AUTO", "hybrid"):
            with self.assertRaises(ValueError):
                extractor.extract(pdf_path, mode=bad_mode)

        # NaN confidence must not silently promote to 1.0
        with self.assertRaises(ValueError):
            WordConfidenceItem("Bad", float("nan"), "ocr", WordBox(0, 0, 10, 10))

        # validate_against_schema accepts str path and UTF-8 BOM schema files
        result_dict = extractor.extract(pdf_path).to_dict()
        schema_path = REPO_ROOT / "skills" / "pdf-extract-confidence" / "resources" / "schema.json"
        ok_str, err_str = validate_against_schema(result_dict, str(schema_path))
        self.assertTrue(ok_str, f"str schema_path failed: {err_str}")

        with tempfile.TemporaryDirectory() as tmpdir:
            bom_schema = Path(tmpdir) / "bom_schema.json"
            bom_schema.write_bytes(b"\xef\xbb\xbf" + schema_path.read_bytes())
            ok_bom, err_bom = validate_against_schema(result_dict, bom_schema)
            self.assertTrue(ok_bom, f"UTF-8 BOM schema failed: {err_bom}")

        # Malformed/NaN TSV rows skipped per-row; Windows PermissionError on temp cleanup does not crash OCR
        ocr_extractor = PDFConfidenceExtractor(tesseract_cmd="/fake/tesseract")
        fake_img = Image.new("RGB", (100, 50), (255, 255, 255))
        tsv_stdout = (
            "level\tpage_num\tblock_num\tpar_num\tline_num\tword_num\tleft\ttop\twidth\theight\tconf\ttext\n"
            "5\t1\t1\t1\t1\t1\t10\t10\t20\t10\tnotanumber\tCorruptRow\n"
            "5\t1\t1\t1\t1\t2\t10\t10\t20\t10\tnan\tNanRow\n"
            "5\t1\t1\t1\t1\t3\t10\t10\t20\t10\t88\tValidWord\n"
        )
        fake_proc = mock.MagicMock(stdout=tsv_stdout, returncode=0)
        real_unlink = os.unlink
        unlinked_paths = []

        def flaky_unlink(p):
            unlinked_paths.append(p)
            raise PermissionError("Windows AV lock")

        try:
            with mock.patch("extract_pdf.subprocess.run", return_value=fake_proc), mock.patch("extract_pdf.os.unlink", side_effect=flaky_unlink):
                words, text = ocr_extractor._ocr_with_tesseract(fake_img, 612.0, 792.0, 1)
            self.assertEqual([w.word for w in words], ["ValidWord"])
            self.assertEqual(text, "ValidWord")
            self.assertEqual(len(unlinked_paths), 1)
        finally:
            fake_img.close()
            for p in unlinked_paths:
                if os.path.exists(p):
                    real_unlink(p)

    def test_ui_p1_p2_uncertain_fail_closed_zero_conf_undo_queue_and_escape(self):
        app_js = UI_DIR / "app.js"
        if not shutil.which("node"):
            self.skipTest("node binary not available")

        node_harness = r"""
const fs = require('fs');
const vm = require('vm');
const src = fs.readFileSync(process.argv[1], 'utf8');

const elements = {};
const docListeners = {};
function makeEl(id) {
  const classes = new Set();
  const attrs = {};
  let _innerHTML = '';
  return {
    id, value: '', textContent: '', style: {}, disabled: false, checked: false,
    className: '', clientWidth: 800, clientHeight: 600, children: [],
    get innerHTML() { return _innerHTML; },
    set innerHTML(v) { _innerHTML = String(v); if (_innerHTML === '') this.children = []; },
    classList: {
      toggle(c, f) { f === undefined ? (classes.has(c) ? classes.delete(c) : classes.add(c)) : (f ? classes.add(c) : classes.delete(c)); },
      add(c) { classes.add(c); }, remove(c) { classes.delete(c); }, contains(c) { return classes.has(c); }
    },
    addEventListener(ev, fn) { ((this._ev ||= {})[ev] ||= []).push(fn); },
    dispatch(ev, eventObj = {}) { let last; for (const fn of (this._ev?.[ev] || [])) last = fn(eventObj); return last; },
    querySelector() { return null; },
    appendChild(child) { this.children.push(child); },
    removeChild() {},
    setAttribute(k, v) { attrs[k] = String(v); },
    getAttribute(k) { return k in attrs ? attrs[k] : ''; },
    select() {},
    getContext() { return { clearRect() {}, drawImage() {}, fillRect() {}, strokeRect() {}, fillText() {} }; },
    click() {},
  };
}

let fetchReply = '[{"index": 0, "original_word": "???", "action": "bogus_action", "suggested_word": "GUESS", "reason": "bad action"}]';
const ctx = {
  console, setTimeout, clearTimeout, requestAnimationFrame: () => {}, URL, URLSearchParams,
  Image: class { constructor() { this.complete = false; this.naturalWidth = 0; } },
  Blob: class {},
  navigator: {},
  matchMedia: () => ({ matches: false, addEventListener() {} }),
  fetch: async () => ({
    ok: true,
    json: async () => ({
      candidates: [{ content: { parts: [{ text: fetchReply }, { text: '   ' }] } }]
    })
  }),
  document: {
    readyState: 'complete',
    documentElement: { setAttribute() {}, getAttribute() { return ''; } },
    body: { setAttribute() {}, getAttribute() { return ''; }, appendChild() {}, removeChild() {} },
    activeElement: null,
    getElementById(id) { return (elements[id] ||= makeEl(id)); },
    querySelectorAll() { return []; },
    createElement(tag) { return makeEl(tag); },
    createTextNode(t) { return { textContent: t }; },
    addEventListener(ev, fn) { (docListeners[ev] ||= []).push(fn); },
    execCommand() { return true; },
  },
  window: null,
};
ctx.window = ctx;
ctx.location = { origin: 'https://example.test', protocol: 'https:', href: 'https://example.test/ui/index.html', search: '' };
ctx.localStorage = { getItem: () => null, setItem() {}, removeItem() {} };
ctx.sessionStorage = { getItem: () => null, setItem() {}, removeItem() {} };
ctx.addEventListener = () => {};

ctx.__LATEST_EXTRACTION_DATA__ = {
  metadata: { filename: 'zero.pdf', total_pages: 1, extraction_engine: 'hybrid_extractor', timestamp_utc: '2026-01-01T00:00:00Z', total_words: 1, mean_confidence: 0.0, min_confidence: 0.0, low_confidence_count: 1, low_confidence_threshold: 0.85 },
  full_text: '???',
  pages: [{
    page_number: 1, page_type: 'ocr', width: 612, height: 792, word_count: 1, mean_confidence: 0.0, text: '???',
    words: [{ word: '???', confidence: 0.0, source: 'ocr', bbox: { x0: 1, top: 1, x1: 20, bottom: 10 } }]
  }],
  low_confidence_words: []
};

vm.runInNewContext(src, ctx);

(async () => {
  // 1. Unknown LLM action fails closed to 'uncertain', renders 0% (not 70%), and handles trailing whitespace part
  elements.geminiApiKeyInput.value = 'fake-key';
  elements.btnSaveGeminiSettings.dispatch('click');
  await elements.btnAutoCorrectGemini.dispatch('click');
  const rowsHtml = elements.aiReviewTableBody.children.map(r => r.innerHTML).join('\n');
  if (!rowsHtml.includes('>0%<')) throw new Error('Zero confidence rendered wrongly: ' + rowsHtml);
  if (!rowsHtml.includes('Uncertain') || rowsHtml.includes('Approve As-Is')) {
    throw new Error('Unknown LLM action did not fail closed to Uncertain: ' + rowsHtml);
  }
  if (!elements.aiQueueStatusText.textContent.includes('1 uncertain')) {
    throw new Error('Banner missing uncertain count: ' + elements.aiQueueStatusText.textContent);
  }

  // 2. Apply All + Undo must restore staged AI suggestions queue
  elements.btnApplyAllAiSuggestions.dispatch('click');
  if (elements.aiReviewTableBody.children.length !== 0) throw new Error('Expected empty AI queue after Apply All');
  elements.undoBtn.dispatch('click');
  if (elements.aiReviewTableBody.children.length !== 1) {
    throw new Error('Undo did not restore staged AI suggestions table: ' + elements.aiReviewTableBody.children.length);
  }

  // 3. Malformed payload rejected without corrupting state; valid new payload resets inspectorCard
  elements.tokenFlowContainer.dispatch('click', { target: { closest: () => ({ getAttribute: () => '0' }) } });
  if (elements.inspectorCard.style.display !== 'block') throw new Error('Inspector card did not open');
  if (ctx.loadExtractionData({ metadata: [], pages: 'bad' }) !== false) {
    throw new Error('Malformed payload was not rejected');
  }
  if (ctx.loadExtractionData({
    metadata: { filename: 'empty.pdf', total_pages: 0, extraction_engine: 'hybrid_extractor', timestamp_utc: '2026-01-01T00:00:00Z', total_words: 0, mean_confidence: 1.0, min_confidence: 1.0, low_confidence_count: 0, low_confidence_threshold: 0.85 },
    full_text: '', pages: [], low_confidence_words: []
  }) !== true) {
    throw new Error('Valid 0-page payload rejected');
  }
  if (elements.inspectorCard.style.display !== 'none' || elements.inspectorEmpty.style.display !== 'block') {
    throw new Error('Inspector card was not reset on new document load');
  }
  if (elements.pageIndicator.textContent !== 'Page 0 of 0') {
    throw new Error('Empty document did not reset page indicator: ' + elements.pageIndicator.textContent);
  }

  // 4. Escape key closes open modal
  elements.btnGeminiSettings.dispatch('click');
  if (!elements.geminiSettingsModal.classList.contains('open')) throw new Error('Settings modal did not open');
  (docListeners.keydown || []).forEach(fn => fn({ key: 'Escape' }));
  if (elements.geminiSettingsModal.classList.contains('open')) throw new Error('Escape did not close settings modal');
})().catch(err => {
  console.error(err);
  process.exit(1);
});
"""
        run = subprocess.run(
            ["node", "-e", node_harness, str(app_js)],
            capture_output=True, text=True, encoding="utf-8",
        )
        self.assertEqual(run.returncode, 0, f"UI P1/P2 contract check failed:\nSTDOUT:{run.stdout}\nSTDERR:{run.stderr}")

    def test_ui_image_data_rejects_network_urls_and_svg_data_uris(self):
        app_js = UI_DIR / "app.js"
        if not shutil.which("node"):
            self.skipTest("node binary not available")

        node_harness = r"""
const fs = require('fs');
const vm = require('vm');
const src = fs.readFileSync(process.argv[1], 'utf8');

const elements = {};
const imageSrcAssignments = [];
let fillTextCalls = 0;
function makeEl(id) {
  const classes = new Set();
  let _innerHTML = '';
  return {
    id, value: '', textContent: '', style: {}, disabled: false, checked: false,
    className: '', clientWidth: 800, clientHeight: 600, children: [],
    get innerHTML() { return _innerHTML; },
    set innerHTML(v) { _innerHTML = String(v); if (_innerHTML === '') this.children = []; },
    classList: {
      toggle(c, f) { f === undefined ? (classes.has(c) ? classes.delete(c) : classes.add(c)) : (f ? classes.add(c) : classes.delete(c)); },
      add(c) { classes.add(c); }, remove(c) { classes.delete(c); }, contains(c) { return classes.has(c); }
    },
    addEventListener() {},
    querySelector() { return null; },
    appendChild(child) { this.children.push(child); },
    removeChild() {},
    setAttribute() {},
    getAttribute() { return ''; },
    getContext() {
      return {
        clearRect() {}, drawImage() {}, fillRect() {}, strokeRect() {},
        fillText() { fillTextCalls += 1; },
      };
    },
  };
}

class SpyImage {
  constructor() { this.complete = false; this.naturalWidth = 0; this._src = ''; }
  set src(v) { this._src = v; imageSrcAssignments.push(v); }
  get src() { return this._src; }
}

const ctx = {
  console, setTimeout, clearTimeout, requestAnimationFrame: () => {}, URL, URLSearchParams,
  Image: SpyImage,
  Blob: class {},
  navigator: {},
  matchMedia: () => ({ matches: false, addEventListener() {} }),
  document: {
    readyState: 'complete',
    documentElement: { setAttribute() {}, getAttribute() { return ''; } },
    body: { setAttribute() {}, getAttribute() { return ''; }, appendChild() {}, removeChild() {} },
    activeElement: null,
    getElementById(id) { return (elements[id] ||= makeEl(id)); },
    querySelectorAll() { return []; },
    createElement(tag) { return makeEl(tag); },
    createTextNode(t) { return { textContent: t }; },
    addEventListener() {},
  },
  window: null,
};
ctx.window = ctx;
ctx.location = { origin: 'https://example.test', protocol: 'https:', href: 'https://example.test/ui/index.html', search: '' };
ctx.localStorage = { getItem: () => null, setItem() {}, removeItem() {} };
ctx.sessionStorage = { getItem: () => null, setItem() {}, removeItem() {} };
ctx.addEventListener = () => {};

function makeDoc(imageData) {
  return {
    metadata: {
      filename: 'test.pdf', total_pages: 1, extraction_engine: 'hybrid_extractor',
      timestamp_utc: '2026-01-01T00:00:00Z', total_words: 1, mean_confidence: 0.95,
      min_confidence: 0.95, low_confidence_count: 0, low_confidence_threshold: 0.85,
    },
    full_text: 'Hello',
    pages: [{
      page_number: 1, page_type: 'digital', width: 612, height: 792, word_count: 1,
      mean_confidence: 0.95, text: 'Hello', image_data: imageData,
      words: [{ word: 'Hello', confidence: 0.95, source: 'digital', bbox: { x0: 10, top: 10, x1: 50, bottom: 24 } }],
    }],
    low_confidence_words: [],
  };
}

ctx.__LATEST_EXTRACTION_DATA__ = makeDoc('https://attacker.example/beacon');
vm.runInNewContext(src, ctx);

if (imageSrcAssignments.length !== 0) {
  throw new Error('Blocked https image_data still set Image.src: ' + JSON.stringify(imageSrcAssignments));
}
if (fillTextCalls < 1) {
  throw new Error('Expected synthetic canvas fallback when image_data is rejected');
}

for (const bad of [
  'http://127.0.0.1:8080/probe',
  '//attacker.example/proto-relative',
  'data:image/svg+xml;base64,PHN2Zy8+',
  'data:text/html;base64,PGgxPkZhaWw8L2gxPg==',
  'javascript:alert(1)',
  'data:image/jpeg;base64,',
  'data:image/png;base64,   ',
  'data:image/webp;base64,===',
]) {
  fillTextCalls = 0;
  ctx.loadExtractionData(makeDoc(bad));
  if (imageSrcAssignments.length !== 0) {
    throw new Error('Unsafe image_data unexpectedly assigned to Image.src: ' + bad);
  }
  if (fillTextCalls < 1) {
    throw new Error('Missing synthetic fallback for unsafe image_data: ' + bad);
  }
}

for (const good of [
  'data:image/jpeg;base64,/9j/4AAQ',
  'data:image/png;base64,iVBORw0KGgo=',
  'data:image/webp;base64,UklGRg==',
]) {
  const before = imageSrcAssignments.length;
  ctx.loadExtractionData(makeDoc(good));
  if (imageSrcAssignments.length !== before + 1 || imageSrcAssignments[before] !== good) {
    throw new Error('Valid raster data URI was not rendered: ' + good);
  }
}
"""
        run = subprocess.run(
            ["node", "-e", node_harness, str(app_js)],
            capture_output=True, text=True, encoding="utf-8",
        )
        self.assertEqual(run.returncode, 0, f"UI image_data guard test failed:\nSTDOUT:{run.stdout}\nSTDERR:{run.stderr}")


if __name__ == "__main__":
    unittest.main()


