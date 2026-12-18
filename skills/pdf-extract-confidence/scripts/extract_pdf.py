#!/usr/bin/env python3
"""
PDF Text and Word-Level Confidence Extraction Engine.

Extracts text from PDF documents (digital, scanned, or hybrid), calculates
normalized per-word confidence scores (0.0 to 1.0), and outputs structured JSON
for both direct full-text consumption and confidence auditing.
"""

from __future__ import annotations

import argparse
import base64
import contextlib
import csv
from datetime import datetime, timezone
import functools
import io
import json
import logging
import math
import os
from pathlib import Path
import re
import shutil
import subprocess
import sys
import tempfile
from typing import Any, Dict, List, Optional, Tuple

import pdfplumber

logger = logging.getLogger("pdf_confidence_extractor")

_VALID_PAGE_TYPES = frozenset({"digital", "ocr", "hybrid", "empty"})
_VALID_EXTRACTION_MODES = frozenset({"auto", "digital", "ocr"})
_VALID_WORD_SOURCES = frozenset({"digital", "ocr", "cloud_docai", "cloud_textract"})
_VALID_LLM_ACTIONS = frozenset({"correct", "approve", "uncertain"})
_BBOX_KEYS = frozenset({"x0", "top", "x1", "bottom"})
_OCR_SPECIAL_CHARS = frozenset("*#()")
_ANOMALY_RE = re.compile(r"[\ufffd\x00-\x08\x0b\x0c\x0e-\x1f\ue000-\uf8ff]")
_JS_ESCAPE_TABLE = str.maketrans({
    "<": "\\u003c",
    ">": "\\u003e",
    "&": "\\u0026",
    "\u2028": "\\u2028",
    "\u2029": "\\u2029",
})
_DATA_PAYLOAD_START = "/* __DATA_PAYLOAD_START__ */"
_DATA_PAYLOAD_END = "/* __DATA_PAYLOAD_END__ */"

_PDF_POINTS_PER_INCH = 72.0
_THERMAL_RECEIPT_MAX_WIDTH_PT = 350.0
_TESSERACT_TIMEOUT_SEC = 120
_CONF_OCR_DELIMITER_NOISE = 0.72
_CONF_OCR_ALPHANUMERIC_CODE = 0.84
_CONF_OCR_SPECIAL_CHAR = 0.81
_CONF_OCR_CLEAN = 0.98


def _is_int(value: Any) -> bool:
    return isinstance(value, int) and not isinstance(value, bool)


def _is_finite_number(value: Any) -> bool:
    return isinstance(value, (int, float)) and not isinstance(value, bool) and math.isfinite(value)


def _is_unit_float(value: Any) -> bool:
    return _is_finite_number(value) and 0.0 <= value <= 1.0


def _validate_threshold(value: float) -> float:
    """Validate that a confidence threshold is a finite float in [0.0, 1.0]."""
    if not _is_unit_float(value):
        raise ValueError(f"threshold must be a finite number in [0.0, 1.0], got {value!r}")
    return round(float(value), 4)


def _validate_dpi(value: int) -> int:
    """Validate that OCR rasterization DPI is an integer in [1, 600]."""
    if not _is_int(value) or not (1 <= value <= 600):
        raise ValueError(f"dpi must be an integer in [1, 600], got {value!r}")
    return value


def _escape_js_json(raw_json: str) -> str:
    """Escape characters that could terminate or corrupt an inline HTML <script> block."""
    return raw_json.translate(_JS_ESCAPE_TABLE)


def _serialize_js_json(data: Dict[str, Any]) -> str:
    """Serialize data as compact JSON safe for embedding inside HTML <script> tags."""
    raw = json.dumps(data, ensure_ascii=False, allow_nan=False, separators=(",", ":"))
    return _escape_js_json(raw)


def _write_stdout_utf8(text: str) -> None:
    """Write UTF-8 text to stdout safely across platforms (including Windows cp1252)."""
    if hasattr(sys.stdout, "reconfigure"):
        try:
            sys.stdout.reconfigure(encoding="utf-8")
        except Exception:
            pass
    try:
        sys.stdout.write(text + "\n")
        sys.stdout.flush()
    except UnicodeEncodeError:
        if hasattr(sys.stdout, "buffer"):
            sys.stdout.buffer.write((text + "\n").encode("utf-8", errors="replace"))
            sys.stdout.buffer.flush()
        else:
            sys.stdout.write(text.encode("ascii", errors="backslashreplace").decode("ascii") + "\n")
            sys.stdout.flush()


def _atomic_write_text(dest: Path, content: str) -> None:
    """Atomically write UTF-8 text to dest via a same-directory temp file and os.replace."""
    dest.parent.mkdir(parents=True, exist_ok=True)
    tmp_path: Optional[str] = None
    try:
        with tempfile.NamedTemporaryFile(
            mode="w", encoding="utf-8", dir=dest.parent, prefix=f".{dest.name}.", suffix=".tmp", delete=False
        ) as tmp_f:
            tmp_path = tmp_f.name
            tmp_f.write(content)
        os.replace(tmp_path, dest)
    except Exception:
        if tmp_path:
            try:
                os.unlink(tmp_path)
            except OSError:
                pass
        raise


class WordBox:
    """Represents a bounding box with coordinates in points."""

    __slots__ = ("x0", "top", "x1", "bottom")

    def __init__(self, x0: float, top: float, x1: float, bottom: float):
        self.x0 = round(float(x0), 2)
        self.top = round(float(top), 2)
        self.x1 = round(float(x1), 2)
        self.bottom = round(float(bottom), 2)

    def to_dict(self) -> Dict[str, float]:
        return {
            "x0": self.x0,
            "top": self.top,
            "x1": self.x1,
            "bottom": self.bottom,
        }


class WordConfidenceItem:
    """Represents an individual word token with confidence and positional metadata."""

    __slots__ = ("word", "confidence", "source", "bbox", "line_number")

    def __init__(
        self,
        word: str,
        confidence: float,
        source: str,
        bbox: WordBox,
        line_number: Optional[int] = None,
    ):
        conf_val = float(confidence)
        if not math.isfinite(conf_val):
            raise ValueError(f"confidence must be a finite number, got {confidence!r}")
        self.word = word
        self.confidence = round(max(0.0, min(1.0, conf_val)), 4)
        self.source = source
        self.bbox = bbox
        self.line_number = line_number

    def to_dict(self) -> Dict[str, Any]:
        result: Dict[str, Any] = {
            "word": self.word,
            "confidence": self.confidence,
            "source": self.source,
            "bbox": self.bbox.to_dict(),
        }
        if self.line_number is not None:
            result["line_number"] = self.line_number
        return result


