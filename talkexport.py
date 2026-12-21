"""talkexport.py — one talk as one file, or one zip (`animatic export`).

`flatten()` writes the talk with every `<!-- include: -->` replaced by the
section's own text, so the file stands alone: the directive's `live` / `do` go on
each shot inside, and the sections' `cites:` / `sources:` join the frontmatter.
The edit is textual, so the author's wording, comments and line breaks survive.

`write_zip()` puts that talk in a folder with the media its screens use and a
`cards.yaml` for them.  A section's pictures come from the shared `_media/`, and a
pool card draws from a folder that can hold hundreds; neither travels, so each
picture on screen becomes a plain card naming its own file.

Both re-read what they wrote and compare it with the original screen by screen.
A difference in the text is an error, never a quietly different talk.
"""

from __future__ import annotations

import dataclasses
import re
import shutil
import tempfile
import warnings
import zipfile
from pathlib import Path
from typing import Optional

import yaml

import render
import talkparse
from mediaresolve import MediaResolver, expand_pools

# Frontmatter that names a folder the export leaves behind.
FOLDER_KEYS = ("include_sections", "quick_sections")
# Files beside the talkfile that change how it parses or times.
SIDECARS = ("roles.yaml", "layouts.yaml", "timing.yaml")
# What a card says about the picture on screen.  The rest of a working card
# (prompts, takes, notes) is about making it, and stays home.
CARD_KEYS = ("type", "status", "alt", "credit", "licence", "playback",
             "sound", "still", "reading-copy", "web-video", "cut", "live_group")
# Paths that are this machine's, not ones a talk tells people to type (`~/workshop`).
LOCAL_PATH_RE = re.compile(r"(?:/home/\w|/Users/\w|~/(?:Documents|\.)|file://)[^\s\"'`<>)\]]*")
# A licence that says the file is not for handing on.
KEEP_RE = re.compile(r"\b(?:do not|don't|not for|not to be|no) (?:\w+ (?:or|and) )?"
                     r"(?:re-?)?(?:distribut|publish|publication|shar|reus)", re.IGNORECASE)
SIZE_RE = re.compile(r"(\d+(?:\.\d+)?)\s*([kmg]?)b?", re.IGNORECASE)

SHOT_SPLIT_RE = re.compile(r"(\s*<!--\s*shot)(?:\s*:)?(.*?)(\s*-->\s*)", re.DOTALL)
ZIP_DATE = (1980, 1, 1, 0, 0, 0)      # a fixed date: the same talk, the same bytes


class ExportError(Exception):
    """The talk cannot be exported as it stands."""


def parse_size(value: str) -> int:
    """`50MB`, `50m`, `1.5g`, `800k` or plain bytes, as bytes (1 MB = 1024 x 1024)."""
    m = SIZE_RE.fullmatch(value.strip())
    n = int(float(m.group(1)) * 1024 ** " kmg".index(m.group(2).lower() or " ")) if m else 0
    if n <= 0:
        raise ValueError(f"{value!r} is not a size: write 50MB, 800KB or 1.5GB")
    return n


def show_size(n: int) -> str:
    return f"{n / (1 << 20):.1f} MB"


# ---------------------------------------------------------------------------
# text
# ---------------------------------------------------------------------------

def _split(text: str, source: str) -> tuple:
    """(frontmatter lines without the `---` pair, or None; body lines)."""
    _meta, body = talkparse._lex_frontmatter(text, source)
    lines = text.split("\n")
    n = len(lines) - len(body)
    return (lines[1:n - 1] if n else None), body


def _edit_shot(text: str, rename: dict, flags: list) -> str:
    """One shot directive (any number of lines) with slugs renamed and flags added.
    `rename` is {"slug": (old, new), "under": (old, new)}."""
    m = SHOT_SPLIT_RE.fullmatch(text)
    if not m:
        raise ExportError(f"cannot rewrite the shot {text.strip()!r}")
    head, body, tail = m.groups()
    if "slug" in rename:
        old, new = rename["slug"]
        body = re.sub(rf"^(\s*){re.escape(old)}(?!\S)", lambda k: k.group(1) + new, body)
    if "under" in rename:
        old, new = rename["under"]
        body = re.sub(rf"(?<!\S)under={re.escape(old)}(?!\S)", "under=" + new, body)
    for f in flags:
        body = body + " " + f
    return head + (":" + body if body.strip() else "") + tail


