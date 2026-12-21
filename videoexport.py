"""videoexport.py — the talk as one video file (`animatic video`).

Every screen of the talk becomes a stretch of video as long as its words take to
say.  The voice is a text-to-speech command, or the speaker's own recording of a
screen.  The picture is the present view, taken apart and put back together:

- a screen with no moving picture is a browser screenshot of the slide;
- over a video, or a picture that drifts (`kb=`), the browser shoots the text and
  the dim as a transparent layer, and ffmpeg lays it over the media file itself.
  Nothing is screen-recorded, so no frame is dropped and the clip keeps its quality.

`live` screens (breaks, questions, hands up) and the quick-select shelf are left
out.  Voice and finished screens are cached, so a second run redoes only what changed.

Needs chromium, ffmpeg and ffprobe.  `video.yaml` beside the talkfile holds the
choices that belong to the talk (docs/video-export.md).
"""

from __future__ import annotations

import base64
import concurrent.futures as cf
import hashlib
import json
import os
import re
import shlex
import shutil
import subprocess
import sys
import tempfile
import textwrap
import time
from dataclasses import dataclass, field
from pathlib import Path
from typing import Optional

import yaml

import render
import talkparse

ROOT = Path(__file__).resolve().parent
SCHEMA = "animatic.video.v1"
FILENAME = "video.yaml"
CACHE_VERSION = "1"                 # bump when the same inputs should render differently

RATES = (24, 25, 30, 60)             # frame rates a video can have; each divides RATE
FPS = 30                            # a deck with no clips to follow
RATE = 48000
FADE = 0.7                          # the pager's own slide fade
STEP_FADE = 0.45                    # and its stepped-image fade
CLEAR_FADE = 2.5                    # `clear`'s fade (--clear-fade)
LEAD = 0.9                          # arrival to first word
TAIL = 0.6                          # last word to the next screen
GAP = 0.35                          # between paragraphs (the voice adds its own)
BEAT = 1.6                          # a `(Beat.)` or `(Silence.)` note
QUOTE_GAP = 1.2                     # after a quote that is read aloud
VOICE_LUFS = -16.0
MUSIC_LUFS = -17.0
DUCK_DB = -14.0                     # looping sound under the voice

DEFAULTS = {"voice": "af_heart", "speed": 0.85, "hold": 6.0, "tts": None,
            "recordings": None, "fps": None, "read": [], "say": {}}
DEFAULT_TTS = "kokoro-say {input} {output} --voice {voice} --speed {speed}"
RECORDING_EXTS = (".wav", ".flac", ".mp3", ".m4a", ".ogg", ".opus")

PAUSE_RE = re.compile(r"^\W*(?:long )?(?:beat|silence|pause)\b", re.IGNORECASE)


class VideoError(Exception):
    """The video cannot be made as asked."""


# ---------------------------------------------------------------------------
# video.yaml
# ---------------------------------------------------------------------------

def load_settings(talk_dir: Path) -> dict:
    """The deck's `video.yaml` over the defaults.  A key it does not know is an
    error: a misspelt `voice:` must not quietly give the wrong voice."""
    out = {k: (v.copy() if isinstance(v, (list, dict)) else v) for k, v in DEFAULTS.items()}
    path = talk_dir / FILENAME
    if not path.is_file():
        return out
    try:
        raw = yaml.safe_load(path.read_text(encoding="utf-8")) or {}
    except yaml.YAMLError as exc:
        raise VideoError(f"{FILENAME}: {exc}")
    if not isinstance(raw, dict):
        raise VideoError(f"{FILENAME}: expected `key: value` lines")
    schema = raw.pop("schema", SCHEMA)
    if schema != SCHEMA:
        raise VideoError(f"{FILENAME}: schema {schema!r} is not {SCHEMA}")
    unknown = sorted(set(raw) - set(DEFAULTS))
    if unknown:
        raise VideoError(f"{FILENAME}: unknown key {', '.join(unknown)} "
                         f"(known: {', '.join(DEFAULTS)})")
    for k, want in (("read", list), ("say", dict)):
        if raw.get(k) is not None and not isinstance(raw[k], want):
            raise VideoError(f"{FILENAME}: `{k}` must be a {'list' if want is list else 'mapping'}")
    for k in ("speed", "hold"):
        if k in raw:
            try:
                raw[k] = float(raw[k])
            except (TypeError, ValueError):
                raw[k] = 0.0
            if raw[k] <= 0:
                raise VideoError(f"{FILENAME}: `{k}` must be a number above 0")
    if raw.get("fps") is not None and raw["fps"] not in RATES:
        raise VideoError(f"{FILENAME}: `fps` must be one of {', '.join(map(str, RATES))}")
    out.update({k: v for k, v in raw.items() if v is not None})
    return out


# ---------------------------------------------------------------------------
# what is said
# ---------------------------------------------------------------------------

@dataclass
class Line:
    """One thing the voice says in one breath: a paragraph, a list item, a quote."""
    text: str
    pause: float = GAP               # silence after it
    item: bool = False               # a spoken list item (reveals step with it)
    nexts: list = field(default_factory=list)   # [next] marks, as 0-1 through the text
    audio: Optional[Path] = None
    start: float = 0.0               # seconds from the screen's arrival
    seconds: float = 0.0


def _squash(text: str) -> str:
    return re.sub(r"\s+", " ", text).strip().casefold()


