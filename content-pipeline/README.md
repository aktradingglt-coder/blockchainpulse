# Content pipeline: saved posts to cited drafts

Turns notes extracted from saved X (and other social) posts into drafts for
other channels:

| Channel | Output | Notes |
| --- | --- | --- |
| X / Threads | `thread.md` | numbered posts, each at most 280 characters |
| Reels / TikTok / Shorts | `script.md` | hook, beats, payoff, call to action, with spoken word count |
| Newsletter | `newsletter.md` | headline, lede, key takeaways, one worked example, caveat |

Every draft ends with the original author's handle and title, and carries a
hidden provenance block listing which claim came from which screenshot.

## The rules it enforces

* **No invented numbers.** A draft may only contain numbers that appear in the
  note's own claims (or its title, date or disclaimer). The editor-written
  `angle` and each claim's `short` version are checked too; a `short` may only
  use numbers from its own claim. Anything else fails the build.
* **Illustrative stays illustrative.** Claims marked `illustrative` are tagged
  "(illustrative example from the source)" in every post and newsletter line
  they appear in, and get an on-screen tag in the video script.
* **Always cite.** Notes without an author handle, title or platform are
  rejected, and every claim must point at a screenshot listed in the note.

The pipeline is template based and deterministic. It does not call a language
model and does not fetch anything.

## Usage

Python 3.10+, standard library only (pytest for the tests).

```sh
cd content-pipeline
python -m repurpose check notes/*.json             # validate notes
python -m repurpose build notes/*.json --out samples
python -m repurpose scaffold "/path/to/The Prediction Markets" --id my-note > notes/my-note.json
python -m pytest -q
```

## Note format

One JSON file per saved source in `notes/`:

```jsonc
{
  "id": "prediction-markets-statistics",
  "topic": "prediction markets",
  "angle": "Editor's hook. No numbers unless a claim has them.",
  "source": {
    "author_handle": "@jasperbellx",
    "title": "How to Use Statistics to Win on Prediction Markets",
    "platform": "X",
    "folder": "The Prediction Markets",        // project folder the screenshots came from
    "files": ["HZgEtaRWcAA_AwA.jpeg", "..."],  // the screenshots, in page order
    "url": null,                               // add the post link when known
    "disclaimer": "The author's own caveat, verbatim"
  },
  "claims": [
    {
      "id": "pm-rule-win-rate",
      "section": "14 Worked case: the 95 cent trader",
      "kind": "rule",              // rule | concept | example | computed | anecdote | research
      "file": "HZgEtaXWAAEdyAv.jpeg",
      "text": "Close to verbatim from the source.",
      "short": "Optional tighter version for scripts and newsletters.",
      "illustrative": false,       // true when the source says the numbers are made up
      "featured": true             // featured claims drive the drafts
    }
  ]
}
```

## Included notes and samples

The three notes in `notes/` were extracted from the screenshots in the
project folders. The generated drafts are in `samples/`.

| Note | Source | Screenshots |
| --- | --- | --- |
| `prediction-markets-statistics` | @jasperbellx, "How to Use Statistics to Win on Prediction Markets" | The Prediction Markets (8) |
| `first-principles-thinking` | @theprasad_ (Memoirs Lab), "How to Use First Principles Thinking to Solve Any Problem" | First Principle Thinking (6) |
| `game-theory-field-guide` | @MentalityOfMenX, "How to Use Game Theory to Win at Life" | The Game Theory (11) |

The source post links were not in the screenshots, so `url` is empty. Add them
before publishing so the credit line links back. A test fails if `samples/`
is out of date with the notes, so rebuild after editing a note.

Before posting anything, a person should still read each draft against the
original pages: the claims were extracted by hand and the guard checks numbers,
not meaning.
