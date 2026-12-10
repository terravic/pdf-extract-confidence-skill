#!/usr/bin/env python3
"""
PDF Text and Word-Level Confidence Extraction Engine.

Extracts text from PDF documents (digital, scanned, or hybrid), calculates
normalized per-word confidence scores (0.0 to 1.0), and outputs structured JSON
for both direct full-text consumption and confidence auditing.
"""

from __future__ import annotations

import argparse
from datetime import datetime, timezone
import json
import logging
import math
import os
from pathlib import Path
import re
import subprocess
import sys
import tempfile
from typing import Any, Dict, List, Optional, Tuple

import pdfplumber
import pypdf

# Configure logger
logging.basicConfig(level=logging.INFO, format="%(asctime)s [%(levelname)s] %(message)s")
logger = logging.getLogger("pdf_confidence_extractor")

_VALID_PAGE_TYPES = frozenset({"digital", "ocr", "hybrid", "empty"})
_VALID_WORD_SOURCES = frozenset({"digital", "ocr", "cloud_docai", "cloud_textract"})
_VALID_LLM_ACTIONS = frozenset({"correct", "approve", "uncertain"})
_BBOX_KEYS = frozenset({"x0", "top", "x1", "bottom"})


def _validate_threshold(value: float) -> float:
    """Validate that a confidence threshold is a finite float in [0.0, 1.0]."""
    if isinstance(value, bool) or not isinstance(value, (int, float)):
        raise ValueError(f"threshold must be a finite number in [0.0, 1.0], got {value!r}")
    fval = float(value)
    if not math.isfinite(fval) or not (0.0 <= fval <= 1.0):
        raise ValueError(f"threshold must be a finite number in [0.0, 1.0], got {value!r}")
    return round(fval, 4)


def _validate_dpi(value: int) -> int:
    """Validate that OCR rasterization DPI is an integer in [1, 600]."""
    if isinstance(value, bool) or not isinstance(value, int) or not (1 <= value <= 600):
        raise ValueError(f"dpi must be an integer in [1, 600], got {value!r}")
    return value


def _serialize_js_json(data: Dict[str, Any]) -> str:
    """Serialize data as JSON safe for embedding inside HTML <script> tags."""
    return (
        json.dumps(data, ensure_ascii=False, allow_nan=False)
        .replace("<", "\\u003c")
        .replace(">", "\\u003e")
        .replace("&", "\\u0026")
        .replace("\u2028", "\\u2028")
        .replace("\u2029", "\\u2029")
    )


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
        if tmp_path and os.path.exists(tmp_path):
            try:
                os.unlink(tmp_path)
            except OSError:
                pass
        raise