def _inline(path: Path, body: list, vocab: tuple, sections_dir: Path,
            flags: tuple = ()) -> list:
    """`body` (a file's lines, frontmatter off) with its includes spliced in, and
    `flags` on every shot that does not carry them already."""
    blocks = talkparse._lex_blocks(body, str(path), *vocab)
    edits = []                                       # (first, last, new lines)
    for b in blocks:
        if b["kind"] == "include":
            target = talkparse.resolve_include(b["path"], path, sections_dir,
                                               str(path), b["line"])
            _front, inner = _split(target.read_text(encoding="utf-8"), str(target))
            inner = _inline(target, inner, vocab, sections_dir,
                            tuple(dict.fromkeys(flags + tuple(b["flags"]))))
            while inner and not inner[0].strip():
                inner.pop(0)
            while inner and not inner[-1].strip():
                inner.pop()
            at = b["line"] - 1
            # a directive ends the paragraph around it; a blank line does the same
            before = [""] if at > 0 and body[at - 1].strip() else []
            after = [""] if at + 1 < len(body) and body[at + 1].strip() else []
            edits.append((at, at, before + inner + after))
        elif b["kind"] == "shot":
            add = [f for f in flags if f not in b["shot"].flags]
            if add:
                first, last = b["shot"].line_begin - 1, b["line"] - 1
                edits.append((first, last, _edit_shot(
                    "\n".join(body[first:last + 1]), {}, add).split("\n")))
    return _apply(body, edits)


def _apply(lines: list, edits: list) -> list:
    out = list(lines)
    for first, last, new in sorted(edits, key=lambda e: e[0], reverse=True):
        out[first:last + 1] = new
    return out


def _rename_shots(text: str, source: str, vocab: tuple, names: list) -> str:
    """`names` holds one {"slug": new, "under": new} per shot, in document order."""
    front, body = _split(text, source)
    shots = [b for b in talkparse._lex_blocks(body, source, *vocab) if b["kind"] == "shot"]
    if len(shots) != len(names):
        raise ExportError(f"the flattened talk has {len(shots)} shots, "
                          f"the original {len(names)}")
    edits = []
    for b, want in zip(shots, names):
        shot = b["shot"]
        if shot.cont:
            continue                       # takes its picture from the shot before it
        have = {"slug": shot.slug, "under": shot.flags.get("under")}
        rename = {k: (have[k], want[k]) for k in have if have[k] and have[k] != want[k]}
        if rename:
            first, last = shot.line_begin - 1, b["line"] - 1
            edits.append((first, last, _edit_shot(
                "\n".join(body[first:last + 1]), rename, []).split("\n")))
    return _join(front, _apply(body, edits))


def _join(front: Optional[list], body: list) -> str:
    return "\n".join((["---"] + front + ["---"] if front is not None else []) + body)


def _key_span(front: list, key: str) -> Optional[tuple]:
    """(first, stop) lines of a top-level frontmatter key and its value."""
    for i, ln in enumerate(front):
        if re.match(rf"{re.escape(key)}\s*:", ln):
            stop = i + 1
            for j in range(i + 1, len(front)):
                t = front[j]
                if t[:1] in (" ", "\t") or re.match(r"-(\s|$)", t):
                    stop = j + 1           # blank and comment lines only join if more follows
                elif t.strip() and not t.startswith("#"):
                    break
            return i, stop
    return None


def _dump(value: dict) -> list:
    return yaml.safe_dump(value, allow_unicode=True, sort_keys=False,
                          width=1000).rstrip("\n").split("\n")


def _set_key(front: list, key: str, value) -> list:
    """`key: value` in the frontmatter.  A block mapping that only gains entries
    keeps its lines as written and gets the new ones under them."""
    span = _key_span(front, key)
    if span is None:
        return front + _dump({key: value})
    first, stop = span
    old = (yaml.safe_load("\n".join(front[first:stop])) or {}).get(key)
    if isinstance(old, dict) and isinstance(value, dict) and stop > first + 1:
        child = next((ln for ln in front[first + 1:stop]
                      if ln.strip() and not ln.lstrip().startswith("#")), "")
        pad = child[:len(child) - len(child.lstrip())]
        extra = {k: v for k, v in value.items() if k not in old}
        grown = front[:stop] + [pad + ln for ln in _dump(extra)] + front[stop:]
        try:
            if yaml.safe_load("\n".join(grown)).get(key) == value:
                return grown
        except (yaml.YAMLError, AttributeError):
            pass                           # a flow mapping, say: write it out whole
    return front[:first] + _dump({key: value}) + front[stop:]


