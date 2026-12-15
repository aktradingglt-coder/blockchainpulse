import pytest

from repurpose.model import NoteError, note_from_dict

from .helpers import minimal_note


def test_loads_minimal_note():
    note = note_from_dict(minimal_note())
    assert note.id == "demo"
    assert [c.id for c in note.featured] == ["c1", "r1"]
    assert note.source.credit() == 'Source: "A Guide" by @someone on X.'


def test_claim_file_must_be_listed_in_source():
    data = minimal_note()
    data["claims"][0]["file"] = "missing.jpeg"
    with pytest.raises(NoteError, match="not listed"):
        note_from_dict(data)


def test_duplicate_claim_ids_rejected():
    data = minimal_note()
    data["claims"][1]["id"] = "c1"
    with pytest.raises(NoteError, match="duplicate"):
        note_from_dict(data)


def test_unknown_kind_rejected():
    data = minimal_note()
    data["claims"][0]["kind"] = "opinion"
    with pytest.raises(NoteError, match="unknown kind"):
        note_from_dict(data)


@pytest.mark.parametrize("field", ["author_handle", "title", "platform"])
def test_source_attribution_is_required(field):
    data = minimal_note()
    data["source"][field] = ""
    with pytest.raises(NoteError, match=field):
        note_from_dict(data)


def test_featured_falls_back_to_all_claims():
    data = minimal_note()
    for c in data["claims"]:
        c["featured"] = False
    assert len(note_from_dict(data).featured) == 2