class PageExtractionResult:
    """Encapsulates extracted content and metrics for a single page."""

    def __init__(
        self,
        page_number: int,
        page_type: str,
        width: float,
        height: float,
        text: str,
        words: List[WordConfidenceItem],
        image_data: Optional[str] = None,
    ):
        self.page_number = page_number
        self.page_type = page_type
        self.width = round(float(width), 2)
        self.height = round(float(height), 2)
        self.text = text
        self.words = words
        self.image_data = image_data
        self.word_count = len(words)
        if words:
            self.mean_confidence = round(sum(w.confidence for w in words) / len(words), 4)
        else:
            self.mean_confidence = 1.0

    def to_dict(self) -> Dict[str, Any]:
        result: Dict[str, Any] = {
            "page_number": self.page_number,
            "page_type": self.page_type,
            "width": self.width,
            "height": self.height,
            "word_count": self.word_count,
            "mean_confidence": self.mean_confidence,
            "text": self.text,
            "words": [w.to_dict() for w in self.words],
        }
        if self.image_data:
            result["image_data"] = self.image_data
        return result


class DocumentExtractionResult:
    """Complete document extraction output containing full text, pages, and audit metrics."""

    def __init__(
        self,
        filename: str,
        extraction_engine: str,
        pages: List[PageExtractionResult],
        low_confidence_threshold: float = 0.85,
    ):
        self.filename = filename
        self.extraction_engine = extraction_engine
        self.pages = pages
        self.low_confidence_threshold = _validate_threshold(low_confidence_threshold)
        self.timestamp_utc = datetime.now(timezone.utc).isoformat()

        total_words = 0
        sum_confidence = 0.0
        min_confidence = 1.0
        self.low_confidence_words: List[Dict[str, Any]] = []
        threshold = self.low_confidence_threshold

        for page in pages:
            page_num = page.page_number
            for w in page.words:
                total_words += 1
                sum_confidence += w.confidence
                if w.confidence < min_confidence:
                    min_confidence = w.confidence
                if w.confidence < threshold:
                    self.low_confidence_words.append({
                        "word": w.word,
                        "confidence": w.confidence,
                        "page": page_num,
                        "source": w.source,
                        "bbox": w.bbox.to_dict(),
                        "reason": "ocr_uncertainty" if w.source == "ocr" else "encoding_anomaly",
                    })

        self.total_words = total_words
        if total_words:
            self.mean_confidence = round(sum_confidence / total_words, 4)
            self.min_confidence = round(min_confidence, 4)
        else:
            self.mean_confidence = 1.0
            self.min_confidence = 1.0

        self.full_text = "\n\n".join(page.text for page in pages if page.text.strip())
        self.low_confidence_count = len(self.low_confidence_words)

    def to_dict(self) -> Dict[str, Any]:
        return {
            "metadata": {
                "filename": self.filename,
                "total_pages": len(self.pages),
                "extraction_engine": self.extraction_engine,
                "timestamp_utc": self.timestamp_utc,
                "total_words": self.total_words,
                "mean_confidence": self.mean_confidence,
                "min_confidence": self.min_confidence,
                "low_confidence_count": self.low_confidence_count,
                "low_confidence_threshold": self.low_confidence_threshold,
            },
            "full_text": self.full_text,
            "pages": [p.to_dict() for p in self.pages],
            "low_confidence_words": self.low_confidence_words,
        }

    def to_json(self, indent: Optional[int] = 2) -> str:
        return json.dumps(self.to_dict(), indent=indent, ensure_ascii=False, allow_nan=False)


