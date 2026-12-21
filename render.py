"""render.py — one parse model, three outputs.

- PRESENT view : one self-contained HTML file per deck (no external engine;
  the pager is a small inline script).  One <section> per screen on a
  .stage; VO + stage directions go to the speaker-notes asides ('n' shows
  them in this window; 's' opens the second-window presenter view —
  docs/presenter-view.md); on-screen objects (media, title, stat, lower,
  credits, quotes, lists, paraphrase) render as the slide body.  All look lives in themes/
  (layer reset > base > components > theme) and every value comes from the
  selected theme's tokens.
- PRESENTER page: present/presenter.html, the speaker UI for the second
  window 's' opens (cue id, movement, ordinal, VO, stage notes, next cue,
  wall clock, elapsed, and a preview of the current and next screen).  It
  carries the build-time cue index and is fed by postMessage from the deck,
  so it works over file://; a live screen is labelled, never previewed.
- DOCUMENT view: a self-contained static HTML handout.  The VO prose IS the
  document (the format's answer to "the handout is your notes"); shots become
  figures, stat cards become callouts, card headings become subheadings.
  Same parse, no duplicated authoring.  Print-to-PDF via @media print CSS.
- CUES: ordered slide-id -> script JSON for the future controller.
- MEDIA MANIFEST: slug resolution audit (what resolved where, what is a
  placeholder and why).

Themes: the `theme:` frontmatter field selects themes/<slug>.css
(theme-<slug>.css on disk).  Unknown / TBD themes fall back to `lecture`
with a warning.  See docs/styling.md for the token set and layer contract.

Deterministic: no timestamps, no set iteration, stable ordering everywhere.
"""

from __future__ import annotations

import dataclasses
import html
import json
import re
import shutil
from pathlib import Path
from typing import Optional

import talkparse
import timing

from talkparse import (
    BLUR_MAX,
    BULLETS_VALUES,
    BLACK_ROLE,
    Block,
    LIST_ITEM_RE,
    ORDERED_ITEM_RE,
    Screen,
    Talk,
    TIMER_TOKEN_RE,
    inline_md,
    link_md,
    plain_md,
    slugify,
    spoken_list_items,
    strip_timer_tokens,
    timer_match,
)
from mediaresolve import AUDIO_EXTS, VIDEO_EXTS, MediaResolver, MediaRef, corner_colour
from qr import qr_svg

THEMES_DIR = Path(__file__).resolve().parent / "themes"
KNOWN_THEMES = ("lecture", "workshop")
DEFAULT_THEME = "lecture"

LAYER_ORDER = "@layer reset, base, components, theme, talk;"
STYLE_DIR = "_media/style"   # out-root-relative: fonts and pictures the stylesheets name


# ---------------------------------------------------------------------------
# Theme loading (cascade layers, see docs/styling.md)
# ---------------------------------------------------------------------------


def resolve_theme(talk: Talk) -> str:
    """Resolve the deck's theme: frontmatter theme: -> known slug.

    Idempotent per Talk: the resolved slug is cached on talk.meta
    ('_theme').  Unknown or placeholder themes fall back to the default and
    warn once.
    """
    cached = talk.meta.get("_theme")
    if cached:
        return str(cached)
    raw = str(talk.meta.get("theme", "") or "").strip()
    slug = slugify(raw)
    if slug in KNOWN_THEMES:
        resolved = slug
    else:
        resolved = DEFAULT_THEME
        if raw and raw not in ("tbd", "none", ""):
            talk.warnings.append(
                f"theme: unknown or pending theme {raw!r}; using {resolved!r} "
                f"(known: {', '.join(KNOWN_THEMES)})"
            )
    talk.meta["_theme"] = resolved
    return resolved


def theme_css_files(theme: str) -> list[str]:
    """Ordered stylesheet names for one theme (shared by both views)."""
    return ["reset.css", "base.css", "components.css", f"theme-{theme}.css"]


def load_theme_css(theme: str) -> str:
    """Concatenated layer CSS for one theme (engine import emitted separately)."""
    parts = []
    for name in theme_css_files(theme):
        path = THEMES_DIR / name
        parts.append(path.read_text(encoding="utf-8"))
    return "\n".join(parts)


_CSS_URL = re.compile(r"""url\(\s*(['"]?)([^'")]+)\1\s*\)""")


def _css_with_assets(css: str, base: Path, prefix: str, assets: dict, warn: list) -> str:
    """Point each relative `url(...)` in `css` (relative to `base`) at its
    published copy under STYLE_DIR/<prefix><file name>, and record
    {published path: source} in `assets`.  Absolute, data: and web URLs stay."""
    def swap(m: re.Match) -> str:
        ref = m.group(2).strip()
        if re.match(r"(?i)(data:|https?:|/|#)", ref):
            return m.group(0)
        src = (base / ref.split("?")[0].split("#")[0]).resolve()
        if not src.is_file():
            warn.append(f"style: {ref} not found next to the stylesheet; left out")
            return m.group(0)
        dest = f"{STYLE_DIR}/{prefix}{src.name}"
        if assets.get(dest, src) != src:
            warn.append(f"style: two files named {src.name}; the second ({ref}) is left out")
            return m.group(0)
        assets[dest] = src
        return f'url("../{dest}")'
    return _CSS_URL.sub(swap, css)


def talk_styles(talk: Talk) -> tuple[str, dict]:
    """The views' CSS and the files it names: the theme's four layers, then the
    talk's own stylesheets (frontmatter `style:`, a path or a list, relative
    to talk.md) in the `talk` layer, last, so they restyle anything with plain
    selectors.  Returns (css, {out-root-relative path: source file}); cached
    on the talk, and its warnings are the talk's."""
    cached = talk.meta.get("_styles")
    if cached:
        return cached
    assets: dict = {}
    warn: list = []
    css = _css_with_assets(load_theme_css(resolve_theme(talk)), THEMES_DIR, "", assets, warn)
    raw = talk.meta.get("style") or []
    here = Path(talk.source).parent if talk.source else Path.cwd()
    for name in ([raw] if isinstance(raw, str) else list(raw)):
        path = (here / str(name)).resolve()
        if not path.is_file():
            warn.append(f"style: {name} not found next to the talk; left out")
            continue
        # comments stay home: they are the author's notes (paths, sources), and
        # the page is published
        own = re.sub(r"/\*.*?\*/", "", path.read_text(encoding="utf-8"), flags=re.S)
        own = _css_with_assets(own, path.parent, "talk/", assets, warn)
        css += f"\n/* {path.name} */\n@layer talk {{\n{own}\n}}\n"
    talk.warnings.extend(warn)
    talk.meta["_styles"] = (css, assets)
    return css, assets


def style_blocks(talk: Talk) -> str:
    """Full <style> content for a view: the layer order, then every layer."""
    return f"<style>\n{LAYER_ORDER}\n{talk_styles(talk)[0]}\n</style>"


def publish_styles(talk: Talk, out_root: Path) -> None:
    """Copy the fonts and pictures the stylesheets name into the build."""
    for dest, src in talk_styles(talk)[1].items():
        target = out_root / dest
        target.parent.mkdir(parents=True, exist_ok=True)
        shutil.copy2(src, target)


# ---------------------------------------------------------------------------
# Shared helpers
# ---------------------------------------------------------------------------


def deck_slug(talk: Talk) -> str:
    raw = str(talk.meta.get("slug", "") or Path(talk.source).stem)
    return slugify(raw)


def screen_kind(screen: Screen) -> str:
    """Primary kind of a screen: black | media | stat | lower | credits | card."""
    if any(s.role == BLACK_ROLE for s in screen.shots):
        return "black"
    if screen.media_shot is not None:
        return "media"
    kinds = [b.kind for b in screen.blocks]
    for k in ("stat", "lower", "credits"):
        if k in kinds:
            return k
    return "card"


def screen_title(screen: Screen) -> str:
    h = screen.first_heading
    if h is None:   # a handout-only heading still names the screen in nav
        h = next((b for b in screen.blocks if b.kind == "handout-heading"), None)
    return h.text if h else ""


def vo_paragraphs(screen: Screen) -> list[Block]:
    return [b for b in screen.blocks if b.kind == "vo" and b.text.strip()]


NEXT_MARK_HTML = ('<span class="next-mark" role="img" aria-label="press next">'
                  '<svg viewBox="0 0 24 24" aria-hidden="true"><path d="M6 4l12 8-12 8z"/></svg>'
                  'NEXT</span>')


def notes_vo_html(b: Block) -> str:
    """A VO paragraph for the speaker notes, with a NEXT mark wherever the author
    wrote `[n]` / `[next]` (the presenter presses next there)."""
    out, pos = [], 0
    for off in b.nexts:
        out.append(inline_md(b.text[pos:off]))
        out.append(NEXT_MARK_HTML)
        pos = off
    out.append(inline_md(b.text[pos:]))
    return "".join(out)


def stage_note_html(text: str) -> str:
    """A stage note for the speaker notes.  One line is `(note)`; a note
    written over several lines keeps its line breaks and lists (nested by
    indent), without the parentheses.  Inline markdown works in both."""
    lines = [ln for ln in text.split("\n") if ln.strip()]
    if len(lines) < 2:
        return f'<p class="stage-note">({inline_md(text.strip())})</p>'
    out, para, items = [], [], []   # items: [indent, ordered, text]

    def flush():
        if para:
            out.append("<p>" + "<br>".join(inline_md(p) for p in para) + "</p>")
            para.clear()
        k = 0
        while k < len(items):      # one list per run of one top-level marker
            top, ordered = items[k][0], items[k][1]
            stack, depths, j = [top], [], k
            while j < len(items) and (items[j][0] > top or items[j][1] == ordered):
                ind = max(items[j][0], top)
                while len(stack) > 1 and ind < stack[-1]:
                    stack.pop()
                if ind > stack[-1]:
                    stack.append(ind)
                depths.append(len(stack) - 1)
                j += 1
            out.append(list_html(Block(kind="list", ordered=ordered, depths=depths,
                                       items=[i[2] for i in items[k:j]])))
            k = j
        items.clear()

    for ln in lines:
        bare = ln.strip()
        om = ORDERED_ITEM_RE.match(bare)
        m = LIST_ITEM_RE.match(bare) or om
        indent = len(ln) - len(ln.lstrip())
        if m:
            if para:
                flush()
            items.append([indent, bool(om), m.group(1).strip()])
        elif items and indent > items[-1][0]:
            items[-1][2] += " " + bare       # a wrapped item
        else:
            if items:
                flush()
            para.append(bare)
    flush()
    return f'<div class="stage-note">{"".join(out)}</div>'


def stage_of(screen: Screen) -> list:
    out = []
    for b in screen.blocks:
        out.extend(b.stage)
    return out


def role_blocks(screen: Screen) -> list[Block]:
    return [b for b in screen.blocks if b.kind in ("stat", "lower", "credits")]


def overlay_blocks(screen: Screen) -> list[Block]:
    return [b for b in screen.blocks if b.kind in ("lower", "credits")]


def credits_entries(screen: Screen) -> list[Block]:
    return [b for b in screen.blocks if b.kind == "credits" and b.text.strip()]


def is_black_screen(screen: Screen) -> bool:
    return any(s.role == BLACK_ROLE for s in screen.shots)


def is_credits_screen(screen: Screen) -> bool:
    """A credits SCREEN (end roll): no media shot, credits entries present.

    Contrast: a credits OVERLAY sits on a media screen (media shot present)
    and renders as a corner attribution line.
    """
    return screen.media_shot is None and bool(credits_entries(screen))


def onscreen_blocks(screen: Screen) -> list[Block]:
    """Blocks that are screen objects (not VO)."""
    return [b for b in screen.blocks if b.kind not in ("vo", "print")]


def screen_script(screen: Screen) -> str:
    """Spoken text of a screen: VO paragraphs plus STAT payloads, plain text,
    parentheticals and markdown markers stripped (feeds TTS / script-follower).

    A stat payload ("57.5% of web traffic is bots, not people.") is a sentence
    the speaker reads while the screen shows the number, so it is scripted.
    Lower/credits payloads are attribution labels: screen text, never VO.

    A list under spoken voice-over is spoken as well as shown: its items join
    the script where the list stands, one item per paragraph (spec: Text —
    Spoken lists).
    """
    parts = []
    for b in screen.blocks:
        if b.kind == "vo" and b.text.strip():
            parts.append(plain_md(b.text))
        elif b.kind == "list" and b.spoken:
            for item in spoken_list_items(b.spoken_items or b.items):
                parts.append(item)
        elif b.spoken and b.text.strip():
            # a timer token in a spoken payload (a stat) is shown, never read
            t = strip_timer_tokens(b.text) if b.timer is not None else b.text
            if t.strip():
                parts.append(plain_md(t))
    return "\n\n".join(parts)


def notes_quote_html(b: Block, source: Optional[Block] = None) -> str:
    """A quote for the speaker notes: the quote and its attribution, in the
    notes' own treatment (no slide plate)."""
    inner = f"<blockquote{quote_kind_attr(b.text)}>{quote_paras_html(b.text)}</blockquote>"
    if source is not None and source.text.strip():
        inner += f'<p class="quote-source">{inline_md(source.text)}</p>'
    return f'<div class="quote-block">{inner}</div>'


def speaker_notes(screen: Screen) -> list:
    """The speaker notes of a screen, as (block, html) pairs.

    The notes are a reading copy of the slide: the presenter's words, the
    payloads he reads off (a stat, a paraphrase), and the screen's text that
    follows his words — or all of the screen's text, on a screen with no
    words of its own (spec: Text — Spoken lists, The reading copy).

    A `[notes]` block and the stage notes keep their own places: each is
    emitted where the author wrote it, a stage note right after the words of
    the paragraph it sits in.
    """
    out = []
    silent = not screen_script(screen).strip()   # nothing said on this screen
    spoken_before = False                         # his words have been said
    blocks = screen.blocks
    for i, b in enumerate(blocks):
        if b.kind == "vo" and (b.text.strip() or b.nexts):
            out.append((b, f"<p>{notes_vo_html(b)}</p>"))
            if b.text.strip():
                spoken_before = True
        elif b.kind in ("stat", "paraphrase") and b.spoken and b.text.strip():
            # a payload he reads off: the number, our line under a quote
            out.append((b, f"<p>{inline_md(b.text)}</p>"))
            spoken_before = True
        elif b.kind == "list" and b.items:
            if spoken_before or silent:
                out.append((b, list_html(b)))
        elif b.kind == "quote":
            if spoken_before or silent:
                nxt = blocks[i + 1] if i + 1 < len(blocks) else None
                src = nxt if (nxt is not None and nxt.kind == "quote-source") else None
                out.append((b, notes_quote_html(b, src)))
        elif b.kind == "quote-source":
            pass            # it travels with its quote, never on its own
        elif b.kind == "code" and b.text.strip():
            if spoken_before or silent:
                out.append((b, code_html(b)))
        elif b.kind == "print":      # `[notes]` text: in the notes, off the slide
            inner = []
            for ib in b.inner:
                if ib.kind == "list":
                    inner.append(list_html(ib))
                elif ib.kind == "table":
                    inner.append(table_html(ib))
                elif ib.text.strip():
                    inner.append(f'<p class="print-note">{inline_md(ib.text)}</p>')
            if inner:
                out.append((b, "".join(inner)))
        for st in b.stage:
            out.append((b, stage_note_html(st)))
        for a in b.agent:
            # collapsed: it is for the agent, there to open when checking one
            out.append((b, '<details class="agent-note"><summary tabindex="-1" '
                           'onmousedown="event.preventDefault()">agent</summary>'
                           f'<p>{html.escape(a)}</p></details>'))
    return out


_BEAT_NOTE_RE = re.compile(r"beat\.?", re.IGNORECASE)


def has_beat_note(screen: Screen) -> bool:
    """True when a stage note marks this screen an explicit beat (`(Beat.)`,
    spec: Text — parenthetical prefixes; a `(Beat.)` is a timing/pause)."""
    return any(_BEAT_NOTE_RE.fullmatch(s.strip())
               for b in screen.blocks for s in b.stage)


def cue_video_seconds(screen: Screen, resolver: MediaResolver) -> Optional[float]:
    """The real length of the screen's video, or None when it has no video."""
    shot = screen.media_shot
    if shot is None or not shot.slug:
        return None
    ref = resolver.resolve(shot.slug)
    if not ref.found or not ref.file:
        return None
    if ref.type in ("video", "audio") or Path(ref.file).suffix.lower() in VIDEO_EXTS | AUDIO_EXTS:
        return timing.probe_video_seconds(ref.origin or ref.file)
    return None


def cue_estimate(screen: Screen, resolver: MediaResolver,
                 wpm: float = timing.DEFAULT_WPM) -> float:
    """The screen's `estimated` tier, in seconds (spec: Timing).

    Script word count ÷ `wpm`, floored per screen kind.  A media shot whose
    file is a video contributes the file's real duration from ffprobe, the
    hard floor: a video cannot be played faster than it is.  Screens with no
    voice-over stand on the floor alone.

    The one implementation both `cues.json` (est_seconds) and check 19 use, so
    the artifact and the check can never disagree about the clock.

    A continued countdown (`[timer]` below it) is shared: the screens in its
    span are timed on their own words, and the parent screen takes what is left
    of the countdown (timing.estimate_span_parent).  A continuation screen adds
    no time of its own for the timer.
    """
    words = timing.word_count(screen_script(screen))
    video_seconds = cue_video_seconds(screen, resolver)
    tm = screen.timer
    own_timer = tm is not None and screen.timer_parent is None
    kw = dict(video_seconds=video_seconds, wpm=wpm,
              credits_read=is_credits_screen(screen),
              beat=has_beat_note(screen))
    if own_timer and screen.timer_span:
        base = timing.estimate_seconds(words, screen_kind(screen), **kw)
        return timing.estimate_span_parent(
            base, tm[0], timer_span_seconds(screen, resolver, wpm),
            armed=timer_armed(screen))
    return timing.estimate_seconds(
        words, screen_kind(screen), **kw,
        timer_seconds=tm[0] if own_timer else None,
        timer_armed=timer_armed(screen))


def timer_span_seconds(screen: Screen, resolver: MediaResolver,
                       wpm: float = timing.DEFAULT_WPM) -> float:
    """The estimated seconds of the screens inside a continued countdown's span
    (the time spent on them while the parent's countdown runs); 0 without one."""
    return sum(cue_estimate(x, resolver, wpm) for x in screen.timer_span)


def cited_sources(talk: Talk) -> list[dict]:
    """The handout citation list data: every referenced registry entry, in
    first-appearance order (spec: Text, Receipts).

    `Talk.footnote_ids` carries the stripped `[^id]` references in document
    order; each id keys into the frontmatter `sources:` registry (Frontmatter).  The
    result is the shared payload behind both `deck.sources` in cues.json and
    the document view's Sources list, so the frozen IR and the handout can
    never disagree about what a deck cites.

    A reference whose id has no registry entry is a parse-side defect (check
    28, spec: Error and warning taxonomy) — it is stripped and collected but never emitted here:
    there is no registry value to cite, and the deck already warns.
    """
    registry = talk.meta.get("sources")
    cited = []
    if isinstance(registry, dict):
        for rid in talk.footnote_ids:
            value = registry.get(rid)
            if value is None or not str(value).strip():
                continue
            cited.append({"id": rid, "source": str(value)})
    # An included file's own `cites:` entries count as cited by the talk, after
    # the footnoted ones, whether or not any prose carries a `[^id]` for them.
    cites = talk.meta.get("cites")
    if isinstance(cites, dict):
        seen = {c["id"] for c in cited}
        for rid in getattr(talk, "section_cite_ids", ()):
            value = cites.get(rid)
            if rid in seen or value is None or not str(value).strip():
                continue
            seen.add(rid)
            cited.append({"id": rid, "source": str(value)})
    return cited


# ---------------------------------------------------------------------------
# Media element HTML
# ---------------------------------------------------------------------------

DIM_OVERLAY = (
    '<div class="dim" style="opacity:{op}"></div>'
)


def live_host_html(ref: MediaRef, css_class: str = "slide-media") -> str:
    """The present-view host for a `type: live` card: a window capture.

    `getDisplayMedia` is secure-context only and always needs a user gesture
    (spec: docs/live-capture.md), so the markup ships an idle state with a
    start control, a surface the stream attaches to, and a status line that
    names the remedy when capture is unavailable.  The stream is attached to
    the surface and never torn down by slide changes, so visibility is a slide
    change and nothing else.

    The surface carries no `controls` and is not `loop`ed: a live stream has no
    end to loop and the presenter stops it from the deck's own control.
    """
    poster = ""
    if ref.poster:
        # same relative-path rule as file media: a published poster is
        # out-root-relative, and both views sit one level below the out root
        poster_src = ref.poster if Path(ref.poster).is_absolute() else "../" + ref.poster
        poster = (
            f'<img class="live-poster media-image" src="{html.escape(poster_src)}" '
            f'alt="{html.escape(ref.alt or ref.label)}">'
        )
    group_attr = (
        f' data-live-group="{html.escape(ref.group)}"' if ref.group else ""
    )
    return (
        f'<div class="{css_class} live-host" data-live-surface '
        f'data-live-state="idle" data-live-slug="{html.escape(ref.slug)}"{group_attr}>'
        f"{poster}"
        f'<video class="live-surface" muted playsinline aria-label="'
        f'{html.escape(ref.alt or ref.label)}"></video>'
        f'<div class="live-idle">'
        f'<p class="live-hint">Live window</p>'
        f'<button class="live-start" type="button">Share a window</button>'
        f'</div>'
        f'<div class="live-controls">'
        f'<span class="live-chip">sharing a window</span>'
        f'<button class="live-stop" type="button">Stop</button>'
        f'</div>'
        f'<p class="live-status" role="status"></p>'
        f'</div>'
    )


def shot_playback(ref: MediaRef, flags: dict) -> str:
    """The screen's playback: the shot's `playback=` over the card's
    `playback:`. On a pingpong card the file is the baked forward+reverse
    clip, so `playback=once` plays that once."""
    return flags.get("playback") or ref.playback


def shot_sound(ref: MediaRef, flags: dict) -> bool:
    """The screen's sound: the shot's `sound` / `sound=false` over the card's
    `sound:`."""
    if "sound" in flags:
        return flags["sound"] == "true"
    return bool(ref.sound)


def is_audio(ref: MediaRef) -> bool:
    """An audio card with its file: heard, not seen (card `type: audio`)."""
    return bool(ref.found and ref.file and not ref.live
                and Path(ref.file).suffix.lower() in AUDIO_EXTS)


def captions_attr(ref: MediaRef) -> str:
    """` data-captions='[[start, end, "text"], ...]'` for a slide's media with a
    card `captions:` file; the pager shows the cue under currentTime in the
    slide's .media-captions box (PAGER_JS)."""
    if not ref.captions:
        return ""
    return f' data-captions="{html.escape(json.dumps(ref.captions, ensure_ascii=False))}"'


CAPTIONS_BOX = '<div class="media-captions" aria-hidden="true"><span></span></div>'


def media_html(ref: MediaRef, shot_flags: dict | None = None, css_class: str = "figure-media",
               chain: str | None = None) -> str:
    """One resolved media element (image / video / live capture / placeholder).
    `chain` (a `continue` chain id) marks a slide video the pager hands on,
    still playing, to the next slide of the same chain."""
    flags = shot_flags or {}
    parts = []
    if ref.live:
        if "slide-media" in css_class.split():
            parts.append(live_host_html(ref, css_class=css_class))
        elif ref.poster:
            # document figure: the handout prints the still, never a live stream
            poster = ref.doc_file or ref.poster
            poster_src = poster if Path(poster).is_absolute() else "../" + poster
            parts.append(
                f'<img class="{css_class} media-image" src="{html.escape(poster_src)}" '
                f'alt="{html.escape(ref.alt or ref.label)}" loading="lazy">'
            )
        else:
            parts.append(
                f'<div class="{css_class} media-note" role="img" '
                f'aria-label="live capture: {html.escape(ref.slug)}">'
                f'<span class="ph-type">live window capture</span>'
                f'<span class="ph-note">shown live in the room; not printed in '
                f'the handout</span></div>'
            )
    elif ref.found and ref.file and ref.doc_file and "slide-media" not in css_class.split():
        # document figure: the handout carries a small JPEG, and a video is
        # only its still (a printed page cannot play it, and a black player
        # box is worse than a frame)
        parts.append(
            f'<img class="{css_class} media-image" src="{html.escape("../" + ref.doc_file)}" '
            f'alt="{html.escape(ref.alt or ref.label)}" loading="lazy">'
        )
    elif is_audio(ref):
        label = html.escape(ref.alt or ref.label)
        if "slide-media" in css_class.split():
            # heard, not seen: the zone around it is the picture (media_zone_html).
            # The pager plays it like a slide video (data-autoplay), inside the
            # keypress that changed slide, and stops it on leaving.
            playback = shot_playback(ref, flags)
            advance = "advance" in flags
            once = playback == "once" or advance
            src = html.escape(ref.file if Path(ref.file).is_absolute() else "../" + ref.file)
            attrs = ('preload="none" data-autoplay'
                     + ("" if once else " loop")
                     + (' data-playback="once"' if once else "")
                     + (" data-sound" if shot_sound(ref, flags) else " muted")
                     + (" data-advance" if advance else "")
                     + captions_attr(ref))
            parts.append(
                f'<audio class="media-audio" src="{src}" {attrs} aria-label="{label}"></audio>'
                f'<div class="audio-label" aria-hidden="true">&#9834; {label}</div>'
            )
        else:
            # a printed page cannot play it: a quiet tile naming it
            parts.append(
                f'<div class="{css_class} media-audio-tile" role="img" aria-label="{label}">'
                f'<span class="ph-type">&#9834; audio</span><span class="ph-slug">{label}</span></div>'
            )
    elif ref.found and ref.file:
        ext = Path(ref.file).suffix.lower()
        if ext in (".mp4", ".webm", ".mov", ".m4v"):
            src = html.escape(ref.file if Path(ref.file).is_absolute() else "../" + ref.file)
            # playback (card `playback:`): `once` drops `loop`, so the video
            # stops on its last frame; `pingpong` is a baked forward+reverse
            # file (mediaresolve.publish) that loops like any other
            # `advance` (shot flag): when the video ends, the pager moves to
            # the next screen. A video that loops never ends, so advance
            # implies once. A shot's `playback=` / `sound` override the card
            # for that screen (shot_playback / shot_sound).
            advance = "advance" in flags
            playback = shot_playback(ref, flags)
            loop = "" if playback == "once" or advance else " loop"
            once = ' data-playback="once"' if playback == "once" or advance else ""
            adv = " data-advance" if advance else ""
            # sound (card `sound: true`): drop `muted`. The pager's play()
            # runs inside the keypress that changed slide, which is the user
            # activation browsers want before they play audio; if one still
            # refuses, the pager falls back to muted (PAGER_JS).
            has_sound = shot_sound(ref, flags)
            muted = "" if has_sound else "muted"
            sound = " data-sound" if has_sound else ""
            if "slide-media" in css_class.split():
                # cinematic: plays muted when the slide is active, no native
                # controls bar (the big play button never belongs on a shot).
                # No `autoplay` and preload="none": the pager plays the active
                # slide's video and warms the next few (PAGER_JS warm()). With
                # autoplay + preload="auto" on every slide, a served deck asked
                # for every video at load (a deck with dozens of videos), each range
                # request held one of the browser's six connections to the
                # host, and the images queued behind them never loaded.
                attrs = f'{muted}{loop} playsinline preload="none" data-autoplay{once}{sound}{adv}'
                attrs += captions_attr(ref)
                if ref.doc_file:
                    # the handout's still of this video (card `still:`, shot
                    # `still=`): the still view (`?still`) shows it instead
                    attrs += f' data-still="{html.escape("../" + ref.doc_file)}"'
                if chain:
                    attrs += f' data-chain="{html.escape(chain)}"'
            else:
                # document figure: a reader clicks to play
                attrs = f'controls preload="metadata" {muted}{loop} playsinline{once}{sound}'
            parts.append(
                f'<video class="{css_class} media-video" src="{src}" {attrs} '
                f'aria-label="{html.escape(ref.alt or ref.label)}"></video>'
            )
        else:
            src = html.escape(ref.file if Path(ref.file).is_absolute() else "../" + ref.file)
            # slide media loads eagerly: hidden slides never enter the
            # viewport, so lazy images there would never fetch. Document
            # figures (all visible) may stay lazy.
            lazy = "" if "slide-media" in css_class.split() else ' loading="lazy"'
            parts.append(
                f'<img class="{css_class} media-image" src="{src}" '
                f'alt="{html.escape(ref.alt or ref.label)}"{lazy}>'
            )
    else:
        parts.append(
            f'<div class="{css_class} media-placeholder" role="img" '
            f'aria-label="media pending: {html.escape(ref.slug)}">'
            f'<span class="ph-slug">{html.escape(ref.slug)}</span>'
            f'<span class="ph-type">{html.escape(ref.type)} · {html.escape(ref.status)}</span>'
            f'<span class="ph-note">{html.escape(ref.reason)}</span>'
            f'</div>'
        )
    if flags.get("dim"):
        try:
            op = max(0.0, min(1.0, float(flags["dim"])))
        except ValueError:
            op = 0.0
        parts.append(DIM_OVERLAY.format(op=f"{op:.2f}"))
    return "".join(parts)


# `kb` values: `in` / `out` are slow sideways drifts over an oversized image;
# `zoom-top` is one slow push-in anchored at the top edge, then a hold (a title
# lettered near the top of the picture stays in frame).
KB_VALUES = ("in", "out", "zoom-top")


def media_fit(flags: dict) -> str:
    """How slide media fits the frame: "contain" (letterbox, never crop) or
    "cover" (fill, crop overflow). An explicit fit=contain / fit=cover wins.
    Otherwise contain is the default ( charts, documents and
    4:3 film were being cropped), except under `kb` drift, whose lens needs the
    picture to overfill the frame so an edge never shows. `fit=hero` is about
    text, not media, so it leaves the media at its default."""
    v = flags.get("fit")
    if v in ("contain", "cover"):
        return v
    return "cover" if flags.get("kb") in KB_VALUES else "contain"


def underlay_html(under: MediaRef, flags: dict) -> str:
    """The `under=` backdrop: a still picture that fills the under-stage, left
    sharp; `dim=` darkens it. It fits like any slide media (contain by default,
    `fit=cover` to fill)."""
    if not (under.found and under.file) or \
            Path(under.file).suffix.lower() not in (".png", ".jpg", ".jpeg", ".webp", ".gif", ".avif"):
        return ""
    src = html.escape(under.file if Path(under.file).is_absolute() else "../" + under.file)
    out = (f'<div class="underlay"><img class="underlay-media" src="{src}" '
           f'alt="" aria-hidden="true"></div>')
    if flags.get("dim"):
        try:
            op = max(0.0, min(1.0, float(flags["dim"])))
        except ValueError:
            op = 0.0
        out += DIM_OVERLAY.format(op=f"{op:.2f}")
    return out


# `under=` media are authored on a 1920x1080 stage: a video's pixel size says how
# much of the frame it takes, so a 1270x880 credits roll is 66% wide and 81% tall
STAGE_W, STAGE_H = 1920, 1080


def under_panel_style(ref: MediaRef, radius: float) -> str:
    style = []
    if radius:
        style.append(f"--frost-blur:{radius:g}px")
    size = None
    if ref.found and ref.origin and Path(ref.origin).suffix.lower() in VIDEO_EXTS:
        size = timing.probe_video_size(ref.origin)
    if size:
        style.append(f"width:{min(100.0, size[0] / STAGE_W * 100):.3f}%")
        style.append(f"height:{min(100.0, size[1] / STAGE_H * 100):.3f}%")
    return f' style="{";".join(style)}"' if style else ""


def under_blur(flags: dict) -> float:
    """`blur=` as a radius in px, clamped; 0 when absent or unreadable."""
    try:
        return max(0.0, min(float(BLUR_MAX), float(flags.get("blur") or 0)))
    except ValueError:
        return 0.0


def reveal_modes(flags: dict) -> set:
    """What a shot's `reveal` asks for: the parts of `reveal=list`, `off`,
    `timer` or a `+` join, and for a bare `reveal` (stored as `all`) every
    revealable thing the screen can hide. This is the one place a new
    revealable gets added: list it in REVEALABLES and the bare form covers it."""
    v = str(flags.get("reveal") or "")
    if v == talkparse.REVEAL_ALL:
        return set(REVEALABLES)
    return set(v.split("+"))


# The things a bare `reveal` reveals (which of them step, not in which order:
# the steps follow the order the elements are written on the screen). A new
# revealable opts in by being added here and to the pager's revealOf().
REVEALABLES = ("list", "quote", "timer")   # `source` is opt-in: not part of a bare `reveal`


def reveal_named(flags: dict) -> set:
    """Only what the author spelled out (`reveal=list+timer`): a bare `reveal`
    names nothing, so it never trips the warnings about a named part with
    nothing to act on."""
    v = str(flags.get("reveal") or "")
    return set() if v in ("", talkparse.REVEAL_ALL) else set(v.split("+"))


def reveal_is_bare(flags: dict) -> bool:
    return str(flags.get("reveal") or "") == talkparse.REVEAL_ALL


def reveal_list_block(screen: "Screen"):
    """The screen's first list of 2 or more items, or None."""
    return next((b for b in screen.blocks if b.kind == "list" and len(b.items) >= 2), None)


def reveal_quote_blocks(screen: "Screen") -> list:
    """The screen's quote blocks when there are two or more (each steps as one,
    its `~` citation with it), else none."""
    qs = [b for b in screen.blocks if b.kind == "quote"]
    return qs if len(qs) >= 2 else []


def screen_reveal_modes(screen: "Screen") -> set:
    """Every `reveal` part any shot of the screen asks for (a bare `reveal` asks
    for all of them)."""
    out = set()
    for sh in screen.shots:
        out |= reveal_modes(sh.flags)
    return out


def quote_source_block(screen: "Screen", q) -> Optional[object]:
    """The `~` citation block right under quote block `q`, or None."""
    for n, b in enumerate(screen.blocks):
        if b is q:
            nxt = screen.blocks[n + 1] if n + 1 < len(screen.blocks) else None
            if nxt is not None and nxt.kind == "quote-source" and nxt.text.strip():
                return nxt
            return None
    return None


def reveal_steps(screen: "Screen") -> list:
    """What steps, one press each, in document order, as (block, part) pairs:
    the first list (`list`, one step per item), each quote when there are two or
    more (`quote`), each quote's citation (`source`, shown on its own press
    after the quote when both step). Whichever the screen's reveal asks for and
    has."""
    modes = screen_reveal_modes(screen)
    out = []
    if "list" in modes:
        lst = reveal_list_block(screen)
        if lst is not None:
            out.append((lst, "list"))
    quotes = [b for b in screen.blocks if b.kind == "quote"]
    if "quote" in modes and len(quotes) >= 2:
        out.extend((q, "quote") for q in quotes)
    if "source" in modes:
        out.extend((q, "source") for q in quotes if quote_source_block(screen, q) is not None)
    order = {id(b): n for n, b in enumerate(screen.blocks)}
    # a quote before its own citation; otherwise document order
    return sorted(out, key=lambda e: (order[id(e[0])], e[1] == "source"))


