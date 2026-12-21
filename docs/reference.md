# Command reference

The commands behind the README's quick start: build, serve, pack, handout PDF, web page and agent exports, reports and checks.

## The `animatic` CLI

    animatic build [DECK] [--out DIR] [--watch] [...]   # build.py's own flags
    animatic check [DECK ...] [--corpus [ROOT]] [--strict] [--json]
    animatic serve [DECK] [--watch] [--port N] [--bind ADDR|tailscale] [--quiet]
                                        # serve-deck.py's flags, plus DECK and --watch
    animatic decks [--json]
    animatic pack  [DECK] [--out DIR] [--strict] [--verify] [--inert]
    animatic export [DECK] [--zip] [--max-size SIZE] [--out PATH]
    animatic video [DECK] [--voice NAME] [--speed N] [--only N-M] [--live] [--public] [--size WxH] [--jobs N] [--out PATH]
                                        # one .mp4 of the talk: docs/video-export.md
    animatic token [--show|--check]

`DECK` is a talkfile, a folder holding one (its `talk.md`, or its only
`*.talk.md`), or a deck's name from the content roots: its outdir (`out-w04`),
its slug (`w04-ai-job-search`) or the slug's first segment (`w04`, which is what
pull-deck takes). Omitted, it is the current directory, so `cd decks/W04 &&
animatic build` does the obvious thing and `animatic pack W04` works from
anywhere the content roots can see. A name matching two decks is an error, never
a guess.

The output folder defaults to `out-<first dash segment of the slug>` (`out-w04`
for `W04-ai-job-search`) — the rule `tools/find-talkfile.py` and pull-deck
already use, kept in one place in `cli.py`. `build.py`'s own default stays
`out/`; the CLI's convention is the deck-named folder.

The verbs own the deck question and the exit codes (0 ok, 1 not right, 2 usage)
and never re-implement what a module already knows: `build` and `check` call
`build.main`/`check.main`, and `serve` loads `tools/serve-deck.py` by path.

## Serve and watch, in one terminal

    animatic serve W14 --watch --bind tailscale
    animatic serve W14 --watch --no-reload       # no page refresh; the log stays still

Builds W14, serves it, and rebuilds it on every save — one process, one Ctrl-C.
The server runs in a thread beside build.py's watcher, so the request log and the
build log share the terminal, which is exactly what you want when a page is stale:
you see whether the build ran. `--bind tailscale` binds this box's tailnet address
(a laptop on the tailnet can then open the printed URL); without it the server
listens on loopback only. Browsers get the deck over plain http there, which is a
secure context only for loopback — so window capture (`getDisplayMedia`) will not
work over a tailnet URL. Slides, video and the presenter view do.

A watch build injects the reload snippet into its pages, so an open tab follows
the file: `_watch.js` is the stamp they poll (and, for `animatic pack` and the
transport scripts, the sign that a watcher is building here). The poll is once a
second per open page, so the server does not log it — otherwise it buries the
requests that matter. `--no-reload` leaves the snippet out when a reload would
lose your place. Verbosity is the same trade: the first build prints the whole
summary, later rebuilds print one line, `-v` keeps the essay every time and `-q`
keeps only problems.

## Pack: the release artifact

    animatic pack talk.md [--out DIR] [--strict]
    animatic pack --verify --out DIR

A pack is a plain build (never a watch build), a check, and `BUILD.json` in the
output folder: the slug, title, theme, declared `dur`, the tool version, the
talkfile's SHA-256, and the SHA-256 and size of every file in the tree. It is
path-free on purpose (check 17 and the nav/html property tests forbid
machine-local paths in an artifact) and it carries no timestamps, so packing the
same talkfile twice produces byte-identical `BUILD.json`. That is what makes
`--verify` mean something on the far machine: it re-hashes the tree against the
manifest and reports missing, changed and unlisted files, and it refuses a copy
that carries `_watch.js`. It needs no source tree, so it runs on the laptop at
the venue.

A packed folder needs no server. Open `present/index.html` from disk — that is
the recommended way to present (`docs/live-capture.md`), and the only path where
browser window capture is guaranteed to work without the loopback exception.

