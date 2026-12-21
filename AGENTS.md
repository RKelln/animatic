# AGENTS.md — animatic

Animatic turns one markdown **talkfile** per talk into a present view (cinematic
slides), a document view (the spoken words as prose: handout and web page) and an
agent export. Read `README.md` first for what it is and how to install it.
The code is expected to keep being rewritten; the **talkfile format is the stable
contract** (`docs/format-spec-v1.md`), because authored talks must survive.

`CLAUDE.md` in this repo is a symlink to this file: one source of truth for every
coding agent. Edit `AGENTS.md`, never the symlink.

## Setup

    uv sync                                  # or: python3 -m venv .venv && .venv/bin/pip install -e .
    uv run python tests/run.py               # expect "failed: 0"

Python 3.10+. Runtime dependencies are `pyyaml` and `pillow`. Chromium (handout PDF,
browser tests) and ffmpeg/ffprobe (video features) are optional; tests that need a
missing browser exit 77 (skipped), they do not fail.

## Where things live

- A deck is a folder holding `talk.md`, plus `media/` (pictures, `cards.yaml`,
  `gen-log.md`, `style.md`) beside it. Decks usually live **outside** this repo; the
  specimens here are in `examples/`.
- `corpus.yaml` lists the content roots the corpus harness scans. It is **not tracked**
  (it names where your talks live); copy `corpus.example.yaml` to `corpus.yaml` and
  edit it. With none, the harness checks `examples/` and says so.
- `cli.py`: the `animatic` dispatcher (`build`, `check`, `serve`, `decks`, `pack`, `export`, `video`, `token`).
  The verbs own deck identity and exit codes; `build.py`/`check.py` stay the
  importable plumbing they call.
- `templates/`: `cards.yaml`, `gen-log.md`, `style.md` as new decks inherit them; `video.yaml` for `animatic video`.
- `docs/`: the format spec and feature docs (`format-spec-v1.md` is normative).
- `skills/`: agent skills for people *using* animatic. `skills/animatic/SKILL.md` is how
  to write, check and build a talk (the short form of the spec, with a tested example);
  `skills/reading-copy/SKILL.md` makes one talk fit to publish. Content repos symlink
  them into their `.claude/skills/`.
- `themes/`: CSS tokens and the two themes. `tests/README.md` explains the test layers.

## Commands (verify, don't assume)

    animatic build [DECK] [--out DIR] [--watch] [...]  # the CLI; DECK = talkfile, folder, or deck name (W04); omitted = CWD; default out-<slug>
    animatic check [DECK ...] [--corpus [ROOT]] [--strict] [--json]   # --json = findings as JSON
    animatic decks [--json]                        # deck identity: outdir, slug, theme, dur (--json for tools/scripts)
    animatic pack  [DECK] [--out DIR] [--strict]   # sealed release: plain build + check + BUILD.json; never a watch build
    animatic pack  --verify --out DIR              # re-hash a carried pack against its manifest (needs no source tree)
    animatic pack  [DECK] --inert                  # a copy that cannot publish waypoints: safe to hand out
    animatic export [DECK] [--out PATH]            # the whole talk as one markdown file, includes written in (talkexport.py)
    animatic export [DECK] --zip [--max-size 50MB] # ...as a zip with the media its screens use; bigger files left out
    animatic video [DECK] [--voice NAME] [--speed N] [--only N-M] [--live] [--public] [--out PATH]   # the talk as one .mp4 with a generated voice or recordings (docs/video-export.md; needs chromium, ffmpeg and a tts command)
    animatic token [--show|--check]                # store the waypoint token (no echo, 0600) or report its fingerprint
    animatic serve [DECK] [--watch [--no-reload] [-v|-q]] [--port N] [--bind ADDR|tailscale]   # deck server (video Range, request log; the _watch.js reload poll is not logged); --watch builds too, one terminal; file:// is the recommended venue path
    python3 build.py <talkfile> [--out OUTDIR]     # render present + document views (the CLI's plumbing; same output)
    ANIMATIC_WAYPOINT_TOKEN=... python3 build.py <talkfile>   # a deck that publishes waypoints; without a token, inert (docs/waypoints.md). Prefer the key file ~/.config/animatic/waypoint-token (chmod 600): a remote --watch inherits no environment
    python3 build.py <talkfile> --watch [...]      # rebuild on save and open pages refresh themselves, one line per rebuild (Ctrl-C stops); --no-reload = no page refresh, -v = full summary each time; replaces any watcher already on that --out
    python3 build.py <talkfile> --quick-sections DIR   # trial-build with a quick-select shelf (docs/quick-select.md)
    python3 build.py <talkfile> [--no-fit-check]   # every plain build loads the present view in headless Chromium at 1920x1080 and 1280x720 and warns on each clipped slide (fitcheck.py; about 2 s; skipped under --watch or with no Chromium)
    animatic check --fit [DECK]                    # the check plus a temporary build measured at four window sizes (1920x1080, 1280x720, 1280x800, 1024x768); clipped slides are warnings
    python3 fitcheck.py OUTDIR [WxH ...]           # measure an existing build
    python3 tools/handout-pdf.py <talkfile> <out.pdf> [--figures full|80%]   # handout PDF (see docs/reference.md)
    python3 tools/agent-export.py <talkfile> <out.md> --core <core.md> --page-url URL --home-url URL   # plain-text file: the hands-on parts, for a coding agent beside the home page
    python3 tools/agent-export.py <talkfile> <out.md> --parts-only [--include-room]   # only the hands-on parts, for an agent with its own brief beside the presented talk
    python3 tools/web-export.py --home <talkfile> <out-dir> --agent-url URL --coding-agent-url URL    # home page: do screens in place, Copy buttons, setup card
    python3 tools/reading-review.py <talkfile> <out-dir> [--pages 3,9] [--per-sheet 12] [--skip-web]   # handout + web page, then page sheets, phone/desktop screenshots and a report, for reviewing the reading copy
    python3 tools/contact-sheet.py <talkfile> <sheet.png> [--theme T] [--only 5-9] [--jobs N]   # every slide as one thumbnail sheet, for styling review (examples/specimens/)
    python3 tools/timing-report.py <talkfile> [--dur 2h] [--wpm N] [--screens] [--json]   # how long it runs, by movement, timer and screen
    python3 tools/shorten-includes.py [PATH ...] [--write]   # rewrite `../_sections/x.section.md` includes to the bare section name (proves each rewrite; no PATH = corpus roots)
    python3 build.py --corpus                      # every deck under corpus.yaml roots
    python3 check.py <talkfile> [--strict] [--cues out/cues.json]
    python3 check.py --register                    # the canonical check register (1-58)
    python3 check.py --corpus [ROOT] --strict      # warnings become deck failures
    python3 tests/run.py                           # golden suite: expect "profiles: 67  passed: 81  failed: 0"
    python3 tests/browser_waypoint.py              # real-browser test for waypoints (exit 77: no chromium)
    python3 tests/browser_quick_select.py          # real-browser test for quick select (exit 77: no chromium)
    python3 tests/browser_clear.py                 # real-browser test for `clear=N` (exit 77: no chromium)
    python3 tests/browser_specimens.py [DECK ...]  # clip check: every specimen deck, both themes, four window sizes; no slide clipped or on the edge (exit 77: no chromium)