class PDFConfidenceExtractor:
    """Core extraction engine supporting digital, scanned, and hybrid PDF documents."""

    def __init__(
        self,
        default_threshold: float = 0.85,
        tesseract_cmd: Optional[str] = None,
        dpi: int = 200,
    ):
        self.default_threshold = _validate_threshold(default_threshold)
        self.dpi = _validate_dpi(dpi)
        if tesseract_cmd is not None:
            if not isinstance(tesseract_cmd, str) or not tesseract_cmd.strip():
                raise ValueError("tesseract_cmd must not be empty")
            self.tesseract_cmd: Optional[str] = tesseract_cmd.strip()
        elif "TESSERACT_CMD" in os.environ:
            env_cmd = os.environ["TESSERACT_CMD"].strip()
            if not env_cmd:
                raise ValueError("TESSERACT_CMD environment variable is set but empty")
            self.tesseract_cmd = env_cmd
        else:
            self.tesseract_cmd = self._find_tesseract()
        # Tri-state cache: None = uninitialized, False = unavailable/disabled, object = RapidOCR instance
        self._rapidocr_engine: Any = None

    def _find_tesseract(self) -> Optional[str]:
        """Locate Tesseract executable on the system path or standard locations."""
        candidates = (
            "tesseract",
            "tesseract-ocr",
            "/usr/bin/tesseract",
            "/usr/local/bin/tesseract",
            "/opt/homebrew/bin/tesseract",
            "/usr/bin/tesseract-ocr",
            "C:\\Program Files\\Tesseract-OCR\\tesseract.exe",
            "C:\\Program Files (x86)\\Tesseract-OCR\\tesseract.exe",
        )
        for candidate in candidates:
            found = shutil.which(candidate)
            if found:
                return found

        try:
            import pytesseract
            cmd = getattr(pytesseract.pytesseract, "tesseract_cmd", None)
            if cmd and shutil.which(cmd):
                return cmd
        except ImportError:
            pass

        return None

    def _get_rapidocr_engine(self) -> Any:
        """Lazy loader for pure-Python / ONNX RapidOCR engine if installed."""
        if self._rapidocr_engine is None:
            try:
                from rapidocr_onnxruntime import RapidOCR
                self._rapidocr_engine = RapidOCR()
            except Exception:
                self._rapidocr_engine = False
        return self._rapidocr_engine if self._rapidocr_engine is not False else None

    def evaluate_digital_word_confidence(self, word_text: str, is_ocr_source: bool = False) -> Tuple[float, str]:
        """
        Evaluate confidence for a word based on character integrity, font, and OCR heuristics.
        Returns (confidence_score, status).
        """
        if not word_text:
            return 0.0, "empty"

        # Fast-path clean tokens; only count anomalies when replacement/control/PUA glyphs exist
        if _ANOMALY_RE.search(word_text):
            anomalies = len(_ANOMALY_RE.findall(word_text))
            ratio = (len(word_text) - anomalies) / len(word_text)
            return round(0.5 + (0.4 * ratio), 4), "encoding_anomaly"

        if is_ocr_source:
            if word_text.startswith(("***", "---")):
                return _CONF_OCR_DELIMITER_NOISE, "ocr_delimiter_noise"
            if word_text.isalpha() or word_text.isdigit():
                return _CONF_OCR_CLEAN, "ocr_clean"
            has_digits = any(ch.isdigit() for ch in word_text)
            has_letters = any(ch.isalpha() for ch in word_text)
            if has_digits and has_letters:
                return _CONF_OCR_ALPHANUMERIC_CODE, "ocr_alphanumeric_code"
            if not _OCR_SPECIAL_CHARS.isdisjoint(word_text):
                return _CONF_OCR_SPECIAL_CHAR, "ocr_special_char_token"
            return _CONF_OCR_CLEAN, "ocr_clean"

        return 1.0, "clean"

    def extract_digital_page(
        self,
        page: pdfplumber.page.Page,
        page_number: int,
        precomputed_text: Optional[str] = None,
    ) -> PageExtractionResult:
        """Extract text and words directly from digital PDF vector streams."""
        width = float(page.width)
        height = float(page.height)

        raw_words = page.extract_words(
            x_tolerance=3,
            y_tolerance=3,
            keep_blank_chars=False,
            use_text_flow=True,
            extra_attrs=["fontname"]
        )

        is_ocr_font_page = (width < _THERMAL_RECEIPT_MAX_WIDTH_PT) or any(
            "Courier" in (item.get("fontname") or "") for item in raw_words
        )
        modality = "ocr" if is_ocr_font_page else "digital"

        words: List[WordConfidenceItem] = []
        for item in raw_words:
            text = item.get("text", "").strip()
            if not text:
                continue

            conf, _ = self.evaluate_digital_word_confidence(text, is_ocr_source=is_ocr_font_page)
            bbox = WordBox(
                x0=item.get("x0", 0.0),
                top=item.get("top", 0.0),
                x1=item.get("x1", 0.0),
                bottom=item.get("bottom", 0.0),
            )
            words.append(
                WordConfidenceItem(
                    word=text,
                    confidence=conf,
                    source=modality,
                    bbox=bbox,
                )
            )

        extracted_text = precomputed_text if precomputed_text is not None else page.extract_text(layout=False)
        page_text = extracted_text or " ".join(w.word for w in words)
        return PageExtractionResult(
            page_number=page_number,
            page_type=modality,
            width=width,
            height=height,
            text=page_text,
            words=words,
        )

    @staticmethod
    def _encode_pil_jpeg_data_uri(pil_img: Any, quality: int = 80) -> str:
        needs_convert = getattr(pil_img, "mode", "RGB") != "RGB"
        rgb_img = pil_img.convert("RGB") if needs_convert else pil_img
        try:
            buf = io.BytesIO()
            rgb_img.save(buf, format="JPEG", quality=quality)
            b64_str = base64.b64encode(buf.getbuffer()).decode("ascii")
            return f"data:image/jpeg;base64,{b64_str}"
        finally:
            if needs_convert and hasattr(rgb_img, "close"):
                rgb_img.close()

    @staticmethod
    def _render_page_pil(
        pdf_path: str,
        page_number: int,
        scale: float,
        pdfium_doc: Any = None,
    ) -> Any:
        import pypdfium2 as pdfium

        with contextlib.ExitStack() as stack:
            doc = pdfium.PdfDocument(pdf_path) if pdfium_doc is None else pdfium_doc
            if pdfium_doc is None:
                stack.callback(doc.close)
            pdf_page = doc[page_number - 1]
            if hasattr(pdf_page, "close"):
                stack.callback(pdf_page.close)
            bitmap = pdf_page.render(scale=scale)
            if hasattr(bitmap, "close"):
                stack.callback(bitmap.close)
            return bitmap.to_pil()

    def _ocr_with_tesseract(
        self, pil_image: Any, width: float, height: float, page_number: int
    ) -> Tuple[List[WordConfidenceItem], str]:
        tmp_img_path: Optional[str] = None
        try:
            # Write via open handle so Windows does not fail reopening a locked NamedTemporaryFile
            with tempfile.NamedTemporaryFile(suffix=".png", delete=False) as tmp_img:
                tmp_img_path = tmp_img.name
                pil_image.save(tmp_img, format="PNG", compress_level=1)

            cmd = [self.tesseract_cmd, tmp_img_path, "stdout", "tsv"]
            res = subprocess.run(
                cmd,
                capture_output=True,
                text=True,
                encoding="utf-8",
                errors="replace",
                timeout=_TESSERACT_TIMEOUT_SEC,
                check=True,
            )
            if pil_image.width <= 0 or pil_image.height <= 0:
                return [], ""
            scale_x = width / pil_image.width
            scale_y = height / pil_image.height
            words: List[WordConfidenceItem] = []
            text_tokens: List[str] = []

            reader = csv.reader(io.StringIO(res.stdout), delimiter="\t", quoting=csv.QUOTE_NONE)
            header = next(reader, None)
            if not header:
                return [], ""
            col_idx = {name: idx for idx, name in enumerate(header)}
            required_cols = ("conf", "text", "left", "top", "width", "height")
            if not all(c in col_idx for c in required_cols):
                return [], ""
            i_conf, i_text, i_left, i_top, i_width, i_height = (col_idx[c] for c in required_cols)
            min_cols = max(i_conf, i_text, i_left, i_top, i_width, i_height) + 1

            for row in reader:
                if len(row) < min_cols:
                    continue
                conf_str = row[i_conf].strip()
                text_val = row[i_text].strip()
                if not text_val or conf_str == "-1":
                    continue
                try:
                    conf_val = float(conf_str)
                    raw_left = float(row[i_left])
                    raw_top = float(row[i_top])
                    raw_w = float(row[i_width])
                    raw_h = float(row[i_height])
                except ValueError:
                    continue
                if not all(math.isfinite(v) for v in (conf_val, raw_left, raw_top, raw_w, raw_h)) or conf_val < 0:
                    continue

                left = raw_left * scale_x
                top = raw_top * scale_y
                box_w = raw_w * scale_x
                box_h = raw_h * scale_y
                words.append(
                    WordConfidenceItem(
                        word=text_val,
                        confidence=round(conf_val / 100.0, 4),
                        source="ocr",
                        bbox=WordBox(x0=left, top=top, x1=left + box_w, bottom=top + box_h),
                    )
                )
                text_tokens.append(text_val)
            return words, " ".join(text_tokens)
        except Exception as ex:
            logger.warning("Tesseract OCR execution encountered an error on page %d: %s", page_number, ex)
            return [], ""
        finally:
            if tmp_img_path:
                try:
                    os.unlink(tmp_img_path)
                except OSError:
                    pass

    @staticmethod
    def _split_rapidocr_line(
        text_str: str,
        x0: float,
        top: float,
        x1: float,
        bottom: float,
        score_val: float,
    ) -> List[WordConfidenceItem]:
        line_words = text_str.split()
        if len(line_words) == 1:
            return [
                WordConfidenceItem(
                    word=text_str,
                    confidence=score_val,
                    source="ocr",
                    bbox=WordBox(x0=x0, top=top, x1=x1, bottom=bottom),
                )
            ]

        total_len = sum(len(w) for w in line_words)
        line_width = x1 - x0
        curr_x = x0
        items: List[WordConfidenceItem] = []
        for lw in line_words:
            w_box_width = line_width * (len(lw) / total_len)
            items.append(
                WordConfidenceItem(
                    word=lw,
                    confidence=score_val,
                    source="ocr",
                    bbox=WordBox(x0=curr_x, top=top, x1=min(x1, curr_x + w_box_width), bottom=bottom),
                )
            )
            curr_x += w_box_width
        return items

    def _ocr_with_rapidocr(
        self, pil_image: Any, width: float, height: float, page_number: int
    ) -> Tuple[List[WordConfidenceItem], str]:
        rapidocr = self._get_rapidocr_engine()
        if not rapidocr:
            return [], ""
        try:
            import numpy as np

            ocr_results, _ = rapidocr(np.array(pil_image))
            if not ocr_results:
                return [], ""

            if pil_image.width <= 0 or pil_image.height <= 0:
                return [], ""
            scale_x = width / pil_image.width
            scale_y = height / pil_image.height
            words: List[WordConfidenceItem] = []

            for box_pts, raw_text, raw_score in ocr_results:
                text_str = str(raw_text).strip()
                if not text_str or not box_pts:
                    continue
                try:
                    score_f = float(raw_score)
                except (TypeError, ValueError):
                    continue
                if not math.isfinite(score_f):
                    continue

                score_val = round(score_f, 4)
                xs = [pt[0] for pt in box_pts]
                ys = [pt[1] for pt in box_pts]
                words.extend(
                    self._split_rapidocr_line(
                        text_str,
                        min(xs) * scale_x,
                        min(ys) * scale_y,
                        max(xs) * scale_x,
                        max(ys) * scale_y,
                        score_val,
                    )
                )
            return words, " ".join(w.word for w in words)
        except Exception as ex:
            logger.warning("RapidOCR execution error on page %d: %s", page_number, ex)
            return [], ""

    def _extract_ocr_page_with_pil(
        self,
        page: pdfplumber.page.Page,
        page_number: int,
        pdf_path: str,
        pdfium_doc: Any = None,
    ) -> Tuple[PageExtractionResult, Optional[Any]]:
        """Run OCR extraction and return (result, rendered_pil_image) so callers can reuse the render."""
        width = float(page.width)
        height = float(page.height)
        pil_image = None

        try:
            scale_factor = max(1.0, float(self.dpi) / _PDF_POINTS_PER_INCH)
            pil_image = self._render_page_pil(pdf_path, page_number, scale_factor, pdfium_doc=pdfium_doc)
        except Exception as ex:
            logger.warning("Failed to render page %d with pypdfium2: %s", page_number, ex)

        try:
            if pil_image is not None:
                if self.tesseract_cmd:
                    words, page_text = self._ocr_with_tesseract(pil_image, width, height, page_number)
                    if words:
                        return PageExtractionResult(page_number, "ocr", width, height, page_text, words), pil_image

                words, page_text = self._ocr_with_rapidocr(pil_image, width, height, page_number)
                if words:
                    return PageExtractionResult(page_number, "ocr", width, height, page_text, words), pil_image

            digital_result = self.extract_digital_page(page, page_number)
            if digital_result.words:
                return digital_result, pil_image

            logger.warning(
                "Page %d contains scanned raster image content but no OCR engine is available. "
                "To enable OCR in an agent harness or container: "
                "(1) Debian/Ubuntu: sudo apt-get install -y tesseract-ocr, "
                "(2) macOS: brew install tesseract, "
                "(3) Python/No-root: pip install pytesseract rapidocr-onnxruntime, "
                "(4) Custom binary: set TESSERACT_CMD environment variable or pass --tesseract-cmd PATH.",
                page_number,
            )
            placeholder_text = (
                "[Scanned image content - OCR engine required for pixel recognition. "
                "Install 'tesseract-ocr' or 'rapidocr-onnxruntime' to process scanned pages]"
            )
            return PageExtractionResult(page_number, "ocr", width, height, placeholder_text, []), pil_image
        except Exception:
            if pil_image is not None and hasattr(pil_image, "close"):
                pil_image.close()
            raise

    def extract_ocr_page(
        self,
        page: pdfplumber.page.Page,
        page_number: int,
        pdf_path: str,
        pdfium_doc: Any = None,
    ) -> PageExtractionResult:
        """
        Extract text and words using Optical Character Recognition (OCR) on rendered page images.
        Supports Tesseract OCR (primary) and RapidOCR (pure-Python ONNX fallback).
        """
        result, pil_image = self._extract_ocr_page_with_pil(page, page_number, pdf_path, pdfium_doc=pdfium_doc)
        if pil_image is not None and hasattr(pil_image, "close"):
            pil_image.close()
        return result

    def _encode_pre_rendered_preview(
        self,
        pre_rendered_pil: Any,
        page: Optional[pdfplumber.page.Page],
        scale: float,
    ) -> Optional[str]:
        try:
            resized_img = None
            target_img = pre_rendered_pil
            if page is not None:
                target_w = max(1, int(round(float(page.width) * scale)))
                target_h = max(1, int(round(float(page.height) * scale)))
                if pre_rendered_pil.width > target_w or pre_rendered_pil.height > target_h:
                    from PIL import Image

                    resized_img = pre_rendered_pil.resize((target_w, target_h), Image.Resampling.BILINEAR)
                    target_img = resized_img
            try:
                return self._encode_pil_jpeg_data_uri(target_img)
            finally:
                if resized_img is not None and hasattr(resized_img, "close"):
                    resized_img.close()
        except Exception:
            return None

    def _render_page_image_b64(
        self,
        pdf_path: str,
        page_number: int,
        scale: float = 1.5,
        pdfium_doc: Any = None,
        page: Optional[pdfplumber.page.Page] = None,
        pre_rendered_pil: Any = None,
    ) -> Optional[str]:
        """Render a PDF page to base64 JPEG data URI for visual UI dashboard display."""
        if pre_rendered_pil is not None:
            encoded = self._encode_pre_rendered_preview(pre_rendered_pil, page, scale)
            if encoded is not None:
                return encoded

        try:
            pil_img = self._render_page_pil(pdf_path, page_number, scale, pdfium_doc=pdfium_doc)
            try:
                return self._encode_pil_jpeg_data_uri(pil_img)
            finally:
                if hasattr(pil_img, "close"):
                    pil_img.close()
        except Exception:
            pass

        resolution = max(1, int(round(_PDF_POINTS_PER_INCH * scale)))
        try:
            if page is not None:
                orig = page.to_image(resolution=resolution).original
                try:
                    return self._encode_pil_jpeg_data_uri(orig)
                finally:
                    if hasattr(orig, "close"):
                        orig.close()
            with pdfplumber.open(pdf_path) as pdf:
                orig = pdf.pages[page_number - 1].to_image(resolution=resolution).original
                try:
                    return self._encode_pil_jpeg_data_uri(orig)
                finally:
                    if hasattr(orig, "close"):
                        orig.close()
        except Exception:
            return None

    def _extract_single_page(
        self,
        page: pdfplumber.page.Page,
        page_number: int,
        path_str: str,
        mode: str,
        pdfium_doc: Any,
    ) -> Tuple[PageExtractionResult, Optional[Any]]:
        if mode == "digital":
            return self.extract_digital_page(page, page_number), None
        if mode == "ocr":
            return self._extract_ocr_page_with_pil(page, page_number, path_str, pdfium_doc=pdfium_doc)

        raw_text = (page.extract_text(layout=False) or "") if page.chars else ""
        if raw_text.strip():
            return self.extract_digital_page(page, page_number, precomputed_text=raw_text), None
        if page.images:
            return self._extract_ocr_page_with_pil(page, page_number, path_str, pdfium_doc=pdfium_doc)
        return (
            PageExtractionResult(
                page_number=page_number,
                page_type="empty",
                width=float(page.width),
                height=float(page.height),
                text="",
                words=[],
            ),
            None,
        )

    def extract(
        self,
        pdf_path: str | Path,
        threshold: Optional[float] = None,
        mode: str = "auto",
    ) -> DocumentExtractionResult:
        """
        Execute full extraction pipeline on the specified PDF.

        Args:
            pdf_path: Path to the target PDF file.
            threshold: Minimum confidence threshold (0.0 to 1.0).
            mode: Extraction mode: 'auto', 'digital', or 'ocr'.
        """
        if mode not in _VALID_EXTRACTION_MODES:
            raise ValueError(f"mode must be one of {sorted(_VALID_EXTRACTION_MODES)}, got {mode!r}")

        path = Path(pdf_path).expanduser().resolve()
        if not path.exists():
            raise FileNotFoundError(f"PDF file not found: {path}")
        if not path.is_file():
            raise ValueError(f"Input path is not a file: {path}")

        confidence_threshold = _validate_threshold(threshold) if threshold is not None else self.default_threshold
        pages_result: List[PageExtractionResult] = []
        path_str = str(path)

        pdfium_doc = None
        try:
            import pypdfium2 as pdfium

            pdfium_doc = pdfium.PdfDocument(path_str)
        except Exception:
            pdfium_doc = None

        try:
            with pdfplumber.open(path) as pdf:
                for idx, page in enumerate(pdf.pages, start=1):
                    result, pre_pil = self._extract_single_page(page, idx, path_str, mode, pdfium_doc)
                    try:
                        page_img_b64 = self._render_page_image_b64(
                            path_str,
                            idx,
                            pdfium_doc=pdfium_doc,
                            page=page,
                            pre_rendered_pil=pre_pil,
                        )
                    finally:
                        if pre_pil is not None and hasattr(pre_pil, "close"):
                            pre_pil.close()
                        if hasattr(page, "flush_cache"):
                            page.flush_cache()

                    if page_img_b64:
                        result.image_data = page_img_b64
                    pages_result.append(result)
        finally:
            if pdfium_doc is not None:
                pdfium_doc.close()

        return DocumentExtractionResult(
            filename=path.name,
            extraction_engine="hybrid_extractor",
            pages=pages_result,
            low_confidence_threshold=confidence_threshold,
        )


