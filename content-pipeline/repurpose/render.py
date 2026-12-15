"""Render a note into channel drafts: X/Threads thread, short-form video
script and newsletter blurb.

Each draft is built as a list of segments. Every segment's text is checked by
the number guard before the draft is returned, and every draft ends with the
source credit. Structural labels (tweet counters, beat names) are added only
when formatting, so they never count as claims.
"""

from __future__ import annotations

import re
import textwrap
from dataclasses import dataclass, field

from .guard import allowed_numbers, check_text, validate_note
from .model import Claim, Note

TWEET_LIMIT = 280
_COUNTER_ROOM = 8  # room for an "12/12 " prefix
WORDS_PER_SECOND = 2.5
ILLUSTRATIVE_TAG = "(illustrative example from the source)"
EXAMPLE_KINDS = {"example", "computed"}

_SENTENCE_END = re.compile(r"(?<=[.!?])\s+(?=[A-Z\"“'(])")


@dataclass
class Segment:
    role: str
    text: str
    claim: Claim | None = None


@dataclass
class Draft:
    channel: str
    note_id: str
    segments: list[Segment] = field(default_factory=list)
    credit: str = ""

    @property
    def claims_used(self) -> list[Claim]:
        seen, out = set(), []
        for seg in self.segments:
            if seg.claim and seg.claim.id not in seen:
                seen.add(seg.claim.id)
                out.append(seg.claim)
        return out

    def content_text(self) -> str:
        return "\n".join(s.text for s in self.segments)


def split_for_limit(text: str, limit: int) -> list[str]:
    """Split ``text`` into chunks of at most ``limit`` chars, preferring
    sentence boundaries and falling back to word boundaries."""
    if len(text) <= limit:
        return [text]
    chunks: list[str] = []
    current = ""
    for sentence in _SENTENCE_END.split(text):
        pieces = [sentence] if len(sentence) <= limit else textwrap.wrap(sentence, limit)
        for piece in pieces:
            candidate = f"{current} {piece}".strip()
            if len(candidate) <= limit:
                current = candidate
            else:
                if current:
                    chunks.append(current)
                current = piece
    if current:
        chunks.append(current)
    return chunks


def _tagged(claim: Claim, text: str) -> str:
    return f"{text} {ILLUSTRATIVE_TAG}" if claim.illustrative else text


def _finish(draft: Draft, note: Note) -> Draft:
    allowed = allowed_numbers(note)
    for i, seg in enumerate(draft.segments):
        check_text(seg.text, allowed, f"{note.id}/{draft.channel}/segment {i} ({seg.role})")
    draft.credit = note.source.credit()
    return draft


# --- thread -----------------------------------------------------------------

def build_thread(note: Note, max_claims: int = 8) -> Draft:
    draft = Draft("thread", note.id)
    draft.segments.append(Segment("hook", note.angle))
    for claim in note.featured[:max_claims]:
        room = TWEET_LIMIT - _COUNTER_ROOM
        if claim.illustrative:
            room -= len(ILLUSTRATIVE_TAG) + 1
        # every post of an illustrative claim carries the tag, not just the last
        for part in split_for_limit(claim.text, room):
            draft.segments.append(Segment("claim", _tagged(claim, part), claim))
    closing = f'All of this comes from "{note.source.title}" by {note.source.author_handle}. Go read the original and follow them.'
    draft.segments.append(Segment("credit", closing))
    if note.source.disclaimer:
        for part in split_for_limit(f"Their caveat: {note.source.disclaimer}", TWEET_LIMIT - _COUNTER_ROOM):
            draft.segments.append(Segment("disclaimer", part))
    return _finish(draft, note)


def format_thread(draft: Draft) -> str:
    parts = [seg.text for seg in draft.segments]
    total = len(parts)
    posts = [f"{i}/{total} {text}" for i, text in enumerate(parts, 1)]
    for post in posts:
        if len(post) > TWEET_LIMIT:
            raise ValueError(f"post over {TWEET_LIMIT} chars: {post[:60]}...")
    return "\n\n---\n\n".join(posts)


# --- short-form script ---------------------------------------------------------