# ---------------------------------------------------------------------------
# the talk, loaded once
# ---------------------------------------------------------------------------

@dataclasses.dataclass
class Source:
    """A parsed talk and what the export needs to know about it."""
    path: Path
    talk: "talkparse.Talk"
    resolver: MediaResolver
    text: str                  # flattened, slugs as the sections wrote them
    labels: list               # per shot, its names with a section's `pic--lib` applied


def _parse(path: Path) -> "talkparse.Talk":
    """The talk without its quick-select shelf, which is not part of it."""
    with warnings.catch_warnings():
        warnings.simplefilter("ignore")
        talk = talkparse.build_talk(path)
    talk.screens = talk.main_screens
    return talk


def _resolver(path: Path, talk) -> MediaResolver:
    with warnings.catch_warnings():
        warnings.simplefilter("ignore")
        return MediaResolver(talk_dir=Path(path).resolve().parent, meta=talk.meta)


def _names(shots: list) -> list:
    return [{"slug": s.slug, "under": s.flags.get("under")} for s in shots]


def _shots(talk) -> list:
    return [s for scr in talk.screens for s in scr.shots]


def load(path: Path) -> Source:
    path = Path(path).resolve()
    talk = _parse(path)
    resolver = _resolver(path, talk)
    vocab = (talk.role_vocab, talk.layout_vocab)
    text = path.read_text(encoding="utf-8")
    front, body = _split(text, str(path))
    sections = talkparse._include_sections(talk.meta, path, str(path))
    body = _inline(path, body, vocab, sections)

    front = list(front or [])
    for key in FOLDER_KEYS:
        span = _key_span(front, key)
        if span:
            del front[span[0]:span[1]]
    own = yaml.safe_load("\n".join(front)) or {}
    for key in ("cites", "sources"):
        if talk.meta.get(key) != own.get(key):
            front = _set_key(front, key, talk.meta[key])
    # a section's citations print with no `[^id]` in the prose; say so in the talk
    bare = dataclasses.replace(talk, section_cite_ids=[])
    footnoted = {c["id"] for c in render.cited_sources(bare)}
    always = [c["id"] for c in render.cited_sources(talk) if c["id"] not in footnoted]
    if always and always != own.get("cites-always"):
        front = _set_key(front, "cites-always", always)

    labels, prev = [], {}
    for shot in _shots(talk):
        if not shot.cont:
            prev = {old: resolver.section_label(old) if shot.include is not None else old
                    for old in (shot.slug, shot.flags.get("under")) if old}
        labels.append({k: prev.get(v, v) for k, v in _names([shot])[0].items()})
    return Source(path, talk, resolver, _join(front or None, body), labels)


# ---------------------------------------------------------------------------
# proof: the export is the same talk
# ---------------------------------------------------------------------------

_POSITION = ("line", "line_end", "timer_parent", "inner")


def _block_sig(b) -> tuple:
    return (tuple(repr(getattr(b, f.name)) for f in dataclasses.fields(b)
                  if f.name not in _POSITION),
            tuple(_block_sig(i) for i in b.inner))


def _screen_sig(scr, names: list) -> tuple:
    shots = []
    for shot, name in zip(scr.shots, names):
        flags = {**shot.flags, **({"under": name["under"]} if name["under"] else {})}
        shots.append((name["slug"], shot.role, shot.cont, shot.waypoint, flags))
    return scr.movement, shots, [_block_sig(b) for b in scr.blocks]


