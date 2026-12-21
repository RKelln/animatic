# Changelog

## Unreleased

- Fixed: running check or build with a relative talkfile path from inside the deck folder (`check.py talk.md`) no longer fails to find shared media in `_media/`; the talkfile path is resolved before the deck folder is derived.
- Reading copy (web page and handout) redesigned. It reads in bundled Source Serif 4
  and Source Sans 3 (slides keep their fonts), with a title block led by the talk's
  first picture and its `logline:`, stronger part and screen headings, and larger
  figures. The PDF opens on a cover page with the parts listed; a screen with words sets
  its picture beside them, parts no longer force a new page, and a long quote may break
  between stanzas (L02: 68 pages to 40, no near-empty pages). A picture repeated within one part prints once (was: only
  back to back).
- `style:` in the frontmatter: a talk's own stylesheet, in a new `talk` cascade layer
  after the theme. Fonts and pictures it names are published with the build and the
  web export. Hooks: card `class:`, `data-shot` on slides, `data-slug`/`data-type`
  on figures (docs/styling.md).
- `reading-copy:` on a card takes `{quote, cite, audio}`: the reading copy prints those
  words in place of the picture (a song's lyrics), and with `audio: true` the web page
  plays the card's sound as a small `.m4a`.
- `reading-copy: {animate: true}` on a video card: the page plays it silent, on a loop, like a
  gif; the PDF keeps the still. `frames: [n, ...]` prints those exact frames (from 0) in a row
  in place of the one still. `hero: true` prints a picture full width and tall, never beside
  the words.
- Contents list: a part's entries sit close under its title, indented, with more space before
  the next part (the page's own list margins had been leaking in). On a phone the folded
  "Contents" line is the list's only title. Sources entries take inline markdown, so a `cites:` entry
  can link its title. Two headings in a row on one screen sit together as one title.
- `tools/reading-review.py <talk> <out-dir>`: builds the handout and web page and writes
  numbered page sheets, chosen pages large, phone and desktop screenshots, and a report
  (pages, size, Type 3 or missing fonts, mostly empty pages).

- `animatic video` renders a talk as one `.mp4`: each slide up for as long as its words take
  to say, with a generated voice (any text-to-speech command) or your own recordings, songs
  and clips with their sound, captions, and a chapter per section. `live` screens are left
  out. `video.yaml` beside the talk holds the voice, quotes to read aloud and respellings
  ([docs/video-export.md](docs/video-export.md)). `cut: voice` on a video card ends its
  screen with the words in the video, so a long silent clip under one paragraph is not
  played out in silence. `templates/video.yaml` is a starter `video.yaml`.
- `clear=3` on a shot fades the slide's text out 3 seconds after it arrives (bare `clear`:
  4), and its `dim` with it: a title, then the video behind it at full brightness.
  Check 58 warns when it does nothing.
- `place=top` or `place=bottom` on a shot sets the slide's text at that end of the frame,
  so the middle of the picture stays clear: `<!-- shot: river dim=0.2 place=bottom -->`.
  Check 57 warns when there is nothing to place.
- Audio cards (`type: audio`, an `.mp3` and the like) play: the screen plays the file with
  sound, once by default (`playback: loop` for a bed), over the shot's `under=` backdrop or
  black. They were built as a broken `<img>`. The handout prints a quiet tile with the alt.
- `captions:` on an audio or video card: an `.srt` or `.vtt` whose cues the present view
  shows in step with the media (lyrics), centred in the deck's serif on a soft dark glow.
  Never printed. Check 29 warns on a missing or unreadable file.
- `tools/contact-sheet.py` no longer hangs on decks with video: it shoots the present
  view's new still mode (`present/index.html?still`), where no media loads or plays and
  a slide video shows its handout still (card `still:`, shot `still=`). A slide whose
  screenshot fails or times out is logged and drawn as a red tile instead of ending the
  sheet; the sheet prints how long it took.
- Check 40 also warns when a stepped-image screen has spoken text and no `[next]` marks.
- `animatic export` writes a talk as one markdown file with every include filled in, to
  hand to someone. `--zip` adds the media its screens use (only the pictures a pool
  actually drew), and `--max-size 50MB` leaves out bigger files. It warns about paths on
  your machine and pictures whose licence says not to redistribute them.
- `cites-always:` in the frontmatter lists citations that print in Sources with no `[^id]`.
- The presenter window's "still to come" list (`l`) is now a contents list of the
  whole talk: past screens dimmed, the current one marked and scrolled to, each
  section's time left (`done` once behind). Clicking a row (its number or title) moves
  the deck there, back or forward; a section's heading row goes to its first screen.
  After stepping back, the furthest screen reached is marked `left off`; landing on
  screen 1 or pressing `t` starts it over.
- `skills/animatic/SKILL.md`: a short skill for agents that write, check and build
  talks, with an example talkfile the test suite checks. The `docs` test suite fails
  when a flag, layout, role, CLI verb, tool option or the skill's example drifts
  from the code.
- `tools/agent-export.py --parts-only` writes only the hands-on parts in short form
  (each `{...}` instruction and the screen's typed lines), for an agent that has its
  own brief beside a presented talk; `--include-room` adds the `{...}` notes on `live`
  screens. Check 56 warns on a `do` screen whose short typed command has no `{...}`
  saying what it is for. The spec's "Agent instructions" says how to write one.
- Slide titles that wrap split into even lines (`text-wrap: balance`), so no
  word is left alone on the last line.
- `v` in the deck shows a size guide: the window's size against 1920×1080, how
  much wider or taller it needs to be (green when exact), and a dashed frame
  where HD ends when the window is larger. For rehearsing in an HD-sized window.

- In the presenter window, when long notes flow into two columns the current
  slide preview takes its place in one of them instead of spanning both: first,
  or last with the notes above the image (`f`).
- A bare `https://…` address and `<https://…>` are links everywhere text takes
  inline markdown, as `[text](url)` already was; on a `layout=link` screen either
  can be the address. An address with parentheses of its own keeps them.
- A `layout=link` screen's address can be a link on its own paragraph, under an
  optional title: `[text](url)`, `<https://…>` or a bare `https://…`. Quoted
  (`> …`, or the type-in `` > `address` ``) it keeps the quote's look. `layout=url` is an alias.
- The presenter window names an untitled screen by its shot's slug, before its
  first line of text or a label such as "media screen".
- The presenter window shows stage notes where they are written, between the
  spoken paragraphs, instead of gathering them under the speech.
- A stage note written over several lines keeps its line breaks and lists in the
  speaker notes (it used to become one line joined with `; `), and stage notes
  take inline markdown.
- **Format change:** an instruction for the agent running a workshop is now a
  `{...}` paragraph instead of `(Do: ...)`. The speaker notes show it as a closed
  `agent` chip, so it no longer fills the presenter view; only the agent export
  uses its text, and cues.json no longer lists it under `stage`. `(Do: ...)` is
  an ordinary stage note again, and check 55 warns about it.
- The elapsed clock does not advance on the first screen, so waiting there for
  the talk to start is not counted. Going back to it pauses the clock; `t` there
  zeroes it. Timers are not affected.
- The presenter's slide previews match the slide on stage. A preview used to be
  the slide restyled at a fixed text size inside the presenter window, where the
  theme's window-relative sizes (and its height breakpoints) resolved against
  the presenter's window, not the deck's: type, padding, fences and pictures came
  out at other sizes, and a fitted slide lost its fit. It is now drawn in a frame
  the size of the deck window and scaled down, in the deck window's shape.
- `layout=link`: a screen for a web address. The screen's type-in address
  (`` > `example.org/page` ``) shows as the address without `https://` beside a
  QR code for it, with the screen's title; a media shot is the background, with
  `dim` and the rest as usual. The QR code is drawn at build time by a small
  encoder in `qr.py` (no new dependency; checked against a decoder at every
  size). Check 54 warns when the screen has no address. Specimen screens in both
  decks.
- A stage note such as `(Timing: …)` between a `##` heading and the section's
  first shot (or at the top of the file) no longer makes a blank slide: it is
  ignored.
- The presenter window shows how much talk is left against the talk length
  (the deck's `dur`, or minutes you type), how far over or under that puts you, and the share
  of screens reached. `l` swaps next up for a compact list of everything still to
  come, with each screen's and section's planned time.
- In the presenter window, "Press next to start the timer" (or the coming NEXT
  mark) flashes when the next press starts a `reveal=timer` countdown.
- The presenter window's header is four fixed cells, Screen, Timer, Elapsed and
  Schedule, each a label, one big value and two small lines. They keep their
  places on every screen and at every window size (two rows of two in a narrow
  window), so nothing reflows as you page. The timer cell also shows a waiting
  `reveal=timer` countdown ("starts on the next press"). Text size and the
  notes/image swap moved to the "On screen now" row, the list button to "Next
  up"; the deck title and the waypoint status moved to a footer, and the
  quick-select "Back to deck" line is a banner under the header.
- From about 1220px wide the presenter header is one line tall (each big value
  with its label and small lines beside it), so the notes start higher. `h` (or
  the footer button) moves the header to the bottom of the window, for a laptop
  low on a podium; remembered per browser.
- The presenter's countdown and elapsed time change on the same frame (one
  clock, snapped to the elapsed second), not half a second apart.
- `layout=cols` spaces its two columns by their text: each column is as wide as
  its longest item, and the room left over goes evenly before, between and after
  them, so short items sit together in the middle instead of at the left of two
  half-slide columns. Specimen screens for long items and for check marks in
  columns.
- Bulleted lists on slides have no marker by default: items are set apart by
  space, and sub-points get a quiet dash. `bullets=` on a shot (or `bullets:` in
  the frontmatter, for the deck) picks one: `dot` (the old round bullet), `check`
  (a box: things to do; prints as a box to tick in the handout), `arrow` and
  `dash`, in the accent colour. Print keeps a bullet for bare and dot lists.
  Numbered lists, reveal steps, columns, notes and the agent export are
  unchanged. The source marker (`-`, `*`, `+`) still means nothing, since
  formatters rewrite it. Specimen screens for each marker in both decks.
- A slide whose text shrinks to fit now keeps it off the frame's edge: the fitter
  used to stop once nothing scrolled, which on a centred slide left the title
  against the top edge and the last line against the bottom. Text may now use
  at most half of the slide's padding (hero and code slides keep all of it, as
  before). A specimen deck for the rest of the features
  (`examples/specimens/plain/`) and `tests/browser_specimens.py`, a clip check
  over every specimen deck in both themes at four window sizes (or over the decks
  you name, in their own theme). Over the applied-AI decks it found 398 slide
  sizes clipped or on the edge before this change and 166 after.
  `tools/check-fit.py` is gone: the clip check covers it, and its "slightly
  tall" list had stopped fitting at the themes' current sizes.
- `fit=hero` styling fixes, found with a new specimen deck
  (`examples/specimens/hero/`, one hero screen per combination of features) and
  `tools/contact-sheet.py`, which renders every slide of a deck into one
  thumbnail sheet for review (`--theme`, `--only`, `--size`, `--frames`; a red
  frame marks a slide clipped at the fit floor). Fixed: a type-in quote
  (`` > `text` ``) lost its left padding under the lecture theme; hero lists
  hung their bullets into the slide margin (the indent is now in em); a short
  code span in a hero list or quote stays on one line (`--strict` no longer
  parts from its command) unless that would shrink the block; duo and split
  hero text ran to the slide's top and bottom edge; a hero title that leaves its
  block under 1.5x steps down to a heading, and a hero quote that is not short
  gets a wider column.
- The log is one grid: rows, the `starting` notice for big transfers and the
  header are built from the same format string, so the file column always lines
  up — `starting` sits in the time slot and the size in the size column. The
  header prints with the first row, after the build's report, instead of
  floating above it. A 206 row shows what went over the wire, not a
  "sent of total" that only a hand-made range request ever produced.
- The build report and the request log are readable again: one summary line per
  fact instead of an essay (pool slots, step lists and the six written paths are
  `-v`), paths shown with `~`, warnings gathered into one block above `written`,
  and the log is time / status / size / file / took with no `(no range)` column
  and no stdlib "code 404, message File not found" echo under every 404 row.
- The deck server no longer logs the reload poll: a watched page asks for
  `_watch.js` once a second, and those lines were burying the requests that
  matter. The poll still happens; the log just says so once, in its header.
- `--no-reload` turns the watch build's page refresh off, for when a reload
  would lose your place. Reload is otherwise what `--watch` does.
- `-q/--quiet` and `-v/--verbose` on `build` (and through `serve`): the summary
  prints once, then one line per rebuild; `-v` keeps the essay every time, `-q`
  keeps only problems.
- `animatic serve DECK --watch` builds, serves and rebuilds in one process, so
  keeping a deck live over the network is one command and one terminal. The
  server runs in a thread beside build.py's watcher; `--bind tailscale` binds the
  box's tailnet address so a laptop knows what to open, and the banner now prints
  URLs against the address actually bound (it used to say localhost while
  listening elsewhere).
- The waypoint token can come from a machine key file
  (`~/.config/animatic/waypoint-token`, or `ANIMATIC_WAYPOINT_TOKEN_FILE`) instead
  of only the environment, and `animatic token` stores it without echoing it and
  writes mode 0600. The env var still wins. The file is what makes a `--watch`
  started over ssh (pull-deck.sh) publish: it inherits no environment.
- `--inert` builds with the waypoint publisher left out whatever the token sources
  say — a deck safe to hand out. The handout PDF and web export use it, and
  `animatic pack --inert` seals such a copy; a normal pack records `waypoints` in
  `BUILD.json` and warns when the folder carries the token.
- `animatic` is now the one door: `build`, `check`, `serve`, `decks` and `pack`
  subcommands. `animatic-check` is folded into `animatic check` (`--register`,
  `--strict`, `--corpus` and the new `--json` all still work). A deck argument
  may be a talkfile or a folder holding one, and is the current directory when
  omitted; the output folder defaults to `out-<slug>`.
- `animatic pack` seals a release artifact: a plain build (never a watch build),
  a check, and a path-free `BUILD.json` with the hash of every file. It is
  deterministic, so `animatic pack --verify --out DIR` re-checks a carried copy
  on any machine without a source tree, and refuses one that carries
  `_watch.js`.
- `animatic decks [--json]` answers what the content roots hold, with the folder
  each deck builds into — the fact `tools/find-talkfile.py` and pull-deck had
  each been deriving for themselves.
- `serve-deck.py` (and `animatic serve`) warns when bound to a non-loopback
  address: `getDisplayMedia` needs a secure context, so a LAN bind silently
  disables browser window capture.
- `corpus.yaml` is no longer tracked — it names machine-local content roots.
  `corpus.example.yaml` is the template; with no `corpus.yaml` the corpus check
  scans the repo's `examples/` and says so, and relative roots now resolve
  against the repo root rather than the current directory.

## 0.1.0 — first public release

- The builder: one talkfile to a present view, presenter window, document view,
  `cues.json`, `nav.json` and `media-manifest.json`.
- Handout PDF, web export, home-page and agent export, timing report.
- Check suite (`animatic-check`, `--register`, `--strict`, corpus mode).
- Includes, quick select, waypoints, live capture screens, timers and reveals.
- Golden and property test suite, plus browser tests.