`check.py` exits 0 on a clean deck, 1 on a fatal (or, under `--strict`, a warning),
2 on usage errors. Corpus mode is read-only: it parses and checks, never writes into
a content root. Builds are deterministic — re-running rebuilds identical bytes.

## Rules

- **Docs and the skill change with the code, in the same commit.** A change an author
  or a deck can see (grammar, a flag, layout, role, check, CLI verb or option, tool,
  output) is not done until the places that describe it say so:
  - `docs/format-spec-v1.md` for anything in the talkfile format or `cues.json`;
    `docs/features.md`, `docs/reference.md` or the feature's own doc for the rest;
  - `skills/animatic/SKILL.md` when it changes how a talk is written, checked or built
    (keep it short: add a line or a table row and point at the spec section; its
    example talk must still pass `check --strict`), and `skills/reading-copy/SKILL.md`
    when it changes what the handout or web page prints;
  - this file's Commands list, the README's tables and `llms.txt` when a command, tool or
    doc is added, renamed or removed; `CHANGELOG.md` for anything an author notices.
  `tests/properties/docs_props.py` (the `docs` suite) fails when a flag, layout or role is
  missing from the spec or the skill, a CLI verb from AGENTS.md, README or reference, a
  tool or its option from AGENTS.md and `docs/`, the check range here is stale, or the
  skill's example stops passing. It cannot see a changed *meaning*: reread the skill's
  lines about what you changed.

- **A feature that shows on a slide gets a specimen screen.** The specimen decks in
  `examples/specimens/` (`hero/` for `fit=hero`, `plain/` for everything else) hold one
  screen per combination of on-screen features. Adding or changing a slide feature
  (a block kind, a flag, a layout, a role, a theme rule) means adding the screens that
  show it, in each deck where it can appear, then running
  `python3 tests/browser_specimens.py` (must pass) and looking at
  `tools/contact-sheet.py` sheets in both themes (`--theme workshop`). The clip check
  only sees text that does not fit; the sheet is where a wrong look shows.
- **The handout is public.** It prints `cites:` (public citations), never the
  `sources:` working receipts. Before pointing anyone at a handout or web page, check it
  for local paths, "verify" notes and internal comments (`tools/reading-audit.py`).
  Rebuild it with `tools/handout-pdf.py`; PDFs are build products and are not committed.
- **A packed artifact is path-free and reproducible.** `BUILD.json` carries no host
  paths (check 17's rule, and the artifact travels) and no timestamps, so re-packing
  the same talkfile gives identical bytes and `animatic pack --verify` means something
  on another machine.
- **Zero install base.** There are no shipped users and no compatibility burden. Delete
  defects outright rather than grandfathering them behind deprecation shims.
- `+<role>` is the only overlay syntax. Attribution is canonicalized to `~`.
- Deck frontmatter carries the theme and declared `dur`; check 19 reports when effective
  timing drifts more than 30% from the declaration.
- Nothing that parses today may change meaning. Prove it by running the corpus check over
  every deck you have, not by arguing from a happy path.
- Builds are deterministic: re-running rebuilds identical bytes. Keep it that way.
- Golden files in `tests/expected/` change only through `python3 tests/run.py
  --update-goldens`, and only after you have read the diff and meant it.
- Secrets (such as `FAL_KEY` for image generation) come from the environment, never a file in the repo.
- Leave an author's talkfiles uncommitted unless asked; they review and commit their own content.