def reveal_stepped(screen: "Screen") -> list:
    """The blocks that step, in document order (a quote appears twice when its
    citation steps separately)."""
    return [b for b, _ in reveal_steps(screen)]


def reveal_item_count(screen: "Screen") -> int:
    """Steps: one per list item (sub-points included, as list_html numbers
    them), one per quote, one per separately revealed citation."""
    return sum(len(b.items) if part == "list" else 1 for b, part in reveal_steps(screen))


def reveal_arrival(screen: "Screen") -> int:
    """Steps already showing when the screen opens: 1 when the first thing that
    steps is a list or quote that opens the screen, else 0 (a title comes first,
    or the first step is a citation, whose quote is already up)."""
    steps = reveal_steps(screen)
    if not steps or timer_first(screen):
        return 0
    blk, part = steps[0]
    first = next((b for b in screen.blocks if b.kind not in ("vo", "handout-heading")), None)
    return 1 if (part != "source" and first is blk) else 0


def clear_blocked(screen: "Screen") -> Optional[str]:
    """Why `clear` can do nothing on this screen (check 58), or None."""
    if screen.media_shot is None:
        return "the screen has no picture or video behind the text"
    if not onscreen_blocks(screen):
        return "the screen has no on-screen text"
    if screen.timer is not None:
        return "a countdown would fade out with the text"
    if reveal_steps(screen):
        return "the text appears by key press (reveal) and could fade before it is shown"
    return None


def has_revealable_list(screen: "Screen") -> bool:
    return reveal_list_block(screen) is not None


def has_revealable_quotes(screen: "Screen") -> bool:
    return bool(reveal_quote_blocks(screen))


def revealables_on(screen: "Screen") -> list:
    """The revealable things this screen actually has."""
    out = []
    if has_revealable_list(screen):
        out.append("list")
    if has_revealable_quotes(screen):
        out.append("quote")
    if screen.timer is not None and screen.timer_parent is None:
        out.append("timer")
    return out


def bare_reveal_empty(screen: "Screen") -> bool:
    """A bare `reveal` on a screen with nothing revealable on it (check 45)."""
    return (any(reveal_is_bare(sh.flags) for sh in screen.shots)
            and not revealables_on(screen))


def step_frames_html(frames: list, flags: dict, extra_class: str = "") -> str:
    """A stepped-image card's frames stacked in one `.step-stack`: frame 1 is
    up (`on`) in the markup, the pager moves `on` along them one next-press at
    a time.  Every frame is a plain slide image; the shot's `dim` is drawn once
    over the stack."""
    flags = {k: v for k, v in flags.items() if k != "dim"}
    out = []
    for n, fr in enumerate(frames, 1):
        el = media_html(fr, flags, css_class=f"slide-media step-frame{extra_class}")
        out.append(el.replace("<img ", f'<img data-frame="{n}" ', 1) if "<img " in el
                   else el.replace("<div ", f'<div data-frame="{n}" ', 1))
    out[0] = out[0].replace('class="', 'class="on ', 1)
    return f'<div class="step-stack">{"".join(out)}</div>'


def media_zone_html(ref: MediaRef, flags: dict, chain: str | None = None,
                    under: MediaRef | None = None,
                    frames: list | None = None) -> str:
    """Full-bleed media zone: media element + kb class + fit/dim + role/layout handling."""
    if under is not None and flags.get("layout") in ("piece", "duo", "titled", "split"):
        under = None          # a framed object has no full-bleed ground to put a backdrop on (check 32)
    if is_audio(ref):
        # audio has no picture of its own: the `under=` backdrop if there is
        # one (fitted and dimmed as usual), else plain black
        audio = media_html(ref, flags, css_class="slide-media")
        if under is not None:
            stage = "under-stage" + (" fill" if flags.get("fit") == "cover" else "")
            return (f'<div class="media-zone under audio"><div class="{stage}">'
                    f'{underlay_html(under, flags)}</div>{audio}</div>')
        return f'<div class="media-zone audio">{audio}</div>'
    if under is not None:
        # the shot's own media (a video with a transparent ground) lies over the
        # backdrop, so it takes no kb drift and no dim of its own: dim belongs to
        # the backdrop, or it would darken the very text it is there to protect
        media_flags = {k: v for k, v in flags.items()
                       if k not in ("dim", "kb", "layout", "under", "blur")}
        media = media_html(ref, media_flags, css_class="slide-media", chain=chain)
        radius = under_blur(flags)
        # the media takes its own share of the frame (its pixel size against the
        # 1920x1080 stage), placed by `anchor=`; `blur=` frosts a soft-edged panel
        # behind exactly that box, so a credits roll shorter than the frame leaves
        # the top of the picture (a title) untouched
        anchor = flags.get("anchor") if flags.get("anchor") in ("top", "bottom") else "center"
        panel = f"under-panel anchor-{anchor}" + (" frosted" if radius else "")
        stage = "under-stage" + (" fill" if flags.get("fit") == "cover" else "")
        return (f'<div class="media-zone under"><div class="{stage}">'
                f'{underlay_html(under, flags)}'
                f'<div class="{panel}"{under_panel_style(ref, radius)}>{media}</div>'
                f'</div></div>')
    # Layout flags come from `layout=` (replaces flat piece/duo); read from flags.
    layout_name = flags.get("layout")
    piece = " piece" if layout_name == "piece" else ""
    duo = flags.get("duo")
    # For backward compat, if `layout=duo` or `layout=piece` set directly:
    if layout_name == "duo":
        duo = True  # treat as presence
    duo_cls = ""
    if layout_name == "titled":
        piece = " piece"
    if layout_name == "duo" or (layout_name == "piece" and not piece):
        # duo implies piece (same layering rule as before)
        if not piece:
            piece = " piece"
    # layout=duo puts the object on the right, beside the text column (themes:
    # "object right by default"); it used to fall into the left branch, which
    # laid the picture over the text.
    if layout_name == "duo":
        duo_cls = " duo"
    elif isinstance(duo, str) and duo == "left":
        duo_cls = " duo-left"
    elif duo is not None and not isinstance(duo, bool):
        duo_cls = " duo"
    # Role-driven rendering: stat payloads render as screen objects; lower/credits
    # as overlays. The yaml-backed vocabulary keeps this deterministic.
    if ref.live:
        # a capture is live: Ken Burns drift and a dim scrim both fight it,
        # so a live screen takes neither (fit and layout still apply)
        media_flags = {k: v for k, v in flags.items()
                       if k not in ("dim", "kb", "layout")}
        kbcls = ""
    else:
        framed = bool(piece) or layout_name == "split"      # a framed or split object takes no dim or kb (check 8)
        media_flags = {k: v for k, v in flags.items() if k != "dim" and k not in ("layout",)} if framed else flags
        kbcls = f" kb-{flags['kb']}" if flags.get("kb") in KB_VALUES and layout_name != "split" else ""
    if frames:
        # stepped images: one stack of frames; camera drift would have to run
        # on every frame in step, so a stepped screen takes no kb
        media = step_frames_html(frames, media_flags)
        if media_flags.get("dim"):
            try:
                op = max(0.0, min(1.0, float(media_flags["dim"])))
            except ValueError:
                op = 0.0
            media += DIM_OVERLAY.format(op=f"{op:.2f}")
        kbcls = ""
    else:
        media = media_html(ref, media_flags, css_class=f"slide-media{kbcls}", chain=chain)
    if kbcls and not piece:
        # camera drift: the lens moves over an oversized, already-rasterized
        # picture — the IMAGE is the animated layer (its texture is the
        # full overscan), the lens only clips. No per-frame sampling, and
        # an edge can never surface because the texture exceeds the clip.
        media = f'<div class="kb-lens">{media}</div>'
    # a piece is always contained by its own CSS, so it takes no fit class
    fit = " fit" if media_fit(flags) == "contain" and not piece else ""
    titled_cls = " titled" if layout_name == "titled" else ""
    split_cls = ""
    if layout_name == "split":
        # the right-hand pane: edge to edge, so it fills (cover) unless the shot
        # says fit=contain; the default contain of other layouts would letterbox it
        split_cls = " split"
        fit = " fit" if flags.get("fit") == "contain" else ""
        if fit and not ref.live and ref.found:
            # a contained picture meets its pane without a seam: the pane takes
            # the picture's own corner colour (the slide's text half is untouched)
            pane_bg = corner_colour(ref.origin or ref.file)
            if pane_bg:
                return (f'<div class="media-zone{fit}{piece}{duo_cls}{titled_cls}{split_cls}" '
                        f'style="background:{pane_bg}">{media}</div>')
    return f'<div class="media-zone{fit}{piece}{duo_cls}{titled_cls}{split_cls}">{media}</div>'


# ---------------------------------------------------------------------------
# PRESENT view (owned pager: no external engine, one self-contained file)
# ---------------------------------------------------------------------------

PAGER_JS = """
(function () {
  "use strict";
  var slides = Array.prototype.slice.call(
    document.querySelectorAll(".animatic-slide"));
  // Still view (`present/index.html?still#N`, for screenshots: the contact
  // sheet): no media loads or plays. A slide video becomes its handout still
  // (card `still:`, shot `still=`); one with no still stays a stopped video
  // that loads only its first frame; audio never starts. A headless
  // screenshot waits for its virtual-time budget, and pending media fetches
  // hold virtual time still, so a playing or buffering video can stall it.
  if (/(?:^\\?|&)still(?:=|&|$)/.test(location.search)) {
    document.documentElement.classList.add("animatic-still");
    var sv = document.querySelectorAll("video.media-video, audio");
    for (var svi = 0; svi < sv.length; svi++) {
      var mv = sv[svi];
      var still = mv.getAttribute("data-still");
      if (still && mv.tagName === "VIDEO") {
        var im = document.createElement("img");
        im.className = mv.className.replace(/\\bmedia-video\\b/, "media-image");
        im.src = still;
        im.alt = mv.getAttribute("aria-label") || "";
        mv.parentNode.replaceChild(im, mv);
        continue;
      }
      mv.removeAttribute("data-autoplay");
      mv.removeAttribute("autoplay");
      mv.preload = mv.tagName === "VIDEO" ? "metadata" : "none";
      try { mv.pause(); } catch (err) { /* never break nav */ }
    }
  }
  var panel = document.getElementById("notes-panel");
  var fill = document.getElementById("progress-fill");
  var curEl = document.getElementById("slide-cur");
  var totalEl = document.getElementById("slide-total");
  var cur = 0;
  var lastCur = -1;
  // Modules that cannot own the single onChange slot register here instead
  // (the presenter window wants every arrival; the live module owns onChange).
  var listeners = [];
  var stepListeners = [];
  // fired after next() arrives on a new slide (never for prev, a hash change,
  // a jump or a return): the one place "the talk advanced" is true
  var nextListeners = [];
  // stepped slides (reveal=list, stepped-image cards): stepAt[i] is slide i's step.
  var stepAt = [];
  // quick select (docs/quick-select.md): the shelf sits after the talk, as
  // slides with data-quick="<section>".  Paging stays inside the talk (the main
  // slides) or inside one shelf section; only jump() crosses between them.
  var secOf = slides.map(function (s) { return s.getAttribute("data-quick"); });
  var mainCount = slides.length;
  for (var q = 0; q < slides.length; q++) {
    if (secOf[q] !== null) { mainCount = q; break; }
  }
  // [lo, hi] of the region slide i belongs to: the talk, or its shelf section
  function loOf(i) {
    if (i < mainCount) return 0;
    while (i > mainCount && secOf[i - 1] === secOf[i]) i--;
    return i;
  }
  function hiOf(i) {
    if (i < mainCount) return mainCount - 1;
    while (i + 1 < slides.length && secOf[i + 1] === secOf[i]) i++;
    return i;
  }
  var saved = null;        // {index, step}: where Esc returns to (the first jump's)
  // A --watch rebuild reloads the page; keep the way back across it (per tab).
  var SAVED_KEY = "animatic-return:" + location.pathname;
  function keepSaved() {
    try {
      if (saved) sessionStorage.setItem(SAVED_KEY, JSON.stringify(saved));
      else sessionStorage.removeItem(SAVED_KEY);
    } catch (err) {}
  }
  try {
    var kept = JSON.parse(sessionStorage.getItem(SAVED_KEY) || "null");
    if (kept && kept.index >= 0 && kept.index < mainCount) saved = kept;
  } catch (err) {}
  var moveKind = "nav";    // "jump" | "return" | "nav", readable from onChange listeners
  totalEl.textContent = String(mainCount);

  // The stepping on slide i, or null when it has none.  Two things step, in
  // lockstep, on one counter k: a stepped-image card's frames (`.step-stack`,
  // frame min(k, n)) and a `reveal=list` list's items (item count min(k, m)).
  // `start` is k on arrival: 1 for images alone (frame 1), else the list's own
  // arrival (1 when it opens the slide, 0 when a title comes first, where frame
  // 1 is already up and press 1 brings bullet 1).  `total` is the larger count.
  function revealOf(i) {
    var sl = slides[i];
    if (!sl) return null;
    var st = sl.querySelector(".step-stack");
    var l = sl.querySelector("[data-reveal]");
    var tr = sl.querySelector("[data-timer-reveal]");
    if (!st && !l && !tr) return null;
    var imgs = st ? st.querySelectorAll("[data-frame]").length : 0;
    var items = l ? sl.querySelectorAll("li[data-step], .quote-block[data-step], .quote-source[data-step]").length : 0;
    // `reveal=timer` adds one last step after the others: the press that shows
    // the countdown and starts it. A slide with only a timer opens at step 0.
    // Document order: a timer written above the list (data-timer-reveal="first")
    // takes the first press, and the list and the images follow it one press
    // later; otherwise the timer is the last step.
    var first = !!(tr && tr.getAttribute("data-timer-reveal") === "first");
    return {
      start: first ? 0 : (l ? (parseInt(l.getAttribute("data-reveal"), 10) || 0) : (st ? 1 : 0)),
      total: Math.max(imgs, items) + (tr ? 1 : 0),
      imgs: imgs,
      items: items,
      timer: !!tr,
      timerFirst: first
    };
  }
  function getStep(i) {
    var r = revealOf(i);
    if (!r) return 0;
    return stepAt[i] === undefined ? r.start : stepAt[i];
  }
  function applyStep(i) {
    var r = revealOf(i);
    if (!r) return;
    var k = getStep(i);
    // kl: the step as the list and the images see it (a first timer takes press 1)
    var kl = r.timerFirst ? k - 1 : k;
    var lis = slides[i].querySelectorAll("li[data-step], .quote-block[data-step], .quote-source[data-step]");
    for (var n = 0; n < lis.length; n++) {
      lis[n].classList.toggle("pending", n + 1 > kl);
    }
    // the frame on top is frame k; the one before it stays up under it, so a
    // crossfade never dips to the ground
    var tp = slides[i].querySelector("[data-timer-reveal]");
    if (tp) tp.classList.toggle("pending", r.timerFirst ? k < 1 : k < r.total);
    var frames = slides[i].querySelectorAll(".step-stack [data-frame]");
    var f = Math.max(1, Math.min(frames.length, kl));
    for (var j = 0; j < frames.length; j++) {
      frames[j].classList.toggle("on", j + 1 === f);
      frames[j].classList.toggle("prior", j + 1 === f - 1);
    }
  }
  function setHash() {
    var r = revealOf(cur);
    var k = getStep(cur);
    history.replaceState(null, "", "#" + (cur + 1) + (r && k > r.start ? "." + k : ""));
  }

  // NEXT marks in a notes container: `done` presses are behind us, so mark j is
  // "done" (j < done), "up" (the very next press) or untouched (still to come).
  function markNexts(root, done) {
    var m = root.querySelectorAll(".next-mark");
    for (var j = 0; j < m.length; j++) {
      m[j].classList.toggle("done", j < done);
      m[j].classList.toggle("up", j === done);
    }
  }
  function pressesDone(i) {
    var r = revealOf(i);
    return r ? Math.max(0, getStep(i) - r.start) : 0;
  }

  function notesFor(i) {
    var aside = slides[i].querySelector(".notes");
    // notes HTML is builder-escaped (inline_md) static local output, safe
    return aside ? aside.innerHTML : "";
  }

  // `clear=N`: every arrival shows the text again and starts its wait over,
  // also on a slide you return to while it is still held with its text gone.
  function restartClear(slide) {
    if (!slide.classList.contains("clears")) return;
    slide.classList.remove("clears");
    void slide.offsetWidth;
    slide.classList.add("clears");
  }

  function restartMotion(slide) {
    // Ken Burns drift is a CSS animation on the kb image (compositor
    // thread, translate only). Restart it fresh on every arrival so each
    // visit begins in phase.
    var els = slide.querySelectorAll(".kb-lens .kb-in, .kb-lens .kb-out, .kb-lens .kb-zoom-top");
    for (var i = 0; i < els.length; i++) {
      var el = els[i];
      el.style.animation = "none";
      void el.offsetWidth;   // force reflow so the restart takes
      el.style.animation = "";
    }
    // a play-once video (or audio) starts from the top on every arrival, then holds
    // its last frame (it carries no `loop`)
    var once = slide.querySelectorAll('[data-playback="once"]');
    for (var j = 0; j < once.length; j++) {
      try { once[j].currentTime = 0; } catch (err) { /* not yet seekable */ }
    }
  }

  // the slide you just left stays up, at the opacity it had, under the one fading
  // in (so the colour never dips to the ground), then is dropped. Quick paging
  // is safe: each held slide has its own timer, and a slide you return to is
  // released at once and fades up from where it was.
  // Held slides stack by when they were left (newest on top), not by their
  // place in the deck: with one shared z-index the later slide in the DOM wins,
  // which going BACK put the slide left two presses ago over the one just left.
  var HOLD_MS = 700;
  var holdSeq = 0, holding = 0;
  function dropHold(el) {
    if (el._holdT) { clearTimeout(el._holdT); el._holdT = null; }
    if (el.classList.contains("leaving") && --holding === 0) holdSeq = 0;
    el.classList.remove("leaving");
    el.style.opacity = "";
    el.style.zIndex = "";
  }
  function hold(el) {
    if (el.classList.contains("leaving")) return;
    var o = getComputedStyle(el).opacity;
    el.style.opacity = o;
    el.style.zIndex = String(++holdSeq);
    holding++;
    el.classList.add("leaving");
    el._holdT = setTimeout(function () { dropHold(el); }, HOLD_MS);
  }

  function render() {
    if (cur !== lastCur && slides[lastCur]) {
      hold(slides[lastCur]);
    }
    // a slide you come back to while it is still held fades up from the
    // opacity it was left at (not a jump to full): pin that opacity inline
    // while it turns active, then release it so the transition runs.
    var resume = slides[cur].classList.contains("leaving") ? slides[cur].style.opacity : null;
    dropHold(slides[cur]);
    if (resume !== null) slides[cur].style.opacity = resume;
    for (var i = 0; i < slides.length; i++) {
      if (i === cur) { slides[i].classList.add("active"); }
      else { slides[i].classList.remove("active"); }
      // a slide you are not on is back at its start step (so the presenter's
      // next-up preview shows it as it will open)
      if (i !== cur) delete stepAt[i];
      applyStep(i);
    }
    if (resume !== null) {
      void slides[cur].offsetWidth;   // commit the pinned opacity, then let it fade up
      slides[cur].style.opacity = "";
    }
    if (cur !== lastCur) {
      restartClear(slides[cur]);
      var carried = carryChain(slides[lastCur], slides[cur]);
      lastCur = cur;
      if (!carried) restartMotion(slides[cur]);
    }
    // on the shelf the counter and the bar hold the place the talk is at
    var shown = cur < mainCount ? cur : (saved ? saved.index : mainCount - 1);
    if (fill) fill.style.width = ((shown + 1) / Math.max(1, mainCount) * 100) + "%";
    if (curEl) curEl.textContent = String(shown + 1);
    if (panel && panel.classList.contains("open")) { panel.innerHTML = notesFor(cur); markNexts(panel, pressesDone(cur)); }
    if (window.animatic && typeof window.animatic.onChange === "function") {
      try { window.animatic.onChange(cur); } catch (err) { /* never break nav */ }
    }
    for (var li = 0; li < listeners.length; li++) {
      try { listeners[li](cur); } catch (err) { /* never break nav */ }
    }
    // warm before play: a load() after play() would abort that play
    warmAround(cur);
    // autoplay the active slide's video; pause everything else
    for (var i = 0; i < slides.length; i++) {
      var v = slides[i].querySelector("[data-autoplay]");
      if (v) {
        if (i === cur) { playVideo(v); }
        else { v.pause(); }
      }
    }
  }

  // Quotes that overflow their slide shrink until they fit (a long quote's
  // size class is only an estimate from its length). Hidden slides are still
  // laid out, so every slide is measured up front, and again on resize and
  // once web fonts have loaded. The size is set in em, so it scales with the
  // stage. A short quote (a one-line prompt, a type-in) is never the thing
  // that overflows: shrinking it alone would leave it small beside text that
  // did not shrink, so such a slide is left to fitBodies, which scales evenly.
  function fitQuotes() {
    for (var i = 0; i < slides.length; i++) {
      var body = slides[i].querySelector(".screen-body");
      var q = body && body.querySelector(".quote-block:not(.quote-short) blockquote");
      if (!q) continue;
      q.style.fontSize = "";
      var base = parseFloat(getComputedStyle(q).fontSize);
      var parent = parseFloat(getComputedStyle(q.parentNode).fontSize) || 1;
      var scale = 1;
      while (body.scrollHeight > body.clientHeight + 1 && scale > 0.4) {
        scale -= 0.05;
        q.style.fontSize = (base * scale / parent).toFixed(3) + "em";
      }
      // still overflowing at the floor: something else on the slide is too
      // tall, so the quote goes back to its own size
      if (body.scrollHeight > body.clientHeight + 1) q.style.fontSize = "";
    }
  }
  // Any other slide whose text overflows shrinks its text a little (the
  // screen's size is not known when the deck is built). Only the text scales:
  // the slide body's font size, which every heading, list and stat is sized
  // from in em; media and layout boxes are in vw/% and do not move. The floor
  // is deliberately close to full size: this is for small adjustments, and a
  // slide that still does not fit at the floor is left at the floor and marked
  // data-fit="floor" (with a console warning) for the author to shorten. A
  // slide that fits is never touched. Hero text (text-fit) sizes itself.
  var FIT_FLOOR = 0.75, FIT_STEP = 0.02;
  // A fenced block (.code-block) wraps its long lines under a hanging indent,
  // so width never shrinks the text: only height decides the size.
  function codeBlocks(sl) { return sl.querySelectorAll(".code-block, .quote-block"); }
  // On a slide with a fenced block the content must also stay inside the
  // body's padding, so a block sized to the last pixel never touches the edge.
  // `pad` forces the padding check on a hero list, stat or table as well.
  // A corner timer's plate floats over the slide: text must not run into it,
  // whether or not it is showing yet (a reveal=timer plate is only hidden).
  // Only the plate's own rectangle matters: every line of text is tested
  // against it, so the rest of the width stays usable.
  var TIMER_GAP = 0.2;   // clearance kept around the plate, in em of the text
  function hitsTimer(sl, body) {
    var plate = sl.querySelector(".timer-corner");
    if (!plate) return false;
    var pr = plate.getBoundingClientRect();
    var gap = parseFloat(getComputedStyle(body).fontSize) * TIMER_GAP;
    var walker = document.createTreeWalker(body, NodeFilter.SHOW_TEXT, null);
    var range = document.createRange(), n;
    while ((n = walker.nextNode())) {
      if (!/\\S/.test(n.nodeValue) || plate.contains(n)) continue;
      range.selectNodeContents(n);
      var rs = range.getClientRects();
      for (var i = 0; i < rs.length; i++) {
        var q = rs[i];
        if (q.right > pr.left - gap && q.left < pr.right + gap &&
            q.bottom > pr.top - gap && q.top < pr.bottom + gap) return true;
      }
    }
    return false;
  }
  // First choice for text under the plate: wrap it. Any line of a block that
  // runs into the plate's rectangle makes that block (list item, paragraph,
  // heading, quote) narrower, so its words wrap before the plate and only
  // that block gets taller. Repeats because a wrapped block moves what is
  // below it. A block too narrow to be worth it (under 8em) is left to
  // shrinking, then lifting.
  function textRectsHit(sl, body, fn) {
    var plate = sl.querySelector(".timer-corner");
    if (!plate) return;
    var pr = plate.getBoundingClientRect();
    var gap = parseFloat(getComputedStyle(body).fontSize) * TIMER_GAP;
    var walker = document.createTreeWalker(body, NodeFilter.SHOW_TEXT, null);
    var range = document.createRange(), n;
    while ((n = walker.nextNode())) {
      if (!/\\S/.test(n.nodeValue) || plate.contains(n)) continue;
      range.selectNodeContents(n);
      var rs = range.getClientRects();
      for (var i = 0; i < rs.length; i++) {
        var q = rs[i];
        if (q.right > pr.left - gap && q.left < pr.right + gap &&
            q.bottom > pr.top - gap && q.top < pr.bottom + gap) { fn(n, q, pr, gap); break; }
      }
    }
  }
  function unwrapForTimer(body) {
    var done = body.querySelectorAll("[data-timer-wrap]");
    for (var i = 0; i < done.length; i++) {
      done[i].style.maxWidth = "";
      done[i].style.textWrap = "";
      done[i].removeAttribute("data-timer-wrap");
    }
  }
  function wrapAroundTimer(sl, body) {
    if (!sl.querySelector(".timer-corner")) return;
    // One block per pass, the lowest one that reaches the plate: wrapping it
    // makes the (centred) text taller and moves everything above it up and
    // out of the plate's way, so the blocks above often need no wrap at all.
    for (var pass = 0; pass < 8; pass++) {
      var pick = null, pickBottom = -1;
      textRectsHit(sl, body, function (node, q, pr, gap) {
        var el = node.parentNode && node.parentNode.closest &&
          node.parentNode.closest("li, p, h1, h2, h3, h4, h5, h6, blockquote");
        if (!el || !body.contains(el)) return;
        var box = el.getBoundingClientRect();
        var avail = pr.left - gap - box.left;
        var em = parseFloat(getComputedStyle(el).fontSize) || 16;
        if (avail < em * 8 || avail >= box.width - 1) return;
        if (q.bottom > pickBottom) { pick = { el: el, avail: avail, em: em }; pickBottom = q.bottom; }
      });
      if (!pick) break;
      // in em of the block itself, not px: a presenter preview is a clone drawn
      // at another scale, and em keeps the wrap proportional there
      pick.el.style.maxWidth = (pick.avail / pick.em).toFixed(3) + "em";
      pick.el.style.textWrap = "balance";   // no one-word last line
      pick.el.setAttribute("data-timer-wrap", "");
    }
  }
  // Last resort when shrinking to the floor still leaves text under the plate:
  // raise the text's bottom edge to the plate's top (the body's bottom padding
  // grows to match), so the text sits above it instead of beneath it.
  function liftFromTimer(sl, body) {
    var plate = sl.querySelector(".timer-corner");
    if (!plate || !hitsTimer(sl, body)) return false;
    var gap = parseFloat(getComputedStyle(body).fontSize) * TIMER_GAP;
    var need = body.getBoundingClientRect().bottom - plate.getBoundingClientRect().top + gap;
    if (need <= parseFloat(getComputedStyle(body).paddingBottom)) return false;
    // em of the body (see wrapAroundTimer: a preview clone scales em, not px)
    body.style.paddingBottom = (need / (parseFloat(getComputedStyle(body).fontSize) || 16)).toFixed(3) + "em";
    return true;
  }
  function overflows(sl, body, pad) {
    if (body.scrollHeight > body.clientHeight + 1) return true;
    // layout=cols: a column cell is only as wide as its share, so a word that
    // does not fit it (a narrow window, a long term) makes the text shrink
    var cells = body.querySelectorAll("[data-cols] > li");
    for (var c = 0; c < cells.length; c++) {
      if (cells[c].scrollWidth > cells[c].clientWidth + 1) return true;
    }
    if (hitsTimer(sl, body)) return true;
    // The content must also stay off the slide's edge. A centred column
    // overflows into its top and bottom padding before scrollHeight trips (the
    // title ends up against the frame), so this holds on every slide. A slide
    // with a fence or a hero block (`pad`) keeps the whole padding clear; any
    // other may use half of it (a timer's line box can graze the line with no
    // glyph near the edge, and its digits do not shrink with the text).
    // Floating things (a corner timer's plate) are not in the flow, and a
    // hidden one (a private timer) has no box: both are left out.
    var r = body.getBoundingClientRect(), cs = getComputedStyle(body);
    var give = (pad || codeBlocks(sl).length) ? 1 : 0.5;
    var top = r.top + parseFloat(cs.paddingTop) * give, bot = r.bottom - parseFloat(cs.paddingBottom) * give;
    for (var k = 0; k < body.children.length; k++) {
      var ccs = getComputedStyle(body.children[k]);
      if (ccs.position === "absolute" || ccs.position === "fixed" || ccs.display === "none") continue;
      var c = body.children[k].getBoundingClientRect();
      if (!c.width && !c.height) continue;   // not rendered: a box at 0,0 is not text
      if (c.top < top - 1 || c.bottom > bot + 1) return true;
    }
    return false;
  }
  // Lists written one after another on a centred slide share a left edge.
  // Each list is centred on its own width, so a short list under a long one
  // would sit indented. A run of lists all take the widest one's width; a
  // list after a layout=cols grid starts its text where the grid's left column
  // does. Widths change with the text size, so every fit step calls this.
  function alignLists(body) {
    var kids = body.children, runs = [], run = [];
    for (var k = 0; k <= kids.length; k++) {
      var el = kids[k];
      if (el && /^(UL|OL)$/.test(el.tagName)) {
        el.style.minWidth = el.style.alignSelf = el.style.paddingLeft = "";
        run.push(el);
        continue;
      }
      if (run.length > 1) runs.push(run);
      run = [];
    }
    if (!runs.length || getComputedStyle(body).alignItems !== "center") return;
    runs.forEach(function (lists) {
      var grid = lists.filter(function (l) { return l.hasAttribute("data-cols"); })[0];
      if (grid) {
        var cell = grid.querySelector(":scope > li");
        if (!cell) return;
        var left = cell.getBoundingClientRect().left;
        lists.forEach(function (l) {
          var item = l !== grid && l.querySelector(":scope > li");
          if (!item) return;
          var fs = parseFloat(getComputedStyle(l).fontSize) || 16;
          l.style.alignSelf = "stretch";
          var pad = parseFloat(getComputedStyle(l).paddingLeft) + left - item.getBoundingClientRect().left;
          if (pad > 0) l.style.paddingLeft = (pad / fs).toFixed(3) + "em";
        });
        return;
      }
      var w = Math.max.apply(null, lists.map(function (l) { return l.getBoundingClientRect().width; }));
      lists.forEach(function (l) {
        var fs = parseFloat(getComputedStyle(l).fontSize) || 16;
        l.style.minWidth = (w / fs).toFixed(3) + "em";
      });
    });
  }
  function fitBodies() {
    for (var i = 0; i < slides.length; i++) {
      var sl = slides[i];
      var body = sl.querySelector(".screen-body");
      if (!body || sl.classList.contains("text-fit")) continue;
      body.style.paddingBottom = "";
      sl.removeAttribute("data-fit");
      // one size step: set the text size, then wrap again from scratch (what
      // reaches the plate depends on the size, so wraps made at a larger size
      // must not outlive it)
      var setScale = function (sc) {
        body.style.fontSize = sc === 1 ? "" : sc.toFixed(2) + "em";
        alignLists(body);
        unwrapForTimer(body);
        wrapAroundTimer(sl, body);
      };
      setScale(1);
      if (!overflows(sl, body)) continue;
      var scale = 1;
      while (overflows(sl, body) && scale > FIT_FLOOR + 1e-6) {
        scale = Math.max(FIT_FLOOR, scale - FIT_STEP);
        setScale(scale);
      }
      // still under the plate at the floor: raise the text above it (it can
      // only get here at the floor, so there is nothing left to shrink)
      liftFromTimer(sl, body);
      if (overflows(sl, body)) {
        sl.setAttribute("data-fit", "floor");
        if (window.console) console.warn("animatic: " + sl.id + " still overflows at " + FIT_FLOOR * 100 + "% text; shorten it");
      } else {
        sl.setAttribute("data-fit", scale.toFixed(2));
      }
    }
  }
  // fit=hero with a fenced block, a quote, a list, a stat or a table: that
  // block takes the biggest size at which the whole slide still fits, between
  // the 75% floor and 300% of its normal size, by height alone (long lines
  // wrap). The title sizes itself (hero text, stepping down beside a list or
  // table, see the themes), and only the block scales. A slide still too tall at the floor is
  // marked data-fit="floor", as above.
  var HERO_CODE_MAX = 3, HERO_TITLE_ROOM = 1.5;
  var HERO_BLOCKS = ".code-block, .quote-block, :scope > ul, :scope > ol, " +
    ":scope > .stat, :scope > .md-table, :scope > .paraphrase-block";
  function fitHeroCode() {
    for (var i = 0; i < slides.length; i++) {
      var sl = slides[i];
      var body = sl.querySelector(".screen-body");
      var blocks = body && sl.classList.contains("text-fit") ?
        Array.prototype.slice.call(body.querySelectorAll(HERO_BLOCKS)) : [];
      if (!blocks.length) continue;
      // short code spans stay whole (hero-nowrap) while the block can keep
      // its normal size or grow; if that would shrink it, they wrap again
      var nowrap = !!body.querySelector("li code, blockquote code");
      sl.classList.toggle("hero-nowrap", nowrap);
      sl.classList.remove("hero-title-down");   // a refit starts from the hero title
      var got = fitHeroSlide(sl, body, blocks, nowrap);
      if (nowrap && (got === "floor" || got < 1)) {
        sl.classList.remove("hero-nowrap");
        got = fitHeroSlide(sl, body, blocks, false);
      }
      // a hero title that leaves the block under HERO_TITLE_ROOM of its
      // normal size steps down to a heading (as it always does beside a list):
      // the block is the hero. Kept only if the block comes out bigger.
      if (sl.querySelector(".slide-title") && (got === "floor" || got < HERO_TITLE_ROOM)) {
        sl.classList.add("hero-title-down");
        var wide = sl.classList.contains("hero-nowrap");
        var down = fitHeroSlide(sl, body, blocks, wide);
        if (down !== "floor" && (got === "floor" || down > got + 0.05)) got = down;
        else { sl.classList.remove("hero-title-down"); got = fitHeroSlide(sl, body, blocks, wide); }
      }
      if (got === "floor") {
        sl.setAttribute("data-fit", "floor");
        if (window.console) console.warn("animatic: " + sl.id + " still overflows at " + FIT_FLOOR * 100 + "% text; shorten it");
      } else {
        sl.setAttribute("data-fit", got.toFixed(2));
      }
    }
  }
  // one fit of a hero slide: the scale it settled at, or "floor"
  function fitHeroSlide(sl, body, blocks, wide) {
    // every hero block on the slide scales by the same factor, so stacked
    // quotes (or a list beside a quote) keep their sizes relative to each other
    var bases = [], parents = [];
    blocks.forEach(function (pre) {
      var bq = pre.querySelector("blockquote");
      if (bq) bq.style.fontSize = "";   // fitQuotes may have shrunk it
      pre.style.fontSize = "";
    });
    blocks.forEach(function (pre) {
      bases.push(parseFloat(getComputedStyle(pre).fontSize));
      parents.push(parseFloat(getComputedStyle(pre.parentNode).fontSize) || 1);
    });
    sl.removeAttribute("data-fit");
    body.style.paddingBottom = "";
    var set = function (sc) {
      blocks.forEach(function (pre, k) {
        pre.style.fontSize = (bases[k] * sc / parents[k]).toFixed(3) + "em";
      });
      alignLists(body);
    };
    // with unbreakable spans a line can run wider than its block: that is
    // an overflow too (a wrapping block never does)
    // (as a flex item the block widens to its longest line rather than
    // overflowing, so measure it against the body's content box)
    var tooWide = function () {
      if (!wide) return false;
      var r = body.getBoundingClientRect(), cs = getComputedStyle(body);
      var left = r.left + parseFloat(cs.paddingLeft), right = r.right - parseFloat(cs.paddingRight);
      return blocks.some(function (b) {
        var q = b.getBoundingClientRect();
        return q.left < left - 1 || q.right > right + 1 || b.scrollWidth > b.clientWidth + 1;
      });
    };
    var fits = function () { return !overflows(sl, body, true) && !tooWide(); };
    var scale = 1;
    if (fits()) {
      var lo = 1, hi = HERO_CODE_MAX;
      set(hi);
      if (fits()) { lo = hi; }
      else {
        for (var n = 0; n < 12; n++) {
          var mid = (lo + hi) / 2;
          set(mid);
          if (fits()) lo = mid; else hi = mid;
        }
      }
      scale = lo;
      set(scale);
    } else {
      while (!fits() && scale > FIT_FLOOR + 1e-6) {
        scale = Math.max(FIT_FLOOR, scale - FIT_STEP);
        set(scale);
      }
      if (!fits() && liftFromTimer(sl, body) && fits()) {
        // clear of the plate once the text sits above it
      } else if (!fits()) {
        return "floor";
      }
    }
    return scale;
  }
  function fitAll() { fitQuotes(); fitBodies(); fitHeroCode(); }
  fitAll();
  window.addEventListener("resize", fitAll);
  if (document.fonts && document.fonts.ready) document.fonts.ready.then(fitAll);

  // `continue` shots: slides whose videos share a data-chain show one clip.
  // Moving between two of them swaps the <video> elements, so the one that is
  // playing lands in the new slide and carries on (a move in one step does
  // not pause it); the idle one takes its place in the old slide. Each slide
  // keeps its own classes (fit / kb). Returns true when a video was carried.
  function carryChain(from, to) {
    if (!from || !to || from === to) return false;
    var a = from.querySelector("video[data-chain]");
    var b = to.querySelector("video[data-chain]");
    if (!a || !b || a.getAttribute("data-chain") !== b.getAttribute("data-chain")) return false;
    var ca = a.className, cb = b.className;
    var mark = document.createComment("");
    b.parentNode.replaceChild(mark, b);
    a.parentNode.replaceChild(b, a);
    mark.parentNode.replaceChild(a, mark);
    a.className = cb; b.className = ca;
    return true;
  }

  // `advance` (shot flag): a slide video that plays to its end moves the
  // deck on. Only while its slide is still current: a presenter who has
  // already moved (or gone back) is never overridden.
  (function () {
    var advs = document.querySelectorAll("[data-advance]");
    for (var a = 0; a < advs.length; a++) {
      advs[a].addEventListener("ended", function (e) {
        if (slides[cur] && slides[cur].contains(e.target) && cur < hiOf(cur)) next();
      });
    }
  })();

  // A `sound` video that the browser will not start with audio (autoplay
  // policy: the deck window has had no click or key since it loaded, which is
  // also the case when every move comes from the presenter window) plays muted
  // rather than not at all. The mute is for THIS attempt only: every arrival
  // tries unmuted first, so one early refusal does not silence the clip for
  // the rest of the talk.
  function playVideo(v) {
    if (v.hasAttribute("data-sound")) v.muted = false;
    var p = v.play();
    if (!p || !p.catch) return;
    p.catch(function (err) {
      if (!err) return;
      if (err.name === "NotAllowedError" && !v.muted) {
        v.muted = true;
        var q = v.play(); if (q && q.catch) q.catch(function () {});
        toast("sound blocked by the browser: click once in the deck window, then press R");
      } else if (err.name === "AbortError") {
        // the load was restarted under the play (a warm or reload); play again
        // once the new load can, if this slide is still the one on screen
        v.addEventListener("canplay", function () {
          if (slides[cur] && slides[cur].contains(v)) {
            var q2 = v.play(); if (q2 && q2.catch) q2.catch(function () {});
          }
        }, { once: true });
      }
    });
  }

  // Slide videos are built preload="none" (media_html): nothing loads until
  // the slide is near. warm(i) switches slide i's videos to preload="auto"
  // and starts the load once; the media panel (`m`) calls it for every slide.
  var WARM_AHEAD = 3;      // the next few slides, whatever they hold
  var WARM_VIDEOS = 2;     // plus the next few slides that carry a video
  var KEEP_BEHIND = 2;     // slides behind the current one keep their buffer
  function hasVideo(i) { return !!slides[i].querySelector("[data-autoplay]"); }

  // Warm what is about to be needed and let go of what has been passed. A
  // deck of cards with a long clip six slides ahead still gets that clip warm
  // in time (the video look-ahead counts video slides, not slides), and a clip
  // far behind gives its buffer back so a whole talk never holds every video
  // in memory at once (Firefox and a screen capture both feel that). A video
  // the media panel's Load all pinned is never released.
  function warmAround(c) {
    var w, found = 0, lo = loOf(c), hi = hiOf(c);
    for (w = c; w <= hi; w++) {
      if (w <= c + WARM_AHEAD) { warm(w); if (w > c && hasVideo(w)) found++; continue; }
      if (found >= WARM_VIDEOS) break;
      if (hasVideo(w)) { warm(w); found++; }
    }
    // the look-ahead above stops at the edge of the talk or of the shelf
    // section, and everything outside the region gives its buffer back, except
    // the slide a jump will return to (it would restart its video)
    for (w = 0; w < slides.length; w++) {
      if (w >= lo && w <= hi) { if (w < c - KEEP_BEHIND) release(w); }
      else if (!(saved && w === saved.index)) release(w);
    }
  }
  function release(i) {
    var vids = slides[i].querySelectorAll("[data-autoplay][data-warmed]");
    for (var j = 0; j < vids.length; j++) {
      var v = vids[j];
      // a chained clip is carried between slides, so it is never "behind"
      if (v.hasAttribute("data-pinned") || v.hasAttribute("data-chain")) continue;
      v.removeAttribute("data-warmed");
      v.preload = "none";
      v.pause();
      try { v.load(); } catch (err) { /* never break nav */ }
    }
  }

  // A video the browser cancelled before any data arrived (Firefox shows
  // NS_BINDING_ABORTED) sits at readyState 0 and does nothing. If the slide on
  // screen has one, ask again.
  setInterval(function () {
    var s = slides[cur];
    if (!s) return;
    var v = s.querySelector("[data-autoplay]");
    if (!v || v.error || v.readyState !== 0 || v.networkState === 2) return;
    if (!v.hasAttribute("data-warmed")) { warm(cur); return; }
    try { v.load(); } catch (err) { /* never break nav */ }
    playVideo(v);
  }, 3000);

  function warm(i) {
    var s = slides[i];
    if (!s) return;
    var vids = s.querySelectorAll("[data-autoplay]");
    for (var j = 0; j < vids.length; j++) {
      var v = vids[j];
      if (v.hasAttribute("data-warmed")) continue;
      v.setAttribute("data-warmed", "");
      v.preload = "auto";
      // a video that has not fetched anything yet needs load() to pick up
      // the new preload; one already playing or buffering is left alone
      if (v.readyState === 0 && v.networkState !== 2) {
        try { v.load(); } catch (err) { /* never break nav */ }
      }
    }
  }

  // `r`: force-load the media of the slide on screen. A video that sits at
  // nothing (a cancelled request, a stalled connection) is dropped and fetched
  // again from the top, and a failed image is re-requested past the cache.
  var toastEl = null, toastTimer = null;
  function toast(msg) {
    if (!toastEl) {
      toastEl = document.createElement("div");
      toastEl.setAttribute("style", "position:fixed;left:50%;bottom:1.2em;" +
        "transform:translateX(-50%);padding:.35em .9em;border-radius:.4em;" +
        "background:rgba(0,0,0,.75);color:#fff;font:14px system-ui,sans-serif;" +
        "z-index:99999;pointer-events:none;opacity:0;transition:opacity .2s");
      document.body.appendChild(toastEl);
    }
    toastEl.textContent = msg;
    toastEl.style.opacity = "1";
    clearTimeout(toastTimer);
    toastTimer = setTimeout(function () { toastEl.style.opacity = "0"; }, 1800);
  }
  function reloadMedia() {
    var s = slides[cur];
    if (!s) return;
    var vids = s.querySelectorAll("video.media-video, audio.media-audio"), n = 0, k;
    // First cancel every other slide's in-flight preload: a browser allows only
    // a few connections to one host, and a server that cannot stop a transfer
    // early (no Range) keeps them all busy, so this slide's request would just
    // queue behind them. They warm again once this slide is under way.
    for (k = 0; k < slides.length; k++) { if (k !== cur) release(k); }
    for (k = 0; k < vids.length; k++) {
      var v = vids[k];
      v.setAttribute("data-warmed", "");
      v.removeAttribute("data-stalled");
      v.preload = "auto";
      try { v.pause(); v.load(); } catch (err) { /* never break nav */ }
      if (v.hasAttribute("data-autoplay")) playVideo(v);
      n++;
    }
    var imgs = s.querySelectorAll("img.media-image");
    for (k = 0; k < imgs.length; k++) {
      var im = imgs[k];
      if (im.complete && im.naturalWidth > 0) continue;
      var u = im.getAttribute("src").replace(/[?&]r=\\d+$/, "");
      im.setAttribute("src", u + (u.indexOf("?") < 0 ? "?" : "&") + "r=" + Date.now());
      n++;
    }
    toast(n ? "reloading " + n + " media on this slide" : "no media on this slide");
    setTimeout(function () { warmAround(cur); }, 2500);
  }

  // Captions (card `captions:`, an .srt/.vtt the build turned into
  // data-captions): while the media plays, its slide's .media-captions box
  // shows the cue under currentTime (lyrics over a song). Every animation
  // frame while playing, so a line lands on its word, not up to 250 ms late
  // as timeupdate alone would; timeupdate/seeked still cover a paused seek.
  (function () {
    var els = document.querySelectorAll("[data-captions]");
    for (var ci = 0; ci < els.length; ci++) (function (m) {
      var cues;
      try { cues = JSON.parse(m.getAttribute("data-captions")); } catch (err) { return; }
      var shown = null, raf = 0;
      function box() {
        // looked up each time: a chained clip moves to the next slide
        var s = m.closest(".animatic-slide");
        return s ? s.querySelector(".media-captions span") : null;
      }
      function update() {
        var t = m.currentTime, txt = "";
        for (var k = 0; k < cues.length; k++) {
          if (t >= cues[k][0] && t < cues[k][1]) { txt = cues[k][2]; break; }
        }
        if (txt === shown) return;
        var b = box();
        if (b) { b.textContent = txt; shown = txt; }
      }
      function tick() { update(); raf = m.paused ? 0 : requestAnimationFrame(tick); }
      m.addEventListener("play", function () { if (!raf) raf = requestAnimationFrame(tick); });
      m.addEventListener("timeupdate", update);
      m.addEventListener("seeked", update);
      m.addEventListener("ended", update);
      m.addEventListener("emptied", function () {
        shown = null; var b = box(); if (b) b.textContent = "";
      });
    })(els[ci]);
  })();

  function go(i, updateHash, step) {
    // An index that is not a finite number (a cue id, undefined, NaN) is not a
    // destination.  Ignore it instead of letting cur become NaN: the pager
    // would strip `active` from every slide before restartMotion threw, so the
    // deck went blank and every later next()/prev() stayed NaN until a reload.
    var n = Number(i);
    if (!isFinite(n)) return;
    cur = Math.max(0, Math.min(slides.length - 1, Math.floor(n)));
    var r = revealOf(cur);
    if (r && step !== undefined && step !== null) {
      stepAt[cur] = Math.max(r.start, Math.min(r.total, step));
    } else {
      delete stepAt[cur];
    }
    render();
    if (updateHash !== false) setHash();
  }
  // next/prev move through a reveal list one item at a time, then on to the
  // neighbouring slide. Going back into a revealed slide lands fully shown.
  function stepped() {
    applyStep(cur);
    setHash();
    if (panel.classList.contains("open")) { panel.innerHTML = notesFor(cur); markNexts(panel, pressesDone(cur)); }
    for (var si = 0; si < stepListeners.length; si++) {
      try { stepListeners[si](cur, getStep(cur)); } catch (err) { /* never break nav */ }
    }
  }
  function next() {
    var r = revealOf(cur);
    if (r && getStep(cur) < r.total) { stepAt[cur] = getStep(cur) + 1; stepped(); }
    else if (cur < hiOf(cur)) {
      go(cur + 1);
      for (var ni = 0; ni < nextListeners.length; ni++) {
        try { nextListeners[ni](cur); } catch (err) { /* never break nav */ }
      }
    }
  }
  function prev() {
    var r = revealOf(cur);
    if (r && getStep(cur) > r.start) { stepAt[cur] = getStep(cur) - 1; stepped(); return; }
    if (cur > 0 && cur <= loOf(cur)) return;     // the edge of a shelf section
    // back into a slide lands with everything shown except a revealed timer,
    // which is always waiting for its own press (hidden, not started)
    // (a timer that comes first has nothing before its press to land on: the start)
    go(cur - 1, true, landStep(cur - 1));
  }

  function toggleNotes() {
    if (!panel) return;
    panel.classList.toggle("open");
    if (panel.classList.contains("open")) { panel.innerHTML = notesFor(cur); markNexts(panel, pressesDone(cur)); }
  }

  function fromHash() {
    var m = /^#(\\d+)(?:\\.(\\d+))?$/.exec(location.hash);
    if (m) {
      var n = parseInt(m[1], 10) - 1;
      if (n >= 0 && n < slides.length) {
        go(n, false, m[2] === undefined ? undefined : parseInt(m[2], 10));
      }
    }
  }

  var nextBtn = document.getElementById("next-slide");
  var prevBtn = document.getElementById("prev-slide");
  if (nextBtn) nextBtn.addEventListener("click", next);
  if (prevBtn) prevBtn.addEventListener("click", prev);

  // Tiny public surface for the modules that live beside the pager (live
  // capture reads the current slide to gate its sinks; the hookup panel jumps
  // between demo slides; the presenter window pushes state on every arrival).
  // Additive: nothing here changes pager behaviour, and a listener throwing
  // cannot break navigation. `onChange` stays single-slot (the live module
  // owns it); `addOnChange` is the fan-out for everyone else.
  // A jump lands fully revealed, by the rule prev() uses when it backs into a
  // slide: every item shown, a revealed timer waiting for its own press.
  // A revealed timer whose countdown is continued below it (`[timer]`) and is
  // already running lands with everything shown: coming back to it never stops
  // the room's clock (spec: Timer screens, "Continued timers").
  function landStep(i) {
    var t = revealOf(i);
    if (t && t.timer && window.animatic && window.animatic.timer
        && window.animatic.timer.running(i)) return t.total;
    return t ? (t.timer ? (t.timerFirst ? t.start : t.total - 1) : t.total) : undefined;
  }
  // The first jump from the talk saves where it left; later jumps keep that, so
  // several questions in a row still return to one place.  Stepping around with
  // the normal keys afterwards does not clear it.
  function jump(i) {
    var n = Math.floor(Number(i));
    if (!isFinite(n) || n < 0 || n >= slides.length) return false;
    if (saved === null && cur < mainCount) { saved = { index: cur, step: getStep(cur) }; keepSaved(); }
    moveKind = "jump";
    go(n, true, landStep(n));
    moveKind = "nav";
    return true;
  }
  function returnFromJump() {
    // On a shelf screen with nothing saved (a reload or a #N link landed here,
    // so no jump ever happened) Esc still has to lead somewhere: the talk's
    // last screen.
    if (saved === null) {
      if (cur < mainCount || mainCount < 1) return false;
      moveKind = "return";
      go(mainCount - 1, true, landStep(mainCount - 1));
      moveKind = "nav";
      return true;
    }
    var s = saved;
    saved = null;
    keepSaved();
    moveKind = "return";
    go(s.index, true, s.step);
    moveKind = "nav";
    return true;
  }

  window.animatic = {
    go: go, next: next, prev: prev, warm: warm, reloadMedia: reloadMedia,
    jump: jump, returnFromJump: returnFromJump,
    // go to slide i the way Back lands on it (no saved place, unlike jump)
    land: function (i) { go(i, true, landStep(i)); },
    // the talk's own screen count; total() adds the shelf
    count: function () { return mainCount; },
    total: function () { return slides.length; },
    bounds: function (i) { return [loOf(i), hiOf(i)]; },
    jumped: function () { return saved !== null; },
    returnTo: function () { return saved === null ? null : saved.index; },
    moveKind: function () { return moveKind; },
    current: function () { return cur; },
    step: function () { return getStep(cur); },
    pressesDone: function () { return pressesDone(cur); },
    steps: function () { var r = revealOf(cur); return r ? r.total : 0; },
    stepImages: function () { var r = revealOf(cur); return r ? r.imgs : 0; },
    addOnStep: function (fn) {
      if (typeof fn === "function") stepListeners.push(fn);
    },
    addOnNext: function (fn) {
      if (typeof fn === "function") nextListeners.push(fn);
    },
    onChange: null,
    addOnChange: function (fn) {
      if (typeof fn === "function") listeners.push(fn);
    }
  };

  document.addEventListener("keydown", function (e) {
    if (e.metaKey || e.ctrlKey || e.altKey) return;
    switch (e.key) {
      case "ArrowRight": case "ArrowDown": case "PageDown":
      case " ": e.preventDefault(); next(); break;
      case "ArrowLeft": case "ArrowUp": case "PageUp":
        e.preventDefault(); prev(); break;
      case "Home": e.preventDefault(); go(loOf(cur)); break;
      case "End": e.preventDefault(); go(hiOf(cur)); break;
      // 'n' = notes in THIS window (a one-screen room); 's' = the second
      // window with the speaker UI, which PRESENTER_JS binds (below).
      case "n": case "N": toggleNotes(); break;
      case "r": case "R": reloadMedia(); break;
      // Esc: the notes panel first, then back from a jump (not while another
      // panel is open: its own Esc handler, which runs after this one, closes it)
      case "Escape":
        if (panel && panel.classList.contains("open")) panel.classList.remove("open");
        else if (!document.querySelector(".hookup-panel.open, .debug-panel.open, .media-panel.open")) returnFromJump();
        break;
    }
  });
  window.addEventListener("hashchange", fromHash);

  // basic swipe (tablets / touch surfaces)
  var x0 = null;
  document.addEventListener("pointerdown", function (e) { x0 = e.clientX; });
  document.addEventListener("pointerup", function (e) {
    if (x0 === null) return;
    var dx = e.clientX - x0;
    x0 = null;
    if (Math.abs(dx) > 60) { if (dx < 0) next(); else prev(); }
  });

  fromHash();
  render();
})();
"""


