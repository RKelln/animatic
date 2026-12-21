---
name: animatic
description: Write, edit, check and build animatic talkfiles (one markdown talk.md that renders as slides, a handout/web page and an agent export). Use when drafting or revising a talk or workshop deck, adding shots, media, timers, reveals or exercises, fixing `animatic check` findings, timing a talk, or building/serving/packing a deck.
---

# Animatic: writing and building talks

A **talkfile** (`talk.md`) is a video-essay narration script. Plain paragraphs are
**spoken**; a `<!-- shot -->` comment opens a new **screen** (one slide) wherever the
picture changes; on-screen text is the rare, deliberate exception. The same file builds
the slides (script in the speaker notes), the reading copy (the spoken words as prose:
handout PDF and web page) and an agent export.

Animatic repo: the folder holding `build.py` and `docs/format-spec-v1.md`. The spec is
normative; this skill is the short version. When unsure, read the named spec section
rather than guessing. Never edit animatic's code from this skill.

## A deck

    W05-my-talk/
      talk.md            # the talk
      media/cards.yaml   # one card per picture or video slug (templates/cards.yaml)
      media/style.md     # deck visual defaults; media/gen-log.md: append-only attempt log
      video.yaml         # optional: voice, speed and read-aloud quotes for `animatic video` (templates/video.yaml)
    _media/              # shared media beside the deck folders (library.yaml, files named <slug>.<ext>)
    _sections/           # shared *.section.md screens, included by name

Before writing in someone's content root, read any voice or style guides there
(`VOICE.md`, `TALK_CRAFT.md`, `STYLE_*.md`) and keep the author's voice. Do not commit
an author's talkfiles; they review their own.

## The shape of a talkfile

```markdown
---
format-version: 1.0
slug: w05-my-talk                 # required; cue ids derive from it
title: "My talk"                  # required
theme: workshop                   # required: lecture (dark, image-first) or workshop (daylight, text-first)
dur: 15 min                       # declared length; check 19 reports >30% drift
logline: "The thesis in one sentence."
sources:                          # working receipts: never printed
  smith-2024: "Smith 2024, read p.3 on 2026-11-02; verify table 2"
cites:                            # public citations: the handout's Sources list
  smith-2024: 'Smith, J. (2024). "Title." Journal 3(2).'
---

<!-- shot: lamp kb=in text=light -->
# My talk

Spoken words go under every screen. They are the speaker notes and the handout prose.

## Why it matters

### A heading just before a shot prints in the handout, never on the slide

<!-- shot: river dim=0.4 text=light role=stat -->
57% of traffic is bots.[^smith-2024]

The paragraph after a role= shot is its payload; stat is shown and spoken.

<!-- shot: reveal -->
### Three things

Voice-over before a list is spoken, then the list is read aloud too:

- First, one item per press
- Second
- Third

Words after the list are spoken once it is all showing.

<!-- shot: lamp text=light -->
> A quote gets a screen of its own.
~ Someone worth quoting

(Stage note: presenter only, never spoken, shown or printed.)

<!-- shot: do reveal=timer -->
### Make a plan

> `plan`

[Timer: 5m]

{`plan` means: run the plan skill on their goals.md. Done when plan.md has seven
days and a two-minute bad-day version. If there is no goals.md, ask for two goals first.}

<!-- shot: live -->
### Break
[Timer: 10m]
```

## What each line becomes

Shape decides first, then position (spec: "The model").

| Written | Becomes |
|---|---|
| plain paragraph | spoken; speaker notes and handout prose, never on the slide |
| `#` heading, `>` quote, list, table, fenced code after a shot | screen text: on the slide and in the handout, not spoken |
| list after spoken words on the same screen | spoken **and** shown |
| heading directly **before** a shot | handout heading: titles the next screen in print only |
| `## Title` not right after a shot | a section break (auto-numbered; not a slide) |
| `~ Name` under a quote | attribution |
| `( … )` paragraph | stage note: presenter notes only |
| `{ … }` paragraph | instruction for the person's agent: agent export only (see below) |
| `[notes]` then lines | off the slide, in the notes and the handout |
| `[^id]` | footnote to `sources:`/`cites:`; the handout lists only `cites:` |
| `[Timer: 8:00]` in screen text | countdown on the slide (never in a spoken paragraph: check 39) |

## The shot directive