def build_script(note: Note, beats: int = 4) -> Draft:
    draft = Draft("script", note.id)
    draft.segments.append(Segment("hook", note.angle))
    featured = list(note.featured)
    rules = [c for c in featured if c.kind == "rule"]
    payoff = rules[0] if rules else featured[-1]
    for claim in [c for c in featured if c is not payoff][:beats]:
        draft.segments.append(Segment("beat", claim.brief, claim))
    draft.segments.append(Segment("payoff", payoff.brief, payoff))
    draft.segments.append(
        Segment("cta", f"This comes from {note.source.author_handle}. The full breakdown is linked below. Follow for more like this.")
    )
    return _finish(draft, note)


def format_script(draft: Draft) -> str:
    words = sum(len(s.text.split()) for s in draft.segments)
    seconds = round(words / WORDS_PER_SECOND)
    lines = [f"Format: vertical short (Reels / TikTok / Shorts). Spoken words: {words}, about {seconds}s at {WORDS_PER_SECOND} words/s.", ""]
    beat_no = 0
    for seg in draft.segments:
        if seg.role == "beat":
            beat_no += 1
            label = f"BEAT {beat_no}"
        else:
            label = seg.role.upper()
        lines.append(f"**{label}** - VO: {seg.text}")
        if seg.claim is not None and seg.claim.illustrative:
            lines.append("  On-screen tag: ILLUSTRATIVE EXAMPLE")
    lines.append("")
    lines.append(f"Caption credit: {draft.credit}")
    return "\n".join(lines)


# --- newsletter -----------------------------------------------------------------

def build_newsletter(note: Note, takeaways: int = 3) -> Draft:
    draft = Draft("newsletter", note.id)
    headline, _, lede = note.angle.partition(". ")
    draft.segments.append(Segment("headline", headline.rstrip(".")))
    if lede:
        draft.segments.append(Segment("lede", lede))
    src = note.source
    intro = f'This week\'s read is "{src.title}" by {src.author_handle}, shared on {src.platform}. Here is what is worth keeping.'
    draft.segments.append(Segment("intro", intro))
    featured = list(note.featured)
    rules = [c for c in featured if c.kind == "rule"]
    others = [c for c in featured if c.kind != "rule"]
    picks = (rules + others)[:takeaways]
    for claim in picks:
        draft.segments.append(Segment("takeaway", _tagged(claim, claim.brief), claim))
    example = next(
        (c for c in note.claims if c.kind in EXAMPLE_KINDS and c not in picks and c.featured),
        None,
    ) or next((c for c in note.claims if c.kind in EXAMPLE_KINDS and c not in picks), None)
    if example is not None:
        draft.segments.append(Segment("example", _tagged(example, example.text), example))
    if src.disclaimer:
        draft.segments.append(Segment("disclaimer", f"The author's own caveat: {src.disclaimer}"))
    return _finish(draft, note)


def format_newsletter(draft: Draft) -> str:
    lines = []
    for seg in draft.segments:
        if seg.role == "headline":
            lines += [f"## {seg.text}", ""]
        elif seg.role == "takeaway":
            lines.append(f"- {seg.text}")
        elif seg.role == "example":
            lines += ["", f"**Worked example from the source:** {seg.text}"]
        elif seg.role == "disclaimer":
            lines += ["", f"_{seg.text}_"]
        else:
            lines += [seg.text, ""]
    lines += ["", draft.credit]
    return "\n".join(lines)


# --- all channels -----------------------------------------------------------------

BUILDERS = {
    "thread": (build_thread, format_thread),
    "script": (build_script, format_script),
    "newsletter": (build_newsletter, format_newsletter),
}


def provenance(draft: Draft, note: Note) -> str:
    lines = ["", "<!-- provenance (not part of the post)"]
    lines.append(f"note: {note.id}; folder: {note.source.folder}")
    for claim in draft.claims_used:
        lines.append(f"- {claim.id} [{claim.section}] from {claim.file}")
    lines.append("-->")
    return "\n".join(lines)


def build_all(note: Note) -> dict[str, str]:
    """Return ``{channel: markdown}`` for every channel."""
    validate_note(note)
    out = {}
    for channel, (build, fmt) in BUILDERS.items():
        draft = build(note)
        out[channel] = fmt(draft) + "\n" + provenance(draft, note) + "\n"
    return out