@functools.lru_cache(maxsize=8)
def _load_schema_validator(resolved_path: str, mtime_ns: int, size_bytes: int) -> Any:
    import jsonschema

    schema = json.loads(Path(resolved_path).read_text(encoding="utf-8-sig"))
    validator_cls = jsonschema.validators.validator_for(schema)
    validator_cls.check_schema(schema)
    return validator_cls(schema)


def validate_against_schema(
    output_dict: Dict[str, Any],
    schema_path: Optional[str | Path] = None,
) -> Tuple[bool, Optional[str]]:
    """Validate extraction dictionary against the official JSON schema."""
    try:
        import jsonschema  # noqa: F401
    except ImportError:
        return _validate_structurally(output_dict)

    try:
        raw_path = Path(schema_path).expanduser() if schema_path is not None else Path(__file__).parent.parent / "resources" / "schema.json"
        target_path = raw_path.resolve()
        try:
            stat = target_path.stat()
        except FileNotFoundError:
            return False, f"Schema file not found at {schema_path or target_path}"

        validator = _load_schema_validator(str(target_path), stat.st_mtime_ns, stat.st_size)
        validator.validate(output_dict)
        return True, None
    except Exception as ex:
        return False, str(ex)


def _check_object_keys(obj: Any, required: frozenset[str], allowed: frozenset[str], label: str) -> Optional[str]:
    if not isinstance(obj, dict):
        return f"{label} must be an object"
    missing = required - obj.keys()
    if missing:
        return f"{label} missing required key(s): {sorted(missing)}"
    extra = obj.keys() - allowed
    if extra:
        return f"{label} has unexpected keys: {sorted(extra)}"
    return None


