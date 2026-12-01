"""`layout=link` and its QR code (spec: Flags and layout, `layout=link`).

- qr.py: Reed-Solomon matches the worked example in ISO/IEC 18004 (1-M,
  "01234567"); each version holds exactly its level-M byte capacity (14 bytes
  in version 1, 26 in 2, 2331 in 40) and one more byte takes the next size; the
  format bits in both copies say level M and a valid mask; and the SVG for one
  address is pinned (that exact code was read back by a decoder when it was
  blessed: a change here must be decoded again before the hash moves);
- a `layout=link` screen draws the title, the link's text without `https://` (with
  break points after `/`) and an inline SVG QR code in place of the type-in box;
  a screen with no link on its own paragraph is laid out as usual and check 54 warns.
"""

from __future__ import annotations

import hashlib
import io
import re
import shutil
import tempfile
from contextlib import redirect_stdout
from pathlib import Path

import build as build_mod
import check as check_mod
import qr
import render
import talkparse

PINNED = ("https://example.org/w05/", "a65852a6808f683d")

TALK = """---
title: Link layout
slug: link-props
---

<!-- shot: layout=link -->
### Slides and code

[example.org/talks/w05](https://example.org/talks/w05)

Spoken words, with [a link](https://example.org/x).

<!-- shot: layout=link -->
### No address here

> `typed text`

<!-- shot: layout=url -->
[example.org/alias](https://example.org/alias)

<!-- shot: layout=link -->
https://example.org/wiki/A_(b)

Said after it.
"""


def _format_ok(m: list, errors: list) -> None:
    size = len(m)
    a = [m[i][8] for i in (0, 1, 2, 3, 4, 5, 7)] + [m[8][8], m[8][7]] + [m[8][i] for i in (5, 4, 3, 2, 1, 0)]
    b = [m[8][size - 1 - i] for i in range(8)] + [m[size - 7 + i][8] for i in range(7)]
    word_a = sum(int(v) << i for i, v in enumerate(a))
    word_b = sum(int(v) << i for i, v in enumerate(b))
    if word_a != word_b:
        errors.append("qr: the two copies of the format bits differ")
    data = (word_a ^ 0x5412) >> 10
    if data >> 3 != 0b00:
        errors.append(f"qr: format bits say level {data >> 3:02b}, not M (00)")
    if not m[size - 8][8]:
        errors.append("qr: the dark module is light")


