"""rd_core.jsonio keeps the JSON behaviour the code relied on from orjson (D-037)."""

from __future__ import annotations

import dataclasses
from datetime import UTC, date, datetime
from uuid import UUID

import pytest

from rd_core import jsonio


@pytest.mark.parametrize(
    "body",
    [b"NaN", b"[Infinity]", b'{"v": -Infinity}', b"\xff\xfe", b"{", b"", b'"\\ud800"', b'["x\\udc00"]', b"[" * 100_000],
)
def test_malformed_json_non_finite_constants_and_bad_utf8_are_refused(body: bytes) -> None:
    with pytest.raises(jsonio.JSONDecodeError):
        jsonio.loads(body)


def test_a_surrogate_pair_escape_decodes() -> None:
    assert jsonio.loads(b'"\\ud83d\\ude00"') == "\U0001f600"


def test_bytes_and_text_decode_alike() -> None:
    assert jsonio.loads(b'{"a": [1, 2.5, "\xc3\xa9"]}') == jsonio.loads('{"a": [1, 2.5, "é"]}') == {"a": [1, 2.5, "é"]}


@dataclasses.dataclass
class _Point:
    x: int


def test_dumps_is_compact_utf8_with_iso_dates_and_null_for_non_finite() -> None:
    out = jsonio.dumps(
        {
            "t": datetime(2026, 12, 29, 4, 46, tzinfo=UTC),
            "d": date(2026, 12, 29),
            "u": UUID(int=1),
            "p": _Point(3),
            "nan": float("nan"),
            "s": "é",
        }
    )
    assert (
        out
        == (
            '{"t":"2026-12-29T04:46:00+00:00","d":"2026-12-29","u":"00000000-0000-0000-0000-000000000001",'
            '"p":{"x":3},"nan":null,"s":"é"}'
        ).encode()
    )


def test_dumps_uses_the_callers_default_and_refuses_without_one() -> None:
    assert jsonio.dumps({"o": object}, default=lambda o: "obj") == b'{"o":"obj"}'
    with pytest.raises(TypeError):
        jsonio.dumps({"o": object})
