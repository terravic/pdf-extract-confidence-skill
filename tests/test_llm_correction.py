"""
Unit and integration tests for Agentic LLM Word Correction Engine.
Tests GeminiWordCorrector prompt generation, context windowing, mock evaluation,
Option A staged suggestions, and Option B auto-apply modes.
"""

from __future__ import annotations

import base64
import copy
import io
import json
import os
from pathlib import Path
import subprocess
import sys
import tempfile
import unittest
from unittest import mock

SCRIPTS_DIR = Path(__file__).resolve().parent.parent / "skills" / "pdf-extract-confidence" / "scripts"
if str(SCRIPTS_DIR) not in sys.path:
    sys.path.insert(0, str(SCRIPTS_DIR))

from extract_pdf import validate_against_schema
from llm_correction import GeminiWordCorrector, FormPatchPreprocessor, _extract_json_array
from PIL import Image, ImageDraw

SAMPLES_DIR = Path(__file__).resolve().parent.parent / "samples"
SCHEMA_PATH = Path(__file__).resolve().parent.parent / "skills" / "pdf-extract-confidence" / "resources" / "schema.json"
LLM_SCRIPT = SCRIPTS_DIR / "llm_correction.py"


def _clean_env() -> dict:
    env = dict(os.environ)
    for var in (
        "GEMINI_API_KEY", "GOOGLE_API_KEY", "GEMINI_MODEL", "TESSERACT_CMD",
        "HTTP_PROXY", "HTTPS_PROXY", "ALL_PROXY", "NO_PROXY",
        "http_proxy", "https_proxy", "all_proxy", "no_proxy",
    ):
        env.pop(var, None)
    env["PYTHONUTF8"] = "1"
    return env


class _MockHTTPResponse:
    def __init__(self, payload: dict):
        self._raw = json.dumps(payload).encode("utf-8")

    def read(self) -> bytes:
        return self._raw

    def __enter__(self):
        return self

    def __exit__(self, exc_type, exc, tb):
        return False


