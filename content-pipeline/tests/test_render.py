import json

import pytest

from repurpose.guard import GuardError, allowed_numbers, numbers_in
from repurpose.model import note_from_dict
from repurpose.render import (
    ILLUSTRATIVE_TAG,
    TWEET_LIMIT,
    build_all,
    build_newsletter,
    build_script,
    build_thread,
    format_thread,
    split_for_limit,
)

from .helpers import NOTE_PATHS, SAMPLES, minimal_note

NOTES = [note_from_dict(json.loads(p.read_text())) for p in NOTE_PATHS]
BUILDERS = [build_thread, build_script, build_newsletter]


def strip_provenance(text):
    return text.split("<!-- provenance")[0]


@pytest.mark.parametrize("note", NOTES, ids=lambda n: n.id)
@pytest.mark.parametrize("builder", BUILDERS, ids=lambda b: b.__name__)
def test_drafts_only_use_source_numbers(note, builder):
    draft = builder(note)
    assert numbers_in(draft.content_text()) <= allowed_numbers(note)


@pytest.mark.parametrize("note", NOTES, ids=lambda n: n.id)
def test_every_channel_credits_the_source(note):
    for channel, text in build_all(note).items():
        body = strip_provenance(text)
        assert note.source.author_handle in body, channel
        assert note.source.title in body, channel


@pytest.mark.parametrize("note", NOTES, ids=lambda n: n.id)
def test_thread_posts_fit_the_limit(note):
    posts = format_thread(build_thread(note)).split("\n\n---\n\n")
    assert len(posts) >= 3
    for post in posts:
        assert len(post) <= TWEET_LIMIT, post


@pytest.mark.parametrize("note", NOTES, ids=lambda n: n.id)
def test_illustrative_claims_are_labelled_everywhere(note):
    for builder in (build_thread, build_newsletter):
        for seg in builder(note).segments:
            if seg.claim is not None and seg.claim.illustrative:
                assert seg.text.endswith(ILLUSTRATIVE_TAG), seg.text
    text = build_all(note)["script"]
    if any(s.claim and s.claim.illustrative for s in build_script(note).segments):
        assert "ILLUSTRATIVE EXAMPLE" in text


@pytest.mark.parametrize("note", NOTES, ids=lambda n: n.id)
def test_provenance_points_at_real_files(note):
    for text in build_all(note).values():
        prov = text.split("<!-- provenance")[1]
        for line in prov.splitlines():
            if line.startswith("- "):
                assert line.rsplit(" from ", 1)[1] in note.source.files


def test_invented_number_in_a_claim_short_is_blocked_at_render():
    data = minimal_note()
    data["claims"][1]["short"] = "Never judge a trader by win rate alone, even at 99% wins."
    with pytest.raises(GuardError):
        build_all(note_from_dict(data))


def test_split_for_limit_keeps_every_word_and_respects_limit():
    text = " ".join(["word"] * 200) + ". Another sentence here."
    chunks = split_for_limit(text, 100)
    assert all(len(c) <= 100 for c in chunks)
    assert " ".join(chunks).split() == text.split()


def test_short_text_is_not_split():
    assert split_for_limit("Hello there.", 50) == ["Hello there."]


@pytest.mark.parametrize("note", NOTES, ids=lambda n: n.id)
def test_committed_samples_are_up_to_date(note):
    for channel, text in build_all(note).items():
        sample = SAMPLES / note.id / f"{channel}.md"
        assert sample.read_text(encoding="utf-8") == text, (
            f"{sample} is stale; run: python -m repurpose build notes/*.json --out samples"
        )