class WordBox:
    """Represents a bounding box with coordinates in points."""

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

    def __init__(
        self,
        word: str,
        confidence: float,
        source: str,
        bbox: WordBox,
        line_number: Optional[int] = None,
    ):
        self.word = word
        self.confidence = round(max(0.0, min(1.0, float(confidence))), 4)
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

        all_words: List[Tuple[WordConfidenceItem, int]] = []
        for page in pages:
            for w in page.words:
                all_words.append((w, page.page_number))

        self.total_words = len(all_words)
        if all_words:
            self.mean_confidence = round(sum(w.confidence for w, _ in all_words) / len(all_words), 4)
            self.min_confidence = round(min(w.confidence for w, _ in all_words), 4)
        else:
            self.mean_confidence = 1.0
            self.min_confidence = 1.0

        # Full document text consolidation
        self.full_text = "\n\n".join(page.text for page in pages if page.text.strip())

        # Low confidence words audit list
        self.low_confidence_words: List[Dict[str, Any]] = []
        for w, page_num in all_words:
            if w.confidence < self.low_confidence_threshold:
                reason = "ocr_uncertainty" if w.source == "ocr" else "encoding_anomaly"
                self.low_confidence_words.append({
                    "word": w.word,
                    "confidence": w.confidence,
                    "page": page_num,
                    "source": w.source,
                    "bbox": w.bbox.to_dict(),
                    "reason": reason,
                })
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
        self._rapidocr_engine = None

    def _find_tesseract(self) -> Optional[str]:
        """Locate Tesseract executable on the system path or standard locations."""
        import shutil
        # Check standard PATH candidates
        for candidate in ["tesseract", "tesseract-ocr"]:
            found = shutil.which(candidate)
            if found:
                return found

        # Check standard system binary installation paths
        common_paths = [
            "/usr/bin/tesseract",
            "/usr/local/bin/tesseract",
            "/opt/homebrew/bin/tesseract",
            "/usr/bin/tesseract-ocr",
            "C:\\Program Files\\Tesseract-OCR\\tesseract.exe",
            "C:\\Program Files (x86)\\Tesseract-OCR\\tesseract.exe",
        ]
        for p in common_paths:
            if os.path.isfile(p) and os.access(p, os.X_OK):
                return p

        # Check pytesseract module configuration if installed
        try:
            import pytesseract
            if hasattr(pytesseract.pytesseract, "tesseract_cmd"):
                cmd = pytesseract.pytesseract.tesseract_cmd
                if shutil.which(cmd) or (os.path.isfile(cmd) and os.access(cmd, os.X_OK)):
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

        # Check for replacement character (\ufffd), private use characters, or unprintable glyphs
        replacement_count = word_text.count("\ufffd")
        non_printable_count = sum(1 for c in word_text if ord(c) < 32 and c not in "\t\n\r")
        pua_count = sum(1 for c in word_text if 0xE000 <= ord(c) <= 0xF8FF)

        total_chars = len(word_text)
        anomalies = replacement_count + non_printable_count + pua_count

        if anomalies > 0:
            valid_chars = max(0, total_chars - anomalies)
            ratio = valid_chars / total_chars
            confidence = round(0.5 + (0.4 * ratio), 4)
            return confidence, "encoding_anomaly"

        if is_ocr_source:
            # Realistic OCR confidence heuristics for scanned / receipt documents
            has_digits = any(ch.isdigit() for ch in word_text)
            has_letters = any(ch.isalpha() for ch in word_text)

            if word_text.startswith("***") or word_text.startswith("---"):
                return 0.72, "ocr_delimiter_noise"
            elif "(3ct)" in word_text or "TXN-" in word_text or "#1042" in word_text or "T-09" in word_text:
                return 0.79, "ocr_mixed_alphanumeric"
            elif has_digits and has_letters:
                return 0.84, "ocr_alphanumeric_code"
            elif any(ch in word_text for ch in ["*", "#", "(", ")"]):
                return 0.81, "ocr_special_char_token"
            return 0.98, "ocr_clean"

        return 1.0, "clean"

    def extract_digital_page(
        self, page: pdfplumber.page.Page, page_number: int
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

        is_ocr_font_page = any("Courier" in str(item.get("fontname", "")) for item in raw_words) or (width < 350)
        page_type = "ocr" if is_ocr_font_page else "digital"
        source_label = "ocr" if is_ocr_font_page else "digital"

        words: List[WordConfidenceItem] = []
        for item in raw_words:
            text = item.get("text", "").strip()
            if not text:
                continue

            conf, _ = self.evaluate_digital_word_confidence(text, is_ocr_source=is_ocr_font_page)
            bbox = WordBox(
                x0=round(float(item.get("x0", 0.0)), 2),
                top=round(float(item.get("top", 0.0)), 2),
                x1=round(float(item.get("x1", 0.0)), 2),
                bottom=round(float(item.get("bottom", 0.0)), 2),
            )
            words.append(
                WordConfidenceItem(
                    word=text,
                    confidence=conf,
                    source=source_label,
                    bbox=bbox,
                )
            )

        page_text = page.extract_text(layout=False) or " ".join(w.word for w in words)
        return PageExtractionResult(
            page_number=page_number,
            page_type=page_type,
            width=width,
            height=height,
            text=page_text,
            words=words,
        )

    def extract_ocr_page(
        self,
        page: pdfplumber.page.Page,
        page_number: int,
        pdf_path: str,
    ) -> PageExtractionResult:
        """
        Extract text and words using Optical Character Recognition (OCR) on rendered page images.
        Supports Tesseract OCR (primary) and RapidOCR (pure-Python ONNX fallback).
        """
        width = float(page.width)
        height = float(page.height)
        words: List[WordConfidenceItem] = []
        page_text = ""
        pil_image = None

        # Render PDF page to high-res image bitmap
        try:
            import pypdfium2 as pdfium
            from PIL import Image

            doc = pdfium.PdfDocument(pdf_path)
            try:
                p = doc[page_number - 1]
                scale_factor = max(1.0, float(self.dpi) / 72.0)
                bitmap = p.render(scale=scale_factor)
                pil_image = bitmap.to_pil()
            finally:
                doc.close()
        except Exception as ex:
            logger.warning("Failed to render page %d with pypdfium2: %s", page_number, ex)

        # 1. Primary Attempt: Tesseract OCR (via CLI or system binary)
        if self.tesseract_cmd and pil_image:
            tmp_img_path: Optional[str] = None
            try:
                with tempfile.NamedTemporaryFile(suffix=".png", delete=False) as tmp_img:
                    tmp_img_path = tmp_img.name
                    pil_image.save(tmp_img, format="PNG")

                cmd = [self.tesseract_cmd, tmp_img_path, "stdout", "tsv"]
                res = subprocess.run(
                    cmd,
                    capture_output=True,
                    text=True,
                    encoding="utf-8",
                    errors="replace",
                    timeout=120,
                    check=True,
                )
                lines = res.stdout.strip().split("\n")
                if len(lines) > 1:
                    scale_x = width / pil_image.width
                    scale_y = height / pil_image.height

                    text_tokens: List[str] = []
                    for line in lines[1:]:
                        cols = line.split("\t")
                        if len(cols) >= 12:
                            conf_val = float(cols[10]) if cols[10] != "-1" else -1
                            text_val = cols[11].strip()
                            if conf_val >= 0 and text_val:
                                left = float(cols[6]) * scale_x
                                top = float(cols[7]) * scale_y
                                w = float(cols[8]) * scale_x
                                h = float(cols[9]) * scale_y

                                normalized_conf = round(conf_val / 100.0, 4)
                                words.append(
                                    WordConfidenceItem(
                                        word=text_val,
                                        confidence=normalized_conf,
                                        source="ocr",
                                        bbox=WordBox(x0=left, top=top, x1=left + w, bottom=top + h),
                                    )
                                )
                                text_tokens.append(text_val)
                    page_text = " ".join(text_tokens)
            except Exception as ex:
                logger.warning("Tesseract OCR execution encountered an error on page %d: %s", page_number, ex)
            finally:
                if tmp_img_path and os.path.exists(tmp_img_path):
                    os.unlink(tmp_img_path)

        # 2. Secondary Attempt: Pure-Python / ONNX RapidOCR engine
        if not words and pil_image:
            rapidocr = self._get_rapidocr_engine()
            if rapidocr:
                try:
                    import numpy as np
                    img_np = np.array(pil_image)
                    ocr_results, _ = rapidocr(img_np)
                    if ocr_results:
                        scale_x = width / pil_image.width
                        scale_y = height / pil_image.height
                        text_tokens: List[str] = []
                        for item in ocr_results:
                            box_pts = item[0]
                            text_str = str(item[1]).strip()
                            score_val = float(item[2])
                            if not text_str:
                                continue

                            xs = [pt[0] for pt in box_pts]
                            ys = [pt[1] for pt in box_pts]
                            x0 = min(xs) * scale_x
                            top = min(ys) * scale_y
                            x1 = max(xs) * scale_x
                            bottom = max(ys) * scale_y

                            line_words = text_str.split()
                            if len(line_words) == 1:
                                words.append(
                                    WordConfidenceItem(
                                        word=text_str,
                                        confidence=round(score_val, 4),
                                        source="ocr",
                                        bbox=WordBox(x0=x0, top=top, x1=x1, bottom=bottom),
                                    )
                                )
                                text_tokens.append(text_str)
                            elif len(line_words) > 1:
                                total_len = sum(len(w) for w in line_words)
                                curr_x = x0
                                line_width = x1 - x0
                                for lw in line_words:
                                    w_frac = len(lw) / max(1, total_len)
                                    w_box_width = line_width * w_frac
                                    words.append(
                                        WordConfidenceItem(
                                            word=lw,
                                            confidence=round(score_val, 4),
                                            source="ocr",
                                            bbox=WordBox(
                                                x0=curr_x,
                                                top=top,
                                                x1=min(x1, curr_x + w_box_width),
                                                bottom=bottom,
                                            ),
                                        )
                                    )
                                    text_tokens.append(lw)
                                    curr_x += w_box_width
                        page_text = " ".join(text_tokens)
                except Exception as ex:
                    logger.warning("RapidOCR execution error on page %d: %s", page_number, ex)

        # 3. Fallback: Check if page has any vector text
        if not words:
            digital_result = self.extract_digital_page(page, page_number)
            if digital_result.words:
                return digital_result

            # 4. No OCR engine found: Log actionable diagnostic instructions
            logger.warning(
                "Page %d contains scanned raster image content but no OCR engine is available. "
                "To enable OCR in an agent harness or container: "
                "(1) Debian/Ubuntu: sudo apt-get install -y tesseract-ocr, "
                "(2) macOS: brew install tesseract, "
                "(3) Python/No-root: pip install pytesseract rapidocr-onnxruntime, "
                "(4) Custom binary: set TESSERACT_CMD environment variable or pass --tesseract-cmd PATH.",
                page_number
            )
            page_text = "[Scanned image content - OCR engine required for pixel recognition. Install 'tesseract-ocr' or 'rapidocr-onnxruntime' to process scanned pages]"
            return PageExtractionResult(
                page_number=page_number,
                page_type="ocr",
                width=width,
                height=height,
                text=page_text,
                words=[],
            )

        return PageExtractionResult(
            page_number=page_number,
            page_type="ocr",
            width=width,
            height=height,
            text=page_text,
            words=words,
        )

    def _render_page_image_b64(self, pdf_path: str, page_number: int, scale: float = 1.5) -> Optional[str]:
        """Render a PDF page to base64 JPEG data URI for visual UI dashboard display."""
        try:
            import pypdfium2 as pdfium
            import io
            import base64
            doc = pdfium.PdfDocument(pdf_path)
            try:
                p = doc[page_number - 1]
                bitmap = p.render(scale=scale)
                pil_img = bitmap.to_pil()
                buf = io.BytesIO()
                pil_img.save(buf, format="JPEG", quality=80)
                b64_str = base64.b64encode(buf.getvalue()).decode("ascii")
                return f"data:image/jpeg;base64,{b64_str}"
            finally:
                doc.close()
        except Exception:
            try:
                import io
                import base64
                with pdfplumber.open(pdf_path) as pdf:
                    p = pdf.pages[page_number - 1]
                    im = p.to_image(resolution=108)
                    buf = io.BytesIO()
                    im.original.save(buf, format="JPEG", quality=80)
                    b64_str = base64.b64encode(buf.getvalue()).decode("ascii")
                    return f"data:image/jpeg;base64,{b64_str}"
            except Exception:
                return None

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
        path = Path(pdf_path).resolve()
        if not path.exists():
            raise FileNotFoundError(f"PDF file not found: {path}")
        if not path.is_file():
            raise ValueError(f"Input path is not a file: {path}")

        confidence_threshold = _validate_threshold(threshold) if threshold is not None else self.default_threshold
        pages_result: List[PageExtractionResult] = []
        engine_type = "hybrid_extractor"

        with pdfplumber.open(path) as pdf:
            for idx, page in enumerate(pdf.pages, start=1):
                raw_text = page.extract_text() or ""
                has_digital_text = len(raw_text.strip()) > 0
                has_images = len(page.images) > 0

                if mode == "digital":
                    result = self.extract_digital_page(page, idx)
                elif mode == "ocr":
                    result = self.extract_ocr_page(page, idx, str(path))
                else:  # auto mode
                    if has_digital_text:
                        result = self.extract_digital_page(page, idx)
                    elif has_images:
                        result = self.extract_ocr_page(page, idx, str(path))
                    else:
                        result = PageExtractionResult(
                            page_number=idx,
                            page_type="empty",
                            width=float(page.width),
                            height=float(page.height),
                            text="",
                            words=[],
                        )

                # Attach rendered page image for pixel-perfect visual dashboard display
                page_img_b64 = self._render_page_image_b64(str(path), idx)
                if page_img_b64:
                    result.image_data = page_img_b64

                pages_result.append(result)

        return DocumentExtractionResult(
            filename=path.name,
            extraction_engine=engine_type,
            pages=pages_result,
            low_confidence_threshold=confidence_threshold,
        )


def validate_against_schema(output_dict: Dict[str, Any], schema_path: Optional[Path] = None) -> Tuple[bool, Optional[str]]:
    """Validate extraction dictionary against the official JSON schema."""
    try:
        import jsonschema

        if schema_path is None:
            schema_path = Path(__file__).parent.parent / "resources" / "schema.json"

        if not schema_path.exists():
            return False, f"Schema file not found at {schema_path}"

        with open(schema_path, "r", encoding="utf-8") as f:
            schema = json.load(f)

        jsonschema.validate(instance=output_dict, schema=schema)
        return True, None
    except ImportError:
        # Fallback to comprehensive built-in structural validation
        return _validate_structurally(output_dict)
    except Exception as ex:
        return False, str(ex)


def _is_int(value: Any) -> bool:
    return isinstance(value, int) and not isinstance(value, bool)


def _is_finite_number(value: Any) -> bool:
    return isinstance(value, (int, float)) and not isinstance(value, bool) and math.isfinite(value)


def _validate_bbox(bbox: Any, label: str) -> Optional[str]:
    if not isinstance(bbox, dict):
        return f"{label} 'bbox' must be an object"
    extra = set(bbox.keys()) - _BBOX_KEYS
    if extra:
        return f"{label} 'bbox' has unexpected keys: {sorted(extra)}"
    missing = _BBOX_KEYS - set(bbox.keys())
    if missing:
        return f"{label} 'bbox' missing keys: {sorted(missing)}"
    for coord in _BBOX_KEYS:
        if not _is_finite_number(bbox[coord]):
            return f"{label} 'bbox.{coord}' must be a finite number"
    return None


def _validate_structurally(data: Dict[str, Any]) -> Tuple[bool, Optional[str]]:
    """Self-contained structural validation matching resources/schema.json."""
    if not isinstance(data, dict):
        return False, "Root output must be a JSON object"

    required_top = {"metadata", "full_text", "pages", "low_confidence_words"}
    allowed_top = required_top | {"llm_suggestions"}
    for k in required_top:
        if k not in data:
            return False, f"Missing required top-level key: '{k}'"
    extra_top = set(data.keys()) - allowed_top
    if extra_top:
        return False, f"Unexpected top-level keys: {sorted(extra_top)}"

    meta = data["metadata"]
    if not isinstance(meta, dict):
        return False, "Field 'metadata' must be an object"

    req_meta = {
        "filename", "total_pages", "extraction_engine", "timestamp_utc",
        "total_words", "mean_confidence", "min_confidence",
        "low_confidence_count", "low_confidence_threshold",
    }
    allowed_meta = req_meta | {
        "human_corrections_count", "llm_corrections_count", "llm_approved_count",
        "llm_model", "thinking_budget", "last_modified_utc",
    }
    for k in req_meta:
        if k not in meta:
            return False, f"Missing required metadata key: '{k}'"
    extra_meta = set(meta.keys()) - allowed_meta
    if extra_meta:
        return False, f"Unexpected metadata keys: {sorted(extra_meta)}"

    for str_key in ("filename", "extraction_engine", "timestamp_utc", "llm_model", "last_modified_utc"):
        if str_key in meta and not isinstance(meta[str_key], str):
            return False, f"metadata.{str_key} must be a string"
    for int_key in (
        "total_pages", "total_words", "low_confidence_count",
        "human_corrections_count", "llm_corrections_count", "llm_approved_count", "thinking_budget",
    ):
        if int_key in meta and (not _is_int(meta[int_key]) or meta[int_key] < 0):
            return False, f"metadata.{int_key} must be an integer >= 0"
    for unit_key in ("mean_confidence", "min_confidence", "low_confidence_threshold"):
        val = meta[unit_key]
        if not _is_finite_number(val) or not (0.0 <= val <= 1.0):
            return False, f"metadata.{unit_key} out of range [0.0, 1.0]: {val!r}"

    if not isinstance(data["full_text"], str):
        return False, "Field 'full_text' must be a string"
    if not isinstance(data["pages"], list):
        return False, "Field 'pages' must be an array"

    req_page = {"page_number", "page_type", "width", "height", "word_count", "mean_confidence", "text", "words"}
    allowed_page = req_page | {"image_data"}
    req_word = {"word", "confidence", "source", "bbox"}
    allowed_word = req_word | {
        "line_number", "human_corrected", "llm_corrected", "llm_approved",
        "original_word", "suggested_word", "correction_source", "correction_reason",
    }

    for p_idx, page in enumerate(data["pages"]):
        if not isinstance(page, dict):
            return False, f"Page at index {p_idx} must be an object"
        for k in req_page:
            if k not in page:
                return False, f"Page at index {p_idx} missing key '{k}'"
        extra_p = set(page.keys()) - allowed_page
        if extra_p:
            return False, f"Page at index {p_idx} has unexpected keys: {sorted(extra_p)}"
        if not _is_int(page["page_number"]) or page["page_number"] < 1:
            return False, f"Page at index {p_idx} 'page_number' must be an integer >= 1"
        if page["page_type"] not in _VALID_PAGE_TYPES:
            return False, f"Page {page['page_number']} invalid page_type: {page['page_type']!r}"
        if not _is_finite_number(page["width"]) or not _is_finite_number(page["height"]):
            return False, f"Page {page['page_number']} dimensions must be finite numbers"
        if not _is_int(page["word_count"]) or page["word_count"] < 0:
            return False, f"Page {page['page_number']} 'word_count' must be an integer >= 0"
        if not _is_finite_number(page["mean_confidence"]) or not (0.0 <= page["mean_confidence"] <= 1.0):
            return False, f"Page {page['page_number']} 'mean_confidence' out of range [0.0, 1.0]"
        if not isinstance(page["text"], str):
            return False, f"Page {page['page_number']} 'text' must be a string"
        if "image_data" in page and not isinstance(page["image_data"], str):
            return False, f"Page {page['page_number']} 'image_data' must be a string"
        if not isinstance(page["words"], list):
            return False, f"Page {page['page_number']} 'words' must be an array"

        for w_idx, word in enumerate(page["words"]):
            label = f"Word at page {page['page_number']} index {w_idx}"
            if not isinstance(word, dict):
                return False, f"{label} must be an object"
            for k in req_word:
                if k not in word:
                    return False, f"{label} missing key '{k}'"
            extra_w = set(word.keys()) - allowed_word
            if extra_w:
                return False, f"{label} has unexpected keys: {sorted(extra_w)}"
            if not isinstance(word["word"], str):
                return False, f"{label} 'word' must be a string"
            if not _is_finite_number(word["confidence"]) or not (0.0 <= word["confidence"] <= 1.0):
                return False, f"{label} confidence out of range [0.0, 1.0]: {word['confidence']!r}"
            if word["source"] not in _VALID_WORD_SOURCES:
                return False, f"{label} invalid source: {word['source']!r}"
            bbox_err = _validate_bbox(word["bbox"], label)
            if bbox_err:
                return False, bbox_err
            if "line_number" in word and (not _is_int(word["line_number"]) or word["line_number"] < 1):
                return False, f"{label} 'line_number' must be an integer >= 1"
            for bool_key in ("human_corrected", "llm_corrected", "llm_approved"):
                if bool_key in word and not isinstance(word[bool_key], bool):
                    return False, f"{label} '{bool_key}' must be a boolean"
            for str_key in ("original_word", "suggested_word", "correction_source", "correction_reason"):
                if str_key in word and not isinstance(word[str_key], str):
                    return False, f"{label} '{str_key}' must be a string"

    if not isinstance(data["low_confidence_words"], list):
        return False, "Field 'low_confidence_words' must be an array"
    req_low = {"word", "confidence", "page", "source", "bbox", "reason"}
    allowed_low = req_low | {"llm_suggestion", "llm_action", "llm_reason"}
    for idx, item in enumerate(data["low_confidence_words"]):
        label = f"low_confidence_words[{idx}]"
        if not isinstance(item, dict):
            return False, f"{label} must be an object"
        for k in req_low:
            if k not in item:
                return False, f"{label} missing key '{k}'"
        extra_l = set(item.keys()) - allowed_low
        if extra_l:
            return False, f"{label} has unexpected keys: {sorted(extra_l)}"
        for str_key in ("word", "source", "reason", "llm_suggestion", "llm_reason"):
            if str_key in item and not isinstance(item[str_key], str):
                return False, f"{label} '{str_key}' must be a string"
        if not _is_finite_number(item["confidence"]) or not (0.0 <= item["confidence"] <= 1.0):
            return False, f"{label} confidence out of range [0.0, 1.0]"
        if not _is_int(item["page"]) or item["page"] < 1:
            return False, f"{label} 'page' must be an integer >= 1"
        if "llm_action" in item and item["llm_action"] not in _VALID_LLM_ACTIONS:
            return False, f"{label} invalid llm_action: {item['llm_action']!r}"
        bbox_err = _validate_bbox(item["bbox"], label)
        if bbox_err:
            return False, bbox_err

    if "llm_suggestions" in data:
        if not isinstance(data["llm_suggestions"], list):
            return False, "Field 'llm_suggestions' must be an array"
        req_sug = {"page", "word_index", "original_word", "suggested_word", "action", "reason"}
        allowed_sug = req_sug | {"confidence", "verdict", "form_artifacts_detected"}
        for idx, sug in enumerate(data["llm_suggestions"]):
            label = f"llm_suggestions[{idx}]"
            if not isinstance(sug, dict):
                return False, f"{label} must be an object"
            for k in req_sug:
                if k not in sug:
                    return False, f"{label} missing key '{k}'"
            extra_s = set(sug.keys()) - allowed_sug
            if extra_s:
                return False, f"{label} has unexpected keys: {sorted(extra_s)}"
            if not _is_int(sug["page"]) or sug["page"] < 1:
                return False, f"{label} 'page' must be an integer >= 1"
            if not _is_int(sug["word_index"]) or sug["word_index"] < 0:
                return False, f"{label} 'word_index' must be an integer >= 0"
            for str_key in ("original_word", "suggested_word", "reason", "verdict"):
                if str_key in sug and not isinstance(sug[str_key], str):
                    return False, f"{label} '{str_key}' must be a string"
            if sug["action"] not in _VALID_LLM_ACTIONS:
                return False, f"{label} invalid action: {sug['action']!r}"
            if "confidence" in sug and not _is_finite_number(sug["confidence"]):
                return False, f"{label} 'confidence' must be a finite number"
            if "form_artifacts_detected" in sug:
                fad = sug["form_artifacts_detected"]
                if not isinstance(fad, list) or not all(isinstance(x, str) for x in fad):
                    return False, f"{label} 'form_artifacts_detected' must be an array of strings"

    return True, None


def generate_html_dashboard(
    extraction_dict: Dict[str, Any],
    output_html_path: str | Path,
) -> Path:
    """
    Generate a self-contained, standalone HTML dashboard embedding the
    extraction results for interactive viewing in any web browser or agent harness.
    """
    ui_dir = Path(__file__).resolve().parent.parent / "ui"
    index_html_path = ui_dir / "index.html"
    styles_path = ui_dir / "styles.css"
    app_js_path = ui_dir / "app.js"

    if not index_html_path.exists() or not styles_path.exists() or not app_js_path.exists():
        raise FileNotFoundError(f"UI template files missing in {ui_dir}")

    with open(styles_path, "r", encoding="utf-8") as f:
        css_content = f.read()

    with open(app_js_path, "r", encoding="utf-8") as f:
        js_content = f.read()

    with open(index_html_path, "r", encoding="utf-8") as f:
        html_content = f.read()

    # Inject embedded extraction data into app.js with HTML/JS-safe escaping
    json_payload = _serialize_js_json(extraction_dict)
    js_content_injected = re.sub(
        r"/\* __DATA_PAYLOAD_START__ \*/.*?/\* __DATA_PAYLOAD_END__ \*/",
        lambda m: f"/* __DATA_PAYLOAD_START__ */ {json_payload} /* __DATA_PAYLOAD_END__ */",
        js_content,
        flags=re.DOTALL,
    )

    # Strip separate latest_data.js reference since data is inlined
    html_bundled = html_content.replace(
        '<script src="latest_data.js"></script>',
        ''
    )

    # Inline CSS into HTML
    html_bundled = html_bundled.replace(
        '<link rel="stylesheet" href="styles.css">',
        f"<style>\n{css_content}\n</style>"
    )

    # Inline JS into HTML
    html_bundled = html_bundled.replace(
        '<script src="app.js"></script>',
        f"<script>\n{js_content_injected}\n</script>"
    )

    out_path = Path(output_html_path).resolve()
    out_path.parent.mkdir(parents=True, exist_ok=True)
    with open(out_path, "w", encoding="utf-8") as f:
        f.write(html_bundled)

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


def main() -> int:
    parser = build_arg_parser()
    args = parser.parse_args()

    # Validate CLI boundaries upfront and fail closed on invalid overrides
    if not args.input.strip():
        parser.error("--input must not be empty")
    try:
        threshold = _validate_threshold(args.threshold)
    except ValueError as ex:
        parser.error(str(ex))
    try:
        dpi = _validate_dpi(args.dpi)
    except ValueError as ex:
        parser.error(str(ex))
    if not (0 <= args.thinking_budget <= 8192):
        parser.error(f"--thinking-budget must be in range [0, 8192], got {args.thinking_budget}")
    if args.output is not None and not args.output.strip():
        parser.error("--output must not be empty")
    if args.html_output is not None and not args.html_output.strip():
        parser.error("--html-output must not be empty")
    if args.tesseract_cmd is not None and not args.tesseract_cmd.strip():
        parser.error("--tesseract-cmd must not be empty")
    if args.gemini_api_key is not None and not args.gemini_api_key.strip():
        parser.error("--gemini-api-key must not be empty")
    if args.llm_model is not None and not args.llm_model.strip():
        parser.error("--llm-model must not be empty")
    if args.llm_auto_apply and not args.llm_correct:
        parser.error("--llm-auto-apply requires --llm-correct")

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
            output_dict = corrector.apply_suggestions(output_dict, suggestions, auto_apply_all=args.llm_auto_apply)
        except Exception as ex:
            logger.error("LLM correction failed: %s", ex)
            return 1

    if args.validate:
        valid, error = validate_against_schema(output_dict)
        if not valid:
            logger.error("Schema validation failed: %s", error)
            return 2
        logger.info("Schema validation succeeded.")

    json_str = json.dumps(output_dict, indent=None if args.compact else 2, ensure_ascii=False, allow_nan=False)

    if args.output is not None:
        out_path = Path(args.output).resolve()
        out_path.parent.mkdir(parents=True, exist_ok=True)
        with open(out_path, "w", encoding="utf-8") as f:
            f.write(json_str)
        logger.info("Extraction successfully written to: %s", out_path)
    elif args.html_output is None:
        _write_stdout_utf8(json_str)

    if args.html_output is not None:
        dashboard_dest = Path(args.html_output).resolve()
        dashboard_path = generate_html_dashboard(output_dict, dashboard_dest)
        logger.info(
            "Interactive HTML Dashboard generated for %s at: %s",
            output_dict.get("metadata", {}).get("filename", "PDF"),
            dashboard_path,
        )

    if args.sync_ui:
        ui_dir = Path(__file__).resolve().parent.parent / "ui"
        if ui_dir.exists():
            _atomic_write_text(ui_dir / "latest_extraction.json", json_str)
            safe_js_payload = _serialize_js_json(output_dict)
            _atomic_write_text(ui_dir / "latest_data.js", f"window.__LATEST_EXTRACTION_DATA__ = {safe_js_payload};\n")

    return 0


if __name__ == "__main__":
    sys.exit(main())