WAYPOINT_JS = r"""
(function () {
  "use strict";
  // Waypoints (docs/waypoints.md): publish one word when the talk reaches a
  // marked screen.  Shipped only in a build that was given the token, so every
  // other build has none of this.  The config below is {url, token, words},
  // words being {"<slide index>": "<word>"}.
  var CFG = __WAYPOINT_CFG__;
  var A = window.animatic;
  if (!A || !CFG || !CFG.words) return;
  var TIMEOUT_MS = 3000, RETRY_MS = 500;
  var idxs = Object.keys(CFG.words).map(Number).sort(function (a, b) { return a - b; });
  var hw = -1;                   // slide index of the last word published
  var st = { word: null, status: null, at: null };   // status: pending | ok | fail
  var listeners = [];
  var seq = 0, ctrl = null, retryTimer = null;

  function changed() {
    for (var i = 0; i < listeners.length; i++) {
      try { listeners[i](); } catch (err) { /* never break nav */ }
    }
  }

  // One word, one POST, a 3 s timeout, one retry.  Asynchronous throughout:
  // nothing here is awaited by paging.  A newer publish cancels an older one
  // still in flight, so a slow old response cannot change the status. A request
  // that has already left can still reach the service late: `w` corrects that.
  function publish(idx) {
    var word = CFG.words[String(idx)];
    if (word === undefined) return false;
    hw = idx;
    var mine = ++seq;
    if (ctrl) { try { ctrl.abort(); } catch (err) {} ctrl = null; }
    if (retryTimer) { clearTimeout(retryTimer); retryTimer = null; }
    st = { word: word, status: "pending", at: null };
    changed();
    function finish(ok) {
      if (mine !== seq) return;
      st = { word: word, status: ok ? "ok" : "fail", at: Date.now() };
      changed();
    }
    function attempt(n) {
      if (mine !== seq) return;
      var settled = false, c = null, timer = null;
      function done(ok) {
        if (settled || mine !== seq) return;
        settled = true;
        clearTimeout(timer);
        if (ok) { finish(true); return; }
        if (n < 2) { retryTimer = setTimeout(function () { retryTimer = null; attempt(2); }, RETRY_MS); }
        else finish(false);
      }
      try {
        c = typeof AbortController === "function" ? new AbortController() : null;
        ctrl = c;
        timer = setTimeout(function () {
          if (c) { try { c.abort(); } catch (err) {} }
          done(false);
        }, TIMEOUT_MS);
        fetch(CFG.url, {
          method: "POST", mode: "cors", credentials: "omit", cache: "no-store",
          headers: { "Authorization": "Bearer " + CFG.token, "Content-Type": "text/plain" },
          body: word, signal: c ? c.signal : undefined
        }).then(function (r) { done(!!r.ok); }, function () { done(false); });
      } catch (err) { done(false); }
    }
    attempt(1);
    return true;
  }

  // The latest word at or before the slide the talk is on (the saved slide
  // while a quick-select jump is out).
  function resend() {
    var at = A.current();
    if (at >= A.count()) at = A.returnTo() === null ? A.count() - 1 : A.returnTo();
    var found = -1;
    for (var k = 0; k < idxs.length; k++) if (idxs[k] <= at) found = idxs[k];
    if (found < 0) return false;
    return publish(found);
  }

  // Only next() arriving on a marked screen advances the talk.  prev, a hash
  // change, jump() and returnFromJump() never reach here, and a next() pressed
  // while a jump is out is not the talk advancing either.
  A.addOnNext(function (i) {
    if (A.jumped() || A.moveKind() !== "nav") return;
    if (CFG.words[String(i)] !== undefined && i > hw) publish(i);
  });

  document.addEventListener("keydown", function (e) {
    if (e.metaKey || e.ctrlKey || e.altKey) return;
    if ((e.key === "w" || e.key === "W") && !e.repeat) resend();
  });

  A.waypoint = {
    state: function () { return { enabled: true, word: st.word, status: st.status, at: st.at }; },
    resend: resend,
    addOnChange: function (fn) { if (typeof fn === "function") listeners.push(fn); }
  };

  // Opened at screen 1 with no hash: this is a fresh run, so say `start`.  A
  // reload mid-talk has a hash and publishes nothing.
  if (!location.hash && A.current() === 0 && CFG.words["0"] !== undefined) publish(0);
})();
"""


TIMER_JS = r"""
(function () {
  "use strict";
  // Countdown timers (`[Timer: 8:00]` in screen text; spec: Timer screens).
  // A timer starts the first time its slide is shown in THIS window, then runs
  // on a wall-clock end time (Date.now), never a tick counter, so a throttled
  // tab or a slow frame cannot drift. It keeps running while the presenter is
  // on another slide. Nothing is persisted: a reload starts every timer over.
  // The presenter window gets the state ({mode, endAt, left, duration}) and
  // does its own arithmetic from the same wall clock.
  var A = window.animatic;
  if (!A) return;
  var slides = Array.prototype.slice.call(document.querySelectorAll(".animatic-slide"));
  var st = {};            // slide index -> timer state, once started
  var listeners = [];
  var MIN = 60000;

  function plateOf(i) {
    return slides[i] ? slides[i].querySelector(".timer-plate") : null;
  }
  // A continuation (`[timer]`, data-timer-from) shows the countdown of the slide
  // it continues: state lives under that slide's index, the group's key.
  function key(i) {
    var p = plateOf(i), f = p ? p.getAttribute("data-timer-from") : null;
    return f === null ? i : (parseInt(f, 10) || 0);
  }
  // the slide whose continued countdown covers slide i (its span, through the
  // last continuation, is data-timer-span on the parent's plate), or -1
  function groupOf(i) {
    for (var k = i; k >= 0; k--) {
      if (!plateOf(k)) continue;
      var g = key(k), gp = plateOf(g);
      var end = gp ? gp.getAttribute("data-timer-span") : null;
      return end !== null && parseInt(end, 10) >= i ? g : -1;
    }
    return -1;
  }
  function dur(i) {
    var p = plateOf(i);
    return p ? (parseInt(p.getAttribute("data-timer"), 10) || 0) * 1000 : 0;
  }
  function two(n) { return (n < 10 ? "0" : "") + n; }
  function fmt(sec) {
    var h = Math.floor(sec / 3600), m = Math.floor((sec % 3600) / 60), s = sec % 60;
    return h ? h + ":" + two(m) + ":" + two(s) : m + ":" + two(s);
  }
  // ms left (negative once over); paused and idle states hold their own value
  function leftOf(t, now) { return t.mode === "running" ? t.endAt - now : t.left; }
  // what the digits say: whole seconds rounded up while time remains, then
  // "0:00" for the first second after zero, then "+m:ss" counting up
  function textOf(rem) {
    if (rem > 0) return fmt(Math.ceil(rem / 1000));
    var over = Math.floor(-rem / 1000);
    return over === 0 ? "0:00" : "+" + fmt(over);
  }
  function setDigits(el, text) {
    if (el.getAttribute("data-text") === text) return;
    el.setAttribute("data-text", text);
    el.textContent = "";
    for (var k = 0; k < text.length; k++) {
      var c = document.createElement("span");
      var ch = text.charAt(k);
      c.className = ch === ":" ? "c" : ch === "+" ? "sg" : "d";
      c.textContent = ch;
      el.appendChild(c);
    }
  }
  function paintPlate(p, text, mode, zero) {
    var d = p.querySelector(".timer-digits");
    if (d) setDigits(d, text);
    p.classList.toggle("is-paused", mode === "paused");
    p.classList.toggle("is-zero", !!zero);
    var lab = p.querySelector(".timer-state");
    var want = mode === "paused" ? "paused" : zero ? "over time" : "";
    if (lab && lab.textContent !== want) lab.textContent = want;
  }
  function pulse(p) {
    p.classList.remove("pulse");
    void p.offsetWidth;
    p.classList.add("pulse");
    p.addEventListener("animationend", function () { p.classList.remove("pulse"); }, { once: true });
  }
  function paint(i, now) {
    var t = st[key(i)], p = plateOf(i);
    if (!t || !p) return;
    var rem = leftOf(t, now);
    paintPlate(p, textOf(rem), t.mode, rem <= 0);
  }
  function emit() {
    for (var k = 0; k < listeners.length; k++) {
      try { listeners[k](); } catch (err) { /* never break the timer */ }
    }
  }

  function begin(i) {
    var d = dur(i);
    st[i] = { mode: "running", endAt: Date.now() + d, left: d, dur: d, zeroed: false };
    paint(i, Date.now());
    emit();
  }
  // `reveal=timer`: the plate carries data-timer-reveal. It is hidden and
  // stopped until the slide's last step (the press that reveals it) and starts
  // then, never on arrival. Anything short of that step, including coming back
  // to the slide or stepping back from it, puts it back to hidden and unstarted.
  function armed(i) {
    var p = plateOf(i);
    return !!(p && p.hasAttribute("data-timer-reveal"));
  }
  function arrive(i, fresh) {
    var p = plateOf(i);
    if (!p) return;
    var k = key(i);
    if (k !== i) {
      // a continuation: the group's clock, started here if nothing started it
      if (!st[k]) begin(k);
      paint(i, Date.now());
      return;
    }
    if (fresh && armed(i) && st[i] && p.hasAttribute("data-timer-span") && i === A.current()) {
      // a running group's revealed parent, reached by a move that did not land
      // on the revealed step (a hash, a plain go): show it, never stop it
      var r0 = A.steps(), need0 = p.getAttribute("data-timer-reveal") === "first" ? 1 : r0;
      if (A.step() < need0 && A.land) { A.land(i); return; }
    }
    if (armed(i)) {
      var p0 = plateOf(i);
      var need = p0.getAttribute("data-timer-reveal") === "first" ? 1 : A.steps();
      if (i === A.current() && A.step() >= need) {
        if (!st[i]) begin(i); else paint(i, Date.now());
      } else {
        if (st[i]) { delete st[i]; emit(); }
        paintPlate(p, fmt(dur(i) / 1000), "idle", false);
        p.classList.remove("pulse");
      }
      return;
    }
    if (st[i]) { paint(i, Date.now()); return; }
    begin(i);
  }

  // the repaint loop only reads the clock: the time is never counted here
  function tick() {
    var now = Date.now(), cur = A.current();
    for (var sk in st) {
      var t = st[sk], rem = leftOf(t, now);
      if (rem > 0) { t.zeroed = false; }
      else if (!t.zeroed) {
        t.zeroed = true;
        // the soft pulse is for a zero the room can see
        if (t.mode === "running" && Number(sk) === key(cur) && plateOf(cur)) {
          paint(cur, now); pulse(plateOf(cur));
        }
      }
    }
    paint(cur, now);
  }

  function command(cmd) {
    var i = A.current();
    if (cmd === "home") {
      // `j`: back to the slide that started the countdown this slide is part of
      var g = groupOf(i);
      if (g < 0 || g === i || !A.land) return false;
      A.land(g);
      return true;
    }
    var t = st[key(i)];
    if (!t) return false;
    var now = Date.now();
    if (cmd === "pause") {
      if (t.mode === "running") { t.left = t.endAt - now; t.mode = "paused"; }
      else { t.endAt = now + t.left; t.mode = "running"; }
    } else if (cmd === "reset") {
      t.mode = "running"; t.endAt = now + t.dur; t.left = t.dur; t.zeroed = false;
    } else if (cmd === "add" || cmd === "sub") {
      var dlt = cmd === "add" ? MIN : -MIN;
      if (t.mode === "running") t.endAt += dlt; else t.left += dlt;
    } else return false;
    paint(i, now);
    emit();
    return true;
  }

  // Restart the whole talk: every timer goes back to unstarted (plates show
  // their full duration), then the current slide's timer starts fresh.
  function resetAll() {
    st = {};
    for (var k = 0; k < slides.length; k++) {
      var p = plateOf(k);
      if (!p) continue;
      paintPlate(p, fmt(dur(k) / 1000), "idle", false);
      p.classList.remove("pulse");
    }
    arrive(A.current());
    emit();
  }

  function state() {
    var i = A.current(), t = plateOf(i) ? st[key(i)] : null;
    if (!t) return null;
    // `home`: this slide continues a countdown started elsewhere (`j` goes back)
    return { mode: t.mode, endAt: t.endAt, left: t.left, duration: t.dur,
             home: groupOf(i) >= 0 && groupOf(i) !== i };
  }

  // A revealed timer on this slide still waiting for its press: its length and
  // how many next-presses away that is (1 = the very next one). The presenter
  // window shows it, since the slide itself shows nothing yet.
  function pending() {
    var i = A.current(), p = plateOf(i);
    if (!armed(i) || st[key(i)]) return null;
    var need = p.getAttribute("data-timer-reveal") === "first" ? 1 : A.steps();
    var presses = need - A.step();
    return presses > 0 ? { duration: dur(i), presses: presses } : null;
  }

  // A preview (the presenter's clone of a slide) never runs: put its plate
  // back to the full duration, whatever the deck's own copy says right now.
  function freshen(root) {
    var ps = root.querySelectorAll(".timer-plate");
    for (var k = 0; k < ps.length; k++) {
      var d = (parseInt(ps[k].getAttribute("data-timer"), 10) || 0);
      paintPlate(ps[k], fmt(d), "idle", false);
      ps[k].classList.remove("pulse");
    }
  }

  A.timer = {
    state: state, pending: pending, command: command, freshen: freshen,
    resetAll: resetAll,
    // a started countdown that is continued below (`[timer]`): the pager lands
    // on it revealed; a lone timer keeps the old reset-on-return rule
    running: function (i) {
      var p = plateOf(i);
      return !!(st[i] && p && p.hasAttribute("data-timer-span"));
    },
    addOnChange: function (fn) { if (typeof fn === "function") listeners.push(fn); }
  };
  A.addOnChange(function (i) { arrive(i, true); });
  if (A.addOnStep) A.addOnStep(function (i) { arrive(i); });
  document.addEventListener("keydown", function (e) {
    if (e.metaKey || e.ctrlKey || e.altKey) return;
    var cmd = null;
    switch (e.key) {
      case "p": case "P": cmd = "pause"; break;
      case "0": cmd = "reset"; break;
      case "+": case "=": cmd = "add"; break;
      case "-": case "_": cmd = "sub"; break;
      case "j": case "J": cmd = "home"; break;
    }
    if (cmd && command(cmd)) e.preventDefault();
  });
  window.setInterval(tick, 200);
  document.addEventListener("visibilitychange", function () { if (!document.hidden) tick(); });
  arrive(A.current());
})();
"""