def _validate_bbox(bbox: Any, label: str) -> Optional[str]:
    err = _check_object_keys(bbox, _BBOX_KEYS, _BBOX_KEYS, f"{label} 'bbox'")
    if err:
        return err
    for coord in _BBOX_KEYS:
        if not _is_finite_number(bbox[coord]):
            return f"{label} 'bbox.{coord}' must be a finite number"
    return None


_REQ_TOP = frozenset({"metadata", "full_text", "pages", "low_confidence_words"})
_ALLOWED_TOP = _REQ_TOP | {"llm_suggestions"}
_REQ_META = frozenset({
    "filename", "total_pages", "extraction_engine", "timestamp_utc",
    "total_words", "mean_confidence", "min_confidence",
    "low_confidence_count", "low_confidence_threshold",
})
_ALLOWED_META = _REQ_META | {
    "human_corrections_count", "llm_corrections_count", "llm_approved_count",
    "llm_model", "thinking_budget", "last_modified_utc",
}
_REQ_PAGE = frozenset({"page_number", "page_type", "width", "height", "word_count", "mean_confidence", "text", "words"})
_ALLOWED_PAGE = _REQ_PAGE | {"image_data"}
_REQ_WORD = frozenset({"word", "confidence", "source", "bbox"})
_ALLOWED_WORD = _REQ_WORD | {
    "line_number", "human_corrected", "llm_corrected", "llm_approved",
    "original_word", "suggested_word", "correction_source", "correction_reason",
}
_REQ_LOW = frozenset({"word", "confidence", "page", "source", "bbox", "reason"})
_ALLOWED_LOW = _REQ_LOW | {"llm_suggestion", "llm_action", "llm_reason"}
_REQ_SUG = frozenset({"page", "word_index", "original_word", "suggested_word", "action", "reason"})
_ALLOWED_SUG = _REQ_SUG | {"confidence", "verdict", "form_artifacts_detected"}