def spoken_lines(screen, read: list, used: Optional[set] = None) -> list[Line]:
    """The screen's words in order: what `render.screen_script` gives, one Line a
    paragraph, plus each quote that `read:` names, with `(Beat.)` as silence."""
    out: list[Line] = []
    for b in screen.blocks:
        if b.kind == "vo":
            text = render.plain_md(b.text).strip()
            if text:
                n = max(1, len(b.text))
                out.append(Line(text, nexts=[min(1.0, o / n) for o in b.nexts]))
        elif b.kind == "list" and b.spoken:
            out += [Line(t, item=True) for t in render.spoken_list_items(b.spoken_items or b.items)
                    if t.strip()]
        elif b.kind == "quote" and not b.spoken:
            text = render.plain_md(b.text)
            hit = next((r for r in read if _squash(str(r)) and _squash(str(r)) in _squash(text)), None)
            if hit is not None:
                if used is not None:
                    used.add(hit)
                if out:
                    out[-1].pause = max(out[-1].pause, QUOTE_GAP / 2)
                out.append(Line(text.strip(), pause=QUOTE_GAP))
        elif b.spoken and b.text.strip():
            t = render.strip_timer_tokens(b.text) if b.timer is not None else b.text
            if t.strip():
                out.append(Line(render.plain_md(t).strip()))
        if out and any(PAUSE_RE.match(s) for s in b.stage):
            out[-1].pause = max(out[-1].pause, BEAT)
    return out


def for_voice(text: str, say: dict) -> str:
    """The text as the voice should get it: `say:` respellings, and punctuation
    that a voice trips on made plain.  Captions keep the author's own."""
    for word, said in say.items():
        text = re.sub(rf"(?<!\w){re.escape(str(word))}(?!\w)", lambda _m: str(said), text)
    text = re.sub(r"\s*\u2014\s*", ", ", text)
    text = re.sub(r"\s*\u2026", "", text)
    return text.strip()


def lay_out(lines: list[Line], lead: float = LEAD) -> float:
    """Set each line's start; returns when the last word (and its pause) ends."""
    t = lead
    for ln in lines:
        ln.start = t
        t += ln.seconds + ln.pause
    return t


def step_times(lines: list[Line], presses: int, end: float, lead: float = LEAD) -> list[float]:
    """When each reveal press happens: at the script's [next] marks, else as each
    spoken list item is read, else spread evenly over the screen."""
    if presses <= 0:
        return []
    marks = [ln.start + ln.seconds * f for ln in lines for f in ln.nexts]
    if len(marks) >= presses:
        return marks[:presses]
    items = [ln.start for ln in lines if ln.item]
    if len(items) >= presses:
        return items[-presses:]
    span = max(0.5, end - lead)
    return [lead + span * (k + 1) / (presses + 1) for k in range(presses)]


SENTENCE_RE = re.compile(r"(?<=[.!?])[\"'\u201d\u2019)]*\s+")


def captions(text: str, start: float, seconds: float, width: int = 42) -> list[tuple]:
    """(from, to, text) for one line: two rows at most each, timed by length."""
    chunks = []
    text = re.sub(r"\s+\u2026(?=\s|$)", "", text)     # "... refuse. …" marks a cut, not a word
    for para in text.split("\n"):
        for sentence in SENTENCE_RE.split(para):
            rows = textwrap.wrap(sentence.strip(), width)
            chunks += ["\n".join(rows[i:i + 2]) for i in range(0, len(rows), 2)]
    total = sum(len(c) for c in chunks)
    out, t = [], start
    for c in chunks:
        d = seconds * len(c) / total
        out.append((t, t + d, c))
        t += d
    return out


def srt(cues: list[tuple]) -> str:
    def stamp(s):
        ms = round(s * 1000)
        return f"{ms // 3600000:02d}:{ms // 60000 % 60:02d}:{ms // 1000 % 60:02d},{ms % 1000:03d}"
    return "".join(f"{i}\n{stamp(a)} --> {stamp(b)}\n{t}\n\n" for i, (a, b, t) in enumerate(cues, 1))


# ---------------------------------------------------------------------------
# tools
# ---------------------------------------------------------------------------

def run(cmd: list, what: str, timeout: int = 3600) -> subprocess.CompletedProcess:
    try:
        p = subprocess.run([str(c) for c in cmd], capture_output=True, timeout=timeout,
                           stdin=subprocess.DEVNULL)
    except subprocess.TimeoutExpired:
        raise VideoError(f"{what}: gave up after {timeout} s")
    except OSError as exc:
        raise VideoError(f"{what}: {exc}")
    if p.returncode != 0:
        tail = p.stderr.decode(errors="replace").strip().splitlines()[-4:]
        raise VideoError(f"{what} failed: " + " | ".join(tail or [f"exit {p.returncode}"]))
    return p


def ffmpeg(args: list, what: str) -> subprocess.CompletedProcess:
    return run(["ffmpeg", "-y", "-hide_banner", "-loglevel", "error", *args], what)


def probe(path: Path) -> dict:
    p = run(["ffprobe", "-v", "error", "-show_entries",
             "format=duration:stream=codec_type,codec_name,width,height,r_frame_rate:stream_tags=alpha_mode",
             "-of", "json", path], f"reading {path.name}", timeout=60)
    d = json.loads(p.stdout)
    streams = d.get("streams", [])
    v = next((s for s in streams if s.get("codec_type") == "video"), None)
    tags = {k.lower(): x for k, x in ((v or {}).get("tags") or {}).items()}
    return {"seconds": float(d.get("format", {}).get("duration") or 0),
            "video": v, "audio": any(s.get("codec_type") == "audio" for s in streams),
            "alpha": tags.get("alpha_mode") == "1"}


