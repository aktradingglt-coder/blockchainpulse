import json

from repurpose.cli import main

from .helpers import NOTE_PATHS, minimal_note


def test_build_writes_three_channels(tmp_path):
    assert main(["build", str(NOTE_PATHS[0]), "--out", str(tmp_path)]) == 0
    written = sorted(p.name for p in next(tmp_path.iterdir()).iterdir())
    assert written == ["newsletter.md", "script.md", "thread.md"]


def test_check_fails_on_invented_number(tmp_path, capsys):
    data = minimal_note()
    data["angle"] = "Turn $100 into $5,000 with this."
    bad = tmp_path / "bad.json"
    bad.write_text(json.dumps(data))
    assert main(["check", str(bad)]) == 1
    assert "numbers not found in the source" in capsys.readouterr().err


def test_scaffold_lists_images(tmp_path, capsys):
    (tmp_path / "b.jpeg").write_bytes(b"")
    (tmp_path / "a.png").write_bytes(b"")
    (tmp_path / "notes.txt").write_text("x")
    assert main(["scaffold", str(tmp_path), "--id", "new"]) == 0
    data = json.loads(capsys.readouterr().out)
    assert data["source"]["files"] == ["a.png", "b.jpeg"]
    assert data["claims"] == []
