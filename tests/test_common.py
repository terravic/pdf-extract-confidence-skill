"""Unit tests for shared _common helpers, symlink safety, and package-mode imports."""

from __future__ import annotations

import base64
import importlib
import io
import json
import os
from pathlib import Path
import subprocess
import sys
import tempfile
import types
import unittest
from unittest import mock

from PIL import Image

REPO_ROOT = Path(__file__).resolve().parent.parent
SCRIPTS_DIR = REPO_ROOT / "skills" / "pdf-extract-confidence" / "scripts"
SAMPLES_DIR = REPO_ROOT / "samples"
if str(SCRIPTS_DIR) not in sys.path:
    sys.path.insert(0, str(SCRIPTS_DIR))

import _common
import extract_pdf


def _clean_env() -> dict[str, str]:
    env = dict(os.environ)
    for var in (
        "TESSERACT_CMD", "GEMINI_API_KEY", "GOOGLE_API_KEY", "GEMINI_MODEL",
        "HTTP_PROXY", "HTTPS_PROXY", "ALL_PROXY", "NO_PROXY",
        "http_proxy", "https_proxy", "all_proxy", "no_proxy",
    ):
        env.pop(var, None)
    env["PYTHONUTF8"] = "1"
    return env


class TestCommonValidation(unittest.TestCase):
    """Boundary tests for numeric and CLI validators in _common."""

    def test_is_finite_number_handles_oversized_ints_and_invalid_types(self):
        self.assertTrue(_common.is_finite_number(0))
        self.assertTrue(_common.is_finite_number(0.5))
        self.assertTrue(_common.is_finite_number(-42))
        self.assertFalse(_common.is_finite_number(True))
        self.assertFalse(_common.is_finite_number(False))
        self.assertFalse(_common.is_finite_number(float("nan")))
        self.assertFalse(_common.is_finite_number(float("inf")))
        self.assertFalse(_common.is_finite_number(float("-inf")))
        self.assertFalse(_common.is_finite_number(10**400))
        self.assertFalse(_common.is_finite_number(-(10**400)))
        self.assertFalse(_common.is_finite_number("0.5"))

    def test_is_unit_float_and_validate_threshold_reject_oversized_ints(self):
        self.assertTrue(_common.is_unit_float(0))
        self.assertTrue(_common.is_unit_float(1))
        self.assertTrue(_common.is_unit_float(0.85))
        self.assertFalse(_common.is_unit_float(-0.01))
        self.assertFalse(_common.is_unit_float(1.01))
        self.assertFalse(_common.is_unit_float(10**400))
        self.assertEqual(_common.validate_threshold(0.85126), 0.8513)
        for bad in (10**400, -(10**400), True, False, float("nan"), -0.1, 1.1):
            with self.assertRaises(ValueError):
                _common.validate_threshold(bad)

    def test_validate_structurally_rejects_oversized_json_integers_without_overflow(self):
        doc = {
            "metadata": {
                "filename": "doc.pdf",
                "total_pages": 1,
                "extraction_engine": "hybrid_extractor",
                "timestamp_utc": "2026-01-01T00:00:00Z",
                "total_words": 1,
                "mean_confidence": 0.9,
                "min_confidence": 0.9,
                "low_confidence_count": 0,
                "low_confidence_threshold": 0.85,
            },
            "full_text": "hello",
            "pages": [
                {
                    "page_number": 1,
                    "page_type": "digital",
                    "width": 10**400,
                    "height": 792.0,
                    "word_count": 1,
                    "mean_confidence": 0.9,
                    "text": "hello",
                    "words": [
                        {
                            "word": "hello",
                            "confidence": 0.9,
                            "source": "digital",
                            "bbox": {"x0": 0, "top": 0, "x1": 10, "bottom": 10},
                        }
                    ],
                }
            ],
            "low_confidence_words": [],
        }
        ok, err = extract_pdf._validate_structurally(doc)
        self.assertFalse(ok)
        self.assertIn("dimensions", err or "")

    def test_validate_thinking_budget_boundaries_and_bool_rejection(self):
        self.assertEqual(_common.validate_thinking_budget(0), 0)
        self.assertEqual(_common.validate_thinking_budget(2048), 2048)
        self.assertEqual(_common.validate_thinking_budget(_common.MAX_THINKING_BUDGET), _common.MAX_THINKING_BUDGET)
        for bad in (-1, _common.MAX_THINKING_BUDGET + 1, True, False, 1.5, "1024", None):
            with self.assertRaises(ValueError):
                _common.validate_thinking_budget(bad)