def frame_rate(infos: list) -> int:
    """The rate most of the deck's clips run at, so they play frame for frame:
    a 24 fps clip in a 30 fps video repeats every fourth frame, and it shows."""
    seen: dict = {}
    for info in infos:
        a, _, b = ((info.get("video") or {}).get("r_frame_rate") or "").partition("/")
        try:
            fps = float(a) / float(b or 1)
        except (ValueError, ZeroDivisionError):
            continue
        near = min(RATES, key=lambda r: abs(r - fps))
        if abs(near - fps) < 0.1:
            seen[near] = seen.get(near, 0) + 1
    return max(seen, key=lambda r: (seen[r], r)) if seen else FPS


def loudness(paths: list) -> Optional[float]:
    """Integrated loudness (LUFS) of the files played one after another."""
    args = []
    for p in paths:
        args += ["-i", p]
    n = len(paths)
    norm = "".join(f"[{i}:a:0]aresample={RATE},aformat=channel_layouts=stereo[a{i}];" for i in range(n))
    graph = norm + "".join(f"[a{i}]" for i in range(n)) + f"concat=n={n}:v=0:a=1,ebur128[o]"
    p = run(["ffmpeg", "-hide_banner", "-nostats", *args, "-filter_complex", graph,
             "-map", "[o]", "-f", "null", "-"], "measuring loudness")
    found = re.findall(r"\bI:\s*(-?\d+(?:\.\d+)?) LUFS", p.stderr.decode(errors="replace"))
    return float(found[-1]) if found and float(found[-1]) > -60 else None


def gain(target: float, measured: Optional[float]) -> float:
    return 0.0 if measured is None else max(-20.0, min(20.0, target - measured))


def digest(*parts) -> str:
    h = hashlib.sha256()
    for p in parts:
        h.update(p if isinstance(p, bytes) else str(p).encode())
        h.update(b"\0")
    return h.hexdigest()[:24]


def file_id(path: Path) -> str:
    st = path.stat()
    return f"{path.name}:{st.st_size}:{st.st_mtime_ns}"


def cache_root() -> Path:
    return Path(os.environ.get("XDG_CACHE_HOME") or Path.home() / ".cache") / "animatic" / "video"


# ---------------------------------------------------------------------------
# voice
# ---------------------------------------------------------------------------

def tts_command(settings: dict) -> list:
    """The text-to-speech command, split into words, or a VideoError saying how to
    set one.  `{input}` is a text file, `{output}` the wav to write."""
    template = settings["tts"] or DEFAULT_TTS
    words = shlex.split(template)
    if not words or not any("{output}" in w for w in words) or not any("{input}" in w for w in words):
        raise VideoError("the `tts` command must name {input} (a text file) and {output} (a wav)")
    if shutil.which(os.path.expanduser(words[0])) is None:
        raise VideoError(f"no voice: {words[0]} is not on PATH. Set `tts:` in {FILENAME} to a "
                         "command that reads {input} and writes {output}, or give recordings")
    words[0] = os.path.expanduser(words[0])
    return words


def synthesize(text: str, settings: dict, words: list, cache: Path) -> Path:
    key = digest("voice", *words, settings["voice"], settings["speed"], text)
    out = cache / "voice" / f"{key}.wav"
    if out.is_file():
        return out
    out.parent.mkdir(parents=True, exist_ok=True)
    with tempfile.TemporaryDirectory(prefix="animatic-voice-") as tmp:
        src, wav = Path(tmp) / "in.txt", Path(tmp) / "out.wav"
        src.write_text(text + "\n", encoding="utf-8")
        fill = {"{input}": str(src), "{output}": str(wav), "{voice}": str(settings["voice"]),
                "{speed}": f"{settings['speed']:g}"}
        cmd = [re.sub(r"\{(?:input|output|voice|speed)\}", lambda m: fill[m.group(0)], w) for w in words]
        run(cmd, f"the voice, on {text[:40]!r}", timeout=900)
        if not wav.is_file() or probe(wav)["seconds"] <= 0:
            raise VideoError(f"the voice wrote no sound for {text[:40]!r}")
        part = out.with_suffix(f".{os.getpid()}.part")
        shutil.copyfile(wav, part)
        part.replace(out)
    return out


def recording_for(folder: Optional[Path], cue_id: str) -> Optional[Path]:
    if folder is None:
        return None
    return next((p for e in RECORDING_EXTS if (p := folder / f"{cue_id}{e}").is_file()), None)


# ---------------------------------------------------------------------------
# pictures
# ---------------------------------------------------------------------------

CHROME_CSS = (".progress-track,.pager-ui,.notes-panel,.debug-panel,.media-panel,.size-frame,"
              ".size-guide,.deck-status,.audio-label{display:none!important}")