`--inert` seals a copy with the waypoint publisher left out, whatever the token
sources say: the folder cannot post anything, so it is safe to hand out. Without
it, a pack made where a token is available records `waypoints: true` and says so
at seal time.

## Export: the script as one file

    animatic export W04                          # w04-ai-job-search.md
    animatic export W04 --zip                    # w04-ai-job-search.zip: talk.md and media/
    animatic export W04 --zip --max-size 50MB    # ...without any media file over 50 MB

`pack` gives someone the built slides; `export` gives them the source. The markdown
is a normal talkfile with each `<!-- include: -->` replaced by the section's text, so
it needs no `_sections/` folder. `live` / `do` on the directive move onto each shot
inside. The sections' `cites:` and `sources:` join the frontmatter; citations that
printed with no `[^id]` are listed in `cites-always:`. `--out` takes a file or a folder.

The zip holds one folder: `talk.md`, `media/` with a `cards.yaml`, and the deck's
`roles.yaml`, `layouts.yaml` and `timing.yaml` if it has them. It carries only the files
the screens use: no other takes, prompts or unused cards. A pool card becomes one card
per picture drawn (`art--01`, `art--02`), so the pool folder stays home and the same
pictures show. A section's picture with the same name as one of the deck's is
`<slug>--lib`, as in a build.

`--max-size` takes `50MB`, `800KB`, `1.5GB` or bytes. Each file over it is listed, and
its screen shows a placeholder naming the missing file. Without the option the largest
files are printed, so you can pick a limit.

The export is read back and compared with the original screen by screen before anything
is written; a section that cannot be inlined (a comment it never closes, say) is an
error. Exporting the same talk twice gives identical bytes.

Read it before you send it. It is the working script: stage notes, comments and
`sources:` are all in it. The command warns about paths on your machine and about
pictures whose `licence:` says not to redistribute or publish them.

Two things do not travel: the quick-select shelf (sections the talk never includes),
and a section's `agent-export: skip`, so an agent export or home page built from the
exported file has those screens too.

## Token

    animatic token            # store or replace the waypoint token (prompt, no echo)
    animatic token --show     # sha256 fingerprint of the token in use
    animatic token --check    # where it comes from, and the key file's mode

The token is read from `ANIMATIC_WAYPOINT_TOKEN` or from
`~/.config/animatic/waypoint-token` (mode 0600; override the path with
`ANIMATIC_WAYPOINT_TOKEN_FILE`), and never printed. `docs/waypoints.md` explains
why the file matters: a `--watch` started over ssh inherits no environment.

## Build

    python3 build.py <talkfile> [--out OUTDIR]
    python3 build.py <talkfile> [--out OUTDIR] --watch   # rebuild on every save; one line per rebuild
    python3 build.py <talkfile> --watch --no-reload       # ...without the reload snippet
    python3 build.py <talkfile> --watch -v               # ...with the full summary every time
    python3 build.py <talkfile> --watch -q               # ...with no summary at all
    python3 build.py <talkfile> --watch --lease <path>   # ...and stop when that heartbeat file goes stale

One watcher per `--out`: starting `--watch` on an `--out` that already has one stops the old
watcher first (it prints `replacing the watcher already running…`), so the newest wins. The
owner is recorded in `.<out>.watch.pid` beside the folder (git-ignored); only a pid that is
still a `build.py --watch` is signalled, and plain builds never are. This is how a watcher
started without a waypoint token is swapped for one with it. Linux only (`/proc`).

## Handout PDF

    python3 tools/handout-pdf.py <talkfile> <out.pdf> [--figures capped|full|80%]

Builds the deck, then prints the document view with headless Chromium. Rebuild
it after any edit to the talkfile or its media; the PDF is a build product, so
it is not committed. For example:

    python3 tools/handout-pdf.py examples/roles-demo/talk.md handout.pdf

What the handout does (all from the one talkfile):