def _compare(src: Source, new, names: list) -> None:
    """Raise unless `new` has the original's screens, with `names` for its media."""
    def sigs(talk, per_shot):
        it = iter(per_shot)
        return [_screen_sig(s, [next(it) for _ in s.shots]) for s in talk.screens]

    old_sigs, new_sigs = sigs(src.talk, names), sigs(new, _names(_shots(new)))
    for scr, a, b in zip(src.talk.screens, old_sigs, new_sigs):
        if a != b:
            where = f"from the section {scr.include}" if scr.include else f"line {scr.line}"
            raise ExportError(
                f"screen {scr.idx} ({where}) would read differently in one file. Look for "
                f"a comment, fence or bracket left open in it or the screen before")
    if len(old_sigs) != len(new_sigs):
        raise ExportError(f"the export has {len(new_sigs)} screens, "
                          f"the talk {len(old_sigs)}")
    drop = FOLDER_KEYS + ("cites-always", "media")
    metas = [{k: v for k, v in t.meta.items() if k not in drop} for t in (src.talk, new)]
    if metas[0] != metas[1] or render.cited_sources(src.talk) != render.cited_sources(new):
        raise ExportError("the frontmatter or the Sources list would change")


# ---------------------------------------------------------------------------
# one markdown file
# ---------------------------------------------------------------------------

def _sidecars(src: Source) -> list:
    return [src.path.parent / n for n in SIDECARS if (src.path.parent / n).is_file()]


def flatten(src: Source) -> str:
    """The whole talk as one talkfile."""
    vocab = (src.talk.role_vocab, src.talk.layout_vocab)
    text = _rename_shots(src.text, str(src.path), vocab, src.labels)
    with tempfile.TemporaryDirectory(prefix="animatic-export-") as tmp:
        for f in _sidecars(src):                        # they decide how it parses
            shutil.copyfile(f, Path(tmp) / f.name)
        path = Path(tmp) / "talk.md"
        path.write_text(text, encoding="utf-8")
        _compare(src, _parse(path), src.labels)
    return text


def local_paths(text: str) -> list:
    """(line number, path) for each path on this machine that the text mentions."""
    return [(n, m.group(0)) for n, ln in enumerate(text.split("\n"), 1)
            for m in LOCAL_PATH_RE.finditer(ln)]


# ---------------------------------------------------------------------------
# a zip with its media
# ---------------------------------------------------------------------------

def _card(src: Source, slug: str, media: str, limit: Optional[int],
          frame: bool = False) -> tuple:
    """(card, {name in the folder: file}, [file over `limit`]) for one slug on
    screen.  The card is None when the original has none (a file found by its name
    needs none).  A file left out leaves a placeholder whose brief says so."""
    r = src.resolver
    ref = r._resolve_plain(slug)
    entry = r.card_for(slug)
    if entry is None and (slug in r.shared or ref.source != "deckdir"):
        entry = r.library_entry_for(slug)      # a deck file is not its library namesake
    card = {k: entry[k] for k in CARD_KEYS if k in entry} if entry else {}
    for key in ("alt", "credit", "licence"):   # the words the screen really gets
        card.pop(key, None)
        if getattr(ref, key):
            card[key] = getattr(ref, key)
    files, left = {}, []

    def take(key: str, origin: str, name: str) -> None:
        f = Path(origin)
        if limit is not None and f.stat().st_size > limit:
            left.append(f)
            return
        card[key] = f"{media}/{name}{f.suffix.lower()}"
        files[card[key]] = f

    if ref.live:
        if ref.poster:
            take("poster", ref.poster, slug + "-poster")
    elif ref.found:
        take("file", ref.origin, slug)
        if left:
            card.update(type=ref.type, status="to-find",
                        brief=f"{left[0].name} ({show_size(left[0].stat().st_size)}) "
                              f"was left out of this zip for its size")
        if entry and entry.get("pool"):
            card.pop("type", None)         # the pool's; here the file decides
            if str(src.talk.meta.get("handout-pools", "on")).strip().lower() \
                    in ("off", "no", "false", "0"):
                card["reading-copy"] = False   # no longer a pool, still not in the handout
    elif entry and entry.get("brief"):
        card["brief"] = entry["brief"]     # what the placeholder shows
    for key, value in (("text", r.text_default_for(slug)), ("bg", r.bg_default_for(slug))):
        if value:
            card[key] = value
    spec = None if frame else r.steps_spec(slug)
    if spec:
        card["steps"] = list(spec["steps"])
        if spec["handout"] != slug:
            card["handout"] = spec["handout"]
    if not entry and set(card) <= {"file"}:
        return None, files, left
    return {**card, "slug": slug}, files, left