# what each shot of a slide leaves out
VARIANTS = {
    "full": "",
    # after `clear`: the picture alone
    "clean": ".animatic-slide .dim,.animatic-slide .screen-body{visibility:hidden!important}",
    # under a moving picture: the slide's ground and its `under=` backdrop
    "back": (".animatic-slide *{visibility:hidden!important}"
             ".animatic-slide .underlay,.animatic-slide .underlay *,.under-panel::before"
             "{visibility:visible!important}"),
    # over it: the dim and the text, on nothing
    "over": ("html,body,.stage,.animatic-slide,.media-zone,.kb-lens{background:transparent!important}"
             ".slide-media,.underlay,.underlay *{visibility:hidden!important}"
             ".under-panel::before{display:none!important}"),
}
# Runs before the pager, which swaps videos for stills in the still view.
EARLY_JS = """<script>(function(){var r=window._vx=[];
document.querySelectorAll('.animatic-slide').forEach(function(s){
var m=s.querySelector('video.slide-media,audio');
r.push(m?{tag:m.tagName.toLowerCase(),src:m.getAttribute('src'),muted:m.hasAttribute('muted'),
loop:m.hasAttribute('loop'),chain:m.getAttribute('data-chain'),
captions:m.getAttribute('data-captions')}:null)})})()</script>"""
LATE_JS = """<script>addEventListener('load',function(){
function box(e){var b=e.getBoundingClientRect();return [b.left,b.top,b.width,b.height]}
var A=window.animatic,out=[];
document.querySelectorAll('.animatic-slide').forEach(function(s,i){
if(i>=A.count())return;A.go(i,false);var m=s.querySelector('.slide-media'),l=s.querySelector('.kb-lens');
var k=m&&l?(/\\bkb-(in|out|zoom-top)\\b/.exec(m.className)||[])[1]:null;
out.push({id:s.id,media:window._vx[i],box:m?box(m):null,fit:m?getComputedStyle(m).objectFit:null,
kb:k||null,img:m&&m.tagName==='IMG'?m.getAttribute('src'):null,lens:l?box(l):null,
clears:s.classList.contains('clears'),first:A.step(),steps:A.steps()})});
document.documentElement.setAttribute('data-vx',btoa(unescape(encodeURIComponent(JSON.stringify({view:[innerWidth,innerHeight],slides:out})))))
})</script>"""


def chromium_path() -> Optional[str]:
    return shutil.which("chromium") or shutil.which("chromium-browser") or shutil.which("google-chrome")


def write_variants(present: Path) -> None:
    page = (present / "index.html").read_text(encoding="utf-8")
    for name, css in VARIANTS.items():
        (present / f"vx-{name}.html").write_text(
            page.replace("</head>", f"<style>{CHROME_CSS}{css}</style></head>", 1), encoding="utf-8")
    head, _, tail = page.rpartition("</body>")
    (present / "vx-probe.html").write_text(
        head.replace("</main>", "</main>" + EARLY_JS, 1) + LATE_JS + "</body>" + tail, encoding="utf-8")


class Browser:
    """Headless Chromium over the build, one process a shot (see contact-sheet.py)."""

    def __init__(self, present: Path, size: tuple, shots: Path):
        self.bin, self.present, self.size, self.shots = chromium_path(), present, size, shots

    def _run(self, page: str, where: str, extra: list, size: Optional[tuple] = None) -> bytes:
        w, h = size or self.size
        url = (self.present / f"vx-{page}.html").as_uri() + "?still" + where
        cmd = [self.bin, "--headless=new", "--no-sandbox", "--disable-gpu", "--hide-scrollbars",
               "--mute-audio", f"--window-size={w},{h}",
               "--virtual-time-budget=4000", *extra, url]
        try:
            return run(cmd, f"chromium ({page}{where})", timeout=90).stdout
        except VideoError:                  # a snap Chromium now and then hangs on start
            return run(cmd, f"chromium ({page}{where})", timeout=180).stdout

    def probe(self) -> list:
        # Without --screenshot the window's own frame comes out of the page's
        # height, so ask again for a window that much bigger.
        ask = self.size
        for _ in range(3):
            dom = self._run("probe", "", ["--dump-dom"], ask).decode(errors="replace")
            m = re.search(r'data-vx="([A-Za-z0-9+/=]+)"', dom)
            if not m:
                raise VideoError("the slides could not be measured in chromium")
            got = json.loads(base64.b64decode(m.group(1)))
            if tuple(got["view"]) == tuple(self.size):
                return got["slides"]
            ask = tuple(a + want - have for a, want, have in zip(ask, self.size, got["view"]))
        raise VideoError(f"chromium will not open a {self.size[0]}x{self.size[1]} page")

    def shoot(self, page: str, n: int, step: Optional[int] = None) -> Path:
        dest = self.shots / f"{n:03d}-{page}{'' if step is None else f'-{step}'}.png"
        extra = [f"--screenshot={dest}"]
        if page == "over":
            extra.append("--default-background-color=00000000")
        self._run(page, f"#{n}" + (f".{step}" if step is not None else ""), extra)
        if not dest.is_file():
            raise VideoError(f"chromium wrote no picture of slide {n}")
        return dest


# ---------------------------------------------------------------------------
# one screen
# ---------------------------------------------------------------------------

@dataclass
class Clip:
    """One sound on a screen: a file, when it starts, how loud."""
    path: Path
    start: float
    db: float = 0.0
    loop: bool = False
    skip: float = 0.0


@dataclass
class Scene:
    n: int                           # slide number in the deck, from 1
    cue: dict
    dom: dict
    lines: list
    kind: str = "still"              # still | video | drift
    media: Optional[Path] = None     # the video, or the drifting picture
    info: Optional[dict] = None      # probe() of the video or audio
    sound: bool = False
    loop: bool = False
    fps: int = FPS
    skip: float = 0.0                # a continued clip: how far in it already is
    frames: int = 0
    clips: list = field(default_factory=list)
    states: list = field(default_factory=list)   # (seconds, png): the picture, or the text over it
    back: Optional[Path] = None
    clear_at: Optional[float] = None
    captions: list = field(default_factory=list)

    @property
    def seconds(self) -> float:
        return self.frames / self.fps