`<!-- shot: <slug> [flags] -->` opens a media screen; `<!-- shot -->` or
`<!-- shot: <flags> -->` a text-only one; `black` a black beat; `continue` (or `cont`)
a new screen on the same media (the video keeps playing; flags carry, text does not).

| Flag | Use |
|---|---|
| `fit=contain\|cover\|hero` | contain is the default; `hero` scales the text up |
| `kb=in\|out\|zoom-top` | slow drift (fills the frame) |
| `dim=0.4` · `text=light\|dark` · `bg=#hex\|auto` | readability over a picture; `dim` only with on-screen text (check 30) |
| `place=top\|bottom` | the slide's text at that end of the frame, so the middle of the picture shows |
| `clear` · `clear=3` | the text, and the `dim`, fade out after that many seconds (bare: 4), leaving the picture or video; for a key press instead, follow with `<!-- shot: continue dim=0 -->` and no text |
| `role=stat\|lower\|credits\|paraphrase` | the next paragraph is that role's payload; write it on the media shot, not a second shot |
| `layout=split\|duo\|piece\|titled\|cols\|link` | `split` for screenshots, `cols` for 4-8 short items, `link` for an address with a QR code |
| `reveal` (or `=list`, `=quote`, `=timer`, `list+timer`) | step items/quotes/timer one press at a time; bare `reveal` steps everything in written order |
| `bullets=none\|dot\|check\|arrow\|dash` | list marker on the slide |
| `live` | room-only screen (break, questions, hand-count): out of the handout and agent export |
| `do` | exercise: out of the reading copy, a card on the home page, a part in the agent export |
| `waypoint=word` | publish a word to participants' agents (talk frontmatter `waypoints: {url: …}`) |
| `sound` · `silent` · `playback=once\|loop\|advance` · `advance` | video playback for this screen |
| `still=start\|end\|3s\|50%` | which frame of a video the handout prints |
| `under=<image-slug>` · `blur=0-100` · `anchor=top\|center\|bottom` | a still backdrop beneath a transparent video (a credits roll, a lower-third loop) |

Media slugs are extensionless (`[a-z0-9-]`, 3-40 chars). They resolve: deck
`media/cards.yaml` > `media/<slug>/attempts/` (highest N) > `media/<slug>.<ext>` >
shared `_media/` > placeholder. A missing picture is a grey placeholder, never an error;
write the card with `brief:`, `credit:`, `licence:`, `alt:` (spec: "Media",
`docs/media-pipeline.md`). Stepped diagrams (`steps:`), pools of art (`pool:`) and
card defaults (`text:`, `bg:`, `playback:`, `sound:`) live on the card; `cut: voice` ends
a silent clip with its words in `animatic video`. A song or sound
is a `type: audio` card naming its file; it plays over the shot's `under=` picture or black,
and `captions: media/<slug>/<slug>.srt` (or `.vtt`) shows its lyrics on screen in step.

## Agent instructions `{…}`

Write one on its own paragraph (not under a prose line, closed: check 55) on a `do`
screen, or on a content screen with a hands-on step. A `do` screen whose typed line is
a short command (three words or fewer) needs one (check 56). The reader is an agent
partway through a conversation, with only its own brief, this note and the person's
message. Keep it short and clear:

- Lead with the trigger or purpose: "`plan` means: …".
- Then what to do, in order, in the imperative. Name a skill, file or guide step by its
  name (not its number); don't restate it.
- Say what done looks like, or what to check.
- Use conditions the agent can check ("if there is no `app` folder"), never a setting
  ("at home", "in the room").
- Leave out how the words arrive (typed, pasted), the spoken script, and rules the
  agent's brief already holds.
- A note only the presented talk needs goes on a `live` screen. It reaches the agent
  only through `agent-export.py --parts-only --include-room`.

Shared screens: `<!-- include: about-me -->` splices `../_sections/about-me.section.md`
(`live` or `do` after the name marks every screen inside). Paragraphs after the include,
before the next shot or heading, are spoken on the section's last screen.

## Workflow

