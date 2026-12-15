"""Data model for extracted notes.

A note is one saved source (for example an X post with image pages) plus the
claims an editor extracted from it. Notes live as JSON files; see
``notes/*.json`` and the README for the schema.
"""

from __future__ import annotations

import json
from dataclasses import dataclass, field
from pathlib import Path

CLAIM_KINDS = {"rule", "concept", "example", "computed", "anecdote", "research"}


class NoteError(ValueError):
    """Raised when a note file is malformed."""


@dataclass(frozen=True)
class Source:
    author_handle: str
    title: str
    platform: str
    folder: str
    files: tuple[str, ...]
    url: str | None = None
    publisher: str | None = None
    date: str | None = None
    disclaimer: str | None = None
    references: tuple[str, ...] = ()

    def credit(self) -> str:
        """One-line attribution used at the end of every draft."""
        who = self.author_handle
        if self.publisher:
            who = f"{who} ({self.publisher})"
        line = f'Source: "{self.title}" by {who} on {self.platform}'
        if self.url:
            line += f" - {self.url}"
        return line + "."


@dataclass(frozen=True)
class Claim:
    id: str
    section: str
    kind: str
    text: str
    file: str
    short: str | None = None
    illustrative: bool = False
    featured: bool = False

    @property
    def brief(self) -> str:
        return self.short or self.text


@dataclass(frozen=True)
class Note:
    id: str
    topic: str
    angle: str
    source: Source
    claims: tuple[Claim, ...] = field(default_factory=tuple)

    @property
    def featured(self) -> tuple[Claim, ...]:
        chosen = tuple(c for c in self.claims if c.featured)
        return chosen or self.claims

    def claim(self, claim_id: str) -> Claim:
        for c in self.claims:
            if c.id == claim_id:
                return c
        raise KeyError(claim_id)


def _require(obj: dict, key: str, where: str):
    if key not in obj or obj[key] in (None, ""):
        raise NoteError(f"{where}: missing required field '{key}'")
    return obj[key]


def note_from_dict(data: dict) -> Note:
    nid = _require(data, "id", "note")
    src = _require(data, "source", nid)
    files = tuple(_require(src, "files", f"{nid}.source"))
    source = Source(
        author_handle=_require(src, "author_handle", f"{nid}.source"),
        title=_require(src, "title", f"{nid}.source"),
        platform=_require(src, "platform", f"{nid}.source"),
        folder=_require(src, "folder", f"{nid}.source"),
        files=files,
        url=src.get("url"),
        publisher=src.get("publisher"),
        date=src.get("date"),
        disclaimer=src.get("disclaimer"),
        references=tuple(src.get("references", ())),
    )
    claims = []
    seen = set()
    for i, raw in enumerate(_require(data, "claims", nid)):
        where = f"{nid}.claims[{i}]"
        cid = _require(raw, "id", where)
        if cid in seen:
            raise NoteError(f"{where}: duplicate claim id '{cid}'")
        seen.add(cid)
        kind = _require(raw, "kind", where)
        if kind not in CLAIM_KINDS:
            raise NoteError(f"{where}: unknown kind '{kind}'")
        cfile = _require(raw, "file", where)
        if cfile not in files:
            raise NoteError(f"{where}: file '{cfile}' is not listed in source.files")
        claims.append(
            Claim(
                id=cid,
                section=_require(raw, "section", where),
                kind=kind,
                text=_require(raw, "text", where),
                file=cfile,
                short=raw.get("short"),
                illustrative=bool(raw.get("illustrative", False)),
                featured=bool(raw.get("featured", False)),
            )
        )
    return Note(
        id=nid,
        topic=_require(data, "topic", nid),
        angle=_require(data, "angle", nid),
        source=source,
        claims=tuple(claims),
    )


def load_note(path: str | Path) -> Note:
    with open(path, encoding="utf-8") as fh:
        return note_from_dict(json.load(fh))