def check(errors: list) -> None:
    ecc = qr._rs_remainder([0x10, 0x20, 0x0C, 0x56, 0x61, 0x80, 0xEC, 0x11,
                            0xEC, 0x11, 0xEC, 0x11, 0xEC, 0x11, 0xEC, 0x11], qr._rs_divisor(10))
    if ecc != [0xA5, 0x24, 0xD4, 0xC1, 0xED, 0x36, 0xC7, 0x87, 0x2C, 0x55]:
        errors.append(f"qr: Reed-Solomon differs from the ISO example: {[hex(x) for x in ecc]}")
    for n, side in ((14, 21), (15, 25), (26, 25), (27, 29), (2331, 177)):
        got = len(qr.qr_matrix("a" * n))
        if got != side:
            errors.append(f"qr: {n} bytes drew {got} modules a side, expected {side}")
    try:
        qr.qr_matrix("a" * 2332)
        errors.append("qr: 2332 bytes did not raise (over version 40's capacity)")
    except ValueError:
        pass
    for text in ("a", "https://example.org/w05/", "x" * 300):
        for mask in (None, 0, 5):
            _format_ok(qr.qr_matrix(text, mask=mask), errors)
    url, want = PINNED
    got = hashlib.sha256(qr.qr_svg(url).encode()).hexdigest()[:16]
    if got != want:
        errors.append(f"qr: the SVG for {url} changed ({got}, pinned {want}); decode it before re-pinning")

    tmp = Path(tempfile.mkdtemp(prefix="animatic-link-"))
    try:
        talk = tmp / "talk.md"
        talk.write_text(TALK)
        with redirect_stdout(io.StringIO()) as out:
            build_mod.main([str(talk), "--out", str(tmp / "out")])
        page = (tmp / "out" / "present" / "index.html").read_text()
        first = re.search(r'<section id="link-props-001" class="([^"]*)".*?</section>', page, re.S)
        second = re.search(r'<section id="link-props-002" class="([^"]*)".*?</section>', page, re.S)
        if not first or " link" not in f" {first.group(1)}":
            errors.append("link: the screen with an address has no `link` class")
        else:
            html = first.group(0).split('<aside class="notes">')[0]   # the slide, not its notes
            if '<p class="link-url">example.org/<wbr>talks/<wbr>w05</p>' not in html:
                errors.append("link: the address is not shown bare with break points after `/`")
            if '<svg class="qr"' not in html or "blockquote" in html:
                errors.append("link: no QR code, or the type-in box is still drawn")
        script = talkparse.build_talk(talk).screens[0]
        said = [b.text for b in script.blocks if b.kind == "vo"]
        if len(said) != 1 or not said[0].startswith("Spoken words"):
            errors.append(f"link: the address is spoken, or the voice-over is lost: {said}")
        third = re.search(r'<section id="link-props-003" class="([^"]*)"', page)
        if not third or " link" not in f" {third.group(1)}":
            errors.append("link: `layout=url` is not taken as `layout=link`")
        forms = tmp / "forms.md"
        written = ["[Docs](https://example.org/a)", "<https://example.org/b>",
                   "https://example.org/c?x=1&y=2", "[Mail](mailto:a@example.org)",
                   "> `example.org/d`", "> [E](https://example.org/e)", "> https://example.org/f",
                   "> <https://example.org/g>"]
        refused = ["example.org/h", "www.example.org/i", "[example.org/j]",
                   "See https://example.org/k", "https://example.org/l.", "- https://example.org/m"]
        forms.write_text("---\ntitle: F\n---\n" + "".join(
            f"\n<!-- shot: layout=link -->\n{w}\n" for w in written + refused))
        for w, s in zip(written + refused, talkparse.build_talk(forms).screens):
            if (render.link_url_block(s) is not None) != (w in written):
                errors.append(f"link: {w!r} taken as a link screen: {w not in written}")
        for text, want in (
                ("see https://example.org/a_(b).", '>https://example.org/a_(b)</a>.'),
                ("(at <https://example.org/c>)", '>https://example.org/c</a>)'),
                ("**https://example.org/d**", '<strong><a '),
                ('"https://example.org/e?a=1&b=2", ok', '>https://example.org/e?a=1&amp;b=2</a>&quot;'),
                ("[https://example.org/f](https://example.org/g)", 'href="https://example.org/g">https://example.org/f</a>')):
            got = talkparse.inline_md(text)
            if want not in got or got.count("<a ") != 1:
                errors.append(f"link: {text!r} rendered {got!r}")
        if "<a " in talkparse.inline_md("`https://example.org/h`"):
            errors.append("link: an address in a code span became a link")
        said = talkparse.split_parens("Read https://example.org/a_(b) now (aside https://example.org/c)")
        if said != ("Read https://example.org/a_(b) now", ["aside https://example.org/c"]):
            errors.append(f"link: parentheses around or in an address: {said}")
        bare = talkparse.build_talk(talk).screens[3]
        got = [(b.link, b.text) for b in bare.blocks]
        if got != [(True, "[https://example.org/wiki/A_(b)](https://example.org/wiki/A_%28b%29)"),
                   (False, "Said after it.")]:
            errors.append(f"link: a bare address is not taken as the screen's link: {got}")
        if '<p class="link-url">example.org/<wbr>wiki/<wbr>A_(b)</p>' not in page:
            errors.append("link: a bare address is not shown without https://")
        quoted = tmp / "quoted.md"
        quoted.write_text("---\ntitle: Q\nslug: q\n---\n\n<!-- shot: layout=link -->\n> `example.org/a/b`\n")
        with redirect_stdout(io.StringIO()):
            build_mod.main([str(quoted), "--out", str(tmp / "q")])
        qpage = (tmp / "q" / "present" / "index.html").read_text().split('<aside class="notes">')[0]
        if '<blockquote class="type-in"><p><code>example.org/<wbr>a/<wbr>b</code></p>' not in qpage \
                or '<svg class="qr"' not in qpage:
            errors.append("link: a quoted address does not keep the type-in box beside its QR code")
        if not second or " link" in f" {second.group(1)}":
            errors.append("link: a screen with no address took the link layout")
        if "layout=link needs a link" not in out.getvalue():
            errors.append("link: the build did not warn about the screen with no address")
        res = check_mod.check_file(talk, strict=False, cues_path=None)
        if [f.check for f in res.findings if f.check == 54] != [54]:
            errors.append("link: the screen with no address does not give exactly one check 54 warning")
    finally:
        shutil.rmtree(tmp, ignore_errors=True)
