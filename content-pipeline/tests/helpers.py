from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
NOTE_PATHS = sorted((ROOT / "notes").glob("*.json"))
SAMPLES = ROOT / "samples"


def minimal_note():
    return {
        "id": "demo",
        "topic": "demo",
        "angle": "A short angle with no numbers. It sets up the thread.",
        "source": {
            "author_handle": "@someone",
            "title": "A Guide",
            "platform": "X",
            "folder": "Demo",
            "files": ["a.jpeg", "b.jpeg"],
            "disclaimer": "Illustrative only.",
        },
        "claims": [
            {
                "id": "c1",
                "section": "S",
                "kind": "example",
                "file": "a.jpeg",
                "illustrative": True,
                "featured": True,
                "text": "If it costs 40 cents, the market gives it about a 40% chance.",
            },
            {
                "id": "r1",
                "section": "S",
                "kind": "rule",
                "file": "b.jpeg",
                "featured": True,
                "text": "Never judge a trader by win rate alone.",
            },
        ],
    }