LIVE_JS = r"""
(function () {
  "use strict";
  // Live window capture (card `type: live`, spec: docs/live-capture.md).
  //
  // Two properties this module is built around:
  //  1. One capture SESSION per key (a card's `live_group`, else its slug).
  //     Hosts sharing a group share one stream, so several demo slides can
  //     show the same window with a single picker.
  //  2. The session is not the sink. Frames are only pulled while a <video> is
  //     attached to the stream, so every host detaches when its slide is not
  //     active and re-attaches on arrival. The session (and the permission)
  //     survive that, so re-attaching costs nothing and never re-prompts.
  var hosts = Array.prototype.slice.call(
    document.querySelectorAll("[data-live-surface]"));
  if (!hosts.length) return;

  var supportsCapture = !!(navigator.mediaDevices &&
    typeof navigator.mediaDevices.getDisplayMedia === "function");
  var secure = window.isSecureContext;
  var panel = document.getElementById("hookup-panel");
  var rowsEl = document.getElementById("hookup-rows");
  var slides = Array.prototype.slice.call(
    document.querySelectorAll(".animatic-slide"));

  var sessions = {};   // key -> { stream: MediaStream, label: string }
  var byKey = {};      // key -> [host, ...]

  function keyOf(host) {
    return host.getAttribute("data-live-group") ||
           host.getAttribute("data-live-slug");
  }
  function videoOf(host) { return host.querySelector("video.live-surface"); }
  function state(host, s) { host.setAttribute("data-live-state", s); }
  function status(host, msg) {
    var el = host.querySelector(".live-status");
    if (el) el.textContent = msg || "";
  }
  // A capture can die two ways. `ended` is final (stop sharing, and some
  // platforms' response to the window closing). `mute` is Firefox's response to
  // a captured window going away and it CAN recover, so it must never delete
  // the session: it surfaces a stalled state that hands the control back
  // without throwing away a session that might come back.
  function isEnded(session) {
    if (!session || !session.track) return false;
    try { return session.track.readyState === "ended"; } catch (err) { return false; }
  }
  function isStalled(session) {
    if (!session || !session.track) return false;
    try { return session.track.muted === true; } catch (err) { return false; }
  }
  function slideIndexOf(host) {
    var section = host.closest ? host.closest(".animatic-slide") : null;
    return section ? slides.indexOf(section) : -1;
  }
  function isActive(host) {
    var section = host.closest ? host.closest(".animatic-slide") : null;
    return !!(section && section.classList.contains("active"));
  }

  function attach(host) {
    var session = sessions[keyOf(host)];
    var video = videoOf(host);
    if (!session || !video) return;
    if (video.srcObject !== session.stream) video.srcObject = session.stream;
    status(host, "");
    fitFrame(host);
    if (video.readyState === 0 || !video.videoWidth) {
      video.addEventListener("loadedmetadata", function () { fitFrame(host); }, { once: true });
    }
    var p = video.play();
    if (p && p.catch) p.catch(function () {});
    state(host, "live");
  }

  // The frame must hug the PICTURE, not the zone. A `piece` box is inset from
  // the stage and shaped by the viewport, so a capture of any other shape gets
  // `object-fit: contain` bars inside it — and because the border is drawn on
  // the element, the frame outlined the bars: the "side and top bars" the deck
  // appeared to have on a shared window. Publishing the stream's real ratio and
  // letting the host take it removes the letterbox entirely.
  function fitFrame(host) {
    var video = videoOf(host);
    if (!video || !video.videoWidth || !video.videoHeight) return;
    var ratio = video.videoWidth / video.videoHeight;
    host.style.setProperty("--live-ratio", ratio.toFixed(4));
    host.setAttribute("data-live-ratio", "");
  }

  // A shared window can be resized mid-talk (or the capture switched to another
  // window), and the frame has to follow it rather than keep the first shape.
  window.addEventListener("resize", function () {
    hosts.forEach(fitFrame);
  });

  function detach(host) {
    var video = videoOf(host);
    if (!video) return;
    try { video.pause(); video.srcObject = null; } catch (err) {}
    // drop the fitted shape with the stream: a poster or the idle block should
    // get the zone's shape back, and re-attaching re-fits from the stream's own
    // cached metadata, so there is no visible jump.
    host.removeAttribute("data-live-ratio");
    host.style.removeProperty("--live-ratio");
  }

  // Read/measure surface for the diagnostics dump and the layout probe: the
  // states of every live host, and the frame fit, which is otherwise only
  // observable by eye (a letterboxed capture looks like "the frame has bars").
  // It never starts a capture — `fit` only measures an existing stream.
  if (window.animatic) {
    window.animatic.live = {
      hosts: function () { return hosts.slice(); },
      fit: fitFrame,
      accept: accept,
      states: function () {
        return hosts.map(function (h) { return h.getAttribute("data-live-state"); });
      }
    };
  }

  // Frame cost is gated on visibility: only the active slide holds a sink.
  // State follows the SESSION, not history: a hidden host of a hooked group is
  // "armed" the moment the group is hooked, even if it was never attached (it
  // must not offer to hook again), and "idle" means genuinely unhooked.
  // "stalled" means the session exists but the track is not delivering: the
  // control comes back and the session is kept, because a mute can recover.
  // "unavailable" hosts are left alone: they never had a session to report.
  function syncVisibility() {
    for (var i = 0; i < hosts.length; i++) {
      var host = hosts[i];
      if (host.getAttribute("data-live-state") === "unavailable") continue;
      var key = keyOf(host);
      var session = sessions[key];
      if (isEnded(session)) {
        teardown(key, "the shared window closed; hook up again");
        continue;
      }
      var stalled = isStalled(session);
      if (isActive(host)) {
        if (!session) continue;               // stays idle, control offered
        if (stalled) {
          detach(host);
          state(host, "stalled");
          status(host, "the shared window stopped; hook up again");
        } else {
          attach(host);
        }
      } else {
        detach(host);
        state(host, !session ? "idle" : (stalled ? "stalled" : "armed"));
        if (stalled) status(host, "the shared window stopped; hook up again");
      }
    }
    paint();
  }

  function teardown(key, message) {
    var session = sessions[key];
    if (session) {
      try {
        session.stream.getTracks().forEach(function (t) { t.stop(); });
      } catch (err) {}
      if (session.pc) { try { session.pc.close(); } catch (err) {} }
      delete sessions[key];
    }
    var group = byKey[key] || [];
    for (var i = 0; i < group.length; i++) {
      var video = videoOf(group[i]);
      if (video) { try { video.srcObject = null; } catch (err) {} }
      state(group[i], "idle");
      if (message) status(group[i], message);
    }
    paint();
  }

  // Register a stream as the session for `key` and watch its track. Shared by
  // hook() (this window captured it) and accept() (the presenter window did).
  function adopt(key, stream, track, label, pc) {
    sessions[key] = { stream: stream, track: track, label: label, pc: pc };
    if (track && track.addEventListener) {
      track.addEventListener("ended", function () {
        syncVisibility();   // isEnded() sees it and tears the session down
      });
      track.addEventListener("mute", function () {
        syncVisibility();   // stalled, control handed back, session kept
      });
      track.addEventListener("unmute", function () {
        syncVisibility();   // came back: attach again
      });
    }
    syncVisibility();
  }

  // Resolve once the connection has gathered its candidates (or a moment
  // later): the two windows exchange one offer and one answer over postMessage,
  // so there is no trickle channel to send candidates late.
  function gathered(pc) {
    return new Promise(function (resolve) {
      if (pc.iceGatheringState === "complete") { resolve(); return; }
      var done = function () { pc.removeEventListener("icegatheringstatechange", check); resolve(); };
      var check = function () { if (pc.iceGatheringState === "complete") done(); };
      pc.addEventListener("icegatheringstatechange", check);
      setTimeout(done, 2500);
    });
  }

  // The presenter window picked the window (the browser only starts a capture
  // from a click in the document that calls getDisplayMedia, and the deck
  // cannot be clicked from there) and sends it here over a local peer
  // connection: its offer in, our answer out. Same session as hook() makes.
  function accept(slug, offer, label) {
    var host = null;
    for (var i = 0; i < hosts.length; i++) {
      if (hosts[i].getAttribute("data-live-slug") === slug) { host = hosts[i]; break; }
    }
    if (!host || host.getAttribute("data-live-state") === "unavailable" ||
        typeof RTCPeerConnection !== "function") {
      return Promise.reject(new Error("no live host for " + slug));
    }
    var key = keyOf(host);
    if (sessions[key]) teardown(key, "");
    status(host, "");
    var pc = new RTCPeerConnection({ iceServers: [] });
    pc.ontrack = function (ev) {
      if (sessions[key] && sessions[key].pc === pc) return;
      var stream = ev.streams && ev.streams[0] ? ev.streams[0] : new MediaStream([ev.track]);
      adopt(key, stream, ev.track, label || "", pc);
    };
    pc.onconnectionstatechange = function () {
      if (pc.connectionState !== "failed" && pc.connectionState !== "closed") return;
      var s = sessions[key];
      if (s && s.pc === pc) teardown(key, "the shared window closed; hook up again");
    };
    return pc.setRemoteDescription({ type: "offer", sdp: offer })
      .then(function () { return pc.createAnswer(); })
      .then(function (answer) { return pc.setLocalDescription(answer); })
      .then(function () { return gathered(pc); })
      .then(function () { return pc.localDescription.sdp; });
  }

  function hook(key) {
    var group = byKey[key] || [];
    if (!group.length) return;
    // Re-hooking replaces whatever is there: a stalled or dead session must not
    // linger, and a live one must not be silently doubled.
    if (sessions[key]) teardown(key, "");
    status(group[0], "");
    navigator.mediaDevices.getDisplayMedia({
      video: { displaySurface: "window" },
      audio: false,
      // never offer this deck's own tab: the hall of mirrors
      selfBrowserSurface: "exclude",
      surfaceSwitching: "include"
    }).then(function (stream) {
      var track = stream.getVideoTracks()[0];
      var label = "";
      try { label = (track && track.label) || ""; } catch (err) {}
      adopt(key, stream, track, label, null);
    }).catch(function (err) {
      var name = err && err.name ? err.name : "error";
      status(group[0], "capture refused: " + name);
      paint();
    });
  }

  // ---- the hookup panel: one row per session key -------------------------

  function makeButton(text, onClick) {
    var b = document.createElement("button");
    b.type = "button";
    b.className = "hookup-button";
    b.textContent = text;
    b.addEventListener("click", onClick);
    return b;
  }

  function paint() {
    // every state change ends here: tell the presenter window, which would
    // otherwise show the state as of the last slide change
    try { document.dispatchEvent(new Event("animatic-live-state")); } catch (err) {}
    if (!rowsEl) return;
    rowsEl.textContent = "";
    var keys = Object.keys(byKey);
    for (var i = 0; i < keys.length; i++) {
      var key = keys[i];
      var group = byKey[key];
      var session = sessions[key];
      var row = document.createElement("div");
      row.className = "hookup-row";
      if (session) row.setAttribute("data-hooked", "1");

      var name = document.createElement("p");
      name.className = "hookup-name";
      name.textContent = key;
      row.appendChild(name);

      var cues = [];
      for (var j = 0; j < group.length; j++) {
        var idx = slideIndexOf(group[j]);
        if (idx >= 0) cues.push(idx < window.animatic.count() ? idx + 1 : "shelf");
      }
      var where = document.createElement("p");
      where.className = "hookup-where";
      where.textContent = cues.length > 1
        ? "slides " + cues.join(", ")
        : "slide " + (cues[0] || "?");
      row.appendChild(where);

      var stateEl = document.createElement("p");
      stateEl.className = "hookup-state";
      stateEl.textContent = session
        ? ("hooked" + (session.label ? ": " + session.label : ""))
        : "not hooked";
      row.appendChild(stateEl);

      var actions = document.createElement("div");
      actions.className = "hookup-actions";
      if (session) {
        actions.appendChild(makeButton("stop", function () { teardown(key, ""); }));
      } else {
        actions.appendChild(makeButton("hook up", function () { hook(key); }));
      }
      actions.appendChild(makeButton("go", function () {
        var idx = slideIndexOf(group[0]);
        if (idx >= 0 && window.animatic && window.animatic.go) {
          // a shelf slide is a jump, so Esc can still return to the talk
          if (idx >= window.animatic.count()) window.animatic.jump(idx);
          else window.animatic.go(idx);
        }
        closePanel();
      }));
      row.appendChild(actions);
      rowsEl.appendChild(row);
    }
  }

  function openPanel() {
    if (!panel) return;
    panel.classList.add("open");
    paint();
  }
  function closePanel() {
    if (panel) panel.classList.remove("open");
  }
  function togglePanel() {
    if (!panel) return;
    if (panel.classList.contains("open")) closePanel();
    else openPanel();
  }

  // ---- wiring ------------------------------------------------------------

  for (var i = 0; i < hosts.length; i++) {
    (function (host) {
      var key = keyOf(host);
      if (!byKey[key]) byKey[key] = [];
      byKey[key].push(host);

      var start = host.querySelector(".live-start");
      var stop = host.querySelector(".live-stop");

      if (!supportsCapture || !videoOf(host)) {
        state(host, "unavailable");
        if (start) start.disabled = true;
        status(host, secure
          ? "This browser does not offer window capture."
          : "Window capture needs a secure context: open this deck over file:// or http://localhost.");
        return;
      }

      if (start) {
        start.addEventListener("click", function () { hook(key); });
      }
      if (stop) {
        stop.addEventListener("click", function () { teardown(key, "stopped"); });
      }
    })(hosts[i]);
  }

  document.addEventListener("keydown", function (e) {
    if (e.metaKey || e.ctrlKey || e.altKey) return;
    if (e.key === "d" || e.key === "D") { e.preventDefault(); togglePanel(); }
    else if (e.key === "Escape") closePanel();
  });

  if (window.animatic) window.animatic.onChange = function () { syncVisibility(); };
  paint();
  syncVisibility();
})();
"""


# ---------------------------------------------------------------------------
# PRESENTER window (the deck side: docs/presenter-view.md)
# ---------------------------------------------------------------------------

PRESENTER_JS = r"""
(function () {
  "use strict";
  // Two-window presenter view. 's' opens a SECOND window holding the speaker
  // UI; this module owns that window, holds its handle, and pushes the current
  // state on every pager change. The deck stays the single source of truth and
  // nothing is read back except navigation requests.
  //
  // Why postMessage and not BroadcastChannel/localStorage: a deck opened from
  // file:// has an opaque origin and every file:// document gets its own, so
  // two windows over the same folder are NOT same-origin and the same-origin
  // channels never connect. postMessage is origin-agnostic by design, which is
  // exactly what a folder-opened deck needs. `event.origin` is the string
  // "null" for an opaque origin and is useless as a check, so the window
  // handle (event.source) is what identifies the peer here.
  var WIN_NAME = "animatic-presenter";
  var win = null;
  var slides = Array.prototype.slice.call(
    document.querySelectorAll(".animatic-slide"));
  var statusEl = document.getElementById("deck-status");
  var startedAt = Date.now();   // the talk clock; the presenter can restart it
  var heldAt = null;            // set while the clock stands still (first screen)
  var furthest = -1;            // the furthest talk screen reached this run (see reach)

  function say(msg) {
    if (!statusEl) return;
    statusEl.textContent = msg || "";
    if (msg) statusEl.classList.add("open");
    else statusEl.classList.remove("open");
  }

  function notesOf(sec) {
    var vo = [];
    var aside = sec.querySelector(".notes");
    if (aside) {
      var kids = aside.children;
      for (var i = 0; i < kids.length; i++) {
        var k = kids[i];
        // stage notes carry `stage-note`, never `stage`: `.stage` is the
        // present view's fixed full-viewport slide container, and a paragraph
        // matching it leaves the notes panel entirely.
        if (k.className && /(^|\s)stage-note(\s|$)/.test(k.className)) {
          vo.push(k.outerHTML);
        } else {
          // a list or a code block keeps its wrapper: the innerHTML of a <ul>
          // is a row of bare <li>s, and the bullets the presenter reads would
          // lose their markers in the other window.
          var tag = k.tagName ? k.tagName.toUpperCase() : "";
          vo.push((tag === "UL" || tag === "OL" || tag === "PRE" || tag === "DETAILS")
                  ? k.outerHTML : k.innerHTML);
        }
      }
    }
    return { vo: vo };
  }

  // A preview is a clone of the slide the deck already renders: same markup,
  // same relative srcs (presenter.html sits beside index.html), so the theme
  // styles it with no second stylesheet and no second build path.
  function previewOf(i) {
    if (i < 0 || i >= slides.length) return null;
    var sec = slides[i];
    // A live screen has nothing to preview, and a second sink attached to the
    // capture stream would pull frames for a thumbnail. It is never cloned:
    // the presenter shows a plain label instead.
    if (sec.querySelector("[data-live-surface]")) return null;
    var clone = sec.cloneNode(true);
    if (window.animatic.timer) window.animatic.timer.freshen(clone);
    var notes = clone.querySelector(".notes");
    if (notes && notes.parentNode) notes.parentNode.removeChild(notes);
    clone.classList.add("active");
    clone.classList.remove("clears");   // the speaker's preview keeps the text
    // A preview is a look, not a playback, and a second <video> costs a decoder
    // (a machine with hardware decoding has only a handful: the presenter's
    // previews were starving the deck's own video). So no <video> goes into the
    // presenter at all: each is swapped for a still frame taken from the deck's
    // own copy, or a labelled box when that copy has nothing decoded yet.
    var vids = clone.querySelectorAll("video");
    var srcs = sec.querySelectorAll("video");
    for (var j = 0; j < vids.length; j++) {
      var still = frameOf(srcs[j]);
      var rep;
      if (still) {
        rep = document.createElement("img");
        rep.setAttribute("src", still);
        rep.setAttribute("alt", vids[j].getAttribute("aria-label") || "video frame");
      } else {
        rep = document.createElement("div");
        rep.setAttribute("style", "aspect-ratio:16/9;width:100%;background:#111;" +
          "color:#bbb;display:flex;align-items:center;justify-content:center;" +
          "font:14px system-ui,sans-serif;text-align:center");
        rep.textContent = "video: " + ((vids[j].getAttribute("src") || "").split("/").pop() || "clip");
        waitForFrame(srcs[j]);
      }
      rep.className = vids[j].className;
      vids[j].parentNode.replaceChild(rep, vids[j]);
    }
    var focusable = clone.querySelectorAll("button, [tabindex]");
    for (var k = 0; k < focusable.length; k++) {
      focusable[k].setAttribute("tabindex", "-1");
    }
    return clone.outerHTML;
  }

  // One frame of the deck's own video as a small JPEG, or null when nothing is
  // decoded yet (or the canvas is tainted, as on file://).
  function frameOf(v) {
    try {
      if (!v || v.readyState < 2 || !v.videoWidth) return null;
      var w = Math.min(640, v.videoWidth);
      var h = Math.max(1, Math.round(w * v.videoHeight / v.videoWidth));
      var c = document.createElement("canvas");
      c.width = w; c.height = h;
      c.getContext("2d").drawImage(v, 0, 0, w, h);
      return c.toDataURL("image/jpeg", 0.7);
    } catch (err) { return null; }
  }
  // A video that has no frame yet (the next slide's, not warmed until after
  // the arrival is pushed) gets the presenter its still when it does.
  function waitForFrame(v) {
    if (!v || v.hasAttribute("data-preview-wait")) return;
    v.setAttribute("data-preview-wait", "");
    v.addEventListener("loadeddata", function () {
      v.removeAttribute("data-preview-wait");
      push();
    }, { once: true });
  }

  function liveCueOf(i) {
    var sec = slides[i];
    var host = sec ? sec.querySelector("[data-live-surface]") : null;
    if (!host) return null;
    return {
      slug: host.getAttribute("data-live-slug"),
      key: host.getAttribute("data-live-group") || host.getAttribute("data-live-slug"),
      state: host.getAttribute("data-live-state"),
      status: (host.querySelector(".live-status") || {}).textContent || ""
    };
  }

  function payload() {
    var i = window.animatic.current();
    var n = window.animatic.bounds(i)[1] + 1;   // the talk or the shelf section
    return {
      type: "animatic-state",
      schema: "animatic.presenter.v1",
      index: i,
      count: window.animatic.count(),
      hi: n - 1,
      jumped: window.animatic.jumped(),
      returnTo: window.animatic.returnTo(),
      move: window.animatic.moveKind(),
      step: window.animatic.step(),
      pressesDone: window.animatic.pressesDone(),
      steps: window.animatic.steps(),
      stepImages: window.animatic.stepImages(),
      startedAt: startedAt, heldAt: heldAt, furthest: furthest,
      // the stage's size: a preview is drawn at it, then scaled to its box
      deckW: window.innerWidth, deckH: window.innerHeight,
      notes: notesOf(slides[i]),
      nextNotes: i + 1 < n ? notesOf(slides[i + 1]) : null,
      preview: previewOf(i),
      nextPreview: i + 1 < n ? previewOf(i + 1) : null,
      liveCue: liveCueOf(i),
      timer: window.animatic.timer ? window.animatic.timer.state() : null,
      timerPending: window.animatic.timer ? window.animatic.timer.pending() : null,
      waypoint: window.animatic.waypoint ? window.animatic.waypoint.state() : null
    };
  }

  // The presenter window may STOP a capture, never start one. getDisplayMedia
  // requires transient user activation in the document that calls it (MDN), and
  // a postMessage confers none, so a Start there would be refused by the browser
  // rather than honoured. Stopping needs no activation, and releasing a capture
  // is the thing you want within reach while presenting. Every live screen keeps
  // its own buttons in the deck either way, so nothing depends on this path.
  function stopLive(slug) {
    var all = document.querySelectorAll("[data-live-surface]");
    for (var i = 0; i < all.length; i++) {
      if (all[i].getAttribute("data-live-slug") !== slug) continue;
      var btn = all[i].querySelector(".live-stop");
      if (btn) btn.click();
      return;
    }
  }

  // The slide's Share / Stop buttons give way to the presenter window's while
  // it is open (body.presenter-open hides them), so the projector shows the
  // slide and the controls sit with the notes. The window handle is the only
  // truth: sync it wherever it can change.
  function syncOpen() {
    if (win && win.closed) win = null;
    document.body.classList.toggle("presenter-open", !!win);
  }
  document.addEventListener("animatic-live-state", function () { push(); });
  window.setInterval(syncOpen, 2000);   // a window closed with no goodbye

  function push() {
    if (!win || win.closed) { win = null; syncOpen(); return; }
    try { win.postMessage(payload(), "*"); }
    catch (err) { win = null; }
  }

  function openPresenter() {
    var w = window.open("presenter.html", WIN_NAME, "width=1180,height=820");
    if (!w) {
      // A keypress is a user gesture, so this only fires when the browser is
      // blocking pop-ups outright. Say so on the deck's own screen: a silent
      // failure here looks like a broken key.
      say("The presenter window was blocked. Allow pop-ups for this page, "
        + "then press s again.");
      return;
    }
    win = w;
    syncOpen();
    say("");
    push();
  }

  function closePresenter() {
    if (win && !win.closed) { try { win.close(); } catch (err) {} }
    win = null;
    syncOpen();
  }

  function togglePresenter() {
    if (win && !win.closed) closePresenter();
    else openPresenter();
  }

  window.addEventListener("message", function (e) {
    var d = e.data;
    if (!d || typeof d !== "object" || typeof d.type !== "string") return;
    if (d.type === "animatic-presenter-ready") {
      // the presenter loaded or was reloaded by hand: adopt its handle when
      // ours is gone, then re-push, so a reload re-syncs with nothing to click
      // The presenter repeats this hello every couple of seconds (it cannot see
      // a deck reload), carrying the deck run it last heard from. Answer only
      // when it is new to us or out of date, so a steady hello costs nothing.
      var fresh = !win || win.closed;
      if (fresh && e.source && e.source !== window) { win = e.source; syncOpen(); }
      if (fresh || d.have !== startedAt) push();
      return;
    }
    if (!win || e.source !== win || !window.animatic) return;
    if (d.type === "animatic-presenter-closed") { win = null; syncOpen(); return; }
    if (d.type === "animatic-live-offer" && d.slug && typeof d.sdp === "string") {
      var peer = e.source;
      var reply = function (m) { try { peer.postMessage(m, "*"); } catch (err) {} };
      if (!window.animatic.live) { reply({ type: "animatic-live-answer", slug: d.slug, error: "no live screens" }); return; }
      window.animatic.live.accept(d.slug, d.sdp, d.label).then(function (sdp) {
        reply({ type: "animatic-live-answer", slug: d.slug, sdp: sdp });
      }, function (err) {
        reply({ type: "animatic-live-answer", slug: d.slug, error: String(err && err.message || err) });
      });
      return;
    }
    if (d.type === "animatic-next") window.animatic.next();
    else if (d.type === "animatic-prev") window.animatic.prev();
    else if (d.type === "animatic-reload-media") window.animatic.reloadMedia();
    else if (d.type === "animatic-go" && typeof d.index === "number") {
      window.animatic.go(d.index);
    }
    else if (d.type === "animatic-jump" && typeof d.index === "number") {
      window.animatic.jump(d.index);
    }
    else if (d.type === "animatic-return") window.animatic.returnFromJump();
    else if (d.type === "animatic-preview-request" && typeof d.index === "number") {
      // a look at any slide, for the presenter's search results: the same
      // clone the next-up pane gets, and nothing navigates
      try {
        win.postMessage({ type: "animatic-preview", index: d.index, rid: d.rid,
                          preview: previewOf(d.index) }, "*");
      } catch (err) {}
    }
    else if (d.type === "animatic-restart-clock") {
      startedAt = Date.now();
      if (heldAt !== null) heldAt = startedAt;
      if (window.animatic.timer) window.animatic.timer.resetAll();
      furthest = window.animatic.current() < window.animatic.count() ? window.animatic.current() : -1;
      push();
    }
    else if (d.type === "animatic-waypoint-resend" && window.animatic.waypoint) {
      window.animatic.waypoint.resend();
    }
    else if (d.type === "animatic-timer" && window.animatic.timer) {
      window.animatic.timer.command(d.cmd);
    }
    else if (d.type === "animatic-live" && d.action === "stop" && d.slug) {
      stopLive(d.slug);
    }
  });

  document.addEventListener("keydown", function (e) {
    if (e.metaKey || e.ctrlKey || e.altKey) return;
    if (e.key === "s" || e.key === "S") { e.preventDefault(); togglePresenter(); }
  });

  // The talk clock does not advance on the first screen, so waiting there for
  // the talk to begin costs nothing.  Leaving moves the start forward by the
  // wait.  Registered before push, which then sends the new values.
  function holdClock() {
    var first = window.animatic.current() === 0;
    if (first && heldAt === null) heldAt = Date.now();
    else if (!first && heldAt !== null) {
      startedAt += Date.now() - heldAt;
      heldAt = null;
    }
  }
  holdClock();
  window.animatic.addOnChange(holdClock);

  // The furthest screen of the talk reached this run, so the presenter's
  // contents can show where you left off after stepping back. Only the talk's
  // own moves count: not the shelf, and not a quick-select jump or anything
  // stepped through while one is out. Arriving on the first screen by a plain
  // move starts it over (returning there from a jump does not); so does `t`.
  function reach() {
    var A = window.animatic, i = A.current();
    if (i >= A.count() || A.jumped() || A.moveKind() === "jump") return;
    if (i === 0 && A.moveKind() === "nav") furthest = 0;
    else if (i > furthest) furthest = i;
  }
  reach();
  window.animatic.addOnChange(reach);

  // Every arrival, including the ones the live module drives.
  window.animatic.addOnChange(push);
  window.animatic.addOnStep(push);
  if (window.animatic.timer) window.animatic.timer.addOnChange(push);
  if (window.animatic.waypoint) window.animatic.waypoint.addOnChange(push);

  // Read-only surface for the diagnostics dump: whether a presenter window is
  // actually open right now. Nothing here drives the presenter.
  window.animatic.presenter = {
    open: function () { return !!(win && !win.closed); }
  };
})();
"""


# ---------------------------------------------------------------------------
# PRESENTER page (the presenter side: what runs in the second window)
# ---------------------------------------------------------------------------

