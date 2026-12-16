# Features

Optional features of the talkfile and the present view. The grammar itself is in [format-spec-v1.md](format-spec-v1.md).

## Includes

`<!-- include: path [live] -->` on its own line splices another file's screens in at
that point, so a standard piece (a privacy slide, an about-me, credits) is
written once and used by every talk. The path is relative to the including file;
absolute paths are refused. Name included files `*.section.md` (the corpus check
treats `*.talk.md` as decks).

Write the **name alone** and it is a section: `<!-- include: ai-terms -->` splices
`../_sections/ai-terms.section.md`, the folder beside the deck directory that
every deck's `quick_sections:` line already names. A token with a `/` or a `.` is
a path and resolves exactly as it did before, so the long form is always there
when you want another folder or a one-off file. One frontmatter line moves where
names resolve:

    include_sections: ../_sections     # the default

A name written *inside* an included file resolves in the talk's directory, not in
the one that file sits in: one folder, one setting, however deep the nesting. A
name with no section behind it is fatal (check 22) and prints the directory it
searched.

- Each file is lexed on its own. Every screen from an included file points at the
  directive's line in the talk (warnings, `nav.json` ranges), and `nav.json` adds
  `"include"` naming the include as it was written (`ai-terms`, or the path).
- `live` marks every screen inside as live-only (see the `live` shot flag in
  "What the handout does"). A `continue` shot after the include does not inherit it.
- Text written after the include, before the next shot or heading, joins the section's
  **last screen**: a paragraph is spoken there, after the section's own words, and a
  `(Stage: ...)` note is that screen's note. Use it to tie a shared section to this talk.
  It follows the section's last `[next]` mark, and stays out of the handout if that screen
  is `live`. If the section later gains a screen at its end, the text moves to that one.
- Includes nest to 3 deep. A missing file, a cycle, an absolute path, an unknown flag
  or a `## Movement` heading inside the section is a fatal error with its line (check 22).
- An included file's frontmatter `cites:` / `sources:` join the talk's; the talk wins.
- A section's media comes only from the shared `_media/` (a library entry, or a file named
  `<slug>.<ext>` / `<slug>/<slug>.<ext>`), never the including deck's `cards.yaml` or
  `media/`, so a section looks the same in every deck. A slug with no shared media is a
  placeholder and the usual warnings. If the deck has its own card or file of that slug, the
  section's copy is published as `<slug>--lib` beside it (`docs/media-pipeline.md`).
- `animatic export` writes the talk with its includes filled in, as one file to hand on
  ([reference.md](reference.md)).
- `--watch` follows included files. Properties: `tests/properties/include_props.py`.

## Link slides

`layout=link` (or `layout=url`) makes a screen for a web address: an optional title,
the address, and a QR code for it drawn at build time.

```markdown
<!-- shot: layout=link -->
## Questions?

[example.org/talk](https://example.org/talk)
```

The link may also be a bare `https://…`, `<https://…>`, quoted with `>`, or a typed
address (`` > `example.org/talk` ``). Quoted forms keep the quote's look. A media shot
becomes the background. Spec: "Links".

## Agent instructions

A paragraph in braces is for the agent running a workshop, not for the room:

```markdown
{Check that everyone has the folder open before moving on.}
```

It is never on the slide, in the handout or spoken. The speaker notes show it as a
closed `agent` chip, and the agent export uses its text. Spec: "Agent instructions".

## Quick select

During Q&A someone asks about a topic the talk does not cover. In the presenter window
press `/`, type "agents", pick a result with Up / Down / Enter, and that slide appears on
the projector. `Esc` returns to exactly where the talk was (same slide, same reveal step).
Full design: `docs/quick-select.md`.

- A talk opts in with one frontmatter line, `quick_sections: ../_sections` (relative to
  the talkfile). A section joins the **shelf** by declaring `quick:` in its own
  frontmatter: `title:` (required) and `keywords:` (a list). A section with no `quick:`
  block stays off the shelf. A section the talk already includes is not shelved twice;
  its title and keywords still reach the search.
