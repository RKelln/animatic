"""`animatic video` (videoexport.py): what is said and when, video.yaml, captions,
chapters, and the filter graph.  No browser, voice or ffmpeg is used."""

from __future__ import annotations

import tempfile
from pathlib import Path

import talkparse
import videoexport as vx

TALK = """---
format-version: 1.0
slug: video-props
title: "Video"
theme: lecture
---

<!-- shot -->
### Title

First words.

(Beat.)

> We will not punish you
> for refusing. \u2026
~ Someone

Last words.

<!-- shot: reveal -->
### List

Before the list.

- One
- Two

<!-- shot -->
> Never read.

(Ryan reads, slowly.)

Press here [next] please.
"""


def _raises(fn) -> str:
    try:
        fn()
    except vx.VideoError as exc:
        return str(exc)
    return ""


def check(errors: list) -> None:
    def want(label, got, expected):
        if got != expected:
            errors.append(f"{label}: got {got!r}, want {expected!r}")

    with tempfile.TemporaryDirectory(prefix="animatic-videoprops-") as tmp:
        d = Path(tmp)
        (d / "talk.md").write_text(TALK, encoding="utf-8")
        one, two, three = talkparse.build_talk(d / "talk.md").screens
        used: set = set()
        read = ["we will NOT punish you for"]
        lines = vx.spoken_lines(one, read, used)
        want("a named quote is read in its place", [ln.text.split()[0] for ln in lines],
             ["First", "We", "Last"])
        want("a beat is a pause", lines[0].pause, vx.BEAT)
        want("the read quote is reported used", used, set(read))
        want("a quote is silent unless named", [ln.text for ln in vx.spoken_lines(one, [])],
             ["First words.", "Last words."])
        items = vx.spoken_lines(two, [])
        want("list items are spoken", [ln.item for ln in items], [False, True, True])
        for ln in items:
            ln.seconds = 2.0
        end = vx.lay_out(items)
        want("steps land on the items", vx.step_times(items, 2, end), [items[1].start, items[2].start])
        marks = vx.spoken_lines(three, [])
        want("an ordinary stage note adds no pause", [ln.pause for ln in marks], [vx.GAP])
        marks[0].seconds = 4.0
        end = vx.lay_out(marks)
        at = vx.step_times(marks, 1, end)
        if len(at) != 1 or not marks[0].start < at[0] < marks[0].start + 4.0:
            errors.append(f"a [next] mark sets the step time inside its line: {at}")
        even = vx.step_times([], 2, 9.9)
        if len(even) != 2 or not 0 < even[0] < even[1] < 9.9:
            errors.append(f"steps with nothing to follow are spread out: {even}")

        want("no video.yaml gives the defaults", vx.load_settings(d), vx.DEFAULTS)
        cfg = d / vx.FILENAME
        cfg.write_text("voice: x\nspeed: 1.1\n")
        want("video.yaml is read", (vx.load_settings(d)["voice"], vx.load_settings(d)["speed"]), ("x", 1.1))
        for bad in ("voyce: x\n", "speed: fast\n", "hold: 0\n", "fps: 29\n", "read: one\n", "schema: other\n", "- a\n"):
            cfg.write_text(bad)
            if not _raises(lambda: vx.load_settings(d)):
                errors.append(f"video.yaml {bad!r} should be refused")
    if vx.DEFAULTS["read"] or vx.DEFAULTS["say"]:
        errors.append("load_settings changed the defaults")

    want("respelling, dash and ellipsis", vx.for_voice("At NYCL \u2014 not NYCLs. \u2026", {"NYCL": "N Y C L"}),
         "At N Y C L, not NYCLs.")
    if not _raises(lambda: vx.tts_command({"tts": "say hello"})):
        errors.append("a tts command without {input} and {output} should be refused")

    text = "A first sentence that is long enough to need more than one row of text. Then a second."
    caps = vx.captions(text, 2.0, 6.0)
    want("captions keep every word", " ".join(" ".join(c[2].split()) for c in caps), text)
    if abs(caps[0][0] - 2.0) > 1e-6 or abs(caps[-1][1] - 8.0) > 1e-6:
        errors.append(f"captions fill their line's time: {caps}")
    if any(len(r) > 42 for c in caps for r in c[2].split("\n")) or any(c[2].count("\n") > 1 for c in caps):
        errors.append("captions are at most two rows of 42")
    want("a cut mark is not a caption", [c[2] for c in vx.captions("Refuse. \u2026\nGo.", 0, 2)], ["Refuse.", "Go."])
    clip = lambda r: {"video": {"r_frame_rate": r}}
    want("the video runs at the rate most clips have",
         vx.frame_rate([clip("24/1"), clip("30000/1001"), clip("24000/1001"), clip("0/0"), {"video": None}]), 24)
    want("no clips: 30 fps", vx.frame_rate([]), 30)
    want("srt stamps", vx.srt([(3661.5, 3662.0, "x")]), "1\n01:01:01,500 --> 01:01:02,000\nx\n\n")

    want("--only", vx.parse_only("2-3,5", 9), {2, 3, 5})
    for bad in ("x", "20-30"):
        if not _raises(lambda: vx.parse_only(bad, 9)):
            errors.append(f"--only {bad} should be refused")

    def scene(n, movement, frames=300, **kw):
        return vx.Scene(n, {"movement": movement, "kind": "media"}, kw.pop("dom", {}), [], frames=frames, **kw)
    want("chapters start at the first kept screen of a section",
         vx.chapters([scene(1, 0), scene(2, 0), scene(4, 2)], [{"index": 2, "title": "Two"}]),
         [(0.0, "Opening"), (20.0, "Two")])

    # a continued clip picks up where the screen before left it
    info = {"seconds": 30.0, "audio": False, "video": {"codec_name": "h264"}, "alpha": False, "path": Path("c.mp4")}
    dom = {"media": {"chain": "7", "captions": None}, "box": [0, 0, 1920, 1080], "fit": "contain"}
    a = scene(1, 0, dom=dom, info=info, loop=True)
    b = scene(2, 0, dom=dom, info=info, loop=True)
    vx.plan(a, 6.0, None)
    vx.plan(b, 6.0, a)
    want("a looping clip holds for `hold`", a.seconds, 6.0)

    # a silent play-once clip under words plays out, unless its card says cut: voice
    words = [vx.Line("Short.", seconds=3.0)]
    plain = vx.Scene(1, {"movement": 0, "kind": "media"}, dom, list(words), info=info)
    vx.plan(plain, 6.0, None)
    want("a play-once clip outlasts the words", plain.seconds, 30.0)
    cut = vx.Scene(1, {"movement": 0, "kind": "media", "media": {"cut": "voice"}}, dom,
                   [vx.Line("Short.", seconds=3.0)], info=info)
    vx.plan(cut, 6.0, None)
    if not 3.0 < cut.seconds < 10.0:
        errors.append(f"cut: voice ends the screen with the words: {cut.seconds}")
    want("a continued clip carries on", b.skip, 6.0)
    c = scene(3, 0, dom={"media": {"chain": None, "captions": None}}, info=info)
    vx.plan(c, 6.0, b)
    want("a play-once clip is shown whole", c.seconds, 30.0)

    b.kind, b.media, b.back = "video", Path("c.mp4"), Path("back.png")
    b.states, b.clear_at = [(0.0, Path("t.png"))], 3.0
    inputs, graph = vx.picture_graph(b, (1920, 1080), Path("prev.png"), False)
    want("one input each: ground, clip, text, last slide", len(inputs), 4)
    for part in ("fade=out:st=3.000:d=2.5:alpha=1", "fade=out:st=0:d=0.7:alpha=1"):
        if part not in graph:
            errors.append(f"the graph should hold {part}")
    if "-stream_loop" not in inputs[1] or "-ss" not in inputs[1]:
        errors.append(f"a continued loop starts partway in and repeats: {inputs[1]}")