class TestCommonImageAndIO(unittest.TestCase):
    """Tests for PIL JPEG encoding and symlink-safe atomic writes."""

    def test_pil_to_jpeg_b64_allowed_modes_and_close_behavior(self):
        class _TrackingImage:
            def __init__(self, img: Image.Image):
                self._img = img
                self.mode = img.mode
                self.closed = False
                self.converted_copies: list[_TrackingImage] = []

            def convert(self, mode: str) -> "_TrackingImage":
                copy_img = _TrackingImage(self._img.convert(mode))
                self.converted_copies.append(copy_img)
                return copy_img

            def save(self, fp, **kwargs):
                return self._img.save(fp, **kwargs)

            def close(self):
                self.closed = True
                self._img.close()

        # Grayscale 'L': converted under allowed_modes=("RGB",), kept as-is under ("RGB", "L").
        gray_rgb_only = _TrackingImage(Image.new("L", (12, 12), 128))
        try:
            b64_rgb = _common.pil_to_jpeg_b64(gray_rgb_only, quality=80, allowed_modes=("RGB",))
            self.assertEqual(len(gray_rgb_only.converted_copies), 1)
            self.assertTrue(gray_rgb_only.converted_copies[0].closed)
            self.assertFalse(gray_rgb_only.closed)
            with Image.open(io.BytesIO(base64.b64decode(b64_rgb))) as decoded:
                self.assertEqual(decoded.format, "JPEG")
                self.assertEqual(decoded.mode, "RGB")
        finally:
            gray_rgb_only.close()

        gray_allowed = _TrackingImage(Image.new("L", (12, 12), 128))
        try:
            b64_l = _common.pil_to_jpeg_b64(gray_allowed, quality=80, allowed_modes=("RGB", "L"))
            self.assertEqual(len(gray_allowed.converted_copies), 0)
            self.assertFalse(gray_allowed.closed)
            with Image.open(io.BytesIO(base64.b64decode(b64_l))) as decoded:
                self.assertEqual(decoded.format, "JPEG")
                self.assertEqual(decoded.mode, "L")
        finally:
            gray_allowed.close()

        # RGBA is converted under both allowed_modes settings, and converted temp image is closed.
        rgba = _TrackingImage(Image.new("RGBA", (12, 12), (255, 0, 0, 128)))
        try:
            b64_rgba = _common.pil_to_jpeg_b64(rgba, quality=80, allowed_modes=("RGB", "L"))
            self.assertEqual(len(rgba.converted_copies), 1)
            self.assertTrue(rgba.converted_copies[0].closed)
            self.assertFalse(rgba.closed)
            with Image.open(io.BytesIO(base64.b64decode(b64_rgba))) as decoded:
                self.assertEqual(decoded.format, "JPEG")
                self.assertEqual(decoded.mode, "RGB")
        finally:
            rgba.close()

    def test_atomic_write_text_cleans_up_temp_file_on_replace_failure(self):
        with tempfile.TemporaryDirectory() as tmpdir:
            dest = Path(tmpdir) / "out.json"
            with mock.patch("_common.os.replace", side_effect=OSError("simulated replace failure")):
                with self.assertRaises(OSError):
                    _common.atomic_write_text(dest, '{"ok": true}')
            self.assertEqual(list(Path(tmpdir).iterdir()), [])

    def test_normalize_output_path_and_atomic_write_refuse_symlinks(self):
        with tempfile.TemporaryDirectory() as tmpdir:
            tmp = Path(tmpdir)
            victim = tmp / "sensitive.txt"
            victim.write_text("DO_NOT_OVERWRITE", encoding="utf-8")

            live_link = tmp / "live_link.json"
            dangling_target = tmp / "nonexistent_dir" / "target.json"
            dangling_link = tmp / "dangling_link.json"
            try:
                os.symlink(victim, live_link)
                os.symlink(dangling_target, dangling_link)
            except OSError as ex:
                self.skipTest(f"symlinks unsupported in test environment: {ex}")

            # normalize_output_path must not dereference either live or dangling symlinks.
            self.assertEqual(_common.normalize_output_path(live_link), live_link)
            self.assertTrue(_common.normalize_output_path(live_link).is_symlink())
            self.assertEqual(_common.normalize_output_path(dangling_link), dangling_link)
            self.assertTrue(_common.normalize_output_path(dangling_link).is_symlink())

            with self.assertRaises(OSError):
                _common.atomic_write_text(live_link, "pwned")
            with self.assertRaises(OSError):
                _common.atomic_write_text(dangling_link, "pwned")

            self.assertEqual(victim.read_text(encoding="utf-8"), "DO_NOT_OVERWRITE")
            self.assertFalse(dangling_target.exists())

            # generate_html_dashboard must also refuse symlink destinations without dereferencing.
            doc = {
                "metadata": {
                    "filename": "a.pdf", "total_pages": 0, "extraction_engine": "hybrid_extractor",
                    "timestamp_utc": "2026-01-01T00:00:00Z", "total_words": 0,
                    "mean_confidence": 1.0, "min_confidence": 1.0,
                    "low_confidence_count": 0, "low_confidence_threshold": 0.85,
                },
                "full_text": "", "pages": [], "low_confidence_words": [],
            }
            with self.assertRaises(OSError):
                extract_pdf.generate_html_dashboard(doc, live_link)
            self.assertEqual(victim.read_text(encoding="utf-8"), "DO_NOT_OVERWRITE")

            # CLI extract_pdf.py and llm_correction.py must fail closed on symlink -o / --html-output.
            clean_env = _clean_env()
            sample_pdf = SAMPLES_DIR / "sample_digital_invoice.pdf"
            self.assertTrue(sample_pdf.exists(), f"Missing sample PDF: {sample_pdf}")

            proc = subprocess.run(
                [sys.executable, str(SCRIPTS_DIR / "extract_pdf.py"), "-i", str(sample_pdf), "-o", str(live_link)],
                capture_output=True, text=True, encoding="utf-8", env=clean_env,
            )
            self.assertNotEqual(proc.returncode, 0)
            self.assertIn("Refusing to write to symlink destination", proc.stderr)
            self.assertEqual(victim.read_text(encoding="utf-8"), "DO_NOT_OVERWRITE")

            proc_html = subprocess.run(
                [
                    sys.executable, str(SCRIPTS_DIR / "extract_pdf.py"),
                    "-i", str(sample_pdf), "--html-output", str(live_link),
                ],
                capture_output=True, text=True, encoding="utf-8", env=clean_env,
            )
            self.assertNotEqual(proc_html.returncode, 0)
            self.assertIn("Refusing to write to symlink destination", proc_html.stderr)
            self.assertEqual(victim.read_text(encoding="utf-8"), "DO_NOT_OVERWRITE")

            input_json = tmp / "in.json"
            input_json.write_text(json.dumps(doc), encoding="utf-8")
            proc_llm = subprocess.run(
                [
                    sys.executable, str(SCRIPTS_DIR / "llm_correction.py"),
                    "-i", str(input_json), "-o", str(live_link), "--mock",
                ],
                capture_output=True, text=True, encoding="utf-8", env=clean_env,
            )
            self.assertNotEqual(proc_llm.returncode, 0)
            self.assertIn("Refusing to write to symlink destination", proc_llm.stderr)
            self.assertEqual(victim.read_text(encoding="utf-8"), "DO_NOT_OVERWRITE")


