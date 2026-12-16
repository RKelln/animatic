"""`animatic export` (talkexport.py): one talk as one file, or a zip with its media.

A throwaway tree: `decks/deck/` beside `decks/_media/` and `decks/_sections/`.

- the markdown has no include left, keeps the author's comments, and parses to the
  same screens; a directive's `live` reaches every shot inside (a wrapped one and a
  nested section's too) and not the shot after it; an include line inside a fence
  is text; folder keys (`quick_sections:`) go, the shelf with them;
- section `cites:` join the frontmatter, the talk winning, and the Sources list is
  unchanged, including an entry no `[^id]` points at (`cites-always:`);
- the zip builds on its own to the same document view: a section's shared picture,
  the deck's own picture of the same name, a stepped card with its frames;
- a pool brings only the pictures on screen, and the same ones;
- `--max-size` leaves big files out, with a placeholder that says so, and a stepped
  card that loses a frame stays a valid card;
- same talk, same bytes; a section that cannot be inlined safely is refused and
  nothing is written; the talk and its sections are never overwritten; a licence
  that forbids passing a picture on is reported.
"""

from __future__ import annotations

import io
import shutil
import tempfile
import zipfile
from contextlib import redirect_stderr, redirect_stdout
from pathlib import Path

import yaml
from PIL import Image

import build as build_mod
import cli
import render
import talkexport
import talkparse

from .common import err

TALK = """---
type: Talk
format-version: 1.0
content-version: 1
slug: export-props
title: "Export props"
theme: workshop
quick_sections: ../_sections
# a note the author left
cites:
  a: "The talk's own"
dur: 5m
---
<!-- shot: pic -->
# Open

Hello.[^a]
<!-- include: outer live -->
<!-- shot: art -->
### After

A picture from the pool.

```
<!-- include: not-a-directive -->
```

<!-- shot: art -->
### Again

<!-- include: plain -->
"""
OUTER = """---
cites:
  a: "The section's version loses"
  b: "Section citation, no reference"
quick:
  title: Outer
---
<!-- shot: pic
     dim=0.4 -->
### Section picture

<!-- a comment in the section -->
Section words.

<!-- include: inner -->
"""
INNER = "<!-- shot: continue -->\n### Continued\n\n<!-- shot -->\n### Bare\n\nInner words.\n"
PLAIN = "<!-- shot: stepped -->\n### Steps\n\nPlain words.\n"
SHELF = "---\nquick:\n  title: Shelf\n---\n<!-- shot -->\n### Shelf only\n\nNever in the talk.\n"
LIBRARY = """
- {slug: art, type: image, status: have, pool: ../_media/art, alt: Pool art, credit: C, licence: L, text: light}
- {slug: pic, type: image, status: have, file: shared.png, alt: Shared, credit: S, licence: do not redistribute}
- {slug: stepped, type: image, status: have, steps: [st-one, st-two], alt: Steps, credit: C, licence: L}
"""


def _png(path: Path, color, size: int = 16) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    Image.new("RGB", (size, size), color).save(path, "PNG")


def _run(*argv) -> tuple:
    out, er = io.StringIO(), io.StringIO()
    with redirect_stdout(out), redirect_stderr(er):
        code = cli.main(["export", *map(str, argv)])
    return code, out.getvalue() + er.getvalue()


def _document(talk: Path, out: Path) -> str:
    with redirect_stdout(io.StringIO()), redirect_stderr(io.StringIO()):
        build_mod.main([str(talk), "--out", str(out), "--no-fit-check", "--inert"])
    return (out / "document" / "index.html").read_text(encoding="utf-8")


def check(errors: list) -> None:
    tmp = Path(tempfile.mkdtemp(prefix="animatic-exportprops-"))
    try:
        _check(errors, tmp)
    except Exception as exc:
        err(errors, f"export: the run stopped early: {exc!r}")
    finally:
        shutil.rmtree(tmp, ignore_errors=True)


