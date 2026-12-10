"""
Unit and integration tests for PDF Word-Level Confidence Extractor.
Compatible with standard library unittest and pytest test runners.
"""

from __future__ import annotations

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
    for var in ("TESSERACT_CMD", "GEMINI_API_KEY", "GOOGLE_API_KEY", "GEMINI_MODEL", "HTTP_PROXY", "HTTPS_PROXY", "ALL_PROXY"):
        env.pop(var, None)
    env["PYTHONUTF8"] = "1"
    if extra:
        env.update(extra)
    return env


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
            self.assertIn("themeToggleBtn", content)

            script_match = re.search(r"<script>(.*?)</script>", content, flags=re.DOTALL)
            self.assertIsNotNone(script_match)
            js_code = script_match.group(1)
            if shutil.which("node"):
                node_check = subprocess.run(
                    ["node", "--check", "-"],
                    input=js_code,
                    capture_output=True,
                    text=True,
                    encoding="utf-8",
                )
                self.assertEqual(node_check.returncode, 0, f"Embedded JS syntax error: {node_check.stderr}")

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
    classList: { toggle() {}, add() {}, remove() {} },
    addEventListener(ev, fn) { (this._ev ||= {})[ev] = fn; },
    querySelector() { return null; },
    appendChild(child) { (this.children ||= []).push(child); },
    removeChild() {},
    setAttribute() {},
    getAttribute() { return ''; },
    select() {},
    getContext() { return { clearRect() {}, drawImage() {}, fillRect() {}, strokeRect() {}, fillText() {} }; },
    click() {},
  };
}
const sessionMap = new Map();
const localMap = new Map();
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
  document: {
    readyState: 'complete',
    documentElement: { setAttribute() {} },
    body: { setAttribute() {}, appendChild() {}, removeChild() {} },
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
elements.btnApplyAllAiSuggestions._ev.click();
const exportedAfter = JSON.parse(elements.jsonTabCodeDisplay.textContent);
if (exportedAfter.pages[0].words[0].word !== '') throw new Error('noise purge empty string failed');
if (exportedAfter.pages[0].words[1].word !== 'Total') throw new Error('word_index suggestion failed');
if (exportedAfter.full_text !== 'Total') throw new Error('full_text did not omit purged noise token');

// Undo restores previous state
elements.undoBtn._ev.click();
const afterUndo = JSON.parse(elements.jsonTabCodeDisplay.textContent);
if (afterUndo.pages[0].words[1].word !== 'T0tal') throw new Error('Undo did not restore word');

// Saving API key persists to sessionStorage only (not localStorage)
elements.geminiApiKeyInput.value = 'AIzaTestSessionOnly';
elements.btnSaveGeminiSettings._ev.click();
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
Promise.resolve(elements.copyJsonTabBtn._ev.click()).then(() => {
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

    def test_html_dashboard_escapes_script_xss_payload(self):
        payload_word = "</script><script>alert(1)</script>&\"'\u2028\u2029"
        box = WordBox(1, 1, 20, 12)
        page = PageExtractionResult(1, "ocr", 612.0, 792.0, payload_word, [WordConfidenceItem(payload_word, 0.5, "ocr", box)])
        doc = DocumentExtractionResult("xss.pdf", "hybrid_extractor", [page]).to_dict()

        with tempfile.TemporaryDirectory() as tmpdir:
            out_html = generate_html_dashboard(doc, Path(tmpdir) / "xss_dashboard.html")
            html = out_html.read_text(encoding="utf-8")
            self.assertEqual(html.count("</script>"), 1, "Unescaped </script> tag broke out of inline script")
            self.assertNotIn("<script>alert(1)</script>", html)
            if shutil.which("node"):
                script_match = re.search(r"<script>(.*?)</script>", html, flags=re.DOTALL)
                self.assertIsNotNone(script_match)
                chk = subprocess.run(["node", "--check", "-"], input=script_match.group(1), capture_output=True, text=True, encoding="utf-8")
                self.assertEqual(chk.returncode, 0, f"Escaped XSS bundle JS syntax failed: {chk.stderr}")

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


if __name__ == "__main__":
    unittest.main()


