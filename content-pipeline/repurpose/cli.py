"""Command line entry point.

    python -m repurpose build notes/*.json --out samples
    python -m repurpose check notes/*.json
    python -m repurpose scaffold "/path/to/folder of screenshots" --id my-note
"""

from __future__ import annotations

import argparse
import json
import sys
from pathlib import Path

from .guard import GuardError, validate_note
from .model import NoteError, load_note
from .render import build_all

IMAGE_SUFFIXES = {".jpg", ".jpeg", ".png", ".webp"}


def cmd_build(args) -> int:
    for path in args.notes:
        note = load_note(path)
        target = Path(args.out) / note.id
        target.mkdir(parents=True, exist_ok=True)
        for channel, text in build_all(note).items():
            (target / f"{channel}.md").write_text(text, encoding="utf-8")
        print(f"{note.id}: wrote {target}")
    return 0


def cmd_check(args) -> int:
    for path in args.notes:
        note = load_note(path)
        validate_note(note)
        build_all(note)
        print(f"{note.id}: ok ({len(note.claims)} claims)")
    return 0


def cmd_scaffold(args) -> int:
    folder = Path(args.folder)
    files = sorted(p.name for p in folder.iterdir() if p.suffix.lower() in IMAGE_SUFFIXES)
    skeleton = {
        "id": args.id,
        "topic": "",
        "angle": "",
        "source": {
            "author_handle": "",
            "title": "",
            "platform": "X",
            "folder": folder.name,
            "files": files,
            "url": None,
            "disclaimer": None,
        },
        "claims": [],
    }
    json.dump(skeleton, sys.stdout, indent=2)
    print()
    return 0


def main(argv=None) -> int:
    parser = argparse.ArgumentParser(prog="repurpose", description=__doc__.splitlines()[0])
    sub = parser.add_subparsers(dest="command", required=True)
    b = sub.add_parser("build", help="write thread, script and newsletter drafts")
    b.add_argument("notes", nargs="+")
    b.add_argument("--out", default="samples")
    b.set_defaults(func=cmd_build)
    c = sub.add_parser("check", help="validate notes without writing anything")
    c.add_argument("notes", nargs="+")
    c.set_defaults(func=cmd_check)
    s = sub.add_parser("scaffold", help="print an empty note for a folder of screenshots")
    s.add_argument("folder")
    s.add_argument("--id", required=True)
    s.set_defaults(func=cmd_scaffold)
    args = parser.parse_args(argv)
    try:
        return args.func(args)
    except (NoteError, GuardError) as exc:
        print(f"error: {exc}", file=sys.stderr)
        return 1


if __name__ == "__main__":
    sys.exit(main())