class TestLLMCorrectionEngine(unittest.TestCase):
    """Test suite covering GeminiWordCorrector and CLI LLM workflows."""

    def setUp(self):
        self.sample_extraction = {
            "metadata": {
                "filename": "sample_invoice.pdf",
                "total_pages": 1,
                "extraction_engine": "hybrid_extractor",
                "timestamp_utc": "2026-08-28T12:00:00Z",
                "total_words": 5,
                "mean_confidence": 0.88,
                "min_confidence": 0.71,
                "low_confidence_count": 1,
                "low_confidence_threshold": 0.85,
            },
            "full_text": "Invoice Number: INV-2O26-8841 Date: 2026-08-28",
            "pages": [
                {
                    "page_number": 1,
                    "page_type": "ocr",
                    "width": 612.0,
                    "height": 792.0,
                    "word_count": 5,
                    "mean_confidence": 0.88,
                    "text": "Invoice Number: INV-2O26-8841 Date: 2026-08-28",
                    "words": [
                        {"word": "Invoice", "confidence": 1.0, "source": "digital", "bbox": {"x0": 10, "top": 10, "x1": 40, "bottom": 20}},
                        {"word": "Number:", "confidence": 1.0, "source": "digital", "bbox": {"x0": 45, "top": 10, "x1": 80, "bottom": 20}},
                        {"word": "INV-2O26-8841", "confidence": 0.71, "source": "ocr", "bbox": {"x0": 85, "top": 10, "x1": 150, "bottom": 20}},
                        {"word": "Date:", "confidence": 1.0, "source": "digital", "bbox": {"x0": 160, "top": 10, "x1": 190, "bottom": 20}},
                        {"word": "2026-08-28", "confidence": 1.0, "source": "digital", "bbox": {"x0": 195, "top": 10, "x1": 240, "bottom": 20}},
                    ],
                }
            ],
            "low_confidence_words": [
                {
                    "word": "INV-2O26-8841",
                    "confidence": 0.71,
                    "page": 1,
                    "source": "ocr",
                    "bbox": {"x0": 85, "top": 10, "x1": 150, "bottom": 20},
                    "reason": "ocr_uncertainty",
                }
            ],
        }

    def test_default_model_identifier(self):
        with mock.patch.dict(os.environ, {}, clear=True):
            corrector = GeminiWordCorrector()
            self.assertEqual(corrector.model, "gemini-3.8-flash")
            self.assertEqual(corrector.thinking_budget, 2048)

        with mock.patch.dict(os.environ, {"GEMINI_MODEL": "gemini-2.5-pro"}, clear=True):
            env_corrector = GeminiWordCorrector()
            self.assertEqual(env_corrector.model, "gemini-2.5-pro")

    def test_context_window_extraction(self):
        corrector = GeminiWordCorrector()
        words = self.sample_extraction["pages"][0]["words"]
        context = corrector.extract_line_context(words, target_index=2, window_size=2)
        self.assertIn("Invoice Number: INV-2O26-8841 Date: 2026-08-28", context)

    def test_prompt_generation_schema(self):
        corrector = GeminiWordCorrector()
        items = [
            {"index": 0, "original_word": "INV-2O26-8841", "confidence": 0.71, "page": 1, "surrounding_context": "Invoice Number: INV-2O26-8841"}
        ]
        prompt = corrector.generate_correction_prompt(items)
        self.assertIn("Tokens to review:", prompt)
        self.assertIn("INV-2O26-8841", prompt)
        self.assertIn("action", prompt)
        self.assertIn("suggested_word", prompt)

    def test_option_a_staged_suggestions_attachment(self):
        corrector = GeminiWordCorrector(mock_mode=True)
        suggestions = corrector.correct_low_confidence_tokens(self.sample_extraction)

        self.assertEqual(len(suggestions), 1)
        self.assertEqual(suggestions[0]["original_word"], "INV-2O26-8841")
        self.assertEqual(suggestions[0]["suggested_word"], "INV-2026-8841")
        self.assertEqual(suggestions[0]["action"], "correct")

        # Apply in Option A staged mode
        staged_dict = corrector.apply_suggestions(self.sample_extraction, suggestions, auto_apply_all=False)
        self.assertIn("llm_suggestions", staged_dict)
        self.assertEqual(len(staged_dict["llm_suggestions"]), 1)
        # Verify word was NOT modified in-place in staged mode
        self.assertEqual(staged_dict["pages"][0]["words"][2]["word"], "INV-2O26-8841")

        # Verify schema validity
        valid, error = validate_against_schema(staged_dict, SCHEMA_PATH)
        self.assertTrue(valid, f"Schema validation failed: {error}")

    def test_option_b_direct_auto_apply(self):
        corrector = GeminiWordCorrector(mock_mode=True)
        suggestions = corrector.correct_low_confidence_tokens(self.sample_extraction)

        # Apply in Option B auto-apply mode
        auto_dict = corrector.apply_suggestions(self.sample_extraction, suggestions, auto_apply_all=True)

        target_word = auto_dict["pages"][0]["words"][2]
        self.assertEqual(target_word["word"], "INV-2026-8841")
        self.assertEqual(target_word["confidence"], 1.0)
        self.assertTrue(target_word.get("llm_corrected"))
        self.assertEqual(target_word.get("original_word"), "INV-2O26-8841")
        self.assertIn("INV-2026-8841", auto_dict["full_text"])
        self.assertEqual(auto_dict["metadata"]["low_confidence_count"], 0)
        self.assertEqual(auto_dict["metadata"]["llm_corrections_count"], 1)

        # Verify schema validity
        valid, error = validate_against_schema(auto_dict, SCHEMA_PATH)
        self.assertTrue(valid, f"Schema validation failed: {error}")

    def test_cli_llm_flags_execution(self):
        script_path = SCRIPTS_DIR / "extract_pdf.py"
        pdf_path = SAMPLES_DIR / "sample_scanned_receipt.pdf"
        cmd = [
            sys.executable,
            str(script_path),
            "--input", str(pdf_path),
            "--llm-correct",
            "--mock-llm",
            "--llm-model", "gemini-3.7-flash",
            "--validate",
        ]
        result = subprocess.run(cmd, capture_output=True, text=True, encoding="utf-8", env=_clean_env(), check=True)
        output_data = json.loads(result.stdout)

        self.assertIn("llm_suggestions", output_data)
        self.assertGreater(len(output_data["llm_suggestions"]), 0)


    def test_heuristic_ocr_fixes(self):
        corrector = GeminiWordCorrector(mock_mode=True)
        # Test punctuation/colon artifacts
        self.assertEqual(corrector._apply_heuristic_ocr_fix("Larry:", "")[1], "Larry")
        self.assertEqual(corrector._apply_heuristic_ocr_fix("12345)", "")[1], "12345")
        self.assertEqual(corrector._apply_heuristic_ocr_fix("Boulevard,", "")[1], "Boulevard")
        self.assertEqual(corrector._apply_heuristic_ocr_fix("ER),", "")[1], "ER")
        self.assertEqual(corrector._apply_heuristic_ocr_fix("CATECOAY:", "")[1], "CATEGORY")
        self.assertEqual(corrector._apply_heuristic_ocr_fix("iOTICE", "")[1], "NOTICE")
        self.assertEqual(corrector._apply_heuristic_ocr_fix("T0tal", "")[1], "Total")

    def test_multimodal_crop_helpers(self):
        corrector = GeminiWordCorrector(mock_mode=True)
        # Test with empty/invalid inputs
        self.assertIsNone(corrector.crop_word_image_b64(None, {"x0": 0, "top": 0, "x1": 10, "bottom": 10}, 100, 100))
        self.assertIsNone(corrector.crop_word_image_b64("data:image/png;base64,invalid", {}, 100, 100))

    def test_adversarial_form_element_heuristics(self):
        corrector = GeminiWordCorrector(mock_mode=True)
        # Comb tick marks
        action, word, rsn, verd, arts = corrector._apply_heuristic_ocr_fix("|Smith|", "")
        self.assertEqual(action, "correct")
        self.assertEqual(word, "Smith")
        self.assertEqual(verd, "correct_form_artifact")
        self.assertIn("comb_tick", arts)

        action, word, rsn, verd, arts = corrector._apply_heuristic_ocr_fix("|1042", "")
        self.assertEqual(word, "1042")
        self.assertIn("comb_tick", arts)

        # Outer box framing brackets
        action, word, rsn, verd, arts = corrector._apply_heuristic_ocr_fix("[104-10062-10073]", "")
        self.assertEqual(word, "104-10062-10073")
        self.assertIn("outer_box_border", arts)

        # Baseline rules / underscores
        action, word, rsn, verd, arts = corrector._apply_heuristic_ocr_fix("Name_", "")
        self.assertEqual(word, "Name")
        self.assertIn("baseline_rule", arts)

        # Pure noise tokens
        action, word, rsn, verd, arts = corrector._apply_heuristic_ocr_fix("|", "")
        self.assertEqual(action, "correct")
        self.assertEqual(word, "")
        self.assertEqual(verd, "reject_form_noise")

    def test_form_patch_preprocessor(self):
        # Create a synthetic image patch with an outer border, baseline rule, comb tick, and handwritten glyph
        img = Image.new("L", (60, 40), color=255)
        draw = ImageDraw.Draw(img)
        draw.line([(0, 35), (59, 35)], fill=0, width=2) # baseline
        draw.line([(0, 0), (0, 39)], fill=0, width=2) # left border
        draw.line([(20, 25), (20, 35)], fill=0, width=2) # comb tick
        # Letter 'A'
        draw.line([(30, 35), (40, 10)], fill=0, width=2)
        draw.line([(40, 10), (50, 35)], fill=0, width=2)
        draw.line([(34, 25), (46, 25)], fill=0, width=2)

        cleaned_img, artifacts = FormPatchPreprocessor.suppress_form_artifacts(img)
        self.assertTrue(len(artifacts) > 0)
        self.assertTrue("outer_box_border" in artifacts or "baseline_rule" in artifacts)
        # Verify the letter 'A' is still present in the cleaned image
        import numpy as np
        arr = np.array(cleaned_img)
        self.assertTrue(np.any(arr < 128))

    def test_thinking_aware_response_parser(self):
        corrector = GeminiWordCorrector(api_key="test-key", mock_mode=False)
        mock_response = {
            "candidates": [
                {
                    "content": {
                        "parts": [
                            {
                                "thought": True,
                                "text": "Analyzing sub-image patches for form artifacts. Item 0 shows vertical comb tick '|' before 'Smith'."
                            },
                            {
                                "text": json.dumps([
                                    {
                                        "index": 0,
                                        "original_word": "|Smith|",
                                        "action": "correct",
                                        "verdict": "correct_form_artifact",
                                        "suggested_word": "Smith",
                                        "form_artifacts_detected": ["comb_tick"],
                                        "reason": "Stripped vertical comb divider ticks."
                                    }
                                ])
                            }
                        ]
                    }
                }
            ]
        }
        with mock.patch.object(corrector, "_open_request", return_value=_MockHTTPResponse(mock_response)) as mocked_open:
            parsed = corrector._call_gemini_api("test prompt")
            mocked_open.assert_called_once()
        self.assertEqual(len(parsed), 1)
        self.assertEqual(parsed[0]["suggested_word"], "Smith")
        self.assertEqual(parsed[0]["verdict"], "correct_form_artifact")

    def test_api_key_sent_in_header_not_url_and_model_quoted(self):
        corrector = GeminiWordCorrector(api_key="secret-key-123", model="gemini/3.8?bad=1", mock_mode=False)
        captured_req = {}

        def fake_open(req, timeout=45):
            captured_req["url"] = req.full_url
            captured_req["headers"] = {k.lower(): v for k, v in req.header_items()}
            return _MockHTTPResponse({"candidates": [{"content": {"parts": [{"text": "[]"}]}}]})

        with mock.patch.object(corrector, "_open_request", side_effect=fake_open):
            result = corrector._call_gemini_api("hello")

        self.assertEqual(result, [])
        self.assertNotIn("secret-key-123", captured_req["url"])
        self.assertNotIn("?key=", captured_req["url"])
        self.assertIn("gemini%2F3.8%3Fbad%3D1:generateContent", captured_req["url"])
        self.assertEqual(captured_req["headers"].get("x-goog-api-key"), "secret-key-123")

    def test_multi_array_response_parsing_and_invalid_shape_rejection(self):
        prose = (
            'Preliminary notes [{"note": "ignored"}] and more text.\n'
            'Final output:\n[{"index": 0, "original_word": "T0tal", "action": "correct", "suggested_word": "Total", "reason": "0->o"}]'
        )
        parsed = _extract_json_array(prose)
        self.assertEqual(len(parsed), 1)
        self.assertEqual(parsed[0]["suggested_word"], "Total")

        with self.assertRaises(ValueError):
            _extract_json_array('{"not": "a list"}')
        with self.assertRaises(ValueError):
            _extract_json_array('[1, 2, 3]')

    def test_truthiness_fail_closed_and_missing_key_rejected(self):
        with mock.patch.dict(os.environ, {"GOOGLE_API_KEY": "fallback-secret"}, clear=True):
            with self.assertRaises(ValueError):
                GeminiWordCorrector(api_key="")
        with mock.patch.dict(os.environ, {"GEMINI_API_KEY": "", "GOOGLE_API_KEY": "fallback-secret"}, clear=True):
            with self.assertRaises(ValueError):
                GeminiWordCorrector()
        with mock.patch.dict(os.environ, {"GEMINI_MODEL": ""}, clear=True):
            with self.assertRaises(ValueError):
                GeminiWordCorrector(mock_mode=True)
        with self.assertRaises(ValueError):
            GeminiWordCorrector(model="", mock_mode=True)
        with self.assertRaises(ValueError):
            GeminiWordCorrector(thinking_budget=-1, mock_mode=True)

        # Missing API key when mock_mode=False must fail closed instead of stamping gemini-3.8-flash
        with mock.patch.dict(os.environ, {}, clear=True):
            corrector = GeminiWordCorrector(mock_mode=False)
            with self.assertRaises(ValueError):
                corrector.correct_low_confidence_tokens(self.sample_extraction)

    def test_apply_suggestions_negative_index_noise_purge_and_idempotence(self):
        corrector = GeminiWordCorrector(mock_mode=True)
        doc = copy.deepcopy(self.sample_extraction)

        # Negative indices must be ignored without corrupting the last word
        bad_suggestions = [
            {
                "page": 0,
                "page_index": 0,
                "word_index": -1,
                "original_word": "2026-08-28",
                "suggested_word": "CORRUPTED",
                "action": "correct",
                "reason": "malicious negative index",
                "confidence": 0.5,
            }
        ]
        updated = corrector.apply_suggestions(doc, bad_suggestions, auto_apply_all=True)
        self.assertEqual(updated["pages"][0]["words"][-1]["word"], "2026-08-28")
        self.assertEqual(updated["llm_suggestions"], [])

        # Noise purge removes empty token, updates word_count & total_words, and handles all-words-purged
        noise_doc = copy.deepcopy(self.sample_extraction)
        noise_doc["pages"][0]["words"] = [
            {"word": "|", "confidence": 0.4, "source": "ocr", "bbox": {"x0": 1, "top": 1, "x1": 5, "bottom": 10}},
        ]
        noise_doc["pages"][0]["word_count"] = 1
        noise_doc["metadata"]["total_words"] = 1
        noise_sug = corrector.correct_low_confidence_tokens(noise_doc)
        purged = corrector.apply_suggestions(noise_doc, noise_sug, auto_apply_all=True)
        self.assertEqual(purged["pages"][0]["words"], [])
        self.assertEqual(purged["pages"][0]["word_count"], 0)
        self.assertEqual(purged["metadata"]["total_words"], 0)
        self.assertEqual(purged["metadata"]["mean_confidence"], 1.0)
        self.assertEqual(purged["metadata"]["min_confidence"], 1.0)
        self.assertEqual(purged["metadata"]["llm_corrections_count"], 1)
        valid, err = validate_against_schema(purged, SCHEMA_PATH)
        self.assertTrue(valid, f"Purged output failed schema: {err}")

        # Repeated runs preserve original_word and clamp invalid LLM actions to uncertain
        doc2 = copy.deepcopy(self.sample_extraction)
        enriched = corrector._enrich_suggestions(
            [{"index": 0, "action": "delete_everything", "suggested_word": "X", "reason": "bad"}],
            [{"page": 1, "original_word": "INV-2O26-8841", "confidence": 0.71, "source": "ocr"}],
            [(0, 2)],
        )
        self.assertEqual(enriched[0]["action"], "uncertain")

        sug1 = [{"page": 1, "page_index": 0, "word_index": 2, "original_word": "INV-2O26-8841", "suggested_word": "INV-2026-8841", "action": "correct", "reason": "fix1", "confidence": 0.71}]
        corrector.apply_suggestions(doc2, sug1, auto_apply_all=True)
        sug2 = [{"page": 1, "page_index": 0, "word_index": 2, "original_word": "INV-2026-8841", "suggested_word": "INV-2026-8842", "action": "correct", "reason": "fix2", "confidence": 1.0}]
        corrector.apply_suggestions(doc2, sug2, auto_apply_all=True)
        self.assertEqual(doc2["pages"][0]["words"][2]["original_word"], "INV-2O26-8841")
        self.assertEqual(doc2["pages"][0]["words"][2]["word"], "INV-2026-8842")

    def test_rgba_png_crop_and_heuristic_preservation(self):
        # RGBA PNG data URI should crop cleanly without silent JPEG failure
        rgba = Image.new("RGBA", (100, 60), (255, 255, 255, 255))
        draw = ImageDraw.Draw(rgba)
        draw.rectangle([(10, 10), (80, 50)], outline=(0, 0, 0, 255), width=2)
        buf = io.BytesIO()
        rgba.save(buf, format="PNG")
        uri = "data:image/png;base64," + base64.b64encode(buf.getvalue()).decode("ascii")

        raw_b64, enh_b64, _ = FormPatchPreprocessor.crop_dual_patch_b64(
            uri, {"x0": 10, "top": 10, "x1": 80, "bottom": 50}, 100.0, 60.0
        )
        self.assertIsNotNone(raw_b64)
        self.assertIsNotNone(enh_b64)

        # Heuristics must preserve negative numbers and email addresses
        corrector = GeminiWordCorrector(mock_mode=True)
        self.assertEqual(corrector._apply_heuristic_ocr_fix("-50", "Balance: -50 USD")[1], "-50")
        self.assertEqual(corrector._apply_heuristic_ocr_fix("billing@example.com", "Contact billing@example.com")[1], "billing@example.com")

    def test_llm_cli_rejects_non_object_json_and_empty_flags(self):
        with tempfile.TemporaryDirectory() as tmpdir:
            bad_json = Path(tmpdir) / "list.json"
            bad_json.write_text("[]", encoding="utf-8")
            res = subprocess.run(
                [sys.executable, str(LLM_SCRIPT), "--input", str(bad_json), "--mock"],
                capture_output=True, text=True, encoding="utf-8", env=_clean_env(),
            )
            self.assertNotEqual(res.returncode, 0)

            good_json = Path(tmpdir) / "good.json"
            good_json.write_text(json.dumps(self.sample_extraction), encoding="utf-8")
            res_empty_out = subprocess.run(
                [sys.executable, str(LLM_SCRIPT), "--input", str(good_json), "--output", "", "--mock"],
                capture_output=True, text=True, encoding="utf-8", env=_clean_env(),
            )
            self.assertNotEqual(res_empty_out.returncode, 0)

    def test_p1_p2_threshold_validation_malformed_candidates_nan_and_bom_cli(self):
        corrector = GeminiWordCorrector(mock_mode=True)

        # Invalid/NaN threshold must fail closed instead of sending every word
        for bad_thresh in (float("nan"), float("inf"), -0.1, 1.1, True, "0.85"):
            with self.assertRaises(ValueError):
                corrector.correct_low_confidence_tokens(self.sample_extraction, threshold=bad_thresh)

        # Non-dict metadata handled gracefully
        self.assertEqual(corrector.correct_low_confidence_tokens({"metadata": None, "pages": [{"words": []}]}), [])

        # Malformed Gemini candidate shapes handled safely without AttributeError/TypeError
        self.assertEqual(corrector._parse_gemini_candidates({"candidates": [{"content": None}]}), [])
        self.assertEqual(corrector._parse_gemini_candidates({"candidates": [{"content": {"parts": None}}]}), [])
        with self.assertRaises(ValueError):
            corrector._parse_gemini_candidates(["not", "an", "object"])

        # Trailing empty text part after valid JSON part must not break parsing
        trailing_empty = {
            "candidates": [{
                "content": {
                    "parts": [
                        {"thought": True, "text": "thinking..."},
                        {"text": '[{"index": 0, "action": "correct", "suggested_word": "Total", "reason": "ok"}]'},
                        {"text": "   "},
                    ]
                }
            }]
        }
        parsed = corrector._parse_gemini_candidates(trailing_empty)
        self.assertEqual(len(parsed), 1)
        self.assertEqual(parsed[0]["suggested_word"], "Total")

        # NaN/Inf confidence in suggestion must be stripped so JSON serialization succeeds with allow_nan=False
        doc = copy.deepcopy(self.sample_extraction)
        updated = corrector.apply_suggestions(
            doc,
            [{
                "page": 1, "word_index": 2, "original_word": "INV-2O26-8841",
                "suggested_word": "INV-2026-8841", "action": "correct",
                "reason": "fix", "confidence": float("nan"),
            }],
            auto_apply_all=False,
        )
        self.assertNotIn("confidence", updated["llm_suggestions"][0])
        json.dumps(updated, allow_nan=False)

        # CLI reads UTF-8 BOM JSON and creates nested parent dirs atomically for --output
        with tempfile.TemporaryDirectory() as tmpdir:
            bom_input = Path(tmpdir) / "bom_input.json"
            bom_input.write_bytes(b"\xef\xbb\xbf" + json.dumps(self.sample_extraction).encode("utf-8"))
            nested_output = Path(tmpdir) / "nested" / "dir" / "out.json"
            res = subprocess.run(
                [sys.executable, str(LLM_SCRIPT), "--input", str(bom_input), "--output", str(nested_output), "--auto-apply", "--mock"],
                capture_output=True, text=True, encoding="utf-8", env=_clean_env(),
            )
            self.assertEqual(res.returncode, 0, f"BOM CLI failed: {res.stderr}")
            self.assertTrue(nested_output.is_file())
            out_data = json.loads(nested_output.read_text(encoding="utf-8"))
            self.assertEqual(out_data["pages"][0]["words"][2]["word"], "INV-2026-8841")


if __name__ == "__main__":
    unittest.main()