def plan(scene: Scene, hold: float, prev: Optional[Scene]) -> None:
    """Length, sound and reveal times of one screen, from its words and its clip."""
    lead, length = LEAD, 0.0
    if scene.info:
        length = scene.info["seconds"]
        chain = (scene.dom["media"] or {}).get("chain")
        if chain and prev is not None and (prev.dom["media"] or {}).get("chain") == chain:
            scene.skip = prev.skip + prev.seconds
            if scene.loop and length:
                scene.skip %= length
            else:
                scene.skip = min(scene.skip, max(0.0, length - 1 / scene.fps))
    rest = max(0.0, length - scene.skip)
    over_sound = scene.sound and scene.loop and scene.lines
    if scene.sound and not scene.loop and scene.lines:
        lead = rest + 0.3                # the clip has its say, then the voice
    end = lay_out(scene.lines, lead)
    if scene.lines:
        seconds = end + TAIL
        cut = (scene.cue.get("media") or {}).get("cut") == "voice" and not scene.sound
        if scene.info and not scene.loop and not cut:
            seconds = max(seconds, rest)
    elif scene.info and (scene.sound or not scene.loop):
        seconds = rest if scene.sound else max(rest, hold)
    elif scene.cue["kind"] == "black":
        seconds = min(hold, 2.0)
    else:
        seconds = hold
    scene.frames = max(scene.fps, round(seconds * scene.fps))
    if scene.sound and scene.info["audio"]:
        db = gain(MUSIC_LUFS, loudness([scene.info["path"]])) + (DUCK_DB if over_sound else 0)
        scene.clips.append(Clip(scene.info["path"], 0.0, db, scene.loop, scene.skip))
    for ln in scene.lines:
        scene.captions += captions(ln.text, ln.start, ln.seconds)
    raw = (scene.dom["media"] or {}).get("captions")
    if raw:
        scene.captions += [(max(0.0, a - scene.skip), b - scene.skip, t) for a, b, t in json.loads(raw)
                           if scene.skip < b and a - scene.skip < scene.seconds]


def _even(v: float) -> int:
    return max(2, int(round(v / 2)) * 2)


def _fit(fit: str, w: int, h: int) -> str:
    """object-fit as ffmpeg scaling."""
    if fit == "cover":
        return f"scale={w}:{h}:force_original_aspect_ratio=increase,crop={w}:{h}"
    if fit == "fill":
        return f"scale={w}:{h}"
    return f"scale={w}:{h}:force_original_aspect_ratio=decrease:force_divisible_by=2"


def drift_filter(kb: str, w: int, h: int, lw: int, lh: int, fps: int) -> str:
    """The stylesheet's Ken Burns move on a w x h picture seen through an lw x lh
    lens.  `perspective` reads between pixels, so a slow drift does not shake."""
    if kb == "zoom-top":                                # 30 s ease-out to 1.12, then hold
        s = f"(1+0.12*(1-pow(1-min(on/{30 * fps},1),1.8)))"
        x0, x1 = f"(W-W/{s})/2", f"(W+W/{s})/2"
        pts = f"x0='{x0}':y0=0:x1='{x1}':y1=0:x2='{x0}':y2='H/{s}':x3='{x1}':y3='H/{s}'"
    else:                                               # 22 s each way, eased
        u = f"(1-abs(mod(on/{22 * fps},2)-1))"
        e = f"({u}*{u}*(3-2*{u}))"
        if kb == "out":
            e = f"(1-{e})"
        dx = f"({w}*(0.57-0.14*{e})-{lw / 2})"
        dy = f"({h}*(0.525-0.05*{e})-{lh / 2})"
        pts = (f"x0='{dx}':y0='{dy}':x1='W+{dx}':y1='{dy}':"
               f"x2='{dx}':y2='H+{dy}':x3='W+{dx}':y3='H+{dy}'")
    return f"perspective={pts}:interpolation=cubic:sense=source:eval=frame,crop={lw}:{lh}:0:0"


# A still input: decoded and converted once, then repeated.
HOLD = "loop=loop=-1:size=1:start=0,setpts=N/({}*TB)"
YUV = "scale=out_color_matrix=bt709:out_range=tv,format={}"