PRESENTER_UI_JS = r"""
(function () {
  "use strict";
  // The presenter window (docs/presenter-view.md). It owns no deck: the deck
  // window pushes state in, and everything shown here comes from that message
  // plus the cue index the builder wrote into this page. Identity facts (cue
  // id, movement, ordinal, title, whether the screen is live) come from the
  // index so they come from the same parse as cues.json; the script, the
  // stage notes and the previews come from the deck, which owns them.
  var cues = [], deckName = "", deckSecs = 0;
  try {
    var idx = JSON.parse(document.getElementById("cue-index").textContent) || {};
    cues = idx.cues || [];
    deckName = idx.deck || "";
    deckSecs = idx.dur_seconds || 0;
  } catch (err) { cues = []; }

  var state = null;
  // every element this script touches, by its id less the `presenter-` prefix
  var el = {};
  ["wall", "elapsed", "restart", "ordinal", "count", "pos", "shelf", "pct",
   "cue", "where", "prev", "next", "timer", "timer-digits", "timer-state",
   "timer-note", "timer-home", "plan", "slack", "need", "pace", "onclock", "slot",
   "title", "next-title", "next-label", "preview", "next-preview", "notes",
   "next-notes", "upcoming", "live", "status", "waypoint", "quick", "quick-text",
   "quick-back", "smaller", "bigger", "flip", "list", "headpos"]
    .forEach(function (key) {
      el[key] = document.getElementById("presenter-" + key);
    });
  function onClick(key, fn) { if (el[key]) el[key].addEventListener("click", fn); }

  var KIND_LABEL = {
    black: "black beat", media: "media screen", stat: "stat screen",
    card: "card screen", lower: "lower third", credits: "credits roll"
  };

  function say(msg) {
    if (el.status) el.status.textContent = msg || "";
  }

  function label(text) {
    var p = document.createElement("p");
    p.className = "preview-note";
    p.textContent = text;
    return p;
  }

  function cueTitle(cue) {
    if (!cue) return "end of deck";
    return cue.title || cue.slug || KIND_LABEL[cue.kind] || "screen " + cue.ordinal;
  }

  function fillNotes(node, notes) {
    if (!node) return;
    node.textContent = "";
    if (!notes) return;
    var i, p, box;
    for (i = 0; i < notes.vo.length; i++) {
      var m = notes.vo[i];
      if (/^<(p|div) class="stage-note"/.test(m)) {
        // a stage note arrives whole (its class is its styling), in its place
        box = document.createElement("div");
        box.innerHTML = m;
        node.appendChild(box.firstChild);
        continue;
      }
      if (/^\s*<(ul|ol|pre|div|blockquote|details)\b/i.test(m)) {
        // a list, a code block or a quote is a block of its own: any of them
        // inside a <p> is invalid markup, and the bullets would lose their
        // indentation
        box = document.createElement("div");
        box.className = "note-block";
        box.innerHTML = m;
        node.appendChild(box);
        continue;
      }
      p = document.createElement("p");
      // the deck's own notes markup, builder-escaped static output
      p.innerHTML = m;
      node.appendChild(p);
    }
  }

  // A cloned video is a still: one decode, one frame, no second playback.
  function holdStill(video) {
    function seek() {
      try { video.currentTime = Math.min(0.05, video.duration || 0.1); }
      catch (err) {}
    }
    if (video.readyState >= 1) seek();
    else video.addEventListener("loadedmetadata", seek, { once: true });
  }

  // A removed <video> is not a stopped one: it keeps its connection and its
  // decoder until the browser garbage-collects it, and a machine with hardware
  // decoding has only a handful. Two new previews per slide change used to pile
  // up that way and starve the deck window's own video. Let go explicitly.
  function releaseVideos(node) {
    var old = node.querySelectorAll("video");
    for (var i = 0; i < old.length; i++) {
      try { old[i].pause(); old[i].removeAttribute("src"); old[i].load(); }
      catch (err) { /* never break the presenter */ }
    }
  }

  // A preview is the deck's slide drawn at the deck window's own size inside a
  // frame, then scaled down to its box. The theme sizes slides by the viewport
  // (vw/vh/vmin and height breakpoints), and in the presenter's own document
  // those resolve against the presenter window: a clone styled there came out
  // with other type sizes, padding and picture sizes than the stage shows. In
  // a frame of the deck's size every unit and media query means what it means
  // on stage, and the fitters' inline sizes (cloned with the markup) fit again.
  // The frame is sandboxed without scripts and kept between screens, so a
  // change of slide is a swap of markup, not a reload.
  var deckSize = { w: 1920, h: 1080 };
  var themeCss = (document.head.querySelector("style") || {}).textContent || "";
  var FRAME_DOC = "<!DOCTYPE html><html><head><style>" + themeCss +
    ".animatic-slide{opacity:1!important;visibility:visible!important;transition:none!important}" +
    "video,button{pointer-events:none}</style></head>" +
    '<body class="view-present"><main class="stage"></main></body></html>';
  var frameSizer = window.ResizeObserver
    ? new ResizeObserver(function (es) { es.forEach(function (e) { scaleFrame(e.target); }); })
    : null;

  function scaleFrame(node) {
    var f = node.querySelector("iframe.preview-frame");
    if (!f) return;
    f.style.width = deckSize.w + "px";
    f.style.height = deckSize.h + "px";
    f.style.transform = "scale(" + (node.clientWidth / deckSize.w) + ")";
  }

  function frameStage(node, html) {
    var f = node.querySelector("iframe.preview-frame");
    if (!f) {
      f = document.createElement("iframe");
      f.className = "preview-frame";
      f.setAttribute("sandbox", "allow-same-origin");   // readable, never runs
      f.setAttribute("tabindex", "-1");
      f.setAttribute("aria-hidden", "true");
      f.addEventListener("load", function () { frameStage(node, node._previewHtml); });
      f.srcdoc = FRAME_DOC;
      node.appendChild(f);
      if (frameSizer) frameSizer.observe(node);
    }
    node._previewHtml = html;
    scaleFrame(node);
    var doc = f.contentDocument;
    var stage = doc && doc.querySelector(".stage");
    if (!stage) return;                           // still loading: load fills it
    releaseVideos(stage);
    stage.innerHTML = html || "";
    var vids = stage.querySelectorAll("video[data-preview-still]");
    for (var i = 0; i < vids.length; i++) holdStill(vids[i]);
  }

  function fillPreview(node, html, cue) {
    if (!node) return;
    var notes = node.querySelectorAll(".preview-note");
    for (var j = 0; j < notes.length; j++) node.removeChild(notes[j]);
    if (state && state.deckW && state.deckH) {
      deckSize = { w: state.deckW, h: state.deckH };
      document.documentElement.style.setProperty("--deck-ratio", deckSize.w / deckSize.h);
    }
    var say = !cue ? "end of deck"
      // a live window has nothing to preview, and a second sink would pull
      // frames off the capture for a thumbnail
      : cue.live ? "live window capture, no preview"
      : !html ? "no preview" : "";
    frameStage(node, say ? "" : html);
    if (say) node.appendChild(label(say));
  }

  function two(n) { return (n < 10 ? "0" : "") + n; }
  // whole seconds as m:ss, or h:mm:ss from an hour: every duration shown here
  function hms(sec) {
    var h = Math.floor(sec / 3600), m = Math.floor((sec % 3600) / 60), s = sec % 60;
    return h ? h + ":" + two(m) + ":" + two(s) : m + ":" + two(s);
  }

  // One clock for every readout in the header. "Now" is snapped to the
  // elapsed clock's own second grid, so the countdown and elapsed time change
  // on the same frame instead of each ticking at its own moment in the second
  // (two digits flipping half a second apart read as constant movement).
  function clockNow() {
    var n = Date.now();
    if (state && state.startedAt) {
      n = state.startedAt + Math.floor((n - state.startedAt) / 1000) * 1000;
    }
    return n;
  }

  function tick() {
    var now = new Date();
    if (el.wall) {
      el.wall.textContent = two(now.getHours()) + ":" + two(now.getMinutes());
    }
    if (el.elapsed && state && state.startedAt) {
      el.elapsed.textContent = hms(Math.max(0, state.heldAt
        ? Math.floor((state.heldAt - state.startedAt) / 1000)
        : Math.round((clockNow() - state.startedAt) / 1000)));
    }
    paintTimer();
    paintPlan();
  }

  // ---- time left (docs/presenter-view.md, "Time left") ------------------------
  // Planned seconds come from the cue index; the elapsed clock from the deck.
  // The slot is the deck's `dur` unless the presenter types another.
  var arrived = { index: -1, at: 0, run: 0 };   // when this screen came up
  var lastTalk = -1;            // the last screen of the talk itself, not a shelf
  var slotIn = el.slot;
  var slotKey = "animatic-slot:" + deckName;
  function noteArrival() {
    if (state.index !== arrived.index || state.startedAt !== arrived.run) {
      arrived = { index: state.index, at: Date.now(), run: state.startedAt };
    }
    var c = cues[state.index];
    if (c && !c.quick) lastTalk = state.index;
  }
  // where the talk stands: on a shelf screen, where it was left
  function talkAt() {
    var c = state ? cues[state.index] : null;
    if (c && !c.quick) return state.index;
    if (state && typeof state.returnTo === "number") return state.returnTo;
    return lastTalk;
  }
  function planned(from, to) {
    var sum = 0;
    for (var k = from; k < to; k++) if (cues[k] && !cues[k].quick) sum += cues[k].secs || 0;
    return sum;
  }
  function mins(sec) {
    return sec < 60 ? "<1 min" : Math.round(sec / 60) + " min";
  }
  function slotSeconds() {
    var typed = slotIn ? parseFloat(slotIn.value) : NaN;
    return typed > 0 ? typed * 60 : deckSecs;
  }
  function paintPlan() {
    var box = el.plan;
    if (!box || !state) return;
    var at = talkAt();
    // the cell keeps its place when there is nothing to say (the header never
    // reflows from one screen to the next); only its contents go quiet
    box.classList.toggle("is-none", at < 0 || !cues[at]);
    if (at < 0 || !cues[at]) {
      el.slack.textContent = "—";
      el.need.textContent = el.onclock.textContent = el.pace.textContent = "";
      return;
    }
    var own = cues[at].secs || 0;
    var spent = at === arrived.index ? Math.min(own, (Date.now() - arrived.at) / 1000) : 0;
    var need = own - spent + planned(at + 1, cues.length);
    var done = planned(0, at) + spent;
    var elapsed = Math.max(0, ((state.heldAt || Date.now()) - state.startedAt) / 1000);
    var slot = slotSeconds();
    // big: the one thing to read at a glance (spare or over); small: the two
    // numbers it comes from (talk still to give, time still on the clock)
    var gap = slot - elapsed - need;
    el.slack.textContent = !slot ? "no length set"
      : Math.abs(gap) < 60 ? "on time"
      : mins(Math.abs(gap)) + (gap < 0 ? " over" : " spare");
    // line 1 is the talk (what is left, and at your pace); line 2 the clock
    // (what is left of the length, and the length itself), so each line is
    // short enough to stay whole in a compact one-line header
    el.need.textContent = "\u2248 " + mins(need) + " of talk left";
    el.onclock.textContent = !slot ? ""
      : elapsed > slot ? "time was up " + mins(elapsed - slot) + " ago \u00b7 "
      : mins(slot - elapsed) + " on the clock \u00b7 ";
    box.classList.toggle("is-over", !!slot && gap <= -60);
    // the plan is a word count; once enough of it is behind, say how long the
    // rest takes at the pace so far (not for a wildly off clock: not restarted)
    var pace = done >= 300 ? elapsed / done : 1;
    el.pace.textContent =
      Math.abs(pace - 1) >= 0.1 && pace > 0.5 && pace < 2
        ? " \u00b7 your pace \u2248 " + mins(need * pace) : "";
  }
  if (slotIn) {
    // the box shows the length in force: the typed one, else the deck's `dur`
    var deckMins = deckSecs ? String(Math.round(deckSecs / 60)) : "";
    try { slotIn.value = localStorage.getItem(slotKey) || ""; } catch (err) {}
    if (!slotIn.value) slotIn.value = deckMins;
    slotIn.addEventListener("blur", function () {
      if (!slotIn.value) { slotIn.value = deckMins; paintPlan(); }
    });
    slotIn.addEventListener("input", function () {
      try { localStorage.setItem(slotKey, slotIn.value); } catch (err) {}
      paintPlan();
    });
    // a clicker must never be trapped in the box: any key that is not typing
    // leaves it, and the paging keys then page as usual (this runs first)
    slotIn.addEventListener("keydown", function (e) {
      if (/^(Arrow|Page)/.test(e.key)) { slotIn.blur(); return; }   // pages
      if (e.key === "Enter" || e.key === "Escape") slotIn.blur();
      e.stopPropagation();
    });
  }

  // ---- contents (key l): the whole talk, one line per screen, in place of next up
  // Screens already behind are dimmed, the current one is marked, and the list
  // scrolls to it whenever the talk moves (not on every repaint, so a hand
  // scrolling the list is not fought). The shelf is not listed: `/` finds it.
  var upcoming = el.upcoming;
  var listFrom = -1;
  function listOn() { return document.body.classList.contains("next-list"); }
  function span(cls, text) {
    var e = document.createElement("span");
    e.className = cls;
    e.textContent = text;
    return e;
  }
  function paintList() {
    if (!upcoming) return;
    upcoming.hidden = !listOn();
    if (el["next-label"]) el["next-label"].textContent = listOn() ? "Contents" : "Next up";
    if (!listOn() || !state) return;
    var at = talkAt();
    upcoming.textContent = "";
    var movement = null, k, c, li, here = null;
    // the furthest screen reached, marked only when it is ahead of where you are
    var far = typeof state.furthest === "number" && state.furthest > at ? state.furthest : -1;
    for (k = 0; at >= 0 && k < cues.length; k++) {
      c = cues[k];
      if (c.quick) continue;
      if (k === 0 || c.movement !== movement) {
        movement = c.movement;
        // a section's time left: what is planned after the current screen
        var left = 0, last = k;
        for (var j = k; j < cues.length && cues[j].movement === movement; j++) {
          if (cues[j].quick) continue;
          last = j;
          if (j > at) left += cues[j].secs || 0;
        }
        li = document.createElement("li");
        li.className = "up-movement" + (last < at ? " is-past" : "");
        li.dataset.index = String(k);
        li.title = "Go to screen " + (k + 1);
        li.appendChild(span("up-title", c.movement_label || "Opening"));
        li.appendChild(span("up-time", last < at ? "done" : hms(Math.round(left))));
        upcoming.appendChild(li);
      }
      li = document.createElement("li");
      li.className = "up-row" + (k < at ? " is-past" : k === at ? " is-current" : "")
        + (k === far ? " is-furthest" : "");
      li.dataset.index = String(k);
      li.title = "Go to screen " + (k + 1);
      if (k === at) { li.setAttribute("aria-current", "step"); here = li; }
      if (k === far) li.title = "Furthest reached: go back to screen " + (k + 1);
      li.appendChild(span("up-num", String(k + 1)));
      li.appendChild(span("up-title", qCueTitle(c)));
      var tag = [k === far ? "left off" : "", c.use || "", c.timer ? "timer" : ""].filter(Boolean).join(" \u00b7 ");
      if (tag) li.appendChild(span("up-tag", tag));
      li.appendChild(span("up-time", hms(Math.round(c.secs || 0))));
      upcoming.appendChild(li);
    }
    if (at !== listFrom && here) {
      listFrom = at;
      // the current screen near the top, with a little of what is behind it
      var prevRow = here.previousElementSibling;
      var top = (prevRow || here).getBoundingClientRect().top;
      upcoming.scrollTop += top - upcoming.getBoundingClientRect().top;
    }
  }
  // Clicking a row (or a section's heading row) moves the deck there, landing
  // at the screen's start the way a forward press does: a skip ahead, not a
  // quick-select jump, so there is no place for Esc to return to.
  if (upcoming) upcoming.addEventListener("click", function (e) {
    var row = e.target.closest && e.target.closest("li[data-index]");
    if (!row) return;
    var idx = Number(row.dataset.index);
    if (isFinite(idx)) post({ type: "animatic-go", index: idx });
  });

  // The current screen's countdown (state comes from the deck: mode, end time,
  // time left, duration). The arithmetic is local, from the same wall clock,
  // so it stays live between pushes; the deck pushes again on every change.
  function timerText(rem) {
    if (rem > 0) return hms(Math.ceil(rem / 1000));
    var over = Math.floor(-rem / 1000);
    return over === 0 ? "0:00" : "+" + hms(over);
  }
  function paintTimer() {
    var box = el.timer;
    if (!box) return;
    var t = state && state.timer;
    var wait = !t && state && state.timerPending;
    var digits = el["timer-digits"], lab = el["timer-state"];
    var note = el["timer-note"], home = el["timer-home"];
    // the cell keeps its place on every screen; with no countdown it goes quiet
    box.classList.toggle("is-none", !t && !wait);
    box.classList.toggle("is-pending", !!wait);
    if (!t) {
      box.classList.remove("is-paused", "is-zero");
      if (lab) lab.textContent = "";
      if (home) home.hidden = true;
      if (wait) {
        if (digits) digits.textContent = timerText(wait.duration);
        if (note) note.textContent = wait.presses === 1 ? "starts on the next press"
          : "starts in " + wait.presses + " presses";
      } else {
        if (digits) digits.textContent = "—";
        if (note) note.textContent = "none on this screen";
      }
      return;
    }
    // on the shared grid (see clockNow); whole seconds, so a countdown that
    // starts mid-second still reads its full length first
    var rem = t.mode === "running"
      ? Math.floor((t.endAt - clockNow()) / 1000) * 1000 : t.left;
    if (digits) digits.textContent = timerText(rem);
    if (lab) lab.textContent = t.mode === "paused" ? " · paused" : rem <= 0 ? " · over time" : "";
    if (note) note.textContent = t.mode === "paused" ? "p resumes"
      : rem <= 0 ? "time is up" : "of " + timerText(t.duration || 0);
    if (home) home.hidden = !t.home;
    box.classList.toggle("is-paused", t.mode === "paused");
    box.classList.toggle("is-zero", rem <= 0);
  }

  // The next press starts a `reveal=timer` countdown: flash the line in the
  // notes that says so (the generated reminder, else the script's own NEXT mark).
  function paintPending() {
    var t = state && state.timerPending;
    if (!el.notes || !t || t.presses !== 1) return;
    var cue = el.notes.querySelector(".timer-reminder")
      || el.notes.querySelector(".next-mark.up");
    if (cue) cue.classList.add("flash");
  }

  function fitNotes() {
    // Fit ladder for the pane being read from. The notes are why this window
    // exists, so a scroll mid-sentence is the LAST resort, not the default.
    // Measured on the deck's own worst screen (3300 chars of notes):
    //   rung 0 natural flow        - fits a median screen
    //   rung 1 two columns         - fits the worst screen at 1080p, not at 800;
    //                                the preview takes its place in a column
    //   rung 2 solo                - the current pane takes the whole width and
    //                                next-up steps aside (the presenter still
    //                                has cue id, movement and position in the
    //                                header, and the next notes come back the
    //                                moment a screen fits again)
    // Beyond that the pane scrolls and says nothing, which is honest: there is
    // no font size left that is still readable at a glance.
    var panes = document.querySelector(".presenter-panes");
    var pane = document.querySelector(".presenter-pane-current");
    if (!pane || !panes) return;
    var notes = pane.querySelector(".presenter-notes");
    if (!notes) return;
    var flow = notes.parentNode;
    orderFlow(flow, notes);
    panes.classList.remove("solo");
    flow.classList.remove("two-col");
    function fits() { return pane.scrollHeight <= pane.clientHeight + 2; }
    if (fits()) { tieNextPreview(panes); return; }            // rung 0 holds
    flow.classList.add("two-col");
    // the preview still gives up space first: the largest of these heights (in
    // vh, down to the one-column minimum) at which the text fits
    function shrinkToFit() {
      return [34, 28, 23, 18, 15, 12].some(function (h) {
        flow.style.setProperty("--flow-preview-h", h + "vh");
        return fits();
      });
    }
    if (shrinkToFit()) { tieNextPreview(panes); return; }     // rung 1 holds
    if (!listOn()) {                                          // rung 2 (a list
      panes.classList.add("solo");                            // asked for stays)
      shrinkToFit();                          // wider columns: from full size again
    }
  }

  // In two columns the preview is part of the text flow, and columns ignore the
  // CSS `order` that swaps notes and image (key f): put the document in the
  // order shown, image first (top of the first column) or last (end of the
  // second). The notes and live control move, never the preview: moving a frame
  // reloads it.
  function orderFlow(flow, notes) {
    var pv = flow.querySelector(".preview"), live = flow.querySelector(".presenter-live");
    if (!pv || !live) return;
    if (document.body.classList.contains("notes-top")) {
      if (notes.nextElementSibling !== live || live.nextElementSibling !== pv) {
        flow.insertBefore(notes, pv);
        flow.insertBefore(live, pv);
      }
    } else if (pv.nextElementSibling !== live || live.nextElementSibling !== notes) {
      flow.appendChild(live);
      flow.appendChild(notes);
    }
  }

  // The current screen's preview is the one that gives up space, so next-up's
  // must never end up the bigger of the two: it reads as "the next screen is the
  // important one". Measured (probe, 1920x1080, long notes): current shrank to
  // 219px while next-up sat at 238px. CSS cannot compare two boxes, so the
  // settled height is published as a variable and next-up caps itself to it.
  function tieNextPreview(panes) {
    var cur = document.querySelector(".presenter-pane-current .preview");
    if (!cur || !panes) return;
    panes.style.setProperty("--cur-preview-h", Math.round(cur.getBoundingClientRect().height) + "px");
  }

  function paint() {
    if (!state) return;
    var i = state.index;
    var cur = cues[i] || null, nxt = (state.hi === undefined || i < state.hi) ? (cues[i + 1] || null) : null;
    if (el.ordinal) el.ordinal.textContent = String(i + 1);
    if (el.count) el.count.textContent = String(state.count);
    if (el.pct) el.pct.textContent = i < state.count
      ? " \u00b7 " + Math.round(100 * (i + 1) / state.count) + "%" : "";
    // under the big number: where in the talk (section, then the step on a
    // stepping screen), and the cue id on its own quiet line
    if (el.where) {
      var where = cur ? (cur.quick ? "quick-select shelf"
                         : cur.movement_label || "Opening") : "";
      if (cur && state.steps) {
        where += (state.stepImages ? " \u00b7 step " + state.step + " of " + state.steps
                                   : " \u00b7 item " + state.step + " / " + state.steps);
      }
      el.where.textContent = where;
      el.where.title = where;
    }
    if (el.cue) el.cue.textContent = cur ? cur.id : "";
    if (el.title) el.title.textContent = cueTitle(cur);
    if (el["next-title"]) {
      el["next-title"].textContent = nxt || !(cur && cur.quick) ? cueTitle(nxt) : "end of section";
    }
    fillPreview(el.preview, state.preview, cur);
    fillPreview(el["next-preview"], state.nextPreview, nxt);
    fillNotes(el.notes, state.notes);
    fillNotes(el["next-notes"], state.nextNotes);
    if (el.notes) {
      var nm = el.notes.querySelectorAll(".next-mark");
      for (var mj = 0; mj < nm.length; mj++) {
        nm[mj].classList.toggle("done", mj < (state.pressesDone || 0));
        nm[mj].classList.toggle("up", mj === (state.pressesDone || 0));
      }
    }
    noteArrival();
    tick();
    paintList();
    fillLive(state.liveCue);
    paintPending();
    fitNotes();
    say("");
    quickPaint();
    waypointPaint();
  }

  function liveLabel(state_) {
    return state_ === "live" ? "sharing a window"
      : state_ === "stalled" ? "share stopped"
      : state_ === "armed" ? "hooked, on another screen"
      : state_ === "unavailable" ? "window capture is not available here"
      : "not hooked up";
  }

  // Share and Stop live here while this window is open (the deck hides its own
  // slide buttons then). getDisplayMedia wants a click in the document that
  // calls it, so THIS window captures and sends the stream to the deck over a
  // local peer connection: offer out, answer back, both over postMessage. The
  // deck owns the session either way; this window only owns the capture.
  var cap = null;        // { key, stream, pc } while this window holds a capture
  var liveNote = "";
  var liveSig = null;
  var LINK_FAILED = "could not link to the deck window; close this window and share from the slide";
  var canShare = !!(navigator.mediaDevices && navigator.mediaDevices.getDisplayMedia &&
                    typeof RTCPeerConnection === "function");

  function releaseCapture() {
    if (!cap) return;
    var c = cap;
    cap = null;
    try { c.stream.getTracks().forEach(function (t) { t.stop(); }); } catch (err) {}
    try { c.pc.close(); } catch (err) {}
  }
  function noteLive(msg) {
    liveNote = msg || "";
    liveSig = null;
    if (state) fillLive(state.liveCue);
  }
  function gathered(pc) {
    return new Promise(function (resolve) {
      if (pc.iceGatheringState === "complete") { resolve(); return; }
      var done = function () { pc.removeEventListener("icegatheringstatechange", check); resolve(); };
      var check = function () { if (pc.iceGatheringState === "complete") done(); };
      pc.addEventListener("icegatheringstatechange", check);
      setTimeout(done, 2500);
    });
  }
  function giveUp(mine, msg) {
    if (cap !== mine) return;
    releaseCapture();
    post({ type: "animatic-live", action: "stop", slug: mine.slug });
    noteLive(msg);
  }

  function shareLive(cue) {
    releaseCapture();
    noteLive("");
    navigator.mediaDevices.getDisplayMedia({
      video: { displaySurface: "window" },
      audio: false,
      selfBrowserSurface: "exclude",
      surfaceSwitching: "include"
    }).then(function (stream) {
      var track = stream.getVideoTracks()[0];
      var pc = new RTCPeerConnection({ iceServers: [] });
      var mine = { key: cue.key, slug: cue.slug, stream: stream, pc: pc };
      cap = mine;
      pc.addTrack(track, stream);
      // the browser's own "stop sharing" bar ends the track here, not in the deck
      track.addEventListener("ended", function () { giveUp(mine, ""); });
      pc.onconnectionstatechange = function () {
        if (pc.connectionState === "failed") {
          giveUp(mine, LINK_FAILED);
        }
      };
      setTimeout(function () {
        if (cap === mine && pc.connectionState !== "connected") {
          giveUp(mine, LINK_FAILED);
        }
      }, 10000);
      return pc.createOffer().then(function (o) { return pc.setLocalDescription(o); })
        .then(function () { return gathered(pc); })
        .then(function () {
          post({ type: "animatic-live-offer", slug: cue.slug,
                 sdp: pc.localDescription.sdp, label: (track && track.label) || "" });
        });
    }).catch(function (err) {
      releaseCapture();
      noteLive("capture refused: " + (err && err.name ? err.name : "error"));
    });
  }

  function fillLive(cue) {
    var node = el.live;
    if (!node) return;
    // The deck pushes constantly (clock, timers). Rebuilding the buttons under
    // a click in progress would swallow it, so only repaint on a change.
    var sig = cue ? [cue.slug, cue.state, liveNote, !!cap].join("|") : "";
    if (sig === liveSig) return;
    liveSig = sig;
    node.textContent = "";
    if (!cue) { node.classList.remove("open"); return; }
    // the deck dropped the session (its d panel, a closed window): let go of
    // the capture so the browser's sharing indicator goes out with it
    if (cap && cap.key === cue.key && cue.state === "idle" &&
        cap.pc.connectionState === "connected") {
      releaseCapture();
      sig = [cue.slug, cue.state, liveNote, false].join("|");
      liveSig = sig;
    }
    node.classList.add("open");
    // NOT label(): that helper makes a `.preview-note`, which is absolutely
    // positioned to cover the preview box — it would swallow the whole pane
    var text = document.createElement("span");
    text.className = "presenter-live-state";
    text.textContent = liveNote || liveLabel(cue.state);
    node.appendChild(text);
    function add(cls, label, onClick) {
      var b = document.createElement("button");
      b.type = "button";
      b.className = cls;
      b.textContent = label;
      b.addEventListener("click", onClick);
      node.appendChild(b);
    }
    if (canShare && cue.state !== "unavailable" && cue.state !== "live" && cue.state !== "armed") {
      add("presenter-live-start", cue.state === "stalled" ? "Share again" : "Share a window",
          function () { shareLive(cue); });
    }
    if (cue.state === "live" || cue.state === "stalled" || cue.state === "armed") {
      add("presenter-live-stop", "Stop sharing", function () {
        releaseCapture();
        post({ type: "animatic-live", action: "stop", slug: cue.slug });
      });
    }
  }

  function post(msg) {
    if (window.opener) window.opener.postMessage(msg, "*");
  }

  function hello() {
    if (!window.opener) {
      say("Open this window from the deck: press s in the deck window.");
      return;
    }
    post({ type: "animatic-presenter-ready", schema: "animatic.presenter.v1",
           have: state ? state.startedAt : null });
  }

  window.addEventListener("message", function (e) {
    var d = e.data;
    if (!d || typeof d !== "object") return;
    if (window.opener && e.source !== window.opener) return;
    if (d.type === "animatic-live-answer") {
      if (!cap || cap.slug !== d.slug) return;
      var mine = cap;
      if (d.error) { giveUp(mine, "the deck could not take the share: " + d.error); return; }
      mine.pc.setRemoteDescription({ type: "answer", sdp: d.sdp }).catch(function () {
        giveUp(mine, LINK_FAILED);
      });
      return;
    }
    if (d.type === "animatic-preview") { quickPreview(d); return; }
    if (d.type !== "animatic-state") return;
    state = d;
    paint();
  });

  // tell the deck we are gone so its slide gets its own buttons back
  window.addEventListener("pagehide", function () {
    releaseCapture();
    post({ type: "animatic-presenter-closed" });
  });

  onClick("restart", function () { post({ type: "animatic-restart-clock" }); });
  onClick("prev", function () { post({ type: "animatic-prev" }); });
  onClick("next", function () { post({ type: "animatic-next" }); });

  // A layout switch: a class on <body>, its button pressed while on, and the
  // choice remembered per browser, never required (file:// storage can be
  // blocked). Returns the function that flips it (the button and its key).
  function layoutSwitch(cls, key, btn, then) {
    function set(on, save) {
      document.body.classList.toggle(cls, on);
      if (btn) btn.setAttribute("aria-pressed", on ? "true" : "false");
      if (save) { try { localStorage.setItem(key, on ? "1" : "0"); } catch (err) {} }
      if (then) then(on);
      fitNotes();
    }
    function flip() { set(!document.body.classList.contains(cls), true); }
    try { if (localStorage.getItem(key) === "1") set(true, false); } catch (err) {}
    if (btn) btn.addEventListener("click", flip);
    return flip;
  }
  // Notes above or below the slide image (key f): a laptop held at standing
  // height wants the notes at the top of the screen. Default is the image on top.
  var flipNotes = layoutSwitch("notes-top", "animatic-notes-top", el.flip);
  // The whole header at the bottom of the window (key h): on a laptop low on a
  // podium the line being read should be the top line of the screen.
  var flipHead = layoutSwitch("head-bottom", "animatic-head-bottom", el.headpos, function (on) {
    if (el.headpos) el.headpos.textContent = on ? "⇵ header to top" : "⇵ header to bottom";
  });
  // Contents (key l) in place of next up.
  var flipList = layoutSwitch("next-list", "animatic-next-list", el.list, paintList);

  // Text size of the current screen's notes only (next-up stays small).
  // Steps of 10%, remembered like the flip.
  var notesScale = 1;
  function setNotesScale(x, save) {
    notesScale = Math.max(0.6, Math.min(2.5, Math.round(x * 10) / 10));
    document.body.style.setProperty("--notes-scale", String(notesScale));
    if (save) { try { localStorage.setItem("animatic-notes-scale", String(notesScale)); } catch (err) {} }
    fitNotes();
  }
  try {
    var savedScale = parseFloat(localStorage.getItem("animatic-notes-scale"));
    if (savedScale > 0) setNotesScale(savedScale, false);
  } catch (err) {}
  onClick("smaller", function () { setNotesScale(notesScale - 0.1, true); });
  onClick("bigger", function () { setNotesScale(notesScale + 0.1, true); });

  document.addEventListener("keydown", function (e) {
    if (e.metaKey || e.ctrlKey || e.altKey) return;
    switch (e.key) {
      case "ArrowRight": case "ArrowDown": case "PageDown": case " ":
        e.preventDefault(); post({ type: "animatic-next" }); break;
      case "ArrowLeft": case "ArrowUp": case "PageUp":
        e.preventDefault(); post({ type: "animatic-prev" }); break;
      case "r": case "R":
        post({ type: "animatic-reload-media" });
        say("reloading this slide's media in the deck");
        window.setTimeout(function () { say(""); }, 1800);
        break;
      case "s": case "S": e.preventDefault(); window.close(); break;
      case "t": case "T": post({ type: "animatic-restart-clock" }); break;
      case "w": case "W":
        if (state && state.waypoint && !e.repeat) post({ type: "animatic-waypoint-resend" });
        break;
      case "f": case "F": flipNotes(); break;
      case "h": case "H": flipHead(); break;
      case "l": case "L": flipList(); break;
      case "[": setNotesScale(notesScale - 0.1, true); break;
      case "]": setNotesScale(notesScale + 0.1, true); break;
      case "p": case "P": post({ type: "animatic-timer", cmd: "pause" }); break;
      case "0": post({ type: "animatic-timer", cmd: "reset" }); break;
      case "+": case "=": post({ type: "animatic-timer", cmd: "add" }); break;
      case "-": case "_": post({ type: "animatic-timer", cmd: "sub" }); break;
      case "j": case "J": post({ type: "animatic-timer", cmd: "home" }); break;
    }
  });

  // one loop paints every clock; polled often so a grid step shows promptly,
  // but the values only change when clockNow() steps
  window.setInterval(tick, 200);
  hello();
  tick();
  if (window.opener && !state) say("Waiting for the deck to send its state.");
  window.setTimeout(hello, 1500);   // a slow deck still gets its handshake
  // A reloaded deck forgets this window and a presenter has no way to see that
  // happen, so keep saying hello: the deck re-adopts us and re-pushes state, and
  // ignores the hello while nothing has changed.
  window.setInterval(hello, 2000);


  // ---- quick select (docs/quick-select.md) -----------------------------------
  // `/` opens a search over the cue index this page carries. Picking a result
  // asks the deck to jump (animatic-jump); Esc asks it to return
  // (animatic-return). A result's preview is a clone of the deck's own slide,
  // fetched with animatic-preview-request and answered by animatic-preview, so
  // nothing here reads the deck or moves it except by message (file:// has no
  // other channel). The keydown handler is registered in the CAPTURE phase and,
  // while the box is open, stops every key before the handlers above see it.
  var qBox = document.getElementById("quick");
  var qIn = document.getElementById("quick-input");
  var qList = document.getElementById("quick-results");
  var qPrev = document.getElementById("quick-preview");
  onClick("quick-back", function () { post({ type: "animatic-return" }); });
  var qOpen = false, qRows = [], qSel = 0, qReq = 0;
  var QUICK_MAX = 12;

  function qWords(s) {
    return String(s || "").toLowerCase().split(/[^a-z0-9À-￿]+/).filter(Boolean);
  }
  // every typed word is the start of some word in the text
  function qHit(typed, hay) {
    for (var t = 0; t < typed.length; t++) {
      var ok = false;
      for (var h = 0; h < hay.length && !ok; h++) ok = hay[h].indexOf(typed[t]) === 0;
      if (!ok) return false;
    }
    return true;
  }

  // sections: each run of cues from one `quick:` section (the shelf, or an
  // include that declares one) is one row that jumps to its first screen
  var qSecs = [];
  (function () {
    var open = null;
    for (var k = 0; k < cues.length; k++) {
      var c = cues[k];
      if (!c.sec) { open = null; continue; }
      if (!open || open.id !== c.sec) {
        open = { id: c.sec, title: c.sec_title, first: k, shelf: !!c.quick,
                 words: qWords(c.sec_title + " " + (c.sec_kw || []).join(" ")) };
        qSecs.push(open);
      }
    }
  })();
  for (var qk = 0; qk < cues.length; qk++) {
    cues[qk]._w = [qWords(cues[qk].title + " " + (cues[qk].st || "")), qWords(cues[qk].sc)];
  }

  function qFirstLine(c) {
    var t = String(c.st || "").split("\n")[0];
    return t.length > 90 ? t.slice(0, 87) + "..." : t;
  }
  function qCueTitle(c) { return c.title || c.slug || qFirstLine(c) || cueTitle(c); }
  function qCueLabel(c, k) {
    if (c.sec_title) return c.sec_title;
    var sec = c.movement_number ? "Section " + c.movement_number
            : c.movement ? (c.movement_label || "Section") : "Opening";
    return sec + " · slide " + (k + 1);
  }

  function qSearch(text) {
    var typed = qWords(text), out = [];
    if (!typed.length) {
      for (var s = 0; s < qSecs.length; s++) {
        if (qSecs[s].shelf) out.push({ index: qSecs[s].first, title: qSecs[s].title, label: "shelf" });
      }
      return out;          // the menu: every shelf section, whatever the count
    }
    var cand = [], hidden = {};
    for (var i = 0; i < qSecs.length; i++) {
      if (qHit(typed, qSecs[i].words)) {
        cand.push({ score: 3, shelf: qSecs[i].shelf, k: qSecs[i].first,
                    row: { index: qSecs[i].first, title: qSecs[i].title,
                           label: qSecs[i].shelf ? "shelf" : "section" } });
        hidden[qSecs[i].first] = true;      // its first screen is this row
      }
    }
    for (var k = 0; k < cues.length; k++) {
      if (hidden[k]) continue;
      var c = cues[k], score = qHit(typed, c._w[0]) ? 2 : (qHit(typed, c._w[1]) ? 1 : 0);
      if (score) cand.push({ score: score, shelf: !!c.quick, k: k,
                             row: { index: k, title: qCueTitle(c), label: qCueLabel(c, k) } });
    }
    // best score first; shelf rows win a tie (they were written to answer
    // questions); then deck order, so the result is the same every time
    cand.sort(function (a, b) {
      return (b.score - a.score) || ((b.shelf ? 1 : 0) - (a.shelf ? 1 : 0)) || (a.k - b.k);
    });
    return cand.slice(0, QUICK_MAX).map(function (x) { return x.row; });
  }

  function qPaintRows() {
    qList.textContent = "";
    if (!qRows.length) {
      var none = document.createElement("li");
      none.className = "quick-none";
      none.textContent = qIn.value.trim() ? "nothing matches" : "no shelf sections in this deck";
      qList.appendChild(none);
      return;
    }
    qRows.forEach(function (r, n) {
      var li = document.createElement("li");
      li.className = "quick-row" + (n === qSel ? " sel" : "");
      li.setAttribute("role", "option");
      li.setAttribute("aria-selected", n === qSel ? "true" : "false");
      var t = document.createElement("span");
      t.className = "quick-title";
      t.textContent = r.title;
      var l = document.createElement("span");
      l.className = "quick-label";
      l.textContent = r.label;
      li.appendChild(t); li.appendChild(l);
      li.addEventListener("click", function () { qSel = n; qPick(); });
      qList.appendChild(li);
    });
    var on = qList.querySelector(".sel");
    if (on && on.scrollIntoView) on.scrollIntoView({ block: "nearest" });
  }

  function qShowPreview() {
    if (!qRows.length) { releaseVideos(qPrev); qPrev.textContent = ""; return; }
    var r = qRows[qSel], c = cues[r.index];
    if (c.live) { fillPreview(qPrev, null, c); return; }   // the existing no-preview label
    releaseVideos(qPrev);
    qPrev.textContent = "";
    qPrev.appendChild(label("loading preview"));
    qReq++;
    post({ type: "animatic-preview-request", index: r.index, rid: qReq });
  }
  // the deck's answer (see the message handler above)
  function quickPreview(d) {
    if (!qOpen || d.rid !== qReq || !qRows.length || qRows[qSel].index !== d.index) return;
    fillPreview(qPrev, d.preview, cues[d.index]);
  }

  function qRank() {
    qRows = qSearch(qIn.value);
    qSel = 0;
    qPaintRows();
    qShowPreview();
  }
  function qShow() {
    qOpen = true;
    qBox.hidden = false;
    qIn.value = "";
    qRank();
    qIn.focus();
  }
  function qHide() {
    qOpen = false;
    qBox.hidden = true;
    releaseVideos(qPrev);
    qIn.blur();
  }
  function qPick() {
    if (!qRows.length) return;
    var idx = qRows[qSel].index;
    qHide();
    post({ type: "animatic-jump", index: idx });
  }
  function qMove(by) {
    if (!qRows.length) return;
    qSel = (qSel + by + qRows.length) % qRows.length;
    qPaintRows();
    qShowPreview();
  }

  qIn.addEventListener("input", qRank);
  // a click elsewhere must not strand typing outside the box
  qIn.addEventListener("blur", function () {
    if (qOpen) window.setTimeout(function () { if (qOpen) qIn.focus(); }, 0);
  });
  qList.addEventListener("mousedown", function (e) { e.preventDefault(); });

  document.addEventListener("keydown", function (e) {
    var plain = !(e.metaKey || e.ctrlKey || e.altKey);
    if (!qOpen) {
      if (!plain) return;
      if (e.key === "/") { e.preventDefault(); e.stopImmediatePropagation(); qShow(); }
      else if (e.key === "Escape") { post({ type: "animatic-return" }); }
      return;
    }
    // open: nothing below this point reaches the handlers that own s, t, p, f,
    // 0, r, [, ] and the arrows; typing still lands in the input (no
    // preventDefault on a printable key)
    e.stopImmediatePropagation();
    if (!plain) return;
    switch (e.key) {
      case "Escape": e.preventDefault(); qHide(); break;
      case "ArrowDown": e.preventDefault(); qMove(1); break;
      case "ArrowUp": e.preventDefault(); qMove(-1); break;
      case "Enter": e.preventDefault(); qPick(); break;
      case "Tab": case "PageUp": case "PageDown": e.preventDefault(); break;
    }
  }, true);

  // the line under the header while the deck is away from the talk, and the
  // section title in place of "n / m" on a shelf screen
  function quickPaint() {
    if (!state) return;
    var c = cues[state.index] || null;
    var shelf = !!(c && c.quick);
    if (el.pos) el.pos.hidden = shelf;
    if (el.shelf) { el.shelf.hidden = !shelf; el.shelf.textContent = shelf ? (c.sec_title || "shelf") : ""; }
    if (el.quick) {
      var away = state.jumped || shelf;
      el.quick.hidden = !away;
      el["quick-text"].textContent = !away ? ""
        : "Quick: " + ((c && c.sec_title) || cueTitle(c)) + " · Esc returns to " +
          (state.jumped ? (state.returnTo + 1) : "the talk");
    }
  }

  // The waypoint line (docs/waypoints.md): shown only when the deck says it is
  // publishing (a build with the token), so a rehearsal build has no trace of it.
  var wpLine = el.waypoint;
  function waypointPaint() {
    if (!wpLine) return;
    var w = state && state.waypoint;
    wpLine.hidden = !w;
    if (!w) { wpLine.textContent = ""; return; }
    wpLine.classList.toggle("is-fail", !!w.word && w.status === "fail");
    var t = "";
    if (w.at) {
      var d = new Date(w.at), h = d.getHours();
      t = " " + (h % 12 || 12) + ":" + two(d.getMinutes()) + (h < 12 ? "am" : "pm");
    }
    wpLine.textContent = !w.word ? "Waypoint: none yet"
      : w.status === "ok" ? "Waypoint: " + w.word + " \u2713" + t
      : w.status === "fail" ? "Waypoint: " + w.word + " \u2717 not sent, w to retry"
      : "Waypoint: " + w.word + " \u2026 sending";
  }

  // Test surface for the layout harness (tools/presenter-probe.html): it fills
  // this page with a constructed state and drives the REAL paint path, so what
  // it measures is what a live push renders — including the notes fit ladder,
  // which only runs inside paint(). Render-only by design: it never posts back
  // to a deck, so a probe can never move a talk.
  window.presenter = {
    apply: function (s) { state = s; paint(); },
    current: function () { return state; }
  };
})();
"""


