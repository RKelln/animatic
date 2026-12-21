"""The reading copy's design features (docs/styling.md; docs/reference.md, Handout).

Builds fixtures/decks/reading-copy-style in a throwaway folder and checks:

- the first printed screen's picture is the cover, in the title block, with the
  logline; that screen prints no second figure;
- a card with `reading-copy: {quote, cite}` prints the words in place of the
  picture: one <p> per stanza, one .line per line, the cite as inline markdown,
  and the card's `class:` on the figure and on its slide (with data-shot);
- `style:` adds the `talk` layer after the theme, without the stylesheet's
  comments, and publishes the file its url() names and the reading-copy fonts;
- a screen's picture is marked `beside` for print when it has words; a
  `reading-copy: {hero: true}` card is marked `hero` instead;
- with ffmpeg: `audio: true` on a video card with sound gives the document a
  player, and the web export ships the sound as an .m4a beside the page;
  `animate: true` gives a silent looping video on screen, the still in print,
  and the web export ships the loop; `frames:` extracts and prints exact frames.
"""

from __future__ import annotations

import io
import re
import shutil
import subprocess
import sys
import tempfile
from contextlib import redirect_stdout
from pathlib import Path

import build as build_mod

from .common import err

ROOT = Path(__file__).resolve().parents[2]
FIXTURE = ROOT / "tests" / "fixtures" / "decks" / "reading-copy-style"

SONG_CARD = """
- slug: song
  status: approved
  type: video
  alt: a song
  file: media/song.mp4
  sound: true
  class: hymn
  reading-copy:
    quote: |
      First line of the verse,
      second line.

      A new stanza.
    cite: "*A Song*, the fixture"
    audio: true
"""


def _build(deck: Path, out: Path) -> tuple[str, str]:
    with redirect_stdout(io.StringIO()):
        build_mod.main([str(deck / "talk.md"), "--out", str(out)])
    return ((out / "present" / "index.html").read_text(encoding="utf-8"),
            (out / "document" / "index.html").read_text(encoding="utf-8"))


def check(errors: list) -> None:
    tmp = Path(tempfile.mkdtemp(prefix="animatic-reading-"))
    try:
        deck = tmp / "deck"
        shutil.copytree(FIXTURE, deck)
        out = tmp / "out"
        present, doc = _build(deck, out)

        head = re.search(r'<header class="doc-head">(.*?)</header>', doc, re.S)
        if not head or '<figure class="doc-cover" data-slug="cover-still">' not in head.group(1):
            err(errors, "reading: the first screen's picture is not the cover in the title block")
        if head and '<p class="logline">' not in head.group(1):
            err(errors, "reading: the title block has no logline")
        if re.search(r'<figure class="shot[^"]*" data-slug="cover-still"', doc):
            err(errors, "reading: the cover picture also prints as a figure")

        fig = re.search(r'<figure class="([^"]*)" data-slug="song"[^>]*>(.*?)</figure>', doc, re.S)
        if not fig:
            err(errors, "reading: no figure for the song card")
        else:
            cls, inner = fig.groups()
            if cls.split() != ["shot", "shot-quote", "hymn"]:
                err(errors, f"reading: song figure classes are {cls!r}")
            if inner.count("<p>") != 2 or inner.count('<span class="line">') != 3:
                err(errors, f"reading: quote stanzas/lines wrong: {inner[:300]}")
            if '<cite class="reading-cite"><em>A Song</em>, the fixture</cite>' not in inner:
                err(errors, f"reading: cite not rendered as inline markdown: {inner[:300]}")
            if "<img" in inner:
                err(errors, "reading: a quote card still prints its picture")
        if not re.search(r'<section id="[^"]+" class="[^"]*\bhymn\b[^"]*"[^>]*data-shot="song"', present):
            err(errors, "reading: the song slide lacks its card class or data-shot")

        if "@layer reset, base, components, theme, talk;" not in doc or "@layer talk {" not in doc:
            err(errors, "reading: no talk layer after the theme")
        if "Documents/private" in doc or "Documents/private" in present:
            err(errors, "reading: a talk stylesheet comment reached the page")
        if 'url("../_media/style/talk/texture.png")' not in doc:
            err(errors, "reading: the talk stylesheet's url() is not pointed at its published copy")
        for f in ("_media/style/talk/texture.png", "_media/style/source-serif-4-400.woff2"):
            if not (out / f).is_file():
                err(errors, f"reading: {f} not published")

        plain = re.findall(r'<figure class="([^"]*)" data-slug="plain-still"', doc)
        if plain != ["shot beside"]:
            err(errors, f"reading: the long screen's picture should print once, beside: {plain}")

        # `hero: true`: the same picture prints full width, never beside the words
        cards_path = deck / "media" / "cards.yaml"
        plain_cards = cards_path.read_text(encoding="utf-8")
        cards_path.write_text(plain_cards.replace(
            "  alt: a plain picture\n  file: media/frame-4.png\n",
            "  alt: a plain picture\n  file: media/frame-4.png\n  reading-copy:\n    hero: true\n"), encoding="utf-8")
        _p, hero_doc = _build(deck, tmp / "out-hero")
        hero = re.findall(r'<figure class="([^"]*)" data-slug="plain-still"', hero_doc)
        if hero != ["shot hero"]:
            err(errors, f"reading: hero: true should print full width, not beside: {hero}")
        cards_path.write_text(plain_cards, encoding="utf-8")

        if shutil.which("ffmpeg"):
            _check_audio(errors, tmp, deck)
    finally:
        shutil.rmtree(tmp, ignore_errors=True)


