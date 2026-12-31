"""Utilities for deterministic code generation and file output."""

import contextlib
import hashlib
import os
import tempfile
from collections.abc import Callable
from pathlib import Path
from typing import Any, cast

import msgspec
from litestar.exceptions import SerializationException
from litestar.serialization import decode_json, encode_json


def deep_sort_dict(obj: Any) -> Any:
    """Recursively sort all dictionary keys for deterministic JSON output.

    Intentionally operates on arbitrary Any types for generic dict sorting.

    Args:
        obj: Any Python object (dict, list, or primitive).

    Returns:
        The object with all nested dict keys sorted.
    """
    if isinstance(obj, dict):
        return {k: deep_sort_dict(v) for k, v in sorted(obj.items())}  # pyright: ignore[reportUnknownVariableType,reportUnknownArgumentType]
    if isinstance(obj, list):
        return [deep_sort_dict(item) for item in obj]  # pyright: ignore[reportUnknownVariableType]
    return obj


def strip_timestamp_for_comparison(content: bytes) -> bytes:
    """Remove generatedAt and other timestamp fields for content comparison.

    This allows comparing file content while ignoring fields that change
    on every generation (like timestamps).

    Args:
        content: JSON content as bytes.

    Returns:
        JSON content with timestamp fields removed, sorted keys.
    """
    try:
        data = decode_json(content)
        if not isinstance(data, dict):
            return content
        data_dict = cast("dict[str, Any]", data)
        data_dict.pop("generatedAt", None)
        return encode_json(deep_sort_dict(data_dict))
    except (SerializationException, TypeError, ValueError, AttributeError):
        return content


def write_if_changed(
    path: Path,
    content: bytes | str,
    *,
    normalize_for_comparison: Callable[[bytes], bytes] | None = None,
    encoding: str = "utf-8",
) -> bool:
    """Write content to file only if it differs from the existing content.

    Uses hash comparison to avoid unnecessary writes that would trigger
    file watchers and unnecessary rebuilds. Optionally normalizes content
    before comparison (e.g., to strip timestamps).

    Args:
        path: The file path to write to.
        content: The content to write (bytes or str).
        normalize_for_comparison: Optional callback to normalize content before
            comparison (e.g., strip timestamps). The file is written with the
            original content, not the normalized version.
        encoding: Encoding for string content.

    Returns:
        True if file was written (content changed), False if skipped (unchanged).
    """
    if isinstance(content, str):
        if not content.endswith("\n"):
            content += "\n"
        content_bytes = content.encode(encoding)
    else:
        if not content.endswith(b"\n"):
            content += b"\n"
        content_bytes = content

    if path.exists():
        try:
            existing = path.read_bytes()

            if normalize_for_comparison:
                existing_normalized = normalize_for_comparison(existing)
                new_normalized = normalize_for_comparison(content_bytes)
            else:
                existing_normalized = existing
                new_normalized = content_bytes

            existing_hash = hashlib.md5(existing_normalized).hexdigest()  # noqa: S324
            new_hash = hashlib.md5(new_normalized).hexdigest()  # noqa: S324
            if existing_hash == new_hash:
                return False
        except OSError:
            pass

    path.parent.mkdir(parents=True, exist_ok=True)
    fd, tmp_path = tempfile.mkstemp(dir=path.parent, suffix=".tmp")
    closed = False
    try:
        if isinstance(content, str):
            os.write(fd, content.encode(encoding))
        else:
            os.write(fd, content)
        os.close(fd)
        closed = True
        Path(tmp_path).replace(path)
    except BaseException:
        if not closed:
            with contextlib.suppress(OSError):
                os.close(fd)
        Path(tmp_path).unlink(missing_ok=True)
        raise
    return True


def encode_deterministic_json(
    data: dict[str, Any], *, indent: int = 2, serializer: Callable[[Any], bytes] | None = None
) -> bytes:
    """Encode JSON with sorted keys for deterministic output.

    This is a wrapper that ensures all nested dict keys are sorted
    before serialization, producing byte-identical output for the
    same input data regardless of insertion order.

    Args:
        data: Dictionary to encode.
        indent: Indentation level for formatting.
        serializer: Optional custom serializer function. If not provided,
            uses litestar's default encode_json.

    Returns:
        Formatted JSON bytes with sorted keys.
    """
    sorted_data = deep_sort_dict(data)
    if serializer is not None:
        content = msgspec.json.format(serializer(sorted_data), indent=indent)
    else:
        content = msgspec.json.format(encode_json(sorted_data), indent=indent)
    if not content.endswith(b"\n"):
        content += b"\n"
    return content