def _validate_metadata(meta: Any) -> Optional[str]:
    err = _check_object_keys(meta, _REQ_META, _ALLOWED_META, "Field 'metadata'")
    if err:
        return err
    for str_key in ("filename", "extraction_engine", "timestamp_utc", "llm_model", "last_modified_utc"):
        if str_key in meta and not isinstance(meta[str_key], str):
            return f"metadata.{str_key} must be a string"
    for int_key in (
        "total_pages", "total_words", "low_confidence_count",
        "human_corrections_count", "llm_corrections_count", "llm_approved_count", "thinking_budget",
    ):
        if int_key in meta and (not _is_int(meta[int_key]) or meta[int_key] < 0):
            return f"metadata.{int_key} must be an integer >= 0"
    for unit_key in ("mean_confidence", "min_confidence", "low_confidence_threshold"):
        if not _is_unit_float(meta[unit_key]):
            return f"metadata.{unit_key} out of range [0.0, 1.0]: {meta[unit_key]!r}"
    return None


def _validate_word(word: Any, page_number: int, w_idx: int) -> Optional[str]:
    label = f"Word at page {page_number} index {w_idx}"
    err = _check_object_keys(word, _REQ_WORD, _ALLOWED_WORD, label)
    if err:
        return err
    if not isinstance(word["word"], str):
        return f"{label} 'word' must be a string"
    if not _is_unit_float(word["confidence"]):
        return f"{label} confidence out of range [0.0, 1.0]: {word['confidence']!r}"
    if word["source"] not in _VALID_WORD_SOURCES:
        return f"{label} invalid source: {word['source']!r}"
    bbox_err = _validate_bbox(word["bbox"], label)
    if bbox_err:
        return bbox_err
    if "line_number" in word and (not _is_int(word["line_number"]) or word["line_number"] < 1):
        return f"{label} 'line_number' must be an integer >= 1"
    for bool_key in ("human_corrected", "llm_corrected", "llm_approved"):
        if bool_key in word and not isinstance(word[bool_key], bool):
            return f"{label} '{bool_key}' must be a boolean"
    for str_key in ("original_word", "suggested_word", "correction_source", "correction_reason"):
        if str_key in word and not isinstance(word[str_key], str):
            return f"{label} '{str_key}' must be a string"
    return None


def _validate_page(page: Any, p_idx: int) -> Optional[str]:
    err = _check_object_keys(page, _REQ_PAGE, _ALLOWED_PAGE, f"Page at index {p_idx}")
    if err:
        return err
    if not _is_int(page["page_number"]) or page["page_number"] < 1:
        return f"Page at index {p_idx} 'page_number' must be an integer >= 1"
    p_num = page["page_number"]
    if page["page_type"] not in _VALID_PAGE_TYPES:
        return f"Page {p_num} invalid page_type: {page['page_type']!r}"
    if not _is_finite_number(page["width"]) or not _is_finite_number(page["height"]):
        return f"Page {p_num} dimensions must be finite numbers"
    if not _is_int(page["word_count"]) or page["word_count"] < 0:
        return f"Page {p_num} 'word_count' must be an integer >= 0"
    if not _is_unit_float(page["mean_confidence"]):
        return f"Page {p_num} 'mean_confidence' out of range [0.0, 1.0]"
    if not isinstance(page["text"], str):
        return f"Page {p_num} 'text' must be a string"
    if "image_data" in page and not isinstance(page["image_data"], str):
        return f"Page {p_num} 'image_data' must be a string"
    if not isinstance(page["words"], list):
        return f"Page {p_num} 'words' must be an array"
    for w_idx, word in enumerate(page["words"]):
        word_err = _validate_word(word, p_num, w_idx)
        if word_err:
            return word_err
    return None