- A video prints as one JPEG still, a quarter of the way in. Change it with the
  card field `still:` or the shot flag `still=` (`start`, `end`, seconds like
  `3` or `3.5s`, or `50%`); the shot beats the card. Images print as small
  downscaled JPEGs (`_media/doc/`, 1100 px wide), so the PDF stays near 8 MB.
- The first printed screen's picture is the cover: it leads the title block
  (title, logline, venue, date, length), and in print that block, with the
  contents, is the first page. On paper the contents list names the parts only
  (there are no page numbers to point at); a talk with no parts lists every heading.
- A picture shown again within one part (a `continue` shot, a card named twice)
  prints once; a later part may show it again. That screen's text still prints.
- In print, a screen with a sentence or two of spoken prose (120 characters or
  more) sets its picture beside the words at half the column
  (`figure.shot.beside`); a picture with no words under it stays full width.
  A card with `reading-copy: {hero: true}` always prints full width and tall
  (up to 150 mm), for the few pictures that should be big.
  The web page always puts it above.
- In print a part opens with space and a rule, not a new page, and a long quote
  card (a song) may turn the page between stanzas, never inside one.
- A card with `reading-copy: {quote: ...}` prints its words in place of the
  picture; with `audio: true` the web page plays the card's sound under them.
- A video card with `reading-copy: {animate: true}` plays on the page silent, on
  a loop, like a gif (a small muted web copy); the PDF prints its still.
  `frames: [162, 243, 300]` prints those exact frames (counted from 0, as an
  editor's frame counter shows them) in a row instead of the one still: the
  idea of a clip on paper. With `animate`, the page loops and the paper shows
  the frames; without it, both show the frames.
- Sources entries take inline markdown: `[title](url)` in `cites:` is a link on
  the page and the title on paper.
- Two headings in a row on one screen read as one title in two lines.
- A screen whose shot carries the bare flag `live` (`<!-- shot: demo-screen live -->`)
  is for the room only: the present and presenter views show it, the handout
  leaves it out (nav.json says `reason: "live-only"`), and cues.json marks the
  cue `"live_only": true` so a video render must skip it. The bare flag `do`
  marks an exercise screen: presented, left out of the handout and reading copy
  like `live`, but kept in the agent export (`tools/agent-export.py`; spec:
  Screen kinds, Agent export). A `{...}` paragraph is an agent-only instruction.
- `[^id]` refs print as numbered links to the Sources list. If the frontmatter
  has a `cites:` map (id to public citation), the list prints those. The
  `sources:` entries are working receipts and may hold repo paths and "verify
  this" notes, so with `cites:` declared an id that has none is left out, with
  a build warning.
- Figure width: frontmatter `handout-figures:` or `--figures`; `capped` (the
  default, at most 95 mm tall), `full` (the text column), or a share like `80%`.
- Pool art (a random pick from a folder) can stay out of the handout: frontmatter `handout-pools: off`, or `--no-handout-pools` on build.py / `--no-pools` on handout-pdf.py. Slides keep it.
- A card with no picture yet prints a grey box naming the slug; leave it out of a copy for review with frontmatter `handout-placeholders: off`, or `--no-handout-placeholders` (`--no-placeholders` on handout-pdf.py). The text still prints.
- A short screen never splits across pages; a quote need not stay with what follows it.
- Print footer: the deck title on the left and "Page n of N" on the right; frontmatter `handout-footer: <text>` changes the left text, `off` removes both.
- Print is white, 11 pt. The web page keeps the theme's paper colour.

Chromium notes: a snap-packaged Chromium cannot read or write `/tmp` or hidden
directories, so the tool builds into `~/animatic-handout-build/<deck>/`
(override with `--work`, which must be under `$HOME` and not hidden).

## Web page

    python3 tools/web-export.py <talkfile> <out-dir>
    python3 tools/web-export.py --home <talkfile> <out-dir> [--agent-url URL] [--coding-agent-url URL]

`--home` is the version for a person working at home beside their own coding agent: `do` screens print in place, code blocks and typed prompts get Copy buttons, a setup card leads (spec: "Home page and agent export").

Writes the document view as one self-contained folder: `index.html` plus
`media/` holding only the web-sized images the page uses. Every link is
relative, so the folder drops into a static-site `static/` directory or any file
server. It adds `description` / `og:` tags from the title and `logline`, and
refuses to export a page that links outside its folder or shows a local path
(`/home/...`, `~/Documents/...`). Screens flagged `live` are not in it.

Sources: a deck's `[^id]` refs print as a Sources list only when the deck
declares `cites:` (public citations). With only `sources:` (working receipts)
the page and the PDF print no list and the build warns; `handout-sources:
working` in the frontmatter opts a draft copy back in.

## Agent export

    python3 tools/agent-export.py <talkfile> <out.md> --core <core.md> --page-url URL [--home-url URL] [--reading-url URL]
    python3 tools/agent-export.py <talkfile> <out.md> --parts-only [--include-room]

One plain-text file that a person's own coding agent can follow to run the hands-on
parts of a workshop at home, beside the home page above: the shared core file, the
talk's `agent:` frontmatter, and one section per `do` screen or `{...}` instruction.
Like the web export, it refuses to write a local path. Spec: "Home page and agent
export".

`--parts-only` writes only the parts, in short form (each `{...}` instruction and the
screen's typed lines), for an agent that already has its own brief: an agent beside each
person while the talk is presented. It needs no core, urls or `agent:` block.
`--include-room` also makes a part of each `{...}` on a `live` screen, which is where a
note only the presented talk needs belongs. Spec: "Agent instructions" ("Writing one").

## Timing report

    python3 tools/timing-report.py <talkfile> [--dur 2h] [--wpm N] [--screens] [--json]

How long the talk runs: the total against the declared `dur`, split into spoken
words, timers and video, by movement and by screen.

## Contact sheet

    python3 tools/contact-sheet.py <talkfile> <sheet.png> [--theme T] [--only 5-9]

Every slide as one thumbnail sheet, with a red frame on a slide that is clipped even
at the smallest text size. Needs Chromium. See `docs/styling.md`.

The slides are shot in the present view's **still mode**, `present/index.html?still#N`:
no video or audio loads or plays, and a slide video shows its handout still instead (the
card's `still:`, the shot's `still=`, by default a quarter of the way in; a video with no
still stays stopped on its first frame; an audio screen shows a small label with its alt). A headless screenshot waits out a virtual-time
budget, and a video that is buffering or playing can hold that clock for minutes. A
slide whose screenshot fails (60 s, one retry) is logged and drawn as a dark red tile
naming the error; the rest of the sheet renders. `--frames` copies are the same still
view, so a video slide's frame there is the handout JPEG (1100 px), not full size.

## Reading-copy audit and skill

    python3 tools/reading-audit.py <talkfile>

One compact report on a talk's web page and PDF: checker findings, Sources status, screens that
print as a bare heading, spoken text aimed at the room, timers, and anything in the page that should not be
public. `skills/reading-copy/SKILL.md` is the skill that runs it and fixes a talk from the report; it is
written to run on one talk per subagent.

## Check

    python3 check.py <talkfile> [--strict] [--cues out/cues.json]

`check` exits 0 on a clean deck, 1 on any fatal (or, under `--strict`, any
warning), 2 on usage errors. Importable: `from check import check_file` is the
per-deck seam `animatic check` (and the corpus harness) drive.

## Corpus check (register 21)

    python3 build.py --corpus              # roots declared in corpus.yaml
    python3 build.py --corpus <root>       # scan one directory as a corpus

With no `corpus.yaml` beside `check.py` (it is machine-local and not tracked;
`corpus.example.yaml` is the template), the corpus form checks this repo's own
`examples/` root and warns that it is doing so.  Relative roots are resolved
against the repo root, so the declaration means the same thing from any
directory.

Runs the full check over every deck under the declared content roots —
per-deck PASS/FAIL with finding counts, cross-deck slug collisions (check 5)
once, a shared-bank health sweep, and the tag drift / coverage reports
(spec §10) across deck and wiki concept tags. Reads only; never writes into a
content root; deterministic output. Strict variant: `python3 check.py
--corpus [ROOT] --strict` (warnings become deck failures).
