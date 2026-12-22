"""Shared boundary validation, I/O, and image-encoding helpers for PDF extraction scripts."""

from __future__ import annotations

import argparse
import base64
import io
import math
import os
from pathlib import Path
import sys
import tempfile
from typing import Any, Optional, Sequence, Tuple

VALID_LLM_ACTIONS = frozenset({"correct", "approve", "uncertain"})
MAX_THINKING_BUDGET = 8192


def is_int(value: Any) -> bool:
    return isinstance(value, int) and not isinstance(value, bool)


def is_finite_number(value: Any) -> bool:
    if isinstance(value, bool) or not isinstance(value, (int, float)):
        return False
    try:
        return math.isfinite(value)
    except OverflowError:
        return False


def is_unit_float(value: Any) -> bool:
    return is_finite_number(value) and 0.0 <= float(value) <= 1.0


def validate_threshold(value: Any) -> float:
    """Validate that a confidence threshold is a finite number in [0.0, 1.0]."""
    if not is_unit_float(value):
        raise ValueError(f"threshold must be a finite number in [0.0, 1.0], got {value!r}")
    return round(float(value), 4)


def validate_thinking_budget(value: Any) -> int:
    """Validate that a Gemini thinking budget is an integer in [0, 8192]."""
    if not is_int(value) or not (0 <= value <= MAX_THINKING_BUDGET):
        raise ValueError(f"thinking_budget must be an integer in [0, {MAX_THINKING_BUDGET}], got {value!r}")
    return value


def validate_cli_non_empty_flags(
    parser: argparse.ArgumentParser,
    flag_values: Sequence[Tuple[str, Optional[str]]],
) -> None:
    """Reject explicitly supplied empty/whitespace CLI string flag values."""
    for flag, val in flag_values:
        if val is not None and not val.strip():
            parser.error(f"{flag} must not be empty")


def resolve_optional_str(
    value: Optional[str],
    name: str,
    env_vars: Tuple[str, ...],
    default: Optional[str] = None,
) -> Optional[str]:
    """Resolve an explicit string argument or env var override, failing closed on empty values."""
    if value is not None:
        if not isinstance(value, str) or not value.strip():
            raise ValueError(f"{name} must not be empty")
        return value.strip()
    for env_var in env_vars:
        if env_var in os.environ:
            env_val = os.environ[env_var].strip()
            if not env_val:
                raise ValueError(f"{env_var} environment variable is set but empty")
            return env_val
    return default


def pil_to_jpeg_b64(
    pil_img: Any,
    quality: int = 80,
    allowed_modes: Tuple[str, ...] = ("RGB", "L"),
) -> str:
    """Encode a PIL image to base64 JPEG, converting unsupported modes cleanly."""
    needs_convert = getattr(pil_img, "mode", "RGB") not in allowed_modes
    target = pil_img.convert("RGB") if needs_convert else pil_img
    try:
        buf = io.BytesIO()
        target.save(buf, format="JPEG", quality=quality)
        return base64.b64encode(buf.getbuffer()).decode("ascii")
    finally:
        if needs_convert and hasattr(target, "close"):
            target.close()


def write_stdout_utf8(text: str) -> None:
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


def normalize_output_path(path: str | os.PathLike[str]) -> Path:
    """Normalize an output destination path without dereferencing symlinks."""
    return Path(os.path.abspath(os.path.expanduser(path)))


def atomic_write_text(dest: Path, content: str) -> None:
    """Atomically write UTF-8 text to dest via a same-directory temp file and os.replace."""
    if dest.is_symlink():
        raise OSError(f"Refusing to write to symlink destination: {dest}")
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
