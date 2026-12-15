"""Guards that keep drafts honest.

The main rule: a draft may only contain numbers that appear in the note it
was built from. Numbers are compared after normalising thousands separators
and trailing zeros, so "11,000" matches "11000" and "0.10" matches "0.1".
Signs are ignored ("-30" and "30" are the same number for this check).
"""

from __future__ import annotations

import re
from decimal import Decimal, InvalidOperation

from .model import Note

_NUMBER = re.compile(r"\d[\d,]*(?:\.\d+)?|\.\d+")


class GuardError(ValueError):
    """Raised when a draft breaks a provenance rule."""


def _normalise(token: str) -> str:
    token = token.replace(",", "")
    try:
        value = Decimal(token)
    except InvalidOperation:  # pragma: no cover - regex only yields digits
        return token
    if value == value.to_integral_value():
        return str(value.quantize(Decimal(1)))
    return format(value.normalize(), "f")


def numbers_in(text: str) -> set[str]:
    """Return the set of normalised numbers found in ``text``."""
    found = set()
    for match in _NUMBER.finditer(text):
        token = match.group(0).rstrip(",")
        # "1,2" style citations: split when commas are not thousands groups
        if "," in token and not re.fullmatch(r"\d{1,3}(?:,\d{3})+(?:\.\d+)?", token):
            for part in token.split(","):
                if part:
                    found.add(_normalise(part))
            continue
        found.add(_normalise(token))
    return found


def allowed_numbers(note: Note) -> set[str]:
    """Numbers a draft built from ``note`` is allowed to mention."""
    allowed: set[str] = set()
    for claim in note.claims:
        allowed |= numbers_in(claim.text)
    for meta in (note.source.title, note.source.date or "", note.source.disclaimer or ""):
        allowed |= numbers_in(meta)
    return allowed


def check_text(text: str, allowed: set[str], where: str) -> None:
    extra = numbers_in(text) - allowed
    if extra:
        raise GuardError(f"{where}: numbers not found in the source: {sorted(extra)}")


def validate_note(note: Note) -> None:
    """Check the editor-written parts of a note against its claims.

    * the angle may not introduce numbers that no claim contains;
    * a claim's ``short`` version may only use numbers from that same claim.
    """
    allowed = allowed_numbers(note)
    check_text(note.angle, allowed, f"{note.id}.angle")
    for claim in note.claims:
        if claim.short:
            check_text(claim.short, numbers_in(claim.text), f"{note.id}.{claim.id}.short")