DEBUG_JS = r"""
(function () {
  "use strict";
  // Diagnostic dump on `i`. Three audiences, one payload:
  //   - the console, so the presenter can copy-paste it as a bug report
  //   - an on-screen panel, because devtools may not be open in a room
  //   - window.animatic.debug(), so an agent driving the deck can read it
  // The load-bearing part is the HIT TEST: today's two bugs were "the control
  // is there but something is on top of it" and "the state hides the control",
  // and neither is visible to a state-only check. This dump answers both.
  var slides = Array.prototype.slice.call(
    document.querySelectorAll(".animatic-slide"));
  var stage = document.getElementById("stage");
  var box = document.getElementById("debug-panel");
  var out = document.getElementById("debug-output");
  var problems = [];

  window.addEventListener("error", function (e) {
    problems.push("error: " + String(e.message || e));
  });
  window.addEventListener("unhandledrejection", function (e) {
    var r = e && e.reason;
    problems.push("rejection: " + String((r && r.message) || r));
  });

  function describe(el) {
    if (!el) return null;
    var cls = (typeof el.className === "string" && el.className)
      ? "." + el.className.split(" ")[0] : "";
    return el.tagName + cls;
  }

  // Inactive slides are hidden with visibility, not display, so their controls
  // still have a real rect. Without this, a hit test on a screen you are not
  // looking at blames a cover that does not exist (measured: the deck reported
  // "covered" on a healthy slide before this check existed).
  function hiddenAncestor(el) {
    var n = el;
    var outermost = null;
    while (n && n !== document.body) {
      var s = window.getComputedStyle(n);
      if (s.display === "none" || s.visibility === "hidden" || s.opacity === "0") {
        outermost = describe(n);   // keep walking: the useful answer is the
      }                            // outermost hider (the slide), not the leaf
      n = n.parentElement;
    }
    return outermost;
  }

  function hit(el) {
    if (!el) return null;
    var r = el.getBoundingClientRect();
    if (!r.width || !r.height) {
      return { target: describe(el), visible: false, note: "zero size" };
    }
    var hidden = hiddenAncestor(el);
    if (hidden) {
      return {
        target: describe(el),
        visible: false,
        hiddenBy: hidden,
        note: "not on the active screen"
      };
    }
    var top = document.elementFromPoint(r.left + r.width / 2, r.top + r.height / 2);
    return {
      target: describe(el),
      visible: true,
      rect: [Math.round(r.left), Math.round(r.top),
             Math.round(r.width), Math.round(r.height)],
      topAtCentre: describe(top),
      reachable: !!(top && (el === top || el.contains(top) || top.contains(el)))
    };
  }

  function trackOf(video) {
    try {
      var s = video && video.srcObject;
      return s && s.getVideoTracks ? s.getVideoTracks()[0] : null;
    } catch (err) { return null; }
  }

  function liveDump() {
    return Array.prototype.slice
      .call(document.querySelectorAll("[data-live-surface]"))
      .map(function (host) {
        var video = host.querySelector("video.live-surface");
        var state = host.getAttribute("data-live-state");
        var control = host.querySelector(
          state === "live" || state === "stalled" ? ".live-stop" : ".live-start");
        var track = trackOf(video);
        // letterbox: the frame hugging the picture is the thing a person
        // actually notices ("why does it have bars?"), and it is invisible to
        // every state check
        var box = host.getBoundingClientRect();
        var frameRatio = box.height ? box.width / box.height : null;
        var streamRatio = (video && video.videoWidth && video.videoHeight)
          ? video.videoWidth / video.videoHeight : null;
        return {
          slug: host.getAttribute("data-live-slug"),
          group: host.getAttribute("data-live-group"),
          state: state,
          video: video ? {
            hasStream: !!video.srcObject,
            paused: video.paused,
            readyState: video.readyState,
            size: video.videoWidth + "x" + video.videoHeight
          } : null,
          frame: { w: Math.round(box.width), h: Math.round(box.height) },
          streamRatio: streamRatio ? +streamRatio.toFixed(3) : null,
          letterboxed: (frameRatio && streamRatio)
            ? Math.abs(frameRatio - streamRatio) > 0.02 : null,
          track: track ? {
            label: track.label,
            muted: track.muted,
            readyState: track.readyState,
            enabled: track.enabled
          } : null,
          control: hit(control),
          status: (host.querySelector(".live-status") || {}).textContent || ""
        };
      });
  }

  function collect() {
    var cur = (window.animatic && window.animatic.current)
      ? window.animatic.current() : 0;
    var sec = slides[cur] || null;
    var heading = sec ? sec.querySelector(".slide-title") : null;
    var presenter = null;
    try {
      presenter = (window.animatic && window.animatic.presenter
        && window.animatic.presenter.open) ? window.animatic.presenter.open() : null;
    } catch (err) { presenter = "error: " + String(err); }
    return {
      schema: "animatic.debug.v1",
      deck: {
        slug: stage ? stage.getAttribute("data-deck") : null,
        title: document.title,
        screens: window.animatic.count(),
        shelf: slides.length - window.animatic.count(),
        hash: location.hash || "(none)"
      },
      env: {
        href: location.href,
        protocol: location.protocol,
        secureContext: window.isSecureContext,
        captureApi: !!(navigator.mediaDevices &&
                       navigator.mediaDevices.getDisplayMedia),
        viewport: window.innerWidth + "x" + window.innerHeight,
        dpr: window.devicePixelRatio
      },
      position: {
        ordinal: cur + 1,
        cue: sec ? sec.id : null,
        movement: sec ? Number(sec.getAttribute("data-movement")) : null,
        kind: sec ? sec.getAttribute("data-kind") : null,
        title: heading ? heading.textContent.trim() : null
      },
      panels: {
        notes: !!(document.getElementById("notes-panel") &&
                  document.getElementById("notes-panel").classList.contains("open")),
        hookup: !!(document.getElementById("hookup-panel") &&
                   document.getElementById("hookup-panel").classList.contains("open")),
        debug: !!(box && box.classList.contains("open"))
      },
      presenterOpen: presenter,
      hitTests: {
        nextButton: hit(document.getElementById("next-slide")),
        prevButton: hit(document.getElementById("prev-slide"))
      },
      live: liveDump(),
      problems: problems.slice(-8)
    };
  }

  function render(info) {
    var text = JSON.stringify(info, null, 2);
    if (out) out.textContent = text;
    console.log("--- animatic debug ---\n" + text + "\n--- end animatic debug ---");
    return text;
  }

  function toggle() {
    if (!box) return null;
    var opening = !box.classList.contains("open");
    if (opening) {
      var info = collect();
      box.classList.add("open");
      render(info);
      if (out && window.getSelection && document.createRange) {
        // pre-selected so a copy is one keystroke, no dragging
        var range = document.createRange();
        range.selectNodeContents(out);
        var sel = window.getSelection();
        sel.removeAllRanges();
        sel.addRange(range);
      }
      return info;
    }
    box.classList.remove("open");
    return null;
  }

  document.addEventListener("keydown", function (e) {
    if (e.metaKey || e.ctrlKey || e.altKey) return;
    if (e.key === "i" || e.key === "I") { e.preventDefault(); toggle(); }
    else if (e.key === "Escape" && box && box.classList.contains("open")) {
      box.classList.remove("open");
    }
  });

  if (window.animatic) {
    window.animatic.debug = collect;
    window.animatic.debugToggle = toggle;
  }
})();
"""


SIZE_JS = r"""
(function () {
  "use strict";
  // Size guide on `v`: the window's size in CSS pixels against a 1920x1080
  // projector, for rehearsing in an HD-sized window on a bigger monitor (a
  // page cannot resize the window it lives in). The readout says how far off
  // each side is and turns green on the exact size; when the window is larger,
  // a dashed frame from the top-left corner marks where 1920x1080 ends.
  var W = 1920, H = 1080;
  var box = document.getElementById("size-guide");
  var frame = document.getElementById("size-frame");
  if (!box || !frame) return;
  function side(have, want, grow, shrink) {
    var d = want - have;
    return d === 0 ? "" : (d > 0 ? grow + " " + d : shrink + " " + (-d));
  }
  function paint() {
    var w = window.innerWidth, h = window.innerHeight;
    var todo = [side(w, W, "wider by", "narrower by"),
                side(h, H, "taller by", "shorter by")].filter(Boolean);
    var hd = todo.length === 0;
    box.classList.toggle("hd", hd);
    box.textContent = w + " × " + h +
      (hd ? "  ·  HD" : "  ·  for HD: " + todo.join(", ")) +
      (window.devicePixelRatio !== 1 ? "  ·  zoom/scale " +
        Math.round(window.devicePixelRatio * 100) / 100 + "x" : "");
    frame.hidden = hd || (w < W && h < H);
    frame.style.width = Math.min(W, w) + "px";
    frame.style.height = Math.min(H, h) + "px";
  }
  function toggle() {
    var opening = !box.classList.contains("open");
    box.classList.toggle("open", opening);
    frame.classList.toggle("open", opening);
    if (opening) paint();
  }
  window.addEventListener("resize", function () {
    if (box.classList.contains("open")) paint();
  });
  document.addEventListener("keydown", function (e) {
    if (e.metaKey || e.ctrlKey || e.altKey) return;
    if (e.key === "v" || e.key === "V") { e.preventDefault(); toggle(); }
  });
})();
"""


MEDIA_JS = r"""
(function () {
  "use strict";
  // Media panel on `m`: every image and video in the deck, in slide order,
  // with what the browser has actually got (read from the elements, not
  // guessed), and a Load all button. Built for presenting from a served
  // folder, where a slow link used to leave slides blank with no error:
  //   ready    image decoded / video can play through without stalling
  //   loading  partly there (videos show how much is buffered)
  //   waiting  not asked for yet (videos stay preload="none" until near)
  //   failed   the request failed: a missing file shows up here
  // Load all warms videos two at a time, so images and the slide on screen
  // keep getting connections while it runs.
  var box = document.getElementById("media-panel");
  var list = document.getElementById("media-list");
  var sumEl = document.getElementById("media-summary");
  var btn = document.getElementById("media-load-all");
  if (!box || !list) return;
  var slides = Array.prototype.slice.call(
    document.querySelectorAll(".animatic-slide"));
  // A video that makes no progress for STALL_MS is skipped (marked stalled) so
  // one dead connection cannot hold the queue; MAX_MS caps a slow-but-moving one.
  var CONCURRENT = 2, STALL_MS = 12000, MAX_MS = 90000;
  var timer = null, running = false;

  // one row per file; a file shown on several slides is one row
  function inventory() {
    var rows = [], bySrc = {};
    for (var i = 0; i < slides.length; i++) {
      var els = slides[i].querySelectorAll("img.media-image, video.media-video");
      for (var j = 0; j < els.length; j++) {
        var el = els[j];
        // the attribute, not currentSrc: currentSrc stays "" on a video
        // until it loads, which would split one file into two rows
        var src = el.getAttribute("src") || "";
        if (!src) continue;
        var row = bySrc[src];
        if (!row) {
          row = { src: src, kind: el.tagName === "VIDEO" ? "video" : "image",
                  slides: [], els: [] };
          bySrc[src] = row; rows.push(row);
        }
        if (row.slides.indexOf(i) < 0) row.slides.push(i);
        row.els.push(el);
      }
    }
    return rows;
  }

  function bufferedPct(v) {
    var d = v.duration;
    if (!isFinite(d) || d <= 0) return 0;
    var got = 0;
    for (var k = 0; k < v.buffered.length; k++) got += v.buffered.end(k) - v.buffered.start(k);
    return Math.min(100, Math.round(got / d * 100));
  }

  function stateOf(row) {
    var best = { s: "waiting", pct: 0 };
    for (var k = 0; k < row.els.length; k++) {
      var el = row.els[k], st;
      if (row.kind === "image") {
        if (el.complete && el.naturalWidth > 0) st = { s: "ready", pct: 100 };
        else if (el.complete) st = { s: "failed", pct: 0 };
        else st = { s: "loading", pct: 0 };
      } else {
        var pct = bufferedPct(el);
        if (el.error || el.networkState === 3) st = { s: "failed", pct: 0 };
        else if (el.readyState >= 4 || (pct >= 100 && el.readyState >= 3)) st = { s: "ready", pct: pct };
        else if (el.hasAttribute("data-stalled")) st = { s: "stalled", pct: pct };
        else if (el.readyState > 0 || el.networkState === 2) st = { s: "loading", pct: pct };
        else st = { s: "waiting", pct: 0 };
      }
      if (rank(st.s) > rank(best.s)) best = st;
    }
    return best;
  }
  function rank(s) { return { failed: 5, ready: 4, loading: 3, stalled: 2, waiting: 1 }[s] || 0; }

  function name(src) {
    var q = src.split("?")[0];
    return decodeURIComponent(q.substring(q.lastIndexOf("/") + 1));
  }

  function paint() {
    var rows = inventory(), counts = { image: {}, video: {} }, html = [];
    for (var r = 0; r < rows.length; r++) {
      var row = rows[r], st = stateOf(row);
      counts[row.kind][st.s] = (counts[row.kind][st.s] || 0) + 1;
      counts[row.kind].all = (counts[row.kind].all || 0) + 1;
      var label = st.s;
      if (row.kind === "video" && st.s !== "failed" && st.s !== "waiting") label += " " + st.pct + "%";
      var nums = row.slides.map(function (n) { return n < window.animatic.count() ? n + 1 : "shelf"; }).join(", ");
      html.push('<li class="media-row media-' + st.s + '" data-slide="' + row.slides[0] + '">' +
        '<span class="media-state">' + label + '</span>' +
        '<span class="media-kind">' + row.kind + '</span>' +
        '<span class="media-name">' + esc(name(row.src)) + '</span>' +
        '<span class="media-where">' + nums + '</span></li>');
    }
    list.innerHTML = html.join("");
    function line(kind) {
      var c = counts[kind];
      if (!c.all) return "";
      return kind + "s " + (c.ready || 0) + "/" + c.all + " ready" +
        (c.stalled ? " · " + c.stalled + " stalled" : "") +
        (c.failed ? " · " + c.failed + " failed" : "");
    }
    var parts = [line("image"), line("video")].filter(Boolean);
    sumEl.textContent = parts.join(" · ") + (running ? " · loading all…" : "");
    btn.disabled = running;
  }

  function esc(t) {
    return String(t).replace(/[&<>"]/g, function (c) {
      return { "&": "&amp;", "<": "&lt;", ">": "&gt;", '"': "&quot;" }[c];
    });
  }

  function isReady(v) {
    return v.readyState >= 4 || (v.readyState >= 3 && bufferedPct(v) >= 100);
  }

  // Every video in the deck, autoplay or not. Running it again retries the
  // ones that stalled or failed.
  function loadAll() {
    if (running) return;
    running = true;
    var queue = [];
    for (var i = 0; i < slides.length; i++) {
      var vids = slides[i].querySelectorAll("video.media-video");
      for (var j = 0; j < vids.length; j++) {
        // pinned: the pager's look-behind release leaves it alone
        vids[j].setAttribute("data-pinned", "");
        if (!isReady(vids[j])) queue.push({ v: vids[j], i: i });
      }
    }
    var active = 0;
    function pump() {
      while (active < CONCURRENT && queue.length) start(queue.shift());
      if (!active && !queue.length) { running = false; }
      paint();
    }
    function kick(v, i) {
      var retry = v.hasAttribute("data-stalled") || v.error || v.networkState === 3;
      v.removeAttribute("data-stalled");
      if (window.animatic && window.animatic.warm) window.animatic.warm(i);
      // warm() only touches autoplay videos, and only once; cover the rest,
      // and re-request one that stalled or failed
      if (v.preload !== "auto") v.preload = "auto";
      if (retry || (v.readyState === 0 && v.networkState !== 2)) {
        try { v.load(); } catch (err) { /* never break the panel */ }
      }
    }
    function start(job) {
      active++;
      var v = job.v, done = false, poll, lastSig = "", lastMove = Date.now(), began = Date.now();
      function finish(stalled) {
        if (done) return;
        done = true; clearInterval(poll);
        v.removeEventListener("canplaythrough", onDone);
        v.removeEventListener("error", onDone);
        if (stalled === true && !isReady(v)) v.setAttribute("data-stalled", "");
        active--; pump();
      }
      function onDone() { finish(false); }
      v.addEventListener("canplaythrough", onDone);
      v.addEventListener("error", onDone);
      kick(v, job.i);
      poll = setInterval(function () {
        if (isReady(v)) { finish(false); return; }
        var sig = v.readyState + ":" + bufferedPct(v) + ":" + v.networkState;
        if (sig !== lastSig) { lastSig = sig; lastMove = Date.now(); }
        if (Date.now() - lastMove > STALL_MS || Date.now() - began > MAX_MS) finish(true);
      }, 1000);
      if (isReady(v)) finish(false);
    }
    pump();
  }

  function open() {
    box.classList.add("open");
    paint();
    if (!timer) timer = setInterval(paint, 500);
  }
  function close() {
    box.classList.remove("open");
    if (timer) { clearInterval(timer); timer = null; }
  }
  function toggle() { if (box.classList.contains("open")) close(); else open(); }

  btn.addEventListener("click", function (e) { e.preventDefault(); loadAll(); });
  list.addEventListener("click", function (e) {
    var li = e.target.closest ? e.target.closest("li[data-slide]") : null;
    if (li && window.animatic) {
      // a shelf slide is a jump, so Esc can still return to the talk
      var si = Number(li.getAttribute("data-slide"));
      if (si >= window.animatic.count()) window.animatic.jump(si);
      else window.animatic.go(si);
    }
  });
  document.addEventListener("keydown", function (e) {
    if (e.metaKey || e.ctrlKey || e.altKey) return;
    if (e.key === "m" || e.key === "M") { e.preventDefault(); toggle(); }
    else if (e.key === "Escape" && box.classList.contains("open")) close();
  });

  if (window.animatic) {
    window.animatic.media = function () {
      return inventory().map(function (row) {
        var st = stateOf(row);
        return { file: name(row.src), kind: row.kind, state: st.s,
                 buffered: st.pct, slides: row.slides.map(function (n) { return n + 1; }) };
      });
    };
    window.animatic.loadAllMedia = loadAll;
  }
})();
"""


# ---------------------------------------------------------------------------
# QUICK SELECT (docs/quick-select.md)
#
# The scripts above carry the quick-select logic for every deck: a deck with no
# `quick_sections` simply has an empty shelf (mainCount equals the slide count,
# no slide has data-quick).  This block is the presenter window's search markup,
# its style, and the text the build indexes for it.
# ---------------------------------------------------------------------------


QUICK_CSS = """<style>
  .quick[hidden] { display: none; }
  .quick {
    position: fixed; inset: 0; z-index: 90;
    display: flex; align-items: flex-start; justify-content: center;
    padding: 6vh 4vw 4vh;
    background: color-mix(in srgb, var(--stage-bg) 82%, transparent);
  }
  .quick-panel {
    width: min(70rem, 100%); max-height: 88vh;
    display: grid; grid-template-columns: minmax(0, 1fr) minmax(0, 1fr);
    grid-template-rows: auto minmax(0, 1fr); column-gap: 1.2rem; row-gap: 0.7rem;
    padding: 1rem 1.2rem 1.2rem; border-radius: 0.7em;
    background: var(--stage-bg); color: var(--stage-ink);
    border: 1px solid color-mix(in srgb, var(--stage-ink) 28%, transparent);
    box-shadow: 0 1.2rem 3rem rgba(0, 0, 0, 0.45);
  }
  .quick-input {
    grid-column: 1 / -1; font: inherit; font-size: 1.15rem;
    padding: 0.45em 0.7em; border-radius: 0.4em;
    color: var(--stage-ink); background: var(--stage-overlay-bg);
    border: 1px solid color-mix(in srgb, var(--stage-ink) 30%, transparent);
  }
  .quick-input:focus { outline: 2px solid var(--stage-accent); outline-offset: 1px; }
  .quick-results { list-style: none; margin: 0; padding: 0; overflow-y: auto; min-height: 0; }
  .quick-row, .quick-none {
    display: flex; flex-direction: column; gap: 0.1rem;
    padding: 0.4em 0.6em; border-radius: 0.35em; cursor: pointer;
  }
  .quick-none { cursor: default; color: var(--stage-muted); }
  .quick-row.sel { background: color-mix(in srgb, var(--stage-accent) 22%, transparent); }
  .quick-title { font-size: 1rem; overflow-wrap: anywhere; }
  .quick-label { font-size: 0.72rem; letter-spacing: 0.1em; text-transform: uppercase; color: var(--stage-muted); }
  .quick-prev { container-type: inline-size; min-width: 0; align-self: start; }
  .quick-prev .preview { width: 100%; max-height: none; min-height: 0; }
</style>
"""

QUICK_HTML = """<div class="quick" id="quick" role="dialog" aria-label="quick select" hidden>
<div class="quick-panel">
<input type="text" class="quick-input" id="quick-input" autocomplete="off" spellcheck="false" placeholder="Find a slide or a topic" aria-label="quick select search">
<ul class="quick-results" id="quick-results" role="listbox" aria-label="results"></ul>
<div class="quick-prev"><div class="preview" id="quick-preview"></div></div>
</div>
</div>
"""


def search_text(screen: Screen) -> str:
    """The text a screen shows, one line per block, for the presenter's quick
    search.  Stage notes and handout-only blocks are left out: they are not
    what an audience asks about."""
    lines = []
    for b in screen.blocks:
        if b.kind in ("heading", "quote", "quote-source", "stat", "lower",
                      "credits", "paraphrase", "code"):
            if b.text.strip():
                lines.append(plain_md(b.text))
        elif b.kind == "list":
            lines.extend(plain_md(i) for i in b.items if i.strip())
        elif b.kind == "table":
            lines.extend(plain_md(" ".join(r)) for r in b.rows)
    return "\n".join(lines)


def waypoint_words(talk: Talk) -> dict:
    """{slide index: word} for the screens the talk marks (docs/waypoints.md)."""
    return {i: s.waypoint for i, s in enumerate(talk.screens) if s.waypoint}


def waypoint_script(talk: Talk, token: Optional[str]) -> str:
    """The publishing module, or "" for a build without the token or without
    marks.  This is the ONLY place the token is written into any output."""
    token = (token or "").strip()
    words = waypoint_words(talk)
    wp = talk.meta.get("waypoints")
    if not token or not words or not isinstance(wp, dict) or not wp.get("url"):
        return ""
    cfg = json.dumps({"url": str(wp["url"]).strip(), "token": token,
                      "words": {str(i): w for i, w in words.items()}},
                     separators=(",", ":")).replace("<", "\\u003c")
    return f"<script>\n{WAYPOINT_JS.replace('__WAYPOINT_CFG__', cfg)}\n</script>\n"


def render_present(talk: Talk, resolver: MediaResolver, out_dir: Path,
                   waypoint_token: Optional[str] = None) -> Path:
    out_dir.mkdir(parents=True, exist_ok=True)
    theme = resolve_theme(talk)
    sections = []
    for i, screen in enumerate(talk.screens):
        # slide 1 is statically active: a deck is never a blank page even
        # before the pager script runs (progressive enhancement)
        first = " active" if i == 0 else ""
        sections.append(_present_section(talk, screen, resolver, first=first))
    meta = talk.meta
    title = html.escape(str(meta.get("title", deck_slug(talk))))
    # the capture script ships only to decks that have a live screen, so a
    # deck with no live card keeps byte-identical HTML
    has_live = any(
        resolver.resolve(s.media_shot.slug).live
        for s in talk.screens
        if s.media_shot and s.media_shot.slug
    )
    live_script = f"<script>\n{LIVE_JS}\n</script>\n" if has_live else ""
    # the timer module ships only to decks that have a timer, so a deck with
    # none keeps byte-identical HTML
    timer_script = (f"<script>\n{TIMER_JS}\n</script>\n"
                    if any(s.timer is not None for s in talk.screens) else "")
    waypoint_mod = waypoint_script(talk, waypoint_token)
    hookup = (
        '<aside class="hookup-panel" id="hookup-panel" aria-label="demo hookup">\n'
        '<h2 class="hookup-title">Demo hookup</h2>\n'
        '<p class="hookup-lede">Hook each live screen before the talk. '
        'The permission cannot be remembered, so this is once per session. '
        'Press <kbd>d</kbd> to close.</p>\n'
        '<div class="hookup-rows" id="hookup-rows"></div>\n'
        '</aside>\n'
    ) if has_live else ""
    doc = f"""<!DOCTYPE html>
<html lang="en">
<head>
<meta charset="utf-8">
<meta name="viewport" content="width=device-width, initial-scale=1">
<title>{title} — present view</title>
{style_blocks(talk)}
</head>
<body class="view-present">
<main class="stage" id="stage" data-deck="{html.escape(deck_slug(talk))}">
{chr(10).join(sections)}
</main>
<div class="progress-track"><div class="progress-fill" id="progress-fill"></div></div>
<nav class="pager-ui" aria-label="slides">
<button type="button" id="prev-slide" aria-label="previous">&#8249;</button>
<span class="counter"><span id="slide-cur">1</span> / <span id="slide-total">1</span></span>
<button type="button" id="next-slide" aria-label="next">&#8250;</button>
</nav>
<aside class="notes-panel" id="notes-panel" aria-live="polite"></aside>
<aside class="debug-panel" id="debug-panel" aria-label="diagnostics">
<div class="debug-head">diagnostics &middot; <code>i</code> to refresh &middot; <code>Esc</code> to close</div>
<pre id="debug-output" tabindex="0"></pre>
</aside>
<aside class="media-panel" id="media-panel" aria-label="media">
<div class="debug-head">media &middot; <code>m</code> or <code>Esc</code> to close &middot; click a row to go to its slide</div>
<div class="media-bar"><span id="media-summary"></span><button type="button" id="media-load-all" class="hookup-button">Load all</button></div>
<ol class="media-list" id="media-list"></ol>
</aside>
<div class="size-frame" id="size-frame" hidden></div>
<p class="size-guide" id="size-guide" aria-live="polite"></p>
<p class="deck-status" id="deck-status" role="status" aria-live="polite"></p>
{hookup}<script>
{PAGER_JS}
</script>
{timer_script}{waypoint_mod}<script>
{PRESENTER_JS}
</script>
<script>
{DEBUG_JS}
</script>
<script>
{MEDIA_JS}
</script>
<script>
{SIZE_JS}
</script>
{live_script}</body>
</html>
"""
    path = out_dir / "index.html"
    path.write_text(doc, encoding="utf-8")
    return path


def render_presenter(talk: Talk, resolver: MediaResolver, out_dir: Path,
                     waypoints_live: bool = False) -> Path:
    """The presenter window: present/presenter.html (docs/presenter-view.md).

    The speaker UI lives in a SECOND window, which means it cannot be a copy of
    the present view: two windows over the same folder may not be same-origin
    (a deck opened from `file://` gets an opaque origin per document), so the
    presenter cannot be loaded with its own pager and driven from outside. The
    split is therefore: this page carries the identity half of every cue (id,
    ordinal, movement, title, kind, live) as a build-time index, and the deck
    pushes the runtime half (script, stage notes, previews, position) by
    postMessage. The index is emitted from the same parse as cues.json, so a
    live screen is marked preview-less BEFORE anything runs, and the property
    suite can assert it without a browser.

    Relative-path rule: this file sits beside `index.html` in the out root's
    `present/` dir, which is what lets the deck's cloned slide markup (with its
    `../_media/...` srcs) render here unchanged.
    """
    out_dir.mkdir(parents=True, exist_ok=True)
    theme = resolve_theme(talk)
    meta = talk.meta
    title = html.escape(str(meta.get("title", deck_slug(talk))))

    tt = timing.load(Path(talk.source).parent if talk.source else Path.cwd())
    index = []
    for screen in talk.screens:
        # the clock the presenter plans against: measured > authored > estimated
        secs, _tier = tt.effective(f"{deck_slug(talk)}-{screen.idx:03d}",
                                   cue_estimate(screen, resolver, tt.wpm))
        shot = screen.media_shot
        ref = resolver.resolve(shot.slug) if (shot and shot.slug) else None
        mv = next((m for m in talk.movements if m.index == screen.movement), None)
        slug = next((s.slug for s in screen.shots if s.slug), "")
        index.append({
            "id": f"{deck_slug(talk)}-{screen.idx:03d}",
            "ordinal": screen.idx,
            "movement": screen.movement,
            "movement_label": mv.display if mv is not None else "",
            # the printed ordinal; 0 for an unnumbered (room-only) section
            "movement_number": (mv.number if mv.number is not None else mv.index) if mv is not None else 0,
            "kind": screen_kind(screen),
            "title": plain_md(screen_title(screen)) if screen_title(screen) else "",
            # names an untitled screen better than its kind does
            **({"slug": slug} if slug else {}),
            # a live screen has nothing to preview: the presenter labels it
            # instead of showing a thumbnail
            "live": bool(ref is not None and ref.live),
            # quick select: the search text (what the screen shows, what is
            # said; never the stage notes), and the section a screen belongs
            # to, with its title and keywords
            **({"quick": True} if screen.shelf else {}),
            **({"sec": screen.section[0], "sec_title": screen.section[1],
                "sec_kw": list(screen.section[2])}
               if screen.section else {}),
            # time left: this screen's seconds, and what the upcoming list
            # marks (an exercise or room screen, a countdown)
            "secs": round(secs, 1),
            **({"use": screen.use} if screen.use != "content" else {}),
            **({"timer": screen.timer[0]}
               if screen.timer is not None and screen.timer_parent is None else {}),
            "st": search_text(screen),
            "sc": screen_script(screen),
        })

    cue_index = json.dumps(
        {"schema": "animatic.presenter.v1",
         "deck": str(meta.get("title", deck_slug(talk))),
         "dur_seconds": timing.parse_dur(meta.get("dur")),
         "cues": index},
        ensure_ascii=False, separators=(",", ":"),
    ).replace("<", "\\u003c")   # cannot open a script element from data

    # the status line exists only in a build that publishes (it had the token)
    waypoint_line = ('<span class="wp-status" id="presenter-waypoint" hidden></span>\n'
                     if waypoints_live and waypoint_words(talk) else "")
    doc = f"""<!DOCTYPE html>
<html lang="en">
<head>
<meta charset="utf-8">
<meta name="viewport" content="width=device-width, initial-scale=1">
<title>{title} — presenter view</title>
{style_blocks(talk)}
{QUICK_CSS}</head>
<body class="view-presenter">
<div class="presenter">
<header class="presenter-head">
<section class="ph-cell ph-screen">
<p class="ph-label">Screen<span class="ph-pct" id="presenter-pct"></span></p>
<p class="ph-big"><button type="button" id="presenter-prev" class="ph-step" aria-label="previous screen" title="Previous (&larr;)">&#8249;</button><span class="presenter-pos" id="presenter-pos"><span id="presenter-ordinal">1</span><span class="ph-of"> / <span id="presenter-count">1</span></span></span><span class="presenter-shelf" id="presenter-shelf" hidden></span><button type="button" id="presenter-next" class="ph-step" aria-label="next screen" title="Next (&rarr;)">&#8250;</button></p>
<p class="ph-sub" id="presenter-where"></p>
<p class="ph-sub ph-quiet" id="presenter-cue"></p>
</section>
<section class="ph-cell ph-timer is-none" id="presenter-timer">
<p class="ph-label">Timer<span class="ph-timer-state" id="presenter-timer-state"></span></p>
<p class="ph-big" id="presenter-timer-digits">&mdash;</p>
<p class="ph-sub" id="presenter-timer-note"></p>
<p class="ph-sub ph-quiet">p pause &middot; 0 reset &middot; &plusmn; a minute<span id="presenter-timer-home" hidden> &middot; j back</span></p>
</section>
<section class="ph-cell ph-clock">
<p class="ph-label">Elapsed</p>
<p class="ph-big" id="presenter-elapsed">0:00</p>
<p class="ph-sub"><span id="presenter-wall">--:--</span> now</p>
<p class="ph-sub ph-quiet"><button type="button" id="presenter-restart" class="presenter-restart" title="Restart elapsed time and all timers (t)">t restart</button></p>
</section>
<section class="ph-cell ph-plan is-none" id="presenter-plan">
<p class="ph-label">Schedule</p>
<p class="ph-big" id="presenter-slack">&mdash;</p>
<p class="ph-sub"><span id="presenter-need"></span><span id="presenter-pace"></span></p>
<p class="ph-sub ph-quiet"><span id="presenter-onclock"></span><label class="presenter-slot">length <input type="text" inputmode="numeric" id="presenter-slot" size="3" maxlength="4" placeholder="none" autocomplete="off" title="Talk length: minutes you have, counted from the start of elapsed time"> min</label></p>
</section>
</header>
<p class="presenter-quick" id="presenter-quick" hidden><span id="presenter-quick-text"></span> <button type="button" id="presenter-quick-back" class="presenter-quick-back">Back to deck</button></p>
<main class="presenter-panes">
<section class="presenter-pane presenter-pane-current">
<div class="presenter-pane-head">
<h2 class="presenter-label">On screen now</h2>
<span class="presenter-tools">
<button type="button" id="presenter-smaller" aria-label="smaller notes text" title="Smaller notes text ([)">A&minus;</button>
<button type="button" id="presenter-bigger" aria-label="bigger notes text" title="Bigger notes text (])">A+</button>
<button type="button" id="presenter-flip" aria-label="put the notes above the slide image" title="Swap notes and slide image, top / bottom (f)">&#8645;</button>
</span>
</div>
<p class="presenter-title" id="presenter-title"></p>
<div class="presenter-flow">
<div class="preview" id="presenter-preview"></div>
<div class="presenter-live" id="presenter-live"></div>
<div class="presenter-notes" id="presenter-notes"></div>
</div>
</section>
<section class="presenter-pane presenter-pane-next">
<div class="presenter-pane-head">
<h2 class="presenter-label" id="presenter-next-label">Next up</h2>
<span class="presenter-tools">
<button type="button" id="presenter-list" aria-label="list the whole talk" title="Contents: the whole talk, in place of next up (l)">&#9776;</button>
</span>
</div>
<p class="presenter-title" id="presenter-next-title"></p>
<div class="preview" id="presenter-next-preview"></div>
<div class="presenter-notes" id="presenter-next-notes"></div>
<ol class="presenter-upcoming" id="presenter-upcoming" hidden></ol>
</section>
</main>
<footer class="presenter-foot">
<span class="presenter-deck">{title}</span>
<span class="presenter-status" id="presenter-status" role="status"></span>
{waypoint_line}<button type="button" id="presenter-headpos" class="presenter-headpos" aria-pressed="false" title="Move the clock and position header to the bottom of the window, so the notes start at the top (h)">&#8693; header to bottom</button>
</footer>
{QUICK_HTML}<script type="application/json" id="cue-index">{cue_index}</script>
<script>
{PRESENTER_UI_JS}
</script>
</div>
</body>
</html>
"""
    path = out_dir / "presenter.html"
    path.write_text(doc, encoding="utf-8")
    return path