def picture_graph(scene: Scene, size: tuple, before: Optional[Path], last: bool) -> tuple:
    """(ffmpeg inputs, filter graph) for one screen's picture, ending in [v]."""
    w, h = size
    fps, hold = scene.fps, HOLD.format(scene.fps)
    inputs: list = []
    graph: list = []

    def still(path, fmt, extra=""):
        inputs.append(["-framerate", str(fps), "-i", path])
        i = len(inputs) - 1
        graph.append(f"[{i}:v]{YUV.format(fmt)},{hold}{extra}[s{i}]")
        return f"[s{i}]"

    n = 0

    def lay(base, top, opts=""):
        nonlocal n
        n += 1
        graph.append(f"{base}{top}overlay={opts}format=yuv420[o{n}]")
        return f"[o{n}]"

    if scene.kind == "still":
        cur = still(scene.states[0][1], "yuv420p")
        for at, png in scene.states[1:]:
            fade = CLEAR_FADE if at == scene.clear_at else STEP_FADE
            cur = lay(cur, still(png, "yuva420p", f",fade=in:st={at:.3f}:d={fade}:alpha=1"))
    else:
        cur = still(scene.back, "yuv420p")
        x, y, bw, bh = scene.dom["box"]
        if scene.kind == "video":
            bw, bh = _even(bw), _even(bh)
            args = []
            if scene.info["alpha"] and scene.info["video"]["codec_name"] in ("vp8", "vp9"):
                args += ["-c:v", "libvpx-vp9" if scene.info["video"]["codec_name"] == "vp9" else "libvpx"]
            if scene.loop:
                args += ["-stream_loop", "-1"]
            if scene.skip:
                args += ["-ss", f"{scene.skip:.3f}"]
            inputs.append([*args, "-i", scene.media])
            i = len(inputs) - 1
            fmt = "yuva420p" if scene.info["alpha"] else "yuv420p"
            tail = "" if scene.loop else ",tpad=stop=-1:stop_mode=clone"
            graph.append(f"[{i}:v]fps={fps},{_fit(scene.dom['fit'], bw, bh)},setsar=1,"
                         f"{YUV.format(fmt)}{tail}[m]")
            cur = lay(cur, "[m]", f"x={x:.0f}+({bw}-w)/2:y={y:.0f}+({bh}-h)/2:")
        else:
            lx, ly, lw, lh = scene.dom["lens"]
            lw, lh = _even(lw), _even(lh)
            grow = 1.0 if scene.dom["kb"] == "zoom-top" else 1.3
            ew, eh = _even(lw * grow), _even(lh * grow)
            inputs.append(["-framerate", str(fps), "-i", scene.media])
            i = len(inputs) - 1
            graph.append(f"[{i}:v]{_fit('cover', ew, eh)},setsar=1,{YUV.format('yuv444p')},{hold},"
                         f"{drift_filter(scene.dom['kb'], ew, eh, lw, lh, fps)},format=yuv420p[m]")
            cur = lay(cur, "[m]", f"x={lx:.0f}:y={ly:.0f}:")
        for k, (at, png) in enumerate(scene.states):
            fades = f",fade=in:st={at:.3f}:d={STEP_FADE}:alpha=1" if k else ""
            until = scene.states[k + 1][0] if k + 1 < len(scene.states) else None
            if until is not None:
                fades += f",fade=out:st={until + STEP_FADE:.3f}:d=0.1:alpha=1"
            elif scene.clear_at is not None:
                fades += f",fade=out:st={scene.clear_at:.3f}:d={CLEAR_FADE}:alpha=1"
            cur = lay(cur, still(png, "yuva420p", fades))
    if before is not None:           # the slide just left, fading from over this one
        top = still(before, "yuva420p", f",fade=out:st=0:d={FADE}:alpha=1")
        cur = lay(cur, top, f"enable='lt(t,{FADE + 0.05})':")
    ends = []
    if before is None:
        ends.append(f"fade=in:st=0:d={FADE}")
    if last:
        ends.append(f"fade=out:st={max(0.0, scene.seconds - 1.5):.3f}:d=1.5")
    graph.append(f"{cur}{','.join(ends + ['setsar=1', 'format=yuv420p'])}[v]")
    return inputs, ";".join(graph)


def render_picture(scene: Scene, size: tuple, before: Optional[Path], last: bool,
                   cache: Path) -> tuple:
    """(segment mp4, its last frame as png, was it cached)."""
    inputs, graph = picture_graph(scene, size, before, last)
    ids = []
    for args in inputs:
        p = args[-1]
        ids += [*args[:-1], digest(p.read_bytes()) if p.suffix == ".png" and p != scene.media else file_id(p)]
    key = digest(CACHE_VERSION, size, scene.fps, scene.frames, graph, *ids)
    seg, end = cache / f"{key}.mp4", cache / f"{key}.png"
    if seg.is_file() and end.is_file():
        return seg, end, True
    cache.mkdir(parents=True, exist_ok=True)
    part, pend = cache / f"{key}.part.mp4", cache / f"{key}.part.png"
    flat = [a for args in inputs for a in args]
    ffmpeg([*flat, "-filter_complex", graph, "-map", "[v]", "-frames:v", scene.frames, "-an",
            "-r", scene.fps, "-c:v", "libx264", "-preset", "veryfast", "-crf", "20", "-g", scene.fps * 4,
            "-color_range", "tv", "-colorspace", "bt709", "-color_primaries", "bt709",
            "-color_trc", "bt709", "-video_track_timescale", "30000", part],
           f"slide {scene.n}")
    ffmpeg(["-sseof", "-0.5", "-i", part, "-vf", "scale=in_color_matrix=bt709:in_range=tv,format=rgb24",
            "-update", "1", pend], f"slide {scene.n}, last frame")
    pend.replace(end)
    part.replace(seg)
    return seg, end, False


def render_sound(scene: Scene, out) -> None:
    """Append the screen's sound to `out`: s16le stereo, exactly its picture's length."""
    samples = scene.frames * RATE // scene.fps
    if not scene.clips:
        out.write(bytes(samples * 4))
        return
    args, graph, names = [], [], ""
    for i, c in enumerate(scene.clips):
        args += (["-stream_loop", "-1"] if c.loop else []) + (["-ss", f"{c.skip:.3f}"] if c.skip else [])
        args += ["-i", c.path]
        graph.append(f"[{i}:a:0]aresample={RATE},aformat=sample_fmts=fltp:channel_layouts=stereo,"
                     f"volume={c.db:.2f}dB,adelay={round(c.start * 1000)}:all=1[a{i}]")
        names += f"[a{i}]"
    end = scene.seconds
    graph.append(f"{names}amix=inputs={len(scene.clips)}:normalize=0:dropout_transition=0,"
                 f"alimiter=limit=0.89:level=0,apad,atrim=end_sample={samples},"
                 f"afade=out:st={max(0.0, end - 0.15):.3f}:d=0.15[o]")
    p = ffmpeg([*args, "-filter_complex", ";".join(graph), "-map", "[o]", "-f", "s16le",
                "-ar", RATE, "-ac", "2", "-"], f"slide {scene.n}, sound")
    data = p.stdout[:samples * 4]
    out.write(data + bytes(samples * 4 - len(data)))


# ---------------------------------------------------------------------------
# the whole talk
# ---------------------------------------------------------------------------

