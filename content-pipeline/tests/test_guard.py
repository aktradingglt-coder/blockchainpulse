import copy
import json

import pytest

from repurpose.guard import GuardError, allowed_numbers, numbers_in, validate_note
from repurpose.model import note_from_dict

from .helpers import NOTE_PATHS, minimal_note


def test_numbers_are_normalised():
    assert numbers_in("about 11,000 trades") == {"11000"}
    assert numbers_in("BTC 0.10% above") == {"0.1"}
    assert numbers_in("costs $1,000/month and $30,000/month") == {"1000", "30000"}
    assert numbers_in("payoff (3,3) and [1,3]") == {"1", "3"}
    assert numbers_in("net value 100 - 130 = -30") == {"100", "130", "30"}
    assert numbers_in("no digits here") == set()


def test_angle_cannot_introduce_numbers():
    data = minimal_note()
    data["angle"] = "This trick made 10x returns."
    with pytest.raises(GuardError, match="angle"):
        validate_note(note_from_dict(data))


def test_short_may_only_use_numbers_from_its_own_claim():
    data = minimal_note()
    data["claims"].append(
        {
            "id": "c2",
            "section": "S",
            "kind": "rule",
            "file": "a.jpeg",
            "text": "A rule with no numbers.",
            # 40 exists in claim c1 but not in this claim, so it is rejected
            "short": "A rule worth 40 cents.",
        }
    )
    with pytest.raises(GuardError, match="c2.short"):
        validate_note(note_from_dict(data))


@pytest.mark.parametrize("path", NOTE_PATHS, ids=lambda p: p.stem)
def test_real_notes_pass_the_guard(path):
    validate_note(note_from_dict(json.loads(path.read_text())))


def test_allowed_numbers_include_source_metadata():
    data = copy.deepcopy(minimal_note())
    data["source"]["date"] = "December 2026"
    assert "2026" in allowed_numbers(note_from_dict(data))