def quote_paras_html(text: str) -> str:
    """A quote's paragraphs (blank `>` lines, kept as "\n\n") as <p>s."""
    return "".join(f"<p>{inline_md(p.strip()).replace(chr(10), '<br>')}</p>"
                   for p in text.split("\n\n") if p.strip())


# Quote length tiers on the slide (visible characters). A short quote gets a
# column wide enough to stay on one line; a long one a wide column at reading
# size. The pager's fitQuotes() still shrinks any quote that overflows.
QUOTE_SHORT_MAX = 60
QUOTE_LONG_MIN = 320


# A quote that is only one `code span` is text to type in, not words someone said
# (`> `Hi.``): the views give its blockquote the type-in class.
TYPE_IN_RE = re.compile(r"^`[^`\n]+`$")


def quote_kind_attr(text: str) -> str:
    return ' class="type-in"' if TYPE_IN_RE.match(text.strip()) else ""


# a type-in line that is only a web address (`> `example.org/page``): the
# document view links it, so a reader can click where the room typed
TYPE_IN_URL_RE = re.compile(r"^`((?:https?://)?(?:[a-z0-9-]+\.)+[a-z]{2,}(?:/[A-Za-z0-9_./#?=&%~-]*)?)`$")


def type_in_url(text: str) -> Optional[str]:
    """The full address of a type-in line that is only a web address (a bare
    `example.org/page` is https), else None."""
    m = TYPE_IN_URL_RE.match(text.strip())
    if not m:
        return None
    return m.group(1) if m.group(1).startswith("http") else "https://" + m.group(1)


def type_in_link(text: str, inner_html: str) -> str:
    url = type_in_url(text)
    if url is None:
        return inner_html
    return re.sub(r"(<code>.*?</code>)", lambda c: f'<a class="md-link" href="{html.escape(url)}">{c.group(1)}</a>',
                  inner_html, count=1, flags=re.S)


def link_address(b: Block) -> Optional[tuple]:
    """(label, address) of a block that is only a link: a paragraph or quote
    holding one link in any form, or a type-in web address."""
    if b.kind != "quote":
        return None
    url = type_in_url(b.text)
    if url is not None:
        return b.text.strip().strip("`"), url
    return talkparse.sole_link(b.text)


def link_url_block(screen: Screen) -> Optional[Block]:
    """`layout=link`: the screen's first block that is only a link, which the
    slide shows with its QR code."""
    return next((b for b in screen.blocks if link_address(b)), None)


def link_shown(b: Block) -> str:
    """A link's text as the room reads it: no `https://`, no trailing slash."""
    return re.sub(r"^https?://", "", plain_md(link_address(b)[0])).rstrip("/")


def link_breakable(b: Block) -> str:
    # a long address breaks after a `/`, `?` or `&`, never inside a word
    return re.sub(r"([/?&])(?=.)", r"\1<wbr>", html.escape(link_shown(b)))


def link_html(b: Block) -> tuple[str, str]:
    """The link's text, and a QR code for its address, drawn at build time as
    an SVG."""
    return (f'<p class="link-url">{link_breakable(b)}</p>',
            f'<div class="link-qr">{qr_svg(link_address(b)[1], "QR code for " + link_shown(b))}</div>')


def quote_size_class(text: str) -> str:
    n = len(re.sub(r"[*`]", "", text).replace("\n\n", " "))
    if n <= QUOTE_SHORT_MAX:
        return " quote-short"
    if n >= QUOTE_LONG_MIN or text.count("\n\n") >= 2:
        return " quote-long"
    return ""


def timer_clock(seconds: int) -> str:
    """`m:ss`, or `h:mm:ss` from an hour up (the same rule the pager script uses)."""
    h, rem = divmod(int(seconds), 3600)
    m, sec = divmod(rem, 60)
    return f"{h}:{m:02d}:{sec:02d}" if h else f"{m}:{sec:02d}"


def timer_digits_html(text: str) -> str:
    """The digits as fixed-width cells, so the figures never jiggle whatever
    the display face's numerals are (the pager script builds the same markup)."""
    cls = {":": "c", "+": "sg"}
    return "".join(f'<span class="{cls.get(ch, "d")}">{ch}</span>' for ch in text)


def timer_plate_html(timer: tuple, shape: str, parent: Optional[Screen] = None) -> str:
    """The present view's countdown for a screen's timer (seconds, phrase,
    corner).  `shape`: `inline` (in a line of text), `block` (a token alone on
    its line) or `corner` (a plate in the lower-right of the frame).  The pager's
    timer module (TIMER_JS) animates it; built as it is on arrival, it reads the
    full duration.  A continuation (`parent`, the screen whose countdown it
    shows) carries `data-timer-from`, that screen's slide index, so the pager
    paints the parent's running clock instead of starting one of its own."""
    seconds, phrase, _corner = timer
    tag = "span" if shape == "inline" else "div"
    src = f' data-timer-from="{parent.idx - 1}"' if parent is not None else ""
    return (
        f'<{tag} class="timer-plate timer-{shape}" role="timer" data-timer="{seconds}"{src} '
        f'aria-label="{html.escape(phrase)} timer">'
        f'<span class="timer-digits" aria-hidden="true">{timer_digits_html(timer_clock(seconds))}</span>'
        f'<span class="timer-state"></span></{tag}>'
    )


def screen_where(screen) -> str:
    """Where an author finds a screen: its line in the talkfile, or, for a screen
    that came from an included file, the include directive's line and that file
    (the shots of an included file are pinned to the directive's line)."""
    start = screen.line_range[0]
    inc = screen.include
    return f"line {start}, from {inc}" if inc else f"line {start}"


def timer_reveal_wanted(screen: Screen) -> bool:
    """True when any shot of the screen says `reveal=timer`."""
    return any("timer" in reveal_modes(sh.flags) for sh in screen.shots)


def timer_armed(screen: Screen) -> bool:
    """A screen whose countdown stays hidden and stopped until a next-press
    shows it and starts it: `reveal=timer` on a screen that has a valid timer.
    Without a timer the flag is ignored (check 44), and a continuation (`[timer]`)
    is never revealed: its clock is already the parent's."""
    return (screen.timer is not None and screen.timer_parent is None
            and timer_reveal_wanted(screen))


def timer_reminder_html(screen: Screen) -> str:
    """Presenter-view-only line at the END of the notes of a `reveal=timer` screen
    whose script has no `[n]` / `[next]` cue: the presenter must press next to start
    the timer and keeps forgetting. Generated, never authored; not in speaker_notes(),
    so the reading copy, document view and cue estimate never see it."""
    if not timer_armed(screen):
        return ""
    if any(b.nexts for b in screen.blocks if b.kind == "vo"):
        return ""
    return ('<p class="timer-reminder"><strong>Press next to start the timer '
            f'({timer_clock(screen.timer[0])})</strong></p>')


def timer_first(screen: Screen) -> bool:
    """Document order for the revealables: a revealed timer comes BEFORE the
    revealed list's items when its `[Timer: ...]` is written above the list (a
    corner timer has no visual position, so where the line is written decides).
    Written below the list, or inside the list's own items, or with no revealed
    list on the screen, the timer is the last step, as it always was."""
    if not timer_armed(screen):
        return False
    stepped = reveal_stepped(screen)
    lst = stepped[0] if stepped else None
    tb = screen.timer_block
    return lst is not None and tb is not None and tb is not lst and tb.line < lst.line


def timer_sub(text_html: str, b, mode: str = "present") -> str:
    """Replace the block's live `[Timer: ...]` token (the first valid one, which
    the parser accepted) inside already-rendered HTML.  Present view: the
    countdown in place, or nothing for `corner` (the plate goes to the corner).
    Document view: the quiet words `8 minute timer`, or nothing for `corner`.
    Any other token (invalid, a second one) stays literal text."""
    if b.timer is None:
        return text_html
    for m in TIMER_TOKEN_RE.finditer(text_html):
        got = timer_match(m)
        if got is None:
            continue
        if b.timer[2]:
            rep_ = ""
        elif mode == "present":
            rep_ = timer_plate_html(b.timer, "inline", b.timer_parent)
        else:
            rep_ = ""       # the reading copy never prints a timer
        return text_html[:m.start()] + rep_ + text_html[m.end():]
    return text_html


def list_marker(talk: Talk, screen: Screen) -> str:
    """The marker this screen's bulleted lists show (spec: Flags, `bullets`):
    the shot's `bullets=`, else the frontmatter `bullets:`, else `none`."""
    flags = screen.shots[0].flags if screen.shots else {}
    v = flags.get("bullets")
    if v in BULLETS_VALUES:
        return v
    deck = str(talk.meta.get("bullets", "") or "").strip().lower()
    return deck if deck in BULLETS_VALUES else "none"


def list_html(b, reveal: bool = False, start: Optional[int] = 0, cols: bool = False,
              offset: int = 0, marker: str = "") -> str:
    """A list block: `<ol>` for numbered items, `<ul>` otherwise.  Sub-points
    (`b.depths`) nest as `<ul>` inside the item above.

    `reveal` (shot flag `reveal=list`) marks each item, sub-points included,
    with its step number in document order and the list with `data-reveal`;
    `start` items are showing when the slide opens (None: this list is not the
    first thing that steps, so the marker is on the element before it).  The
    pager hides the rest and shows one more per next-press.  `offset` is the
    number of steps before this list on the screen (stacked quotes written
    above it), so step numbers run in document order across the screen.

    `cols` (shot flag `layout=cols`) sets the list as a two-column grid: the
    top-level items fill the left column first, so `--cols-rows` is half of
    them, rounded up (the stylesheet does the rest).

    `marker` (list_marker) classes a bulleted list `bullets-<marker>` for the
    slide and the reading copy; a numbered list keeps its numbers. Speaker
    notes pass none and keep plain bullets.
    """
    tag = "ol" if b.ordered else "ul"
    mcls = f' class="bullets-{marker}"' if marker and not b.ordered else ""
    depths = list(b.depths) or [0] * len(b.items)
    top = sum(1 for dp in depths if dp == 0) or 1
    out = [f"<{tag}" + mcls + (f' data-reveal="{start}"' if reveal and start is not None else "")
           + (f' data-cols style="--cols-rows:{-(-top // 2)}"' if cols else "") + ">"]
    d = 0
    for n, (text, depth) in enumerate(zip(b.items, depths), 1):
        depth = min(depth, d + 1) if n > 1 else 0
        if n == 1:
            pass
        elif depth > d:
            out.append("<ul>")
        else:
            out.append("</li>" + "</ul></li>" * (d - depth))
        d = depth
        out.append(f'<li data-step="{offset + n}">' if reveal else "<li>")
        out.append(inline_md(text))
    out.append("</li>" + "</ul></li>" * d + f"</{tag}>")
    return "".join(out)


def table_html(b) -> str:
    """A table block; rows[0] is a header row when the source marked one."""
    rows = list(b.rows)
    head = ""
    if b.header and rows:
        cells = "".join(f"<th>{inline_md(c)}</th>" for c in rows.pop(0))
        head = f"<thead><tr>{cells}</tr></thead>"
    body = "".join(
        "<tr>" + "".join(f"<td>{inline_md(c)}</td>" for c in row) + "</tr>"
        for row in rows)
    return f'<table class="md-table">{head}<tbody>{body}</tbody></table>'


# a source line that starts with a list marker or indentation hangs its wrapped
# rows under the text after it (layout only; the characters never change)
_HANG_RE = re.compile(r"^([ \t]*(?:[-*+]|\d+[.)])[ \t]+|[ \t]+)")


def code_html(b) -> str:
    """A fenced block (spec: Text, fenced code): the lines exactly as written,
    HTML-escaped, in a <pre>.  No markdown, no inline code, no cites.  Each
    source line is its own block <span> that ends in its own newline, so the
    text (and copy/paste) is the source's lines exactly, while a long line can
    wrap under a hanging indent: padding-left and a negative text-indent of
    the marker width, in ch."""
    out = []
    for line in b.text.split("\n"):
        m = _HANG_RE.match(line)
        hang = len(m.group(1).expandtabs(4)) if m else 0
        style = f' style="padding-left:{hang}ch;text-indent:-{hang}ch"' if hang else ""
        out.append(f'<span class="cl"{style}>{html.escape(line, quote=False)}\n</span>')
    return f'<pre class="code-block">{"".join(out)}</pre>'


def _present_section(talk: Talk, screen: Screen, resolver: MediaResolver,
                     first: str = "") -> str:
    mshot = screen.media_shot
    ref = resolver.resolve(mshot.slug) if (mshot and mshot.slug) else None
    flags = mshot.flags if mshot else {}
    cue_id = f"{deck_slug(talk)}-{screen.idx:03d}"
    mv = screen.movement
    black = is_black_screen(screen)
    credits_screen = is_credits_screen(screen)
    # slide-level flags come from the screen's first shot (`fit` hero cards)
    sflags = screen.shots[0].flags if screen.shots else {}
    has_body = any(b.kind in ("heading", "stat", "quote", "list", "table")
                   or (b.kind == "code" and b.text.strip())
                   or (b.kind == "timer" and not (b.timer and (b.timer[2] or b.timer_quiet)))
                   for b in screen.blocks)
    tm = screen.timer

    inner = []
    if ref is not None:
        # fit=contain / fit=cover always reach the media; fit=hero is read
        # at slide level (text-fit below) and leaves the media at its default
        under_ref = resolver.resolve(flags["under"]) if flags.get("under") else None
        frames = None
        if ref.steps and not ref.live:
            if mshot.cont:
                # a `continue` screen is the same picture carrying on, so it
                # opens on the frame the last screen ended on and does not step
                ref = dataclasses.replace(resolver.resolve(ref.steps[-1]), slug=ref.slug,
                                          alt=ref.alt)
            elif "off" not in reveal_modes(flags) and under_ref is None:
                frames = [resolver.resolve(n) for n in ref.steps]
        if flags.get("still") and ref.doc_file and not ref.live:
            # the shot's own `still=` frame beats the card's (a video's
            # data-still, which the still view shows; see PAGER_JS)
            own = resolver.doc_still(ref, flags["still"])
            if own:
                ref = dataclasses.replace(ref, doc_file=own)
        inner.append(media_zone_html(ref, dict(flags), chain=mshot.chain, under=under_ref,
                                     frames=frames))
        if ref.captions and not ref.live and not frames:
            inner.append(CAPTIONS_BOX)

    if credits_screen:
        # full end-roll: optional title + entries in balanced columns
        entries = credits_entries(screen)
        h = screen.first_heading
        title = (
            f'<h2 class="credits-title">{inline_md(h.text)}</h2>'
            if h is not None and h.text.strip()
            else ""
        )
        many = " many" if len(entries) >= 3 else " few"
        items = "".join(
            f'<p class="credits-entry">{inline_md(b.text)}</p>'
            for b in entries
        )
        inner.append(
            f'<div class="credits-screen{many}">{title}'
            f'<div class="credits-columns">{items}</div></div>'
        )
    else:
        body = []
        i = 0
        blocks = screen.blocks
        # `reveal=list` (any shot of the screen): the first list's items appear
        # one per next-press.  With nothing on screen before the list, item 1
        # is showing on arrival; with a title first, none are.
        cols_done = False
        link_b = link_url_block(screen) if sflags.get("layout") == "link" else None
        link_qr = link_html(link_b)[1] if link_b is not None else ""
        if sflags.get("layout") == "link" and link_b is None:
            print(f"warn      : {cue_id} ({screen_where(screen)}): layout=link needs a link on its own "
                  f"paragraph ([example.org/page](https://example.org/page)); ignored")
        modes = screen_reveal_modes(screen)
        named = set()
        for sh in screen.shots:
            named |= reveal_named(sh.flags)
        step_list = "list" in modes and any(b.kind == "list" and len(b.items) >= 2 for b in blocks)
        step_quotes = "quote" in modes and sum(1 for b in blocks if b.kind == "quote") >= 2
        step_sources = "source" in modes and any(
            b.kind == "quote" and quote_source_block(screen, b) is not None for b in blocks)
        if "list" in named and not step_list:
            print(f"warn      : {cue_id} ({screen_where(screen)}): reveal=list needs a list of 2 or more items on the screen; ignored")
        if "quote" in named and not step_quotes:
            print(f"warn      : {cue_id} ({screen_where(screen)}): reveal=quote needs 2 or more quotes on the screen; ignored")
        if "source" in named and not step_sources:
            print(f"warn      : {cue_id} ({screen_where(screen)}): reveal=source needs a quote with a ~ source line on the screen; ignored")
        # `reveal=list` / `reveal=quote` (a bare `reveal` does both): the first
        # list's items and the stacked quotes step one per press, numbered in
        # document order.  The first thing that steps carries the arrival marker:
        # none showing when a title (or anything) is written before it, else its
        # first step.
        step_n = 0
        first_step = True
        while i < len(blocks):
            b = blocks[i]
            # VO never renders on the slide body (cinematic slides; VO is
            # spoken, shown in speaker notes only).
            if b.kind == "vo":
                i += 1
                continue
            if b.kind == "heading":
                lvl = min(b.level or 2, 3)
                # a heading right after a shallower one is its subtitle
                prev = blocks[i - 1] if i > 0 else None
                sub = (prev is not None and prev.kind == "heading"
                       and (b.level or 2) > (prev.level or 2))
                cls = "slide-title subtitle" if sub else "slide-title"
                body.append(f"<h{lvl} class='{cls}'>{timer_sub(inline_md(b.text), b)}</h{lvl}>")
            elif b is link_b and (b.link or b.kind != "quote"):
                # layout=link: a link on its own paragraph is set plain beside
                # the QR code.  A quoted one keeps the quote's look, below.
                if i + 1 < len(blocks) and blocks[i + 1].kind == "quote-source":
                    i += 1
                body.append(link_html(b)[0])
            elif b.kind == "quote":
                # quote + its attribution share one centered block, with the
                # credit line hugging the block's right edge
                nxt = blocks[i + 1] if i + 1 < len(blocks) else None
                has_src = nxt is not None and nxt.kind == "quote-source" and nxt.text.strip()
                if has_src:
                    i += 1
                # reveal=quote / reveal=source: the quote's own press, then its
                # citation's. The first thing that steps carries the arrival
                # marker (a citation that steps first has its quote already up).
                qattr = ""
                if step_quotes:
                    step_n += 1
                    qattr = f' data-step="{step_n}"'
                    if first_step:
                        qattr += f' data-reveal="{0 if (body or timer_first(screen)) else 1}"'
                        first_step = False
                sattr = ""
                if has_src and step_sources:
                    step_n += 1
                    sattr = f' data-step="{step_n}"'
                    if first_step:
                        sattr += ' data-reveal="0"'
                        first_step = False
                src = (f'<p class="quote-source"{sattr}>{inline_md(nxt.text)}</p>'
                       if has_src else "")
                words, sized = quote_paras_html(b.text), b.text
                if b is link_b:
                    # the quoted address reads like the plain one, in the
                    # quote's look (a type-in box for a code span)
                    words = link_breakable(b)
                    if TYPE_IN_RE.match(b.text.strip()):
                        words = f"<code>{words}</code>"
                    words, sized = f"<p>{words}</p>", link_shown(b)
                body.append(
                    f'<div class="quote-block{quote_size_class(sized)}"{qattr}>'
                    f'<div class="quote-plate" aria-hidden="true"></div>'
                    f"<blockquote{quote_kind_attr(b.text)}>{timer_sub(words, b)}</blockquote>"
                    f"{src}</div>"
                )
            elif b.kind == "list":
                as_cols = sflags.get("layout") == "cols" and not cols_done
                cols_done = cols_done or as_cols   # only the first list takes the columns
                if step_list:
                    start = (0 if (body or timer_first(screen)) else 1) if first_step else None
                    body.append(timer_sub(list_html(b, True, start, as_cols, offset=step_n,
                                                    marker=list_marker(talk, screen)), b))
                    step_n += len(b.items)
                    first_step = False
                    step_list = False   # only the first list reveals
                else:
                    body.append(timer_sub(list_html(b, cols=as_cols, marker=list_marker(talk, screen)), b))
            elif b.kind == "table":
                body.append(table_html(b))
            elif b.kind == "code":
                if b.text.strip():
                    body.append(code_html(b))
            elif b.kind == "stat":
                body.append(f'<div class="stat">{timer_sub(inline_md(b.text), b)}</div>')
            elif b.kind == "paraphrase":
                # Our words, not the source's: no quotation styling. The block
                # rides alongside the quote above it on the same screen (the
                # both-up screen, spec: Roles).
                if b.text.strip():
                    body.append(
                        f'<div class="paraphrase-block">'
                        f'<p class="paraphrase-text">{timer_sub(inline_md(b.text), b)}</p></div>'
                    )
            elif b.kind == "timer":
                # a token alone on its line: the countdown as a block of large
                # digits in the flow (a `corner` token draws nothing here); an
                # invalid or second token is left as literal text
                if b.timer is None:
                    body.append(f'<p class="timer-literal">{html.escape(b.text)}</p>')
                elif b.timer_quiet:
                    # `([Timer: 5m])`: runs for the presenter window only; the
                    # audience's slide draws nothing
                    body.append(timer_plate_html(b.timer, "block", b.timer_parent).replace(
                        'class="timer-plate ', 'class="timer-plate timer-private ', 1))
                elif not b.timer[2]:
                    body.append(timer_plate_html(b.timer, "block", b.timer_parent))
            # lower / credits overlays are positioned (below); credits entries
            # on a credits screen were rendered above.
            i += 1

        if link_qr:
            # the text is one column and the QR code stands beside it
            body = [f'<div class="link-text">{"".join(body)}</div>', link_qr]
        if body:
            inner.append(f'<div class="screen-body">{"".join(body)}</div>')

        for b in overlay_blocks(screen):
            if b.kind == "lower" and b.text.strip():
                inner.append(f'<div class="lower-third">{link_md(b.text)}</div>')
            elif b.kind == "credits" and b.text.strip():
                inner.append(f'<div class="credits-line">{link_md(b.text)}</div>')

    if tm is not None and tm[2]:
        inner.append(timer_plate_html(tm, "corner", screen.timer_parent))

    # speaker notes: VO + stage directions (never on the slide body). The
    # stage-note class is deliberately NOT "stage": `.stage` is the present
    # view's fixed, full-viewport slide container, so a paragraph carrying
    # `class="stage"` inside the notes panel resolved to `position: fixed;
    # inset: 0` and covered the whole screen instead of sitting in the panel.
    notes = []
    # speaker notes: VO + stage directions (never on the slide body). The
    # stage-note class is deliberately NOT "stage": `.stage` is the present
    # view's fixed, full-viewport slide container, so a paragraph carrying
    # `class="stage"` inside the notes panel resolved to `position: fixed;
    # inset: 0` and covered the whole screen instead of sitting in the panel.
    #
    # The notes are a reading copy of the slide: his words, the payloads he
    # reads off, and the screen's text that follows his words — or all of the
    # slide's text, on a screen with no words of its own (spec: Text — The
    # reading copy).
    notes_html = "".join(html for _b, html in speaker_notes(screen))
    notes_html += timer_reminder_html(screen)

    cls = "animatic-slide" + first
    if sflags.get("fit") == "hero" and not credits_screen and (
            screen.media_shot is None or has_body):
        # fit=hero = hero text as big as the slide allows, including over
        # full-bleed media. fit=contain / fit=cover only say how media fits:
        # before 2026-09-28 any fit on a screen with a heading also turned on
        # hero text and dropped the contain (bots-traffic, mania-vs-ai)
        cls += " text-fit"
    if any(b.kind == "code" and b.text.strip() for b in screen.blocks):
        cls += " has-code"
    if tm is not None:
        cls += " has-timer" + (" timer-has-corner" if tm[2] else "")
    layout_name = sflags.get("layout")
    if layout_name == "duo" and screen.media_shot is not None:
        cls += " duo"
        # A duo screen whose object is a LIVE capture is a demo slide, and it
        # takes demo proportions (themes/components.css): the capture leads and
        # the text is the margin note. The plain duo split gives the capture
        # 32vw, which is a framed object's size and reads as a small window in
        # the room (a small live window was hard to read).
        if ref is not None and ref.live:
            cls += " duo-live"
    if layout_name == "titled" and screen.media_shot is not None:
        cls += " titled"
    if layout_name == "split" and screen.media_shot is not None:
        cls += " split"
    if layout_name == "cols":
        cls += " cols"
    if layout_name == "link" and link_url_block(screen) is not None:
        cls += " link"
    # per-slide text mode (shot flag `text=light|dark`): the author picks the
    # text colour for the ground — light glyphs for dark imagery, ink for
    # bright. Defaults to the room's identity colour (theme handles it).
    if sflags.get("text") in ("light", "dark"):
        cls += f" text-{sflags['text']}"
    # `place=top|bottom`: the text block sits at that end of the frame, so the
    # middle of the picture stays clear (layout=titled places its own heading)
    if sflags.get("place") in ("top", "bottom") and layout_name != "titled":
        cls += f" place-{sflags['place']}"
    # `clear=N`: the text and the dim fade out N seconds after arrival
    clear_s = sflags.get("clear") if not clear_blocked(screen) else None
    if clear_s is not None:
        cls += " clears"
    layout_name = flags.get("layout")
    piece_active = (layout_name == "piece") or ("piece" in flags)
    if ref is not None and flags.get("layout") in (None, "link") and "piece" not in flags:
        # full-bleed background media under screen text (image or video):
        # the common case; themes style the text zone for this ground
        cls += " over-media"
    if black:
        cls += " black-beat"
    # slide ground (shot flag / card key `bg`): a hex colour, or `auto` = the
    # media's own top-left colour, so a contained picture meets its letterbox
    # without a seam.  Unreadable media under `auto` leaves the theme ground.
    bg_val = sflags.get("bg")
    if bg_val == "auto":
        bg_val = (corner_colour(ref.origin or ref.file)
                  if ref is not None and ref.found and not ref.live else None)
        # `auto` also picks the text: light on a dark ground, dark on a bright
        # one, unless the shot or its card already says (`text=`)
        if bg_val and sflags.get("text") not in ("light", "dark"):
            r, g, b = (int(bg_val[i:i + 2], 16) / 255 for i in (1, 3, 5))
            lin = [c / 12.92 if c <= 0.04045 else ((c + 0.055) / 1.055) ** 2.4 for c in (r, g, b)]
            lum = 0.2126 * lin[0] + 0.7152 * lin[1] + 0.0722 * lin[2]
            cls += " text-dark" if lum > 0.18 else " text-light"
    styles = ([f"background:{bg_val}"] if bg_val else []) + (
        [f"--clear-after:{float(clear_s):g}s"] if clear_s is not None else [])
    bg_attr = f' style="{";".join(styles)}"' if styles else ""
    slide_inner = "".join(inner)
    # a shelf screen names its section, so the pager can keep paging inside it
    quick_attr = (f' data-quick="{html.escape(screen.section[0], quote=True)}"'
                  if screen.shelf and screen.section else "")
    if bare_reveal_empty(screen):
        print(f"warn      : {cue_id} ({screen_where(screen)}): reveal has nothing to reveal on this screen "
              f"(no list of 2 or more items, no timer); ignored")
    if screen.timer_span and screen.timer_parent is None:
        # a countdown continued below: the pager keys the group off this slide,
        # and `j` finds it from anywhere up to its last continuation
        slide_inner = slide_inner.replace(
            'class="timer-plate ',
            f'data-timer-span="{screen.timer_span[-1].idx - 1}" class="timer-plate ', 1)
    if timer_reveal_wanted(screen):
        if screen.timer_parent is not None:
            print(f"warn      : {cue_id} ({screen_where(screen)}): reveal=timer on a [timer] continuation is ignored: "
                  f"it shows the countdown above it, which is already running")
        elif screen.timer is None:
            if any("timer" in reveal_named(sh.flags) for sh in screen.shots):
                print(f"warn      : {cue_id} ({screen_where(screen)}): reveal=timer needs a [Timer: ...] on the screen; ignored")
        else:
            # hidden from the start (the pager's step shows it); the timer
            # module starts it on that step, never on arrival
            slide_inner = slide_inner.replace(
                'class="timer-plate ',
                f'data-timer-reveal="{"first" if timer_first(screen) else "last"}" class="timer-plate pending ', 1)
    # hooks for a talk stylesheet (docs/styling.md): the card's `class:` and its slug
    if ref is not None and ref.css_class:
        cls += " " + ref.css_class
    shot_attr = f' data-shot="{html.escape(mshot.slug, quote=True)}"' if (mshot and mshot.slug) else ""
    return (
        f'<section id="{cue_id}" class="{cls}" data-movement="{mv}"'
        f' data-kind="{screen_kind(screen)}"{shot_attr}{quick_attr}{bg_attr}>'
        f'{slide_inner}'
        f'<aside class="notes">{notes_html}</aside>'
        f"</section>"
    )


# ---------------------------------------------------------------------------
# DOCUMENT view (static HTML handout; print-to-PDF via @media print)
# ---------------------------------------------------------------------------


# Print breaks (2026-11-14). Keeping every screen whole left a third of many
# pages blank: a long screen that missed the page jumped whole to the next.
# Now only a short screen is kept whole (a page break never strands a line or
# two of it); a longer one may break, with its figure held to the paragraph
# after it and at least three lines each side of a break (components.css).
PRINT_KEEP_SHARE = 0.4          # of a printed page's text height
_PRINT_WORDS_PER_LINE = 13      # letter, 15 mm margins, 11 pt
_PRINT_LINES_PER_PAGE = 44
_PRINT_FIGURE_LINES = 14        # a capped figure (68 mm) and its margins