def _validate_low_confidence_item(item: Any, idx: int) -> Optional[str]:
    label = f"low_confidence_words[{idx}]"
    err = _check_object_keys(item, _REQ_LOW, _ALLOWED_LOW, label)
    if err:
        return err
    for str_key in ("word", "source", "reason", "llm_suggestion", "llm_reason"):
        if str_key in item and not isinstance(item[str_key], str):
            return f"{label} '{str_key}' must be a string"
    if not _is_unit_float(item["confidence"]):
        return f"{label} confidence out of range [0.0, 1.0]"
    if not _is_int(item["page"]) or item["page"] < 1:
        return f"{label} 'page' must be an integer >= 1"
    if "llm_action" in item and item["llm_action"] not in _VALID_LLM_ACTIONS:
        return f"{label} invalid llm_action: {item['llm_action']!r}"
    return _validate_bbox(item["bbox"], label)


def _validate_llm_suggestion(sug: Any, idx: int) -> Optional[str]:
    label = f"llm_suggestions[{idx}]"
    err = _check_object_keys(sug, _REQ_SUG, _ALLOWED_SUG, label)
    if err:
        return err
    if not _is_int(sug["page"]) or sug["page"] < 1:
        return f"{label} 'page' must be an integer >= 1"
    if not _is_int(sug["word_index"]) or sug["word_index"] < 0:
        return f"{label} 'word_index' must be an integer >= 0"
    for str_key in ("original_word", "suggested_word", "reason", "verdict"):
        if str_key in sug and not isinstance(sug[str_key], str):
            return f"{label} '{str_key}' must be a string"
    if sug["action"] not in _VALID_LLM_ACTIONS:
        return f"{label} invalid action: {sug['action']!r}"
    if "confidence" in sug and not _is_finite_number(sug["confidence"]):
        return f"{label} 'confidence' must be a finite number"
    if "form_artifacts_detected" in sug:
        fad = sug["form_artifacts_detected"]
        if not isinstance(fad, list) or not all(isinstance(x, str) for x in fad):
            return f"{label} 'form_artifacts_detected' must be an array of strings"
    return None


def _validate_structurally(data: Dict[str, Any]) -> Tuple[bool, Optional[str]]:
    """Self-contained structural validation matching resources/schema.json."""
    err = _check_object_keys(data, _REQ_TOP, _ALLOWED_TOP, "Root output")
    if err:
        return False, err

    err = _validate_metadata(data["metadata"])
    if err:
        return False, err

    if not isinstance(data["full_text"], str):
        return False, "Field 'full_text' must be a string"
    if not isinstance(data["pages"], list):
        return False, "Field 'pages' must be an array"
    for p_idx, page in enumerate(data["pages"]):
        err = _validate_page(page, p_idx)
        if err:
            return False, err

    if not isinstance(data["low_confidence_words"], list):
        return False, "Field 'low_confidence_words' must be an array"
    for idx, item in enumerate(data["low_confidence_words"]):
        err = _validate_low_confidence_item(item, idx)
        if err:
            return False, err

    if "llm_suggestions" in data:
        if not isinstance(data["llm_suggestions"], list):
            return False, "Field 'llm_suggestions' must be an array"
        for idx, sug in enumerate(data["llm_suggestions"]):
            err = _validate_llm_suggestion(sug, idx)
            if err:
                return False, err

    return True, None


def generate_html_dashboard(
    extraction_dict: Dict[str, Any],
    output_html_path: str | Path,
    _serialized_payload: Optional[str] = None,
) -> Path:
    """
    Generate a self-contained, standalone HTML dashboard embedding the
    extraction results for interactive viewing in any web browser or agent harness.
    """
    ui_dir = Path(__file__).resolve().parent.parent / "ui"
    try:
        css_content = (ui_dir / "styles.css").read_text(encoding="utf-8")
        js_content = (ui_dir / "app.js").read_text(encoding="utf-8")
        html_content = (ui_dir / "index.html").read_text(encoding="utf-8")
    except FileNotFoundError as ex:
        raise FileNotFoundError(f"UI template files missing in {ui_dir}") from ex

    json_payload = _serialized_payload if _serialized_payload is not None else _serialize_js_json(extraction_dict)
    start_idx = js_content.find(_DATA_PAYLOAD_START)
    end_idx = js_content.find(_DATA_PAYLOAD_END, start_idx + len(_DATA_PAYLOAD_START)) if start_idx != -1 else -1
    if start_idx != -1 and end_idx != -1:
        js_content_injected = (
            f"{js_content[:start_idx]}{_DATA_PAYLOAD_START} {json_payload} {_DATA_PAYLOAD_END}"
            f"{js_content[end_idx + len(_DATA_PAYLOAD_END):]}"
        )
    else:
        js_content_injected = js_content

    html_bundled = (
        html_content
        .replace('<script src="latest_data.js"></script>', "")
        .replace('<link rel="stylesheet" href="styles.css">', f"<style>\n{css_content}\n</style>")
        .replace('<script src="app.js"></script>', f"<script>\n{js_content_injected}\n</script>")
    )

    out_path = Path(output_html_path).expanduser().resolve()
    _atomic_write_text(out_path, html_bundled)
    return out_path