Run from the animatic repo (or `uv run animatic …` there; `python3 build.py` /
`python3 check.py` are the same plumbing).

    animatic check talk.md --strict           # 0 = clean; read every warning, each names its line
    animatic build talk.md --watch            # out-<slug>/present/index.html (s = presenter window), document/index.html
    animatic serve talk.md --watch            # build + serve in one terminal (video Range)
    python3 tools/timing-report.py talk.md    # run time by section and screen vs dur
    python3 tools/contact-sheet.py talk.md sheet.png   # every slide on one image (needs Chromium); look at it
    animatic pack talk.md                     # sealed, verifiable copy for the venue; present from file://
    animatic export talk.md [--zip]           # the script to hand on: one .md with includes written in; --zip adds its media (--max-size 50MB)
    animatic video talk.md [--only 1-8]       # one .mp4 with a generated voice or recordings; video.yaml beside the talk (docs/video-export.md)

Then the reading copy: `skills/reading-copy/SKILL.md` audits and fixes the handout and
web page for one talk. Workshop home page and agent brief: `tools/web-export.py --home`
and `tools/agent-export.py` (`docs/reference.md`). For agents beside a presented talk:
`python3 tools/agent-export.py talk.md parts.md --parts-only [--include-room]`.

## A video of the talk

`animatic video` renders the talk as one `.mp4`: each slide up while a generated voice
(or the author's recordings) says its spoken words, with captions and chapters. Settings
go in `video.yaml` beside the talkfile; start from `templates/video.yaml`
(`docs/video-export.md` has every key).

1. Copy the template. Let the author choose the voice: render one or two slides in a few
   voices (`--only 3 --voice NAME --out try-NAME.mp4`) and let them listen.
2. Preview the first section with `--only 1-8`. Look at frames from it (ffmpeg `-ss`), and
   find long silences (`silencedetect`); you cannot hear the voice, so say so.
3. Fix what the video gets wrong, then render the whole talk. Unchanged slides come from
   the cache, so a re-render after a small fix takes minutes.

What changes in the video, and what to do about it:

- **Room lines.** Stage notes are not spoken, and `live` screens are left out (`--live`
  keeps them). A spoken line that leans on the room ("hands up if…", "as you just saw")
  needs rewording so it works both ways, or moving into a `( … )` stage note. The talk
  is the author's: propose the change.
- **Quotes are silent** unless `read:` names them; name the ones the speaker reads aloud.
- **A silent clip that plays once outlasts its words**, so a long montage under one
  paragraph plays on in silence. `cut: voice` on its card ends the screen with the words.
- **Names the voice gets wrong** go in `say:` as respellings; captions keep the original.


- **The screen doesn't repeat the voice.** A picture and a few words on the slide; the
  argument in the spoken paragraphs. A handful of `##` sections per talk, at the turns
  in the argument.
- **Write for the ear.** About 130-150 words a minute; keep `timing-report` near `dur`.
- **The handout is public.** Working notes go in `sources:` or `( … )`, never `cites:`
  or spoken text. Room business ("after the break", "scan this") goes in a stage note
  or a `live` screen. No local paths in anything that prints.
- **Every hands-on step** is a `do` screen with the exact words to type in a quote with
  a code span or a fence, and a `reveal=timer` countdown so the clock starts on a press.
  A typed-line quote on a content screen is an example to read, not something to type
  (no Copy button on the home page): lines to type belong on `do` screens.
- **No em dashes in screen text.** Never invent a citation, number or quote; mark what
  you could not verify in `sources:` and tell the author.

## Mistakes to avoid

- Two shots in a row with nothing between them (the first becomes an empty screen).
- A heading meant for the slide placed above the shot: put it on the line after.
- `role=lower` as its own shot after a media shot: put `role=` on the media shot.
- An unclosed `(` makes the rest of the paragraph spoken text that prints in the handout
  (check 46). `(Do: …)` is a stage note, not an agent instruction (use `{…}`).
- A `[Timer: …]` inside a spoken paragraph or a `( … )` does nothing.
- `[next]` marks in spoken text cue the presenter to press; if a screen has any, it needs
  one per press (check 40). A stepped-image screen with spoken text always needs them: one
  fewer than its frames.

## Where to read more

Spec sections (`docs/format-spec-v1.md`): The model, Frontmatter, The shot directive,
Screen kinds, Spoken lists, Timer screens, Roles, Directions, Agent instructions,
Receipts, Media. Also `docs/features.md` (includes, link slides, quick select,
waypoints), `docs/presenter-view.md`, `docs/styling.md`, `python3 check.py --register`
(every check by number), and `examples/tour/talk.md` (a whole talk).
