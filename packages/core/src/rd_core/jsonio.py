"""JSON encoding and decoding for every service, on the standard library (D-037).

orjson 3.13.0, the newest release, has unfixed memory-safety advisories in both its decoder and its compact encoder
(PYSEC-2026-4403 to 4406), and this code decodes untrusted provider payloads. These helpers keep the behaviour the
code relied on from orjson:

* ``loads`` takes bytes or text, decodes bytes as strict UTF-8, and refuses the non-standard constants ``NaN``,
  ``Infinity`` and ``-Infinity``, escapes for a lone UTF-16 surrogate and nesting too deep for the interpreter,
  raising :data:`JSONDecodeError` (a ``ValueError``) for every malformed input;
* ``dumps`` returns compact UTF-8 bytes, writes datetimes, dates and times in ISO 8601, UUIDs as strings and
  dataclasses as objects, and writes non-finite floats as ``null`` (never invalid JSON).
"""

from __future__ import annotations

import dataclasses
import json
import math
import re
from collections.abc import Callable
from datetime import date, datetime, time
from typing import Any
from uuid import UUID

JSONDecodeError = json.JSONDecodeError
#: A \uD800-\uDBFF escape not followed by a \uDC00-\uDFFF one, or a low half not preceded by a high one.
_LONE_SURROGATE = re.compile(
    r"\\u[dD][89abAB][0-9a-fA-F]{2}(?!\\u[dD][c-fC-F][0-9a-fA-F]{2})"
    r"|(?<!\\u[dD][89abAB][0-9a-fA-F]{2})\\u[dD][c-fC-F][0-9a-fA-F]{2}"
)


def _refuse_constant(name: str) -> Any:  # noqa: ANN401 - json's parse_constant contract
    raise JSONDecodeError(f"non-standard JSON constant {name}", name, 0)


def loads(data: bytes | bytearray | memoryview | str) -> Any:  # noqa: ANN401 - JSON is untyped until validated
    """Parse one JSON document. Malformed JSON, invalid UTF-8 and NaN or Infinity all raise JSONDecodeError."""
    if isinstance(data, (bytes, bytearray, memoryview)):
        try:
            text = bytes(data).decode("utf-8")
        except UnicodeDecodeError as exc:
            raise JSONDecodeError(f"invalid UTF-8: {exc.reason}", "", exc.start) from exc
    else:
        text = data
    lone = _LONE_SURROGATE.search(text) if "\\u" in text else None
    if lone is not None:  # an escape for half a UTF-16 pair decodes to no character; orjson refused it too
        raise JSONDecodeError("lone surrogate escape", text, lone.start())
    try:
        return json.loads(text, parse_constant=_refuse_constant)
    except RecursionError as exc:  # nesting deeper than the interpreter's stack: malformed for our purposes
        raise JSONDecodeError("JSON nested too deeply", "", 0) from exc


def _native(obj: Any) -> Any:  # noqa: ANN401 - any value json cannot write itself
    if isinstance(obj, (datetime, date, time)):
        return obj.isoformat()
    if isinstance(obj, UUID):
        return str(obj)
    if dataclasses.is_dataclass(obj) and not isinstance(obj, type):
        return dataclasses.asdict(obj)
    raise TypeError(f"{type(obj).__name__} is not JSON serializable")


def _finite(obj: Any) -> Any:  # noqa: ANN401 - walks any JSON-like value
    if isinstance(obj, float) and not math.isfinite(obj):
        return None
    if isinstance(obj, dict):
        return {k: _finite(v) for k, v in obj.items()}
    if isinstance(obj, (list, tuple)):
        return [_finite(v) for v in obj]
    return obj


def dumps(obj: Any, *, default: Callable[[Any], Any] | None = None) -> bytes:  # noqa: ANN401 - any JSON-like value
    """Compact UTF-8 JSON. ``default`` handles what neither json nor the types above can write."""

    def fallback(value: Any) -> Any:  # noqa: ANN401
        try:
            return _native(value)
        except TypeError:
            if default is None:
                raise
            return default(value)

    def encode(value: Any) -> str:  # noqa: ANN401
        return json.dumps(value, default=fallback, ensure_ascii=False, separators=(",", ":"), allow_nan=False)

    try:
        text = encode(obj)
    except ValueError:  # a NaN or infinity somewhere: written as null, as JSON has no such number
        text = encode(_finite(obj))
    return text.encode()