def build_arg_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(
        description="Extract PDF text and compute per-word confidence scores into structured JSON."
    )
    parser.add_argument(
        "-i", "--input",
        required=True,
        help="Path to the input PDF file to process.",
    )
    parser.add_argument(
        "-o", "--output",
        default=None,
        help="Path to save the resulting JSON file. If omitted, prints to stdout.",
    )
    parser.add_argument(
        "-t", "--threshold",
        type=float,
        default=0.85,
        help="Confidence cutoff threshold in range [0.0, 1.0] for flagging low confidence words (default: 0.85).",
    )
    parser.add_argument(
        "-m", "--mode",
        choices=["auto", "digital", "ocr"],
        default="auto",
        help="Extraction modality: 'auto' (detect per page), 'digital' (fast vector), or 'ocr' (raster scan).",
    )
    parser.add_argument(
        "--html-output", "--dashboard",
        dest="html_output",
        default=None,
        help="Path to generate a standalone interactive HTML dashboard containing the extracted document.",
    )
    parser.add_argument(
        "--compact",
        action="store_true",
        help="Output unformatted compact JSON instead of pretty-printed JSON.",
    )
    parser.add_argument(
        "--validate",
        action="store_true",
        help="Validate generated JSON against the resources/schema.json definition.",
    )
    parser.add_argument(
        "--tesseract-cmd",
        default=None,
        help="Explicit path to the Tesseract OCR executable (e.g. /usr/bin/tesseract).",
    )
    parser.add_argument(
        "--dpi",
        type=int,
        default=200,
        help="Rendering resolution (DPI) for OCR page rasterization (default: 200).",
    )
    parser.add_argument(
        "--llm-correct",
        action="store_true",
        help="Enable agentic LLM (Gemini) word correction for low confidence tokens.",
    )
    parser.add_argument(
        "--gemini-api-key",
        default=None,
        help="Gemini API Key for LLM word correction (defaults to GEMINI_API_KEY environment variable).",
    )
    parser.add_argument(
        "--llm-model",
        default=None,
        help="Gemini model name for agentic correction (defaults to GEMINI_MODEL env var or gemini-3.8-flash).",
    )
    parser.add_argument(
        "--thinking-budget",
        type=int,
        default=2048,
        help="Thinking budget token allocation for Gemini 3.8 Flash (default: 2048, range 0..8192).",
    )
    parser.add_argument(
        "--no-preprocess-patches",
        action="store_true",
        help="Disable morphological sub-image patch preprocessing for form elements.",
    )
    parser.add_argument(
        "--llm-auto-apply",
        action="store_true",
        help="Automatically apply all LLM suggestions directly to the text and word array (Option B).",
    )
    parser.add_argument(
        "--mock-llm",
        action="store_true",
        help="Use mock heuristic LLM responses for offline execution and testing.",
    )
    parser.add_argument(
        "--sync-ui",
        action="store_true",
        help="Opt-in: sync latest extraction payload into skills/pdf-extract-confidence/ui/latest_* files.",
    )
    return parser


def _validate_cli_args(parser: argparse.ArgumentParser, args: argparse.Namespace) -> Tuple[float, int]:
    if not args.input.strip():
        parser.error("--input must not be empty")
    try:
        threshold = _validate_threshold(args.threshold)
        dpi = _validate_dpi(args.dpi)
    except ValueError as ex:
        parser.error(str(ex))
    if not (0 <= args.thinking_budget <= 8192):
        parser.error(f"--thinking-budget must be in range [0, 8192], got {args.thinking_budget}")
    for flag, val in (
        ("--output", args.output),
        ("--html-output", args.html_output),
        ("--tesseract-cmd", args.tesseract_cmd),
        ("--gemini-api-key", args.gemini_api_key),
        ("--llm-model", args.llm_model),
    ):
        if val is not None and not val.strip():
            parser.error(f"{flag} must not be empty")
    if args.llm_auto_apply and not args.llm_correct:
        parser.error("--llm-auto-apply requires --llm-correct")
    return threshold, dpi


def _run_llm_correction(
    output_dict: Dict[str, Any],
    args: argparse.Namespace,
    threshold: float,
) -> Dict[str, Any]:
    try:
        from .llm_correction import GeminiWordCorrector
    except ImportError:
        from llm_correction import GeminiWordCorrector

    corrector = GeminiWordCorrector(
        api_key=args.gemini_api_key,
        model=args.llm_model,
        mock_mode=args.mock_llm,
        thinking_budget=args.thinking_budget,
        preprocess_patches=not args.no_preprocess_patches,
    )
    logger.info("Executing agentic LLM word correction with model: %s...", corrector.model)
    suggestions = corrector.correct_low_confidence_tokens(output_dict, threshold=threshold)
    logger.info("Agentic LLM generated %d word suggestions/approvals.", len(suggestions))
    return corrector.apply_suggestions(output_dict, suggestions, auto_apply_all=args.llm_auto_apply)


def main() -> int:
    logging.basicConfig(level=logging.INFO, format="%(asctime)s [%(levelname)s] %(message)s")
    parser = build_arg_parser()
    args = parser.parse_args()
    threshold, dpi = _validate_cli_args(parser, args)

    try:
        extractor = PDFConfidenceExtractor(
            default_threshold=threshold,
            tesseract_cmd=args.tesseract_cmd,
            dpi=dpi,
        )
        result = extractor.extract(
            pdf_path=args.input,
            threshold=threshold,
            mode=args.mode,
        )
    except Exception as ex:
        logger.error("Extraction failed: %s", ex)
        return 1

    output_dict = result.to_dict()

    if args.llm_correct:
        try:
            output_dict = _run_llm_correction(output_dict, args, threshold)
        except Exception as ex:
            logger.error("LLM correction failed: %s", ex)
            return 1

    if args.validate:
        valid, error = validate_against_schema(output_dict)
        if not valid:
            logger.error("Schema validation failed: %s", error)
            return 2
        logger.info("Schema validation succeeded.")

    needs_json_str = args.output is not None or args.html_output is None or args.sync_ui
    json_str = (
        json.dumps(
            output_dict,
            indent=None if args.compact else 2,
            separators=(",", ":") if args.compact else None,
            ensure_ascii=False,
            allow_nan=False,
        )
        if needs_json_str
        else ""
    )

    try:
        if args.output is not None:
            out_path = Path(args.output).expanduser().resolve()
            _atomic_write_text(out_path, json_str)
            logger.info("Extraction successfully written to: %s", out_path)
        elif args.html_output is None:
            _write_stdout_utf8(json_str)

        safe_js_payload: Optional[str] = None
        if args.html_output is not None or args.sync_ui:
            safe_js_payload = _escape_js_json(json_str) if (args.compact and needs_json_str) else _serialize_js_json(output_dict)

        if args.html_output is not None:
            dashboard_dest = Path(args.html_output).expanduser().resolve()
            dashboard_path = generate_html_dashboard(output_dict, dashboard_dest, _serialized_payload=safe_js_payload)
            logger.info(
                "Interactive HTML Dashboard generated for %s at: %s",
                output_dict.get("metadata", {}).get("filename", "PDF"),
                dashboard_path,
            )

        if args.sync_ui:
            ui_dir = Path(__file__).resolve().parent.parent / "ui"
            if ui_dir.exists():
                _atomic_write_text(ui_dir / "latest_extraction.json", json_str)
                _atomic_write_text(ui_dir / "latest_data.js", f"window.__LATEST_EXTRACTION_DATA__ = {safe_js_payload};\n")
    except OSError as ex:
        logger.error("Failed to write output file: %s", ex)
        return 1

    return 0


if __name__ == "__main__":
    sys.exit(main())