def _ref_sig(resolver, slug: Optional[str]) -> Optional[tuple]:
    if not slug:
        return None
    ref = resolver.resolve(slug)
    return (ref.found, ref.origin, ref.type if ref.found else None, ref.alt, ref.credit,
            ref.licence, ref.live, ref.poster, ref.group, ref.playback, ref.sound,
            ref.still, ref.steps, ref.handout)


def write_zip(src: Source, out: Path, limit: Optional[int] = None) -> dict:
    """Write the talk and its media to `out`, without any media file over `limit`
    bytes.  Returns what happened: {"text", "files" (name: size), "bytes",
    "left" (slug: size), "missing", "differs", "restricted" (slug: licence)}."""
    flatten(src)                                        # the text proof, before any media
    talk, r = src.talk, src.resolver
    expand_pools(talk, r)                               # every use gets its final slug
    vocab = (talk.role_vocab, talk.layout_vocab)
    names = _names(_shots(talk))
    text = _rename_shots(src.text, str(src.path), vocab, names)

    media = str(talk.meta.get("media", "media")).strip("/")
    if not re.fullmatch(r"[\w-][\w.-]*(?:/[\w-][\w.-]*)*", media):
        media = "media"                                 # a folder outside the deck's
        front, body = _split(text, str(src.path))
        text = _join(_set_key(front, "media", media), body)

    used = list(dict.fromkeys(v for n in names for v in (n["slug"], n["under"]) if v))
    frames = [f for slug in used for f in (r.steps_spec(slug) or {}).get("steps", ())]
    cards, files, left = [], {}, {}
    for slug in dict.fromkeys(used + frames):
        card, got, big = _card(src, slug, media, limit, frame=slug not in used)
        if card:
            cards.append(card)
        files.update(got)
        if big:
            left[slug] = big[0].stat().st_size
    for card in cards:                                  # frames are all there, or not steps
        if any(f in left for f in card.get("steps", ())):
            card.pop("steps")
            card.pop("handout", None)
            left.setdefault(card["slug"], 0)
    missing = [slug for slug in used if not r.resolve(slug).found]

    folder = re.sub(r"[^\w.-]+", "-", r.deck_id()).strip("-.") or "talk"
    with tempfile.TemporaryDirectory(prefix="animatic-export-") as tmp:
        deck = Path(tmp) / folder
        # a talk with no `slug:` takes its cue ids from the talkfile's name
        talkfile = "talk.md" if talk.meta.get("slug") else src.path.name
        texts = {talkfile: text}
        for f in _sidecars(src):
            texts[f.name] = f.read_text(encoding="utf-8")
        if cards:
            texts[f"{media}/cards.yaml"] = "\n".join(
                "\n".join(_dump([c])) + "\n" for c in cards)
        (deck / media).mkdir(parents=True)
        for rel, body in texts.items():
            (deck / rel).write_text(body, encoding="utf-8")
        for rel, origin in files.items():
            (deck / rel).symlink_to(origin)             # resolves to the original: comparable
        new = _parse(deck / talkfile)
        nr = _resolver(deck / talkfile, new)
        expand_pools(new, nr)
        _compare(src, new, names)
        differs = [s for s in used
                   if s not in left and _ref_sig(r, s) != _ref_sig(nr, s)]

    out.parent.mkdir(parents=True, exist_ok=True)
    part = out.with_name(out.name + ".part")
    try:
        with zipfile.ZipFile(part, "w") as zf:
            for rel in sorted([*texts, *files], key=lambda n: (n != talkfile, n)):
                info = zipfile.ZipInfo(f"{folder}/{rel}", ZIP_DATE)
                info.external_attr = 0o644 << 16
                if rel in texts:
                    info.compress_type = zipfile.ZIP_DEFLATED
                    zf.writestr(info, texts[rel])
                else:                                   # pictures and video are compressed already
                    info.file_size = files[rel].stat().st_size
                    with files[rel].open("rb") as fh, zf.open(info, "w") as dst:
                        shutil.copyfileobj(fh, dst, 1 << 20)
        part.replace(out)
    finally:
        part.unlink(missing_ok=True)
    return {"text": text, "bytes": out.stat().st_size, "left": left,
            "files": {rel: f.stat().st_size for rel, f in files.items()},
            "missing": missing, "differs": differs,
            "restricted": {c["slug"]: str(c["licence"]) for c in cards
                           if ("file" in c or "poster" in c)
                           and KEEP_RE.search(str(c.get("licence") or ""))}}