def _check(errors: list, tmp: Path) -> None:
    def want(ok, msg: str) -> None:
        if not ok:
            err(errors, f"export: {msg}")

    decks = tmp / "decks"
    deck, shared, sections = decks / "deck", decks / "_media", decks / "_sections"
    for d in (deck, sections):
        d.mkdir(parents=True)
    talk = deck / "talk.md"
    talk.write_text(TALK, encoding="utf-8")
    for name, text in (("outer", OUTER), ("inner", INNER), ("plain", PLAIN), ("shelf", SHELF)):
        (sections / f"{name}.section.md").write_text(text, encoding="utf-8")
    _png(deck / "media" / "pic.png", (200, 0, 0))
    _png(shared / "shared.png", (0, 0, 200))
    _png(shared / "st-one.png", (9, 9, 9))
    _png(shared / "st-two.png", (90, 9, 9))
    for i in range(6):
        _png(shared / "art" / f"art-{i}.png", (i * 40, 50, 50))
    (shared / "library.yaml").write_text(LIBRARY, encoding="utf-8")

    # -- one markdown file
    md = tmp / "one.md"
    code, log = _run(talk, "--out", md)
    want(code == 0, f"markdown export exited {code}: {log}")
    text = md.read_text(encoding="utf-8")
    lone = tmp / "lone" / "talk.md"
    lone.parent.mkdir()
    lone.write_text(text, encoding="utf-8")
    a, b = talkparse.build_talk(talk), talkparse.build_talk(lone)
    want(not b.includes and "include: outer" not in text, "an include is left")
    want("<!-- include: not-a-directive -->" in text, "a line inside a fence was touched")
    want("# a note the author left" in text and "<!-- a comment in the section -->" in text,
         "the author's comments were lost")
    want("quick_sections" not in text and "Never in the talk" not in text,
         "the shelf or its folder key is still there")
    want([s.live_only for s in b.screens] == [s.live_only for s in a.main_screens]
         == [False, True, True, True, False, False, False],
         f"live flags: {[s.live_only for s in b.screens]}")
    want(b.meta["cites"] == a.meta["cites"] and b.meta["cites"]["a"] == "The talk's own",
         f"cites: {b.meta['cites']}")
    want(render.cited_sources(a) == render.cited_sources(b)
         and [c["id"] for c in render.cited_sources(b)] == ["a", "b"],
         "the Sources list changed")

    # -- zip
    z = tmp / "one.zip"
    code, log = _run(talk, "--zip", "--out", z)
    want(code == 0 and "does not come out the same" not in log, f"zip exited {code}: {log}")
    want("'pic--lib' is in the zip, but its licence says" in log,
         "a no-redistribution licence was not reported")
    want("'pic' is in the zip, but" not in log,
         "the deck's own picture took its library namesake's licence")
    first = z.read_bytes()
    _run(talk, "--zip", "--out", z)
    want(z.read_bytes() == first, "two zips of one talk differ")
    far = tmp / "far"
    with zipfile.ZipFile(z) as zf:
        zf.extractall(far)
        names = zf.namelist()
    want(names[0] == "export-props/talk.md", f"first entry is {names[0]}")
    want(sum("/art--" in n for n in names) == 2, f"pool pictures in the zip: {names}")
    want((far / "export-props/media/pic.png").read_bytes()
         != (far / "export-props/media/pic--lib.png").read_bytes(),
         "the deck's picture and the section's are the same file")
    want(_document(talk, tmp / "o1") == _document(far / "export-props/talk.md", tmp / "o2"),
         "the zip's document view differs from the talk's")

    # -- size limit
    _png(shared / "st-two.png", (90, 9, 9), 3000)
    code, log = _run(talk, "--zip", "--max-size", "5KB", "--out", z)
    want(code == 0 and "left out : st-two" in log, f"--max-size: {code} {log}")
    with zipfile.ZipFile(z) as zf:
        cards = {c["slug"]: c for c in
                 yaml.safe_load(zf.read("export-props/media/cards.yaml"))}
        want(not any("st-two" in n for n in zf.namelist()), "the big file is in the zip")
    want("left out" in cards["st-two"].get("brief", "") and "file" not in cards["st-two"],
         f"the left-out card: {cards['st-two']}")
    want("steps" not in cards["stepped"], "a stepped card kept a missing frame")
    for bad in (("--max-size", "5KB"), ("--zip", "--max-size", "big")):
        try:
            code, _ = _run(talk, *bad)
        except SystemExit as exc:
            code = exc.code
        want(code == 2, f"{bad} exited {code}")
    want((talkexport.parse_size("1.5g"), talkexport.parse_size("50MB"), talkexport.parse_size("7"))
         == (1610612736, 52428800, 7), "parse_size")

    # -- refusals
    want(_run(talk, "--out", talk)[0] == 2 and talk.read_text(encoding="utf-8") == TALK,
         "export may overwrite the talk")
    sec = sections / "plain.section.md"
    want(_run(talk, "--out", sec)[0] == 2, "export may overwrite a section")
    sec.write_text(PLAIN + "\n<!-- never closed\n", encoding="utf-8")
    talk.write_text(TALK + "\n<!-- shot -->\n### Last\n\nSwallowed if inlined.\n", encoding="utf-8")
    gone = tmp / "gone.md"
    code, log = _run(talk, "--out", gone)
    want(code == 1 and not gone.exists(), f"an unclosed comment: exit {code}, {log}")
