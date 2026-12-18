"""Audio cards and captions (spec: Media pipeline contract, `type: audio` and
`captions:`; check 29).

Builds a throwaway deck under /tmp from a generated tone and clip:

- an audio card becomes an <audio> the pager plays (data-autoplay, data-sound,
  once by default, `playback: loop` loops), never an <img>; its zone is the
  shot's `under=` backdrop, else black; the still view label names it;
- the handout prints a quiet tile with the card's alt, no player and no image;
- `captions:` (.srt or .vtt) reaches the slide's media as data-captions, cue for
  cue, with a .media-captions box; the handout prints none of the words;
- a missing, unreadable or wrong-type captions file, or captions on an image
  card, raises check 29 and the screen builds without captions.

Needs ffmpeg; without it only the caption parser is pinned.
"""

from __future__ import annotations

import html as htmllib
import io
import json
import os
import re
import shutil
import subprocess
import tempfile
from contextlib import redirect_stdout
from pathlib import Path

import build as build_mod
import check as check_mod
from mediaresolve import parse_captions

from .common import err

TALK = """\
---
type: Talk
format-version: 1.0
slug: audio-demo
title: "Audio demo"
theme: lecture
---

<!-- shot: song -->

A song over black.

<!-- shot: song-loop under=backdrop dim=0.3 -->

A looping bed over a picture.

<!-- shot: clip-cc -->

A clip with captions.

<!-- shot: song-nocc -->

A song whose captions file is missing.

<!-- shot: song-badcc -->

A song whose captions file cannot be read.

<!-- shot: backdrop -->

A picture that asks for captions.
"""

CARDS = """\
- slug: song
  type: audio
  status: file
  file: media/tone.mp3
  captions: media/song.srt
  alt: "Song: a tone"
- slug: song-loop
  type: audio
  status: file
  file: media/tone.mp3
  playback: loop
  alt: "Song: a looping tone"
- slug: clip-cc
  type: video
  status: file
  file: media/clip.mp4
  captions: media/clip.vtt
- slug: song-nocc
  type: audio
  status: file
  file: media/tone.mp3
  captions: media/nope.srt
- slug: song-badcc
  type: audio
  status: file
  file: media/tone.mp3
  captions: media/bad.srt
- slug: backdrop
  type: image
  status: file
  file: media/backdrop.png
  captions: media/song.srt
"""

SRT = """\
1
00:00:00,000 --> 00:00:01,500
First line,
second line

2
00:00:01,500 --> 00:00:03,000
<i>Second</i> cue
"""

VTT = """\
WEBVTT

NOTE a comment block

00:00.000 --> 00:01.000
Only cue
"""

BAD = """\
1
00:00:0x,000 --> soon
Unreadable
"""


def _check_parser(errors: list, tmp: Path) -> None:
    (tmp / "a.srt").write_text(SRT, encoding="utf-8")
    (tmp / "a.vtt").write_text(VTT, encoding="utf-8")
    (tmp / "bad.srt").write_text(BAD, encoding="utf-8")
    got = parse_captions(tmp / "a.srt")
    if got != [[0.0, 1.5, "First line,\nsecond line"], [1.5, 3.0, "Second cue"]]:
        err(errors, f"audio: srt parsed as {got}")
    got = parse_captions(tmp / "a.vtt")
    if got != [[0.0, 1.0, "Only cue"]]:
        err(errors, f"audio: vtt parsed as {got}")
    try:
        parse_captions(tmp / "bad.srt")
        err(errors, "audio: an unreadable cue line parsed")
    except ValueError:
        pass


def _section(page: str, n: int) -> str:
    secs = re.findall(r"<section\b.*?</section>", page, re.S)
    return secs[n] if n < len(secs) else ""