class TestPackageModeImports(unittest.TestCase):
    """Verify relative package-mode imports for extract_pdf and llm_correction."""

    def test_package_relative_imports_without_scripts_on_sys_path(self):
        pkg_name = "_test_pkg_pdf_extract_scripts"
        saved_sys_path = list(sys.path)
        saved_common = sys.modules.get("_common")
        saved_llm = sys.modules.get("llm_correction")
        scripts_resolved = SCRIPTS_DIR.resolve()

        def _is_scripts_dir(entry: str) -> bool:
            try:
                return Path(entry or ".").resolve() == scripts_resolved
            except (OSError, RuntimeError):
                return False

        pkg = types.ModuleType(pkg_name)
        pkg.__path__ = [str(SCRIPTS_DIR)]
        pkg.__package__ = pkg_name

        try:
            sys.modules.pop("_common", None)
            sys.modules.pop("llm_correction", None)
            sys.modules[pkg_name] = pkg
            sys.path[:] = [p for p in sys.path if not _is_scripts_dir(p)]

            pkg_extract = importlib.import_module(f"{pkg_name}.extract_pdf")
            self.assertEqual(pkg_extract.__package__, pkg_name)
            self.assertNotIn(f"{pkg_name}.llm_correction", sys.modules)

            # Exercise the lazy package-relative `.llm_correction` import path before direct import.
            llm_args = types.SimpleNamespace(
                gemini_api_key=None,
                llm_model=None,
                mock_llm=True,
                thinking_budget=0,
                no_preprocess_patches=True,
                llm_auto_apply=False,
            )
            with mock.patch.dict(os.environ, _clean_env(), clear=True):
                corrected = pkg_extract._run_llm_correction({"pages": []}, llm_args, 0.85)
            self.assertEqual(corrected["llm_suggestions"], [])
            self.assertIn(f"{pkg_name}.llm_correction", sys.modules)
            self.assertNotIn("llm_correction", sys.modules)

            pkg_llm = importlib.import_module(f"{pkg_name}.llm_correction")
            self.assertEqual(pkg_llm.__package__, pkg_name)
            self.assertIs(pkg_extract._common, pkg_llm._common)
            self.assertIs(pkg_extract._write_stdout_utf8, pkg_extract._common.write_stdout_utf8)
            self.assertNotIn("_common", sys.modules)
            self.assertNotIn("llm_correction", sys.modules)
        finally:
            sys.path[:] = saved_sys_path
            for mod_name in list(sys.modules):
                if mod_name == pkg_name or mod_name.startswith(f"{pkg_name}."):
                    sys.modules.pop(mod_name, None)
            if saved_common is not None:
                sys.modules["_common"] = saved_common
            else:
                sys.modules.pop("_common", None)
            if saved_llm is not None:
                sys.modules["llm_correction"] = saved_llm
            else:
                sys.modules.pop("llm_correction", None)


if __name__ == "__main__":
    unittest.main()