def _print_share(body_html: str) -> float:
    """Roughly how much of a printed page a screen's document HTML fills."""
    lines = 0.0
    for para in re.split(r"</?(?:p|li|h[2-4]|blockquote|pre|tr)\b", body_html):
        words = len(re.sub(r"<[^>]+>", " ", para).split())
        if words:
            lines += -(-words // _PRINT_WORDS_PER_LINE) + 0.5
    lines += _PRINT_FIGURE_LINES * body_html.count('<figure class="shot')
    return lines / _PRINT_LINES_PER_PAGE


def _figure_css(talk: Talk, override=None) -> str:
    """The handout's figure width (frontmatter `handout-figures:`, or the
    `override` from the command line): `capped` (the default: natural width,
    at most 68 mm tall), `full` (the text column's width), or a share of it
    (`80%`).  Print only; the web page already fits its column."""
    value = str(override or talk.meta.get("handout-figures") or "capped").strip().lower()
    m = re.fullmatch(r"(\d{1,3})%", value)
    if value == "full":
        w, h = "100%", "none"
    elif m and 10 <= int(m.group(1)) <= 100:
        w, h = f"{int(m.group(1))}%", "none"
    else:
        if value != "capped":
            print(f"warn      : handout-figures {value!r} is not capped, full or n%; using capped")
        return ""
    return (f"<style>@media print {{ figure.shot img {{ width: {w}; "
            f"max-height: {h}; object-fit: contain; }} }}</style>")


def _footer_css(talk: Talk, deck_title: str) -> str:
    """Print footer: the deck title (or frontmatter `handout-footer:`) on the
    left, "Page n of N" on the right.  `handout-footer: off` leaves it out.
    Page margin boxes, so it needs a browser that prints them (Chromium 131+)."""
    raw = talk.meta.get("handout-footer")
    text = deck_title if raw is None else str(raw).strip()
    if text.lower() in ("off", "no", "false", "0"):
        return ""
    esc = text.replace("\\", "\\\\").replace('"', '\\"').replace("\n", " ")
    box = "font: 8.5pt 'Source Sans 3', sans-serif; color: #777;"
    return (f'<style>@page {{ @bottom-left {{ content: "{esc}"; {box} }} '
            f'@bottom-right {{ content: "Page " counter(page) " of " counter(pages); {box} }} }}</style>\n')


def _screen_cite_numbers(screen: Screen, cite_no: dict) -> list[int]:
    """The handout's source numbers this screen cites, ascending.

    The prose already carries a numbered marker at each claim; this is the
    same set, collected, so a reader at the bottom of a screen can see what it
    rested on without scrolling to the list.  `print` blocks hold nested
    blocks (a `[notes]` run), so the walk is recursive.
    """
    seen: set[int] = set()

    def walk(blocks) -> None:
        for b in blocks:
            for rid, _tail in b.refs or ():
                n = cite_no.get(rid)
                if n:
                    seen.add(n)
            if b.kind == "print":
                walk(b.inner)

    walk(screen.blocks)
    return sorted(seen)


def _screen_sources_html(screen: Screen, cite_no: dict) -> str:
    nums = _screen_cite_numbers(screen, cite_no)
    if not nums:
        return ""
    links = ", ".join(f'<a href="#src-{n}">{n}</a>' for n in nums)
    return f'<p class="screen-sources">Sources: {links}</p>'


def _toc_html(entries: list) -> str:
    """The contents list: the talk's own headings, in screen order.

    Grouped by part, so a two-column index can break between parts and never
    mid-part (a column that starts at "The bill" with no part title above it
    reads as a lost item).  A second heading on the same screen points at the
    same anchor and is left out only when it is the same label too.  Below two
    entries a list is noise, so nothing is emitted.
    """
    groups: list = []          # [(part label, part anchor, [rows])]
    for lvl, label, anchor in entries:
        label = label.strip()
        if not label or not anchor:
            continue
        row = (lvl, label, anchor)
        if lvl == 2:
            groups.append((label, anchor, []))
            continue
        if not groups:
            groups.append(("", "", []))
        rows = groups[-1][2]
        if rows and rows[-1] == row:
            continue
        rows.append(row)
    total = sum(len(rows) + (1 if part else 0) for part, _a, rows in groups)
    if total < 2:
        return ""
    blocks = []
    for part, part_anchor, rows in groups:
        items = "".join(
            f'<li class="toc-h{lvl}"><a href="#{html.escape(a)}">'
            f"{html.escape(lab)}</a></li>"
            for lvl, lab, a in rows
        )
        head = (f'<a class="toc-part" href="#{html.escape(part_anchor)}">'
                f"{html.escape(part)}</a>") if part else ""
        blocks.append(f'<section class="toc-group">{head}'
                      f'<ol class="toc-list">{items}</ol></section>')
    return (
        '<nav class="doc-toc" aria-label="Contents">'
        '<h2 class="toc-title">Contents</h2>'
        f'<div class="toc-cols">{"".join(blocks)}</div></nav>'
    )


def _is_pool_slug(resolver: MediaResolver, slug: str | None) -> bool:
    """True for a pool pick: a card with `pool:`, or the `<card>--NN` name a
    pick is given once the draws are made."""
    if not slug:
        return False
    card = resolver.card_for(slug)      # a section's `art--lib--01` answers by its whole name
    if card is None:
        m = re.fullmatch(r"(.+)--\d{2,}", slug)
        card = resolver.card_for(m.group(1)) if m else None
    return bool(card and card.get("pool"))


# Print: a screen with this many characters of spoken prose (a sentence or two)
# sets its picture beside the words at half the column; above them, the picture
# and a few lines fill half a page and the next screen's picture does not fit.
BESIDE_PROSE = 120


def reading_quote_html(ref: MediaRef) -> str:
    """A card's `reading-copy:` words: the quote (a blank line starts a new
    stanza, a line break is kept), the cite, and with `audio: true` a player
    for the card's own sound (the web page and the local document view; the
    print stylesheet hides it)."""
    q = ref.reading_quote or {}
    stanzas = [st for st in re.split(r"\n\s*\n", q.get("quote", "")) if st.strip()]
    body = "".join(
        "<p>" + "".join(f'<span class="line">{inline_md(line.strip())}</span>'
                        for line in st.strip().splitlines()) + "</p>"
        for st in stanzas)
    cite = f'<cite class="reading-cite">{inline_md(q["cite"])}</cite>' if q.get("cite") else ""
    audio = ""
    if q.get("audio") and ref.found and ref.file:
        src = ref.file if Path(ref.file).is_absolute() else "../" + ref.file
        audio = (f'<audio class="reading-audio" controls preload="none" '
                 f'src="{html.escape(src)}" aria-label="{html.escape(ref.alt or ref.label)}"></audio>')
    return f'<blockquote class="reading-quote">{body}{cite}</blockquote>{audio}'


def render_document(talk: Talk, resolver: MediaResolver, out_dir: Path,
                    figures: str | None = None,
                    pools: bool | None = None,
                    placeholders: bool | None = None,
                    home: bool = False,
                    omit: set | None = None) -> Path:
    """`home` (the home page, tools/web-export.py --home): exercise (`do`) screens
    print in place like content screens; `omit` is the set of screen ordinals it
    leaves out (`agent-export: skip` sections).  Default: the reading copy, unchanged."""
    out_dir.mkdir(parents=True, exist_ok=True)
    theme = resolve_theme(talk)
    meta = talk.meta
    deck_title = str(meta.get("title", deck_slug(talk)))
    meta_bits = [str(v) for v in
                 (meta.get("venue"), meta.get("date"), meta.get("format"), meta.get("dur"))
                 if v]

    # The handout's citation list, numbered in first-appearance order.  The
    # `[^id]` refs in the prose become links to these numbers.
    #
    # `cites:` (optional frontmatter map, id -> public citation): the
    # registry entries are working receipts (repo paths, "verify this"), so
    # a deck that declares `cites:` prints those in the handout instead.  An
    # id with no public form is left out, never printed raw; build.py warns.
    cited = cited_sources(talk)
    cites = talk.meta.get("cites")
    if isinstance(cites, dict):
        cited = [{"id": c["id"], "source": str(cites[c["id"]])}
                 for c in cited if str(cites.get(c["id"], "")).strip()]
    elif str(talk.meta.get("handout-sources", "")).strip().lower() != "working":
        # No public citations declared: the working receipts never print.
        # `handout-sources: working` opts a draft copy back in.
        cited = []
    cite_no = {c["id"]: n for n, c in enumerate(cited, start=1)}

    fig_css = _figure_css(talk, figures)
    fig_css = fig_css + "\n" if fig_css else ""
    fig_css += _footer_css(talk, deck_title)
    # Pool art is decoration (a random pick from a folder), so a handout can
    # leave it out: frontmatter `handout-pools: off`, or `--no-handout-pools`.
    if pools is None:
        pools = str(talk.meta.get("handout-pools", "on")).strip().lower() not in ("off", "no", "false", "0")
    # A card with no picture yet prints a grey box naming the slug and why.
    # For a copy that goes out for review: `handout-placeholders: off`, or
    # `--no-handout-placeholders`.  The screen's text still prints.
    if placeholders is None:
        placeholders = str(talk.meta.get("handout-placeholders", "on")).strip().lower() not in ("off", "no", "false", "0")

    # The cover picture: the first printed screen's picture leads the title
    # block (and the PDF's cover page) instead of printing as a figure.
    cover_html, cover_screen = "", None
    first = next((sc for sc in talk.screens
                  if not (home and sc.idx in (omit or ()))
                  and not is_black_screen(sc)
                  and not (sc.live_only and not (home and sc.exercise))), None)
    if first is not None and first.media_shot is not None and first.media_shot.slug:
        cref = resolver.resolve(first.media_shot.slug)
        if (cref.found and cref.doc_file and cref.reading_copy and not cref.reading_quote
                and not cref.live):
            cover_html = (f'<figure class="doc-cover" data-slug="{html.escape(cref.slug)}">'
                          f'<img src="{html.escape("../" + cref.doc_file)}" '
                          f'alt="{html.escape(cref.alt or cref.label)}"></figure>')
            cover_screen = first.idx

    opening = []
    movement_sections = []
    current = {"idx": 0, "items": opening}
    shown: set = set()   # pictures already printed in this part: a repeat is left out
    toc: list = []    # (level, label, anchor) for the contents list
    for screen in talk.screens:
        if home and screen.idx in (omit or ()):
            continue
        if is_black_screen(screen) or (screen.live_only and not (home and screen.exercise)):
            continue  # black beats have no prose; live-only screens stay off paper
        cue_id = f"{deck_slug(talk)}-{screen.idx:03d}"   # same key nav.json uses
        section_title = ""
        if screen.movement != current["idx"]:
            m = next((m for m in talk.movements if m.index == screen.movement), None)
            current = {"idx": screen.movement, "items": []}
            shown = set()
            # the section's first screen does not repeat the section's title
            section_title = m.title if m is not None else ""
            if m is not None:
                movement_sections.append(
                    (m.display, current["items"])
                )
                # the part title is a chapter in the contents, anchored at the
                # first screen under it (the movement heading has no id of its
                # own, so this is where a jump should land)
                toc.append((2, m.display, f"cue-{cue_id}"))
        slug = screen.media_shot.slug if screen.media_shot else None
        # The same picture again within one part (a `continue` shot, a card
        # named twice) prints once, at its first appearance; a later part may
        # show it again as a callback.  The screen's text still prints.
        repeat = bool(slug) and (slug in shown or screen.idx == cover_screen)
        if slug:
            shown.add(slug)
        body = (_doc_screen_blocks(
                    talk, screen, resolver, skip_deck_h1=deck_title,
                    cite_no=cite_no,
                    skip_figure=(repeat
                                 or (not pools and _is_pool_slug(resolver, slug))
                                 or (not placeholders and bool(slug)
                                     and not resolver.resolve(slug).found)),
                    toc=toc, anchor=f"cue-{cue_id}", skip_section_title=section_title,
                    mark_print=home)
                + _screen_sources_html(screen, cite_no))
        if home and screen.exercise:
            body = COPY_ON + body + COPY_OFF
        keep = " keep" if _print_share(body) <= PRINT_KEEP_SHARE else ""
        current["items"].append(f'<div class="screen{keep}" id="cue-{cue_id}">{body}</div>')

    def render_flow(blocks) -> str:
        return "".join(blocks)

    open_html = f'<section class="opening">{render_flow(opening)}</section>' if opening else ""
    mov_html = "".join(
        f'<section class="movement" data-movement="{i}"><h2 class="movement">{html.escape(label)}</h2>{render_flow(items)}</section>'
        for i, (label, items) in enumerate(movement_sections, start=1)
    )

    # Receipts surface once, as the handout citation list (spec: Text): every
    # referenced `sources:` registry entry, first-appearance order.  The
    # registry value is the citation — ids are authoring keys and stay in
    # cues.json, never on the page.  No receipts, no section.
    sources_html = ""
    if cited:
        items = "".join(
            f'<li id="src-{n}">{inline_md(src["source"])}</li>'
            for n, src in enumerate(cited, start=1)
        )
        sources_html = (
            '<section class="sources">'
            '<h2 class="sources">Sources</h2>'
            f'<ol class="doc-sources">{items}</ol>'
            "</section>"
        )

    # Blank-source decks must not gain a stray blank line: emit each section
    # only when it has content, so receipt-free output stays byte-clean.
    body_sections = "\n".join(s for s in (open_html, mov_html, sources_html) if s)
    # The contents list has three lives, all from one function: a rail on a wide
    # screen (a 151-screen page needs an outline that stays on screen), a folded
    # "Contents" line on a phone (an inline 38-item index owns the first screen),
    # and the plain list on paper, where there is nothing to fold.
    toc_html = _toc_html(toc)
    toc_rail = toc_html.replace('class="doc-toc"', 'class="doc-toc doc-toc-rail"')
    toc_inline = toc_html.replace('class="doc-toc"', 'class="doc-toc doc-toc-inline"')
    toc_mobile = ('<details class="doc-toc-mobile"><summary>Contents</summary>'
                  + toc_html.replace('class="doc-toc"', 'class="doc-toc doc-toc-mobile-body"')
                  + "</details>") if toc_html else ""
    logline = str(meta.get("logline") or "").strip()
    logline_html = f'<p class="logline">{inline_md(logline)}</p>\n' if logline else ""

    doc = f"""<!DOCTYPE html>
<html lang="en">
<head>
<meta charset="utf-8">
<meta name="viewport" content="width=device-width, initial-scale=1">
<title>{html.escape(deck_title)}</title>
{style_blocks(talk)}
{fig_css}</head>
<body class="view-document">
{toc_rail}
<article>
<header class="doc-head">{cover_html}
<h1>{html.escape(deck_title)}</h1>
{logline_html}<p class="meta">{" · ".join(f"<span>{html.escape(b)}</span>" for b in meta_bits if b)}</p>
</header>{toc_mobile}{toc_inline}
{body_sections}
</article>
</body>
</html>
"""
    path = out_dir / "index.html"
    path.write_text(doc, encoding="utf-8")
    return path


CITE_OPEN, CITE_CLOSE = "\ue000", "\ue001"   # private-use fences round a citation number through inline_md


def _with_cites(b: Block, cite_no: dict) -> str:
    """The block's text with a citation marker where each `[^id]` sat.  The
    parser kept only the text just before each ref; find that text (a shorter
    tail if parentheticals were stripped since) and mark the spot, else the
    end of the block.  Run the result through `_cite_links` after
    inline_md."""
    text = b.text
    if not b.refs or not cite_no:
        return text
    points = []   # (offset, number)
    pos = 0
    for rid, tail in b.refs:
        n = cite_no.get(rid)
        if n is None:
            continue
        at = -1
        for cut in (len(tail), 24, 12):
            t = tail[-cut:] if cut < len(tail) else tail
            if t:
                at = text.find(t, pos)
                if at >= 0:
                    at += len(t)
                    break
        if at < 0:
            at = len(text)
        pos = at
        points.append((at, n))
    for at, n in sorted(points, reverse=True):
        text = f"{text[:at]}{CITE_OPEN}{n}{CITE_CLOSE}{text[at:]}"
    return text


def _cite_links(rendered: str) -> str:
    return re.sub(
        CITE_OPEN + r"(\d+)" + CITE_CLOSE,
        lambda m: f'<sup class="cite"><a href="#src-{m.group(1)}">{m.group(1)}</a></sup>',
        rendered)


# Home page only: comment markers around the parts whose typed lines and code blocks are for the person
# to copy (a `do` screen, a `[notes]` run). tools/web-export.py puts Copy buttons inside them and
# nowhere else, then removes the markers. They nest, so a `[notes]` run inside a `do` screen is fine.
COPY_ON = "<!--copy:on-->"
COPY_OFF = "<!--copy:off-->"


def _doc_screen_blocks(talk: Talk, screen: Screen, resolver: MediaResolver,
                       skip_deck_h1: str, cite_no: dict | None = None,
                       skip_figure: bool = False,
                       toc: list | None = None, anchor: str = "",
                       skip_section_title: str = "", mark_print: bool = False) -> str:
    """`mark_print` (the home page): a `[notes]` run is bracketed by COPY_ON / COPY_OFF, so the web
    export knows its typed lines and code blocks are for the person to copy."""
    out = []
    cite_no = cite_no or {}
    headings = toc if toc is not None else []
    media_shot = screen.media_shot
    ref = resolver.resolve(media_shot.slug) if (media_shot and media_shot.slug) else None
    if ref is not None and media_shot.flags.get("still") and ref.doc_file and not ref.live:
        # this shot's own `still=` frame beats the card's
        own = resolver.doc_still(ref, media_shot.flags["still"])
        if own:
            ref = dataclasses.replace(ref, doc_file=own)
    credits_entries_ = credits_entries(screen)
    is_credits = is_credits_screen(screen)
    # a handout heading (written just before the screen's shot) leads the
    # screen in the handout, ahead of its figure; it never reaches a slide
    for b in screen.blocks:
        if b.kind != "handout-heading":
            continue
        if b.text.strip() == skip_deck_h1 and screen.movement == 0:
            continue  # deck title already in the header
        if skip_section_title and b.text.strip() == skip_section_title:
            continue  # the section heading just above already says it
        lvl = 2 if (b.level or 2) <= 1 else min(b.level or 3, 4)
        headings.append((lvl, plain_md(strip_timer_tokens(b.text)), anchor))
        out.append(f"<h{lvl} class='screen-heading'>{_cite_links(inline_md(_with_cites(b, cite_no)))}</h{lvl}>")
    # figure first (media shot leads the screen), then flow blocks
    consumed = set()
    if ref is not None and not ref.reading_copy:
        ref = None      # card `reading-copy: false`: a slide picture only; the words still print
    if ref is not None and ref.live and not ref.poster:
        ref = None      # a live capture with no poster has nothing to print: no figure, the words still print
    if ref is not None and not skip_figure:
        cap = "".join(
            f'<figcaption>{link_md(b.text)}</figcaption>'
            for b in screen.blocks if b.kind in ("lower", "credits") and b.text.strip()
        )
        kind = "shot"
        if ref.reading_quote:
            # card `reading-copy: {quote: ...}`: the words in place of the picture
            inner = reading_quote_html(ref)
            kind = "shot shot-quote"
        else:
            # the shot's playback / sound overrides hold in the handout as the
            # card's do; slide-only flags (advance, kb, fit) stay out
            doc_flags = {k: v for k, v in media_shot.flags.items()
                         if k in ("playback", "sound")}
            inner = media_html(ref, doc_flags, css_class="figure-media")
            if ref.reading_frames and ref.found:
                # card `reading-copy: {frames: [...]}`: those frames in a row, for the one still
                imgs = []
                for n in ref.reading_frames:
                    f = resolver.doc_frame(ref, n)
                    if f:
                        imgs.append(f'<img class="reading-frame" src="{html.escape("../" + f)}" '
                                    f'alt="{html.escape(ref.alt or ref.label)}, frame {n}" loading="lazy">')
                if imgs:
                    inner += f'<div class="reading-frames">{"".join(imgs)}</div>'
                    kind += " frames"
            if ref.reading_animate and ref.found and ref.file:
                # card `reading-copy: {animate: true}`: on screen it plays silent,
                # on a loop, like a gif; print keeps the still beside it
                src = ref.file if Path(ref.file).is_absolute() else "../" + ref.file
                inner += (f'<video class="figure-media media-video reading-animate" src="{html.escape(src)}" '
                          f'autoplay muted loop playsinline preload="auto" '
                          f'aria-label="{html.escape(ref.alt or ref.label)}"></video>')
                kind += " animated"
            if ref.reading_hero:
                kind += " hero"       # print: full width and tall, never beside the words
            elif " frames" not in kind and sum(len(b.text) for b in screen.blocks if b.kind == "vo") >= BESIDE_PROSE:
                kind += " beside"     # print: the picture sits beside the words, not above them
        if ref.css_class:
            kind += " " + ref.css_class
        out.append(f'<figure class="{kind}" data-slug="{html.escape(ref.slug)}" '
                   f'data-type="{html.escape(ref.type)}">{inner}{cap}</figure>')
        # lower/credits already rendered as the figure caption: don't repeat them
        consumed = {id(b) for b in screen.blocks if b.kind in ("lower", "credits")}
    flow = []
    from_print = set()
    for b in screen.blocks:      # a `[handout]` run prints in place, in the flow
        if b.kind == "print":
            from_print.update(id(ib) for ib in b.inner)
        flow.extend(b.inner if b.kind == "print" else [b])
    in_run = False
    for b in flow:
        if mark_print and (id(b) in from_print) != in_run:
            in_run = not in_run
            out.append(COPY_ON if in_run else COPY_OFF)
        if id(b) in consumed:
            continue
        if b.kind == "vo":
            if b.text.strip():
                out.append(f'<p class="vo">{_cite_links(inline_md(_with_cites(b, cite_no)))}</p>')
        elif b.kind == "heading":
            if b.text.strip() == skip_deck_h1 and screen.movement == 0:
                continue  # deck title already in the header
            if skip_section_title and b.text.strip() == skip_section_title:
                continue  # the section heading just above already says it
            lvl = 2 if (b.level or 2) <= 1 else min(b.level or 3, 4)
            headings.append((lvl, plain_md(strip_timer_tokens(b.text)), anchor))
            out.append(f"<h{lvl} class='screen-heading'>{timer_sub(_cite_links(inline_md(_with_cites(b, cite_no))), b, 'doc')}</h{lvl}>")
        elif b.kind == "quote":
            kind_attr = ' class="type-in"' if b.link else quote_kind_attr(b.text)
            out.append(f"<blockquote{kind_attr}>{type_in_link(b.text, timer_sub(_cite_links(quote_paras_html(_with_cites(b, cite_no))), b, 'doc'))}</blockquote>")
        elif b.kind == "quote-source":
            out.append(f'<p class="doc-quote-source">{inline_md(b.text)}</p>')
        elif b.kind == "list":
            out.append(timer_sub(list_html(b, marker=list_marker(talk, screen)), b, "doc"))
        elif b.kind == "table":
            out.append(table_html(b))
        elif b.kind == "code":
            if b.text.strip():
                out.append(code_html(b))
        elif b.kind == "timer":
            # the clock never prints: one quiet line (a `corner` timer's line
            # comes last, below the screen's content)
            if b.timer is None:
                out.append(f'<p class="vo">{html.escape(b.text)}</p>')
            # a timer is the room's clock: the reading copy prints nothing
        elif b.kind == "stat":
            if b.text.strip():
                out.append(f'<div class="stat-callout"><p>{timer_sub(_cite_links(inline_md(_with_cites(b, cite_no))), b, "doc")}</p></div>')
        elif b.kind == "paraphrase":
            # Callout-level object in the prose flow (the stat-callout
            # treatment is the model), never a figure: our words beside the
            # source's, in the handout as on the stage (spec: Roles).
            if b.text.strip():
                out.append(
                    f'<div class="paraphrase-block">'
                    f'<p class="paraphrase-text">{timer_sub(_cite_links(inline_md(_with_cites(b, cite_no))), b, "doc")}</p></div>'
                )
        elif b.kind in ("lower", "credits") and not is_credits:
            if b.text.strip():
                out.append(f'<p class="screen-caption">{link_md(b.text)}</p>')
        # stage notes never reach the handout
    if is_credits and credits_entries_:
        items = "".join(
            f'<p class="credits-entry">{inline_md(b.text)}</p>'
            for b in credits_entries_
        )
        out.append(f'<div class="doc-credits">{items}</div>')
    if in_run:
        out.append(COPY_OFF)
    return "".join(out)


# ---------------------------------------------------------------------------
# CUES (ordered slide id -> script) + nav + media manifest
# ---------------------------------------------------------------------------


def render_cues(talk: Talk, resolver: MediaResolver, out_dir: Path) -> Path:
    """The machine contract: one entry per screen, in presentation order.

    Each cue carries its script, on-screen text, shots, resolved media, and
    `est_seconds` — the estimated timing tier (spec: Timing).  The estimate is
    computed here, on the way into the artifact, because it is a product of
    the parse model (words, screen kind, media file); authored and measured
    overrides live in the deck-local `timing.yaml` (timing.py) and are
    deliberately not echoed into cues.json, which stays a pure builder output.
    """
    out_dir.mkdir(parents=True, exist_ok=True)
    tt = timing.load(Path(talk.source).parent if talk.source else Path.cwd())
    cues = []
    by_movement: dict[int, list[str]] = {}

    for screen in talk.screens:
        cue_id = f"{deck_slug(talk)}-{screen.idx:03d}"
        if not screen.shelf:      # a shelf screen is in no movement of the talk
            by_movement.setdefault(screen.movement, []).append(cue_id)

        screen_obj = {"kind": "screen"}
        text = []
        timer_at = None
        for b in screen.blocks:
            if b.kind == "heading":
                text.append({"kind": "heading", "level": b.level, "text": b.text})
            elif b.kind == "quote":
                text.append({"kind": "quote", "text": b.text})
            elif b.kind == "quote-source":
                text.append({"kind": "source", "text": b.text})
            elif b.kind == "list":
                entry = {"kind": "list", "items": list(b.items)}
                if b.depths:
                    entry["depths"] = list(b.depths)
                if b.ordered:
                    entry["ordered"] = True
                if b.spoken:
                    entry["spoken"] = True     # read aloud as well as shown
                text.append(entry)
            elif b.kind == "table":
                text.append({"kind": "table", "header": b.header,
                             "rows": [list(r) for r in b.rows]})
            elif b.kind in ("stat", "lower", "credits", "paraphrase", "code", "timer"):
                if b.text.strip():
                    text.append({"kind": b.kind, "text": b.text})
            if b.timer is not None and text and text[-1]["kind"] == b.kind:
                timer_at = len(text) - 1
        screen_text = text if text else None

        media = None
        shots = []
        for s in screen.shots:
            shots.append({
                "slug": s.slug,
                "role": s.role,
                "flags": dict(sorted(s.flags.items())),
            })
            if s.is_media and s.slug:
                media = media_ref_dict(resolver.resolve(s.slug))

        cues.append({
            "id": cue_id,
            "ordinal": screen.idx,
            "movement": screen.movement,
            "kind": screen_kind(screen),
            "title": screen_title(screen) or None,
            "shots": shots,
            "media": media,
            "screen_text": screen_text,
            "script": screen_script(screen),
            "stage": stage_of(screen) or None,
            "est_seconds": cue_estimate(screen, resolver, tt.wpm),
            # live-only: shown in the live deck, never in a recorded video or
            # the handout.  A video renderer must skip cues where this is true.
            **({"live_only": True} if screen.live_only else {}),
            # who the screen is for: `exercise` (a `do` screen) or `room`
            # (`live`); absent means content (spec: Screen kinds)
            **({"use": screen.use} if screen.use != "content" else {}),
            # quick select: on the shelf, after the talk (docs/quick-select.md)
            **({"quick": True} if screen.shelf else {}),
            # waypoints: the word published on reaching this screen
            **({"waypoint": screen.waypoint} if screen.waypoint else {}),
            # a countdown (spec: Timer screens): integer seconds, the index of
            # the `screen_text` entry whose text holds the token, and `corner`
            **({"timer": screen.timer[0], "timer_in": timer_at,
                **({"timer_corner": True} if screen.timer[2] else {}),
                **({"timer_reveal": True} if timer_armed(screen) else {}),
                **({"timer_reveal_first": True} if timer_first(screen) else {}),
                **({"timer_continues": f"{deck_slug(talk)}-{screen.timer_parent.idx:03d}"}
                   if screen.timer_parent is not None else {})}
               if screen.timer is not None else {}),
        })

    movements_out = []
    for m in talk.movements:
        movements_out.append({
            "index": m.index,
            "label": m.display,
            "title": m.title,
            "cue_ids": by_movement.get(m.index, []),
        })

    payload = {
        "schema": "animatic.cues.v1",
        "deck": {
            "slug": str(meta_get(talk, "slug", deck_slug(talk))),
            "title": str(meta_get(talk, "title", "")),
            "date": str(meta_get(talk, "date", "")),
            "venue": str(meta_get(talk, "venue", "")),
            "format": str(meta_get(talk, "format", "")),
            "dur": str(meta_get(talk, "dur", "")),
            "theme": str(meta_get(talk, "theme", "")),
            "media_dir": str(meta_get(talk, "media", "media")),
            "bank": str(meta_get(talk, "bank", "")),
            # `sources`: the handout citation list data — every referenced
            # `[^id]` receipt id (first-appearance order) plus its frontmatter
            # `sources:` registry value (spec: Text).  Empty when the deck has
            # no receipts.  The document view renders this same list.
            "sources": cited_sources(talk),
            # no `source` key: talk.source is an absolute machine path and
            # cues.json is a portable artifact (register check 17). If source
            # provenance is ever needed it belongs in nav.json, not here.
        },
        "movements": movements_out,
        "cues": cues,
        "warnings": list(talk.warnings),
    }
    path = out_dir / "cues.json"
    path.write_text(json.dumps(payload, indent=2, ensure_ascii=False) + "\n", encoding="utf-8")
    return path


def meta_get(talk: Talk, key: str, default):
    v = talk.meta.get(key)
    return default if v is None else v


def screen_steps(screen: Screen, resolver: MediaResolver) -> MediaRef | None:
    """The media ref of a screen that steps through images in the present view
    (a stepped-image card, not `reveal=off`, not a `continue` screen), else None."""
    shot = screen.media_shot
    if shot is None or not shot.slug or shot.cont:
        return None
    ref = resolver.resolve(shot.slug)
    if not ref.steps or ref.live or "off" in reveal_modes(shot.flags):
        return None
    if shot.flags.get("under"):
        return None
    return ref


def handout_label(ref: MediaRef) -> str:
    """How a stepped card's handout image reads in the build summary."""
    if ref.handout == ref.slug:
        return "own image"
    if ref.handout == ref.steps[-1]:
        return "last"
    if ref.handout == ref.steps[0]:
        return "first"
    return f"step {ref.steps.index(ref.handout) + 1}"


def step_count_notes(talk: Talk, resolver: MediaResolver) -> list:
    """Check 34: a stepped-image card and a `reveal=list` list on one screen
    advance together, so their counts should match; the shorter one holds at
    its last item or frame.  [(screen, line, message)]."""
    notes = []
    for s in talk.screens:
        ref = screen_steps(s, resolver)
        if ref is None or not reveal_stepped(s):
            continue
        lst = reveal_stepped(s)
        n_items = reveal_item_count(s)
        if lst and n_items != len(ref.steps):
            notes.append((s, s.media_shot.line,
                f"'{ref.slug}' has {len(ref.steps)} image steps and the reveal=list list "
                f"has {n_items} items: they advance together, and the shorter one "
                f"holds on its last until the longer finishes"))
    return notes


def next_mark_notes(talk: Talk, resolver: MediaResolver) -> list:
    """Check 40: a screen's `[n]` / `[next]` marks should equal its next-presses
    that stay on the screen (the steps after the one showing on arrival).  With no
    marks at all only stepped images warn, and only under spoken text: nothing on
    the slide says more frames are coming, while a `reveal=list` list is its own
    cue and an armed timer has its reminder line.  A shelf screen with no marks is
    the section's business, not every deck's.  [(screen, line, message)]."""
    notes = []
    for s in talk.screens:
        marks = sum(len(b.nexts) for b in s.blocks if b.kind == "vo")
        ref = screen_steps(s, resolver)
        if not marks:
            spoken = any(b.kind == "vo" and b.text.strip() for b in s.blocks)
            if ref is not None and spoken and not s.shelf and not reveal_stepped(s):
                n = len(ref.steps) - 1 + (1 if timer_armed(s) else 0)
                notes.append((s, s.media_shot.line,
                    f"'{ref.slug}' has {len(ref.steps)} image steps and the script has no "
                    f"[next] marks: add {n}, where you press next ({n} press(es) stay on "
                    f"this screen), or put `reveal=off` on the shot to show one picture"))
            continue
        imgs = len(ref.steps) if ref is not None else 0
        stepped = reveal_stepped(s)
        lst = stepped[0] if stepped else None
        items = reveal_item_count(s)
        tarm = timer_armed(s)
        if lst is None and not imgs and not tarm:
            presses, how = 0, "nothing on it steps"
        else:
            # the list's own arrival: item 1 showing when nothing precedes it,
            # none when a title comes first; images alone open on frame 1
            # (a handout-only heading, written before the shot comment, is not on the slide)
            start = reveal_arrival(s) if lst is not None else (1 if imgs else 0)
            if timer_first(s):
                start = 0
            steps_n = max(imgs, items) + (1 if tarm else 0)
            presses = steps_n - start
            how = f"{steps_n} steps"
        if marks != presses:
            line = next((b.line for b in s.blocks if b.kind == "vo" and b.nexts), s.line_range[0])
            notes.append((s, line,
                f"{marks} [next] mark(s) in the script but {presses} next-press(es) "
                f"stay on this screen ({how}): the marks and the presses drift apart"))
    return notes


def media_ref_dict(ref: MediaRef) -> dict:
    d = {
        "slug": ref.slug,
        "type": ref.type,
        "status": ref.status,
        "found": ref.found,
        "file": ref.file,
        "source": ref.source,
        "alt": ref.alt,
        "credit": ref.credit,
        "licence": ref.licence,
        "note": ref.note,
        "reason": ref.reason,
    }
    # live refs are the one shape with no file, so they carry their own two
    # fields and nothing else in the manifest changes shape (goldens stay put)
    if ref.live:
        d["live"] = True
        d["poster"] = ref.poster
    # likewise playback appears only when it is not the default loop
    if ref.playback != "loop":
        d["playback"] = ref.playback
    if ref.sound:
        d["sound"] = True
    if not ref.web_video:
        d["web_video"] = False
    if ref.cut:
        d["cut"] = ref.cut
    if ref.captions:
        d["captions"] = ref.captions_file
    # a stepped-image card names its frames and the image the handout prints
    if ref.steps:
        d["steps"] = list(ref.steps)
        d["handout"] = ref.handout
    return d


def render_manifest(talk: Talk, resolver: MediaResolver, out_dir: Path) -> Path:
    out_dir.mkdir(parents=True, exist_ok=True)
    referenced = []
    seen = set()
    for screen in talk.screens:
        cue_id = f"{deck_slug(talk)}-{screen.idx:03d}"
        for s in screen.shots:
            if s.is_media and s.slug not in seen:
                seen.add(s.slug)
                referenced.append({
                    "slug": s.slug,
                    "first_cue": cue_id,
                    "media": media_ref_dict(resolver.resolve(s.slug)),
                })
    payload = {
        "schema": "animatic.media.v1",
        "deck_slug": str(meta_get(talk, "slug", deck_slug(talk))),
        "referenced": referenced,
        "unreferenced_cards": resolver.unreferenced_cards(seen),
    }
    path = out_dir / "media-manifest.json"
    path.write_text(json.dumps(payload, indent=2, ensure_ascii=False) + "\n", encoding="utf-8")
    return path


def render_nav(talk: Talk, out_dir: Path) -> Path:
    """The addressability sidecar (spec: Outputs — cue id -> line range,
    movement, kind).

    One entry per screen, keyed by cue id, in presentation order: the source
    line range the screen owns, its movement, its kind (the same `kind` cues
    carries, so the two sidecars never disagree about a screen), and whether
    the document view contains it.  A screen the document view skips — a
    black beat, which carries no prose to print — is marked here with its
    reason, so the sidecar is the honest map of what each view contains:
    `present/` holds every screen 1:1 with cues, `document/` holds every
    screen whose entry is not marked absent.

    Generated, never authored: the ranges come from the line spans the parser
    attaches to each screen's shots and blocks, so there is zero author
    maintenance and the map cannot drift from the talkfile.  Keys are cue ids
    and nothing else — no unit ids, no `id` field, no grouping spans (spec:
    Screens — the screen is the smallest addressable unit).
    """
    out_dir.mkdir(parents=True, exist_ok=True)
    screens = {}
    for screen in talk.screens:
        cue_id = f"{deck_slug(talk)}-{screen.idx:03d}"
        start, end = screen.line_range
        omitted = is_black_screen(screen) or screen.live_only
        document: dict = {"present": not omitted}
        if omitted:
            document["reason"] = ("black-beat" if is_black_screen(screen)
                                  else "shelf" if screen.shelf
                                  else "exercise" if screen.exercise else "live-only")
        screens[cue_id] = {
            "ordinal": screen.idx,
            "movement": screen.movement,
            "kind": screen_kind(screen),
            "lines": {"start": start, "end": end},
            "document": document,
            **({"include": screen.include} if screen.include else {}),
            **({"quick": True} if screen.shelf else {}),
            **({"waypoint": screen.waypoint} if screen.waypoint else {}),
        }
    payload = {
        "schema": "animatic.nav.v1",
        "deck": {"slug": str(meta_get(talk, "slug", deck_slug(talk)))},
        "screens": screens,
    }
    path = out_dir / "nav.json"
    path.write_text(json.dumps(payload, indent=2, ensure_ascii=False) + "\n", encoding="utf-8")
    return path