def _check_audio(errors: list, tmp: Path, deck: Path) -> None:
    subprocess.run(["ffmpeg", "-y", "-v", "error", "-f", "lavfi", "-i", "color=c=gray:s=64x64:d=1",
                    "-f", "lavfi", "-i", "sine=f=440:d=1", "-shortest", "-pix_fmt", "yuv420p",
                    "-c:a", "aac", str(deck / "media" / "song.mp4")], check=True, timeout=120)
    cards = (deck / "media" / "cards.yaml").read_text(encoding="utf-8")
    cards = re.sub(r"- slug: song\n(?:  .*\n|      .*\n|\n)*", "", cards) + SONG_CARD
    # the long screen's picture becomes a loop: on screen a silent video, on paper the still
    subprocess.run(["ffmpeg", "-y", "-v", "error", "-f", "lavfi", "-i", "color=c=blue:s=64x64:d=1",
                    "-pix_fmt", "yuv420p", str(deck / "media" / "loop.mp4")], check=True, timeout=120)
    cards = cards.replace("  alt: a plain picture\n  file: media/frame-4.png\n",
                          "  alt: a plain picture\n  file: media/loop.mp4\n  reading-copy:\n    animate: true\n"
                          "    frames: [0, 12]\n")
    (deck / "media" / "cards.yaml").write_text(cards, encoding="utf-8")
    _present, doc = _build(deck, tmp / "out-audio")
    loop = re.search(r'<figure class="([^"]*)" data-slug="plain-still"[^>]*>(.*?)</figure>', doc, re.S)
    if not loop or "animated" not in loop.group(1).split() or "<img" not in loop.group(2) \
            or not re.search(r'<video class="[^"]*reading-animate"[^>]*autoplay muted loop', loop.group(2)):
        err(errors, "reading: animate: true gives no silent looping video beside the print still")
    if not loop or loop.group(2).count('class="reading-frame"') != 2 or "frames" not in loop.group(1).split():
        err(errors, "reading: frames: [0, 12] does not print two frames")
    for n in (0, 12):
        if not list((tmp / "out-audio" / "_media" / "doc").glob(f"plain-still@frame-{n}.jpg")):
            err(errors, f"reading: frame {n} was not extracted")
    if not re.search(r'<audio class="reading-audio" controls preload="none" src="\.\./[^"]+\.mp4"', doc):
        err(errors, "reading: audio: true gives the document no player")
    web = tmp / "web"
    r = subprocess.run([sys.executable, str(ROOT / "tools" / "web-export.py"), str(deck / "talk.md"),
                        str(web)], capture_output=True, text=True, timeout=300)
    if r.returncode:
        err(errors, f"reading: web-export failed: {r.stderr[-400:]}")
        return
    page = (web / "index.html").read_text(encoding="utf-8")
    m = re.search(r'<audio class="reading-audio"[^>]* src="(media/[^"]+\.m4a)"', page)
    if not m or not (web / m.group(1)).is_file():
        err(errors, "reading: the web export has no .m4a for the song")
    if not re.search(r'<video class="[^"]*reading-animate" src="media/[^"]+\.loop\.mp4"', page):
        err(errors, "reading: the web export does not ship the loop")
    if not (web / "media" / "style" / "talk" / "texture.png").is_file():
        err(errors, "reading: the web export lacks the talk stylesheet's picture")
