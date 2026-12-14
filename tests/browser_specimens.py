#!/usr/bin/env python3
"""Browser clip check for the specimen decks (examples/specimens/*/talk.md).

Builds every specimen deck in every theme, loads the present view in headless
Chromium at a few real window shapes, and fails on any slide whose text does
not fit:
  - data-fit="floor": the pager shrank the text to its floor and it still
    overflows (the slide is clipped), or
  - a line of screen text, or a list's bullet, outside the slide's safe area
    (1.5% in from each edge): text the fitter did not see, run into the frame.

One page load per deck, theme and size: the pager fits every slide at load,
hidden ones included, so a probe reads them all at once.

    python3 tests/browser_specimens.py            # all decks, both themes, all sizes
    python3 tests/browser_specimens.py -v         # list every slide checked
    python3 tests/browser_specimens.py DECK ...   # your own decks instead, in their own theme

Exit 0 clean, 1 on a clipped slide, 77 when no chromium is installed. Run it
after touching themes/ or the pager's fitting (render.py); a new feature gets a
screen in a specimen deck first (AGENTS.md), so this checks it too.
"""
from __future__ import annotations

import shutil
import subprocess
import sys
import tempfile
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT))
import fitcheck  # noqa: E402  the probe lives there; build.py runs it too

SPECIMENS = ROOT / "examples" / "specimens"
THEMES = ("lecture", "workshop")
SIZES = fitcheck.ALL_SIZES


def main() -> int:
    args = sys.argv[1:]
    verbose = "-v" in args
    given = [Path(a) for a in args if a != "-v"]
    chromium = fitcheck.chromium_path()
    if not chromium:
        print("skip: chromium not found")
        return 77
    decks = [(d / "talk.md" if d.is_dir() else d).resolve() for d in given] or sorted(SPECIMENS.glob("*/talk.md"))
    if not decks:
        print("FAIL: no specimen decks under examples/specimens/")
        return 1
    # snap chromium reads only under $HOME: build inside the repo
    work = Path(tempfile.mkdtemp(prefix="specimen-clip-", dir=ROOT))
    failures = 0
    try:
        for deck in decks:
            for theme in (THEMES if not given else (None,)):
                out = work / f"{deck.parent.name}-{theme or 'own'}"
                cmd = [sys.executable, str(ROOT / "build.py"), str(deck), "--out", str(out), "-q"]
                b = subprocess.run(cmd + (["--theme", theme] if theme else []), capture_output=True, text=True)
                if b.returncode != 0:
                    print(f"FAIL  {deck.parent.name} {theme}: build failed\n{b.stdout}{b.stderr}")
                    failures += 1
                    continue
                cues = fitcheck.load_cues(out)
                results = fitcheck.check(out, SIZES, chromium)
                for (w, h), rows in results.items():
                    tag = f"{deck.parent.name} {theme or 'own theme'} {w}x{h}"
                    if rows is None:
                        print(f"FAIL  {tag}: the probe never reported")
                        failures += 1
                        continue
                    bad = [r for r in rows if r["bad"]]
                    for r in bad:
                        title = (cues.get(r["id"], {}).get("title") or "").strip() or r["id"]
                        print(f"FAIL  {tag}  slide {r['n']} ({title}): " + "; ".join(r["bad"]))
                    failures += len(bad)
                    if not bad:
                        print(f"ok    {tag}: {len(rows)} slides")
                    if verbose:
                        for r in rows:
                            print(f"        {r['n']:3d} fit={r['fit']}")
    finally:
        shutil.rmtree(work, ignore_errors=True)
    print(f"\n{'FAIL' if failures else 'PASS'}: {failures} clipped slide(s)")
    return 1 if failures else 0


if __name__ == "__main__":
    sys.exit(main())