def parse_only(spec: Optional[str], count: int) -> set:
    """`5-9,12` as slide numbers; everything when empty."""
    if not spec:
        return set(range(1, count + 1))
    out = set()
    for part in spec.split(","):
        m = re.fullmatch(r"\s*(\d+)(?:\s*-\s*(\d+))?\s*", part)
        if not m:
            raise VideoError(f"--only {spec}: write slide numbers like 5-9,12")
        out |= set(range(int(m.group(1)), int(m.group(2) or m.group(1)) + 1))
    out &= set(range(1, count + 1))
    if not out:
        raise VideoError(f"--only {spec}: the talk has slides 1 to {count}")
    return out


def chapters(scenes: list, movements: list) -> list[tuple]:
    """(seconds, title) at the first kept screen of each section."""
    names = {m["index"]: m.get("title") or m.get("label") or "" for m in movements}
    out, t, seen = [], 0.0, object()
    for s in scenes:
        if s.cue["movement"] != seen:
            seen = s.cue["movement"]
            out.append((t, names.get(seen) or "Opening"))
        t += s.seconds
    return out


def clock(seconds: float) -> str:
    s = int(seconds)
    return f"{s // 3600}:{s // 60 % 60:02d}:{s % 60:02d}" if s >= 3600 else f"{s // 60}:{s % 60:02d}"


def export(talk_path: Path, out: Path, *, voice: Optional[str] = None, speed: Optional[float] = None,
           only: Optional[str] = None, live: bool = False, public: bool = False,
           size: tuple = (1920, 1080), jobs: int = 4, say=print) -> dict:
    t0 = time.monotonic()
    for tool in ("ffmpeg", "ffprobe"):
        if shutil.which(tool) is None:
            raise VideoError(f"{tool} is not on PATH")
    if chromium_path() is None:
        raise VideoError("chromium is not on PATH")
    settings = load_settings(talk_path.parent)
    if voice:
        settings["voice"] = voice
    if speed:
        settings["speed"] = speed
    folder = None
    if settings["recordings"]:
        folder = (talk_path.parent / str(settings["recordings"])).resolve()
        if not folder.is_dir():
            raise VideoError(f"{FILENAME}: recordings folder not found: {settings['recordings']}")

    # a snap Chromium reads only un-hidden folders under $HOME
    work = Path(tempfile.mkdtemp(prefix="animatic-video-", dir=Path.home()))
    try:
        b = subprocess.run([sys.executable, str(ROOT / "build.py"), str(talk_path), "--out",
                            str(work / "out"), "-q", "--no-fit-check", "--inert", "--link-media"],
                           capture_output=True, text=True)
        if b.returncode != 0:
            raise VideoError("the talk does not build:\n" + (b.stdout + b.stderr).strip())
        return _export(talk_path, out, work, settings, folder, only, live, public, size, jobs, say, t0)
    finally:
        shutil.rmtree(work, ignore_errors=True)