- Shelf sections are built into the deck **after the last real screen**, so slide numbers
  and `#N` links do not move. Paging never leaves the talk, and on the shelf it never
  leaves the section; only a jump crosses. They are in the present view, the presenter
  window, `cues.json` (`quick: true`, `live_only: true`), `nav.json` and the media
  manifest, and **not** in the document view, the handout or the web export. The shelf
  does not count toward timing (check 19). A shelf section's `cites:` / `sources:` serve
  its own screens only and never reach the handout.
- `python3 build.py <talk> --quick-sections DIR` trial-builds a deck with a shelf from
  DIR without editing the talkfile (it overrides the frontmatter line; DIR is relative to
  the working directory). `--watch` follows shelf files; a newly added section file needs
  a fresh build.
- A deck with no `quick_sections` has an empty shelf: its slides, document view, handout and `cues.json` / `nav.json` / `media-manifest.json` are unchanged (only the inline scripts and the presenter page differ).
- Check 48 (fatal): `quick_sections` names a missing directory, a `quick:` block has no
  `title` or a `keywords` that is not a list, or a shelf screen's media does not resolve
  from the shared `_media/` (no placeholder: nobody pages to a hidden slide; the error
  names the section file). `--quick-sections DIR` reads sections from DIR but media from
  the `_media/` beside the deck, not one beside DIR.
- Properties: `tests/properties/quick_props.py`; the browser test is
  `tests/browser_quick_select.py`.

## Waypoints

When the talk reaches a marked slide the deck publishes one word, so participants'
agents can tell them where the room is. Full design: `docs/waypoints.md` (`examples/waypoint-service/` is an example of the service and the machine-side hook;
this is the deck's half).

- Mark a slide with `waypoint=expanding` in its shot (`<!-- shot: waypoint=expanding -->`, or
  alongside other tokens: `<!-- shot: reveal=timer live waypoint=expanding -->`), and give the talk `waypoints: { url: https://example.com/event/waypoint/demo }` in its
  frontmatter. A word is lowercase letters, digits and hyphens, up to 24, used once. Put
  `start` on the first screen. It belongs in the talkfile, never in a section.
- `ANIMATIC_WAYPOINT_TOKEN=... python3 build.py <talk>` builds a deck that publishes.
  The token can also come from the machine key file
  (`~/.config/animatic/waypoint-token`, chmod 600), which is the easier path: no
  secret in shell history, and a `--watch` started over ssh still publishes. The
  token goes into `present/index.html` and nowhere else, and is never printed.
  Without one the build is **inert**: nothing is sent and there is no status line
  or `w` key, so a rehearsal build cannot touch a live room.
- A publishing deck POSTs the bare word with `Authorization: Bearer <token>` (async, 3 s
  timeout, one retry, never blocks paging) when `next()` arrives at a marked slide later
  than the last word sent, and on load at screen 1 with no `#` in the address (`start`).
  Never on prev, a hash change, a quick-select jump or return, or a `next()` pressed while
  a jump is out. It works from `file://` and localhost.
- The presenter window shows `Waypoint: expanding ✓ 7:04pm` or `✗ not sent, w to retry`.
  `w` (deck or presenter window) re-sends the latest word at or before the current slide,
  which is also how to correct a mistake: go back, press `w`.
- `cues.json` and `nav.json` gain a `waypoint` field on marked screens; nothing else in a
  deck changes. Check 49 (fatal): a bad word, a duplicate, a waypoint inside a section's shot, one
  on a shot that opens no screen, the old standalone `<!-- waypoint: ... -->` line, or waypoints without a valid `waypoints.url`.
- Properties: `tests/properties/waypoint_props.py`; the browser test is
  `tests/browser_waypoint.py`.