def check(errors: list) -> None:
    tmp = Path(tempfile.mkdtemp(prefix="animatic-audio-"))
    old_cache = os.environ.get("XDG_CACHE_HOME")
    os.environ["XDG_CACHE_HOME"] = str(tmp / "cache")
    try:
        _check_parser(errors, tmp)
        if shutil.which("ffmpeg") is None:
            return
        deck = tmp / "deck"
        media = deck / "media"
        media.mkdir(parents=True)
        run = lambda *a: subprocess.run(["ffmpeg", "-y", "-v", "error", *a], check=True, timeout=120)
        run("-f", "lavfi", "-i", "sine=f=440:d=3", str(media / "tone.mp3"))
        run("-f", "lavfi", "-i", "color=c=gray:s=64x64:d=1", "-pix_fmt", "yuv420p", str(media / "clip.mp4"))
        run("-f", "lavfi", "-i", "color=c=blue:s=64x64", "-frames:v", "1", str(media / "backdrop.png"))
        (media / "song.srt").write_text(SRT, encoding="utf-8")
        (media / "clip.vtt").write_text(VTT, encoding="utf-8")
        (media / "bad.srt").write_text(BAD, encoding="utf-8")
        (deck / "talk.md").write_text(TALK, encoding="utf-8")
        (media / "cards.yaml").write_text(CARDS, encoding="utf-8")

        out = tmp / "out"
        buf = io.StringIO()
        with redirect_stdout(buf):
            build_mod.main([str(deck / "talk.md"), "--out", str(out)])
        present = (out / "present" / "index.html").read_text(encoding="utf-8")
        document = (out / "document" / "index.html").read_text(encoding="utf-8")

        if re.search(r'<img[^>]+\.mp3"', present + document):
            err(errors, "audio: an audio file is built as an <img>")

        song = _section(present, 0)
        tag = re.search(r"<audio\b[^>]*>", song)
        if not tag:
            err(errors, f"audio: no <audio> on the song slide: {song[:300]}")
        else:
            t = tag.group(0)
            for want in ("data-autoplay", "data-sound", 'data-playback="once"', 'preload="none"'):
                if want not in t:
                    err(errors, f"audio: song tag lacks {want}: {t}")
            if re.search(r"\s(loop|muted|autoplay)\b", t):
                err(errors, f"audio: song tag must not loop, mute or autoplay: {t}")
            m = re.search(r'data-captions="([^"]*)"', t)
            cues = json.loads(htmllib.unescape(m.group(1))) if m else None
            if cues != [[0.0, 1.5, "First line,\nsecond line"], [1.5, 3.0, "Second cue"]]:
                err(errors, f"audio: song data-captions is {cues}")
        if 'class="media-zone audio"' not in song:
            err(errors, "audio: a song with no under= sits in a plain .media-zone.audio")
        if 'class="media-captions"' not in song:
            err(errors, "audio: a captioned slide has no .media-captions box")
        if "audio-label" not in song:
            err(errors, "audio: the song slide has no still-view label")

        bed = _section(present, 1)
        tag = re.search(r"<audio\b[^>]*>", bed)
        if not tag or not re.search(r"\sloop\b", tag.group(0)) or "data-playback" in tag.group(0):
            err(errors, f"audio: playback: loop should loop plainly: {tag and tag.group(0)}")
        if "media-zone under audio" not in bed or "backdrop.png" not in bed:
            err(errors, "audio: under= should put the backdrop behind the audio")
        if "data-captions" in bed or 'class="media-captions"' in bed:
            err(errors, "audio: a card with no captions got captions")

        clip = _section(present, 2)
        vt = re.search(r"<video\b[^>]*>", clip)
        if not vt or 'data-captions="' not in vt.group(0) or 'class="media-captions"' not in clip:
            err(errors, f"audio: a video card's captions did not reach its slide: {vt and vt.group(0)}")

        for n in (3, 4, 5):
            if "data-captions" in _section(present, n):
                err(errors, f"audio: slide {n + 1} has captions it should have dropped")

        tiles = re.findall(r'class="figure-media media-audio-tile"[^>]*aria-label="([^"]*)"', document)
        if "Song: a tone" not in tiles:
            err(errors, f"audio: the handout has no tile naming the song (tiles: {tiles})")
        if "<audio" in document:
            err(errors, "audio: the handout carries a player")
        if "Second cue" in document or "Only cue" in document:
            err(errors, "audio: the handout prints the captions")

        manifest = json.loads((out / "media-manifest.json").read_text())
        entries = {e.get("slug"): e for e in manifest.get("referenced") or [] if isinstance(e, dict)}
        if (entries.get("song", {}).get("media") or {}).get("captions") != "media/song.srt":
            err(errors, f"audio: manifest captions for song is {entries.get('song')}")

        report = check_mod.check_file(str(deck / "talk.md"))
        c29 = [f.message for f in report.findings if f.check == 29]
        for slug, why in (("song-nocc", "no such file"), ("song-badcc", "cannot be read"),
                          ("backdrop", "captions apply to audio and video")):
            if not any(f"'{slug}'" in m and why in m for m in c29):
                err(errors, f"audio: check 29 misses {slug} ({why}); got {c29}")
        for slug in ("song", "song-loop", "clip-cc"):
            if any(f"'{slug}'" in m for m in c29):
                err(errors, f"audio: check 29 flags a good card {slug}: {c29}")
    finally:
        if old_cache is None:
            os.environ.pop("XDG_CACHE_HOME", None)
        else:
            os.environ["XDG_CACHE_HOME"] = old_cache
        shutil.rmtree(tmp, ignore_errors=True)
