"""Turn extracted notes from saved social posts into cited drafts for other channels.

The pipeline is deterministic and template based. It never generates facts:
every sentence in a draft comes from a claim in a note, from the note's
editor-written angle, or from fixed template wording, and a guard rejects any
draft that contains a number not present in the note's own claims.
"""

__all__ = ["load_note", "build_all", "validate_note"]

from .model import load_note  # noqa: E402
from .render import build_all  # noqa: E402
from .guard import validate_note  # noqa: E402