def _export(talk_path, out, work, settings, folder, only, live, public, size, jobs, say, t0) -> dict:
    present = work / "out" / "present"
    data = json.loads((work / "out" / "cues.json").read_text(encoding="utf-8"))
    talk = talkparse.build_talk(talk_path)
    screens = {s.idx: s for s in talk.screens}
    write_variants(present)
    shots = work / "shots"
    shots.mkdir()
    browser = Browser(present, size, shots)
    doms = browser.probe()
    wanted = parse_only(only, len(doms))

    scenes, used, skipped = [], set(), []
    for i, dom in enumerate(doms):
        cue, n = data["cues"][i], i + 1
        screen = screens.get(cue["ordinal"])
        if cue["id"] != dom["id"] or screen is None:
            raise VideoError(f"slide {n}: the script and the slides do not line up")
        lines = spoken_lines(screen, settings["read"], used)
        if n not in wanted:
            continue
        if cue.get("live_only") and not live:
            skipped.append(n)
            continue
        scenes.append(Scene(n, cue, dom, lines))
    if not scenes:
        raise VideoError("no slides to show: every one asked for is a live screen (--live keeps them)")
    missing = [r for r in settings["read"] if r not in used]
    if missing:
        raise VideoError(f"{FILENAME}: no quote in the talk holds {missing[0]!r}")

    # the media each screen plays; the rate comes from the whole talk, so a
    # preview (--only) runs at the same one
    infos = {}
    for dom in doms:
        if dom["media"] and dom["media"]["src"] not in infos:
            path = (present / dom["media"]["src"].split("?")[0]).resolve()
            infos[dom["media"]["src"]] = {**probe(path), "path": path}
    fps = settings["fps"] or frame_rate(list(infos.values()))
    for s in scenes:
        s.fps, m = fps, s.dom["media"]
        if m and not (public and (s.cue.get("media") or {}).get("web_video") is False):
            s.info = infos[m["src"]]
            s.sound, s.loop = not m["muted"] and s.info["audio"], m["loop"]
            if m["tag"] == "video":
                s.kind, s.media = "video", s.info["path"]
        elif not m and s.dom["kb"] and s.dom["img"]:
            s.kind, s.media = "drift", (present / s.dom["img"].split("?")[0]).resolve()

    # the voice, and the shots meanwhile
    cache = cache_root()
    speaking = [s for s in scenes if s.lines]
    words = None
    if any(recording_for(folder, s.cue["id"]) is None for s in speaking):
        words = tts_command(settings)
    say(f"video    : {len(scenes)} slides, voice {settings['voice']} at {settings['speed']:g}, {fps} fps"
        + (f"; left out {len(skipped)} live slide(s): {', '.join(map(str, skipped))}" if skipped else ""))

    with cf.ThreadPoolExecutor(max_workers=max(1, jobs)) as pool:
        pics: dict = {}
        for s in scenes:
            page = "full" if s.kind == "still" else "over"
            ks = range(s.dom["first"], s.dom["steps"] + 1) if s.dom["steps"] else [None]
            pics[s.n] = {"states": [pool.submit(browser.shoot, page, s.n, k) for k in ks]}
            if s.kind != "still":
                pics[s.n]["back"] = pool.submit(browser.shoot, "back", s.n)
            elif s.dom["clears"]:
                pics[s.n]["clean"] = pool.submit(browser.shoot, "clean", s.n)
        try:
            for k, s in enumerate(speaking, 1):
                rec = recording_for(folder, s.cue["id"])
                if rec is not None:      # one take for the screen: its lines share it by length
                    whole = probe(rec)["seconds"]
                    total = sum(len(ln.text) for ln in s.lines)
                    for ln in s.lines:
                        ln.seconds, ln.pause = whole * len(ln.text) / total, 0.0
                    s.lines[0].audio = rec
                else:
                    for ln in s.lines:
                        ln.audio = synthesize(for_voice(ln.text, settings["say"]), settings, words, cache)
                        ln.seconds = probe(ln.audio)["seconds"]
                if k % 10 == 0 or k == len(speaking):
                    say(f"voice    : {k} of {len(speaking)} slides  [{clock(time.monotonic() - t0)}]")
            for s in scenes:
                p = pics[s.n]
                p["states"] = [f.result() for f in p["states"]]
                s.back = p["back"].result() if "back" in p else None
                p["clean"] = p["clean"].result() if "clean" in p else None
        except BaseException:
            pool.shutdown(wait=False, cancel_futures=True)
            raise
    say(f"pictures : shot  [{clock(time.monotonic() - t0)}]")

    generated = [ln.audio for s in speaking for ln in s.lines
                 if ln.audio and (folder is None or ln.audio.parent != folder)]
    # forty lines tell the voice's level as well as five hundred
    voice_db = gain(VOICE_LUFS, loudness(generated[:40])) if generated else 0.0
    prev = None
    for s in scenes:
        plan(s, settings["hold"], prev)
        for ln in s.lines:
            if ln.audio:
                own = folder is not None and ln.audio.parent == folder
                s.clips.append(Clip(ln.audio, ln.start,
                                    gain(VOICE_LUFS, loudness([ln.audio])) if own else voice_db))
        p = pics[s.n]
        end = s.lines[-1].start + s.lines[-1].seconds if s.lines else s.seconds
        s.states = list(zip([0.0] + step_times(s.lines, len(p["states"]) - 1, end), p["states"]))
        if s.dom["clears"]:
            s.clear_at = float(s.cue["shots"][0]["flags"]["clear"])
            if s.kind == "still":
                s.states.append((s.clear_at, p["clean"]))
        prev = s

    total = sum(s.seconds for s in scenes)
    store = cache / "screens" / data["deck"]["slug"]
    segs, keep, before, done, fresh = [], set(), None, 0.0, 0
    raw = work / "sound.raw"
    with raw.open("wb") as sound:
        for k, s in enumerate(scenes, 1):
            seg, before, cached = render_picture(s, size, before, k == len(scenes), store)
            render_sound(s, sound)
            segs.append(seg)
            keep |= {seg.name, before.name}
            fresh += not cached
            done += s.seconds
            if k % 10 == 0 or k == len(scenes):
                say(f"slides   : {k} of {len(scenes)}, {clock(done)} of {clock(total)}"
                    f"  [{clock(time.monotonic() - t0)}]")

    cues, t = [], 0.0
    for s in scenes:
        cues += [(t + a, t + min(b, s.seconds), x) for a, b, x in s.captions]
        t += s.seconds
    marks = chapters(scenes, data["movements"])
    (work / "list.txt").write_text("".join(
        "file '" + str(p).replace("'", "'\\''") + "'\n" for p in segs), encoding="utf-8")
    esc = lambda v: re.sub(r"([=;#\\\n])", r"\\\1", str(v))
    meta = [";FFMETADATA1", f"title={esc(data['deck'].get('title') or '')}"]
    for i, (a, name) in enumerate(marks):
        b = marks[i + 1][0] if i + 1 < len(marks) else t
        meta += ["[CHAPTER]", "TIMEBASE=1/1000", f"START={round(a * 1000)}", f"END={round(b * 1000)}",
                 f"title={esc(name)}"]
    (work / "meta.txt").write_text("\n".join(meta) + "\n", encoding="utf-8")
    subs = out.with_suffix(".srt")
    out.parent.mkdir(parents=True, exist_ok=True)
    subs.write_text(srt(cues), encoding="utf-8")
    part = out.with_name(f".{out.stem}.part.mp4")
    try:
        args = ["-f", "concat", "-safe", "0", "-i", work / "list.txt",
                "-f", "s16le", "-ar", RATE, "-ac", "2", "-i", raw]
        if cues:
            args += ["-i", subs]
        args += ["-i", work / "meta.txt", "-map", "0:v", "-map", "1:a"]
        if cues:
            args += ["-map", "2:s", "-c:s", "mov_text", "-metadata:s:s:0", "language=eng",
                     "-disposition:s:0", "0"]
        ffmpeg([*args, "-map_metadata", "3" if cues else "2", "-map_chapters", "3" if cues else "2",
                "-c:v", "copy", "-c:a", "aac", "-b:a", "192k", "-movflags", "+faststart", part],
               "joining the video")
        part.replace(out)
    finally:
        part.unlink(missing_ok=True)
    if only is None:                 # a whole run: drop what this deck no longer uses
        for p in store.iterdir():
            if p.name not in keep:
                p.unlink()
    return {"out": out, "srt": subs, "seconds": total, "slides": len(scenes), "fresh": fresh,
            "skipped": skipped, "chapters": marks, "took": time.monotonic() - t0}
