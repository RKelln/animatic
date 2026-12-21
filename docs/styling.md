# Styling: design tokens and themes

This file is the human reference for how animatic looks; the CSS in `themes/`
is the machine source. Two themes ship: `lecture` (default) and `workshop`.

## The layer contract

Every view inlines the same five stylesheet layers, in order:

| Layer | File | Job |
|---|---|---|
| reset | themes/reset.css | Box model, UA margins, media defaults. No look. |
| base | themes/base.css | Element defaults, font stacks, view scopes (`body.view-present` / `body.view-document`). Everything reads tokens. |
| components | themes/components.css | The animatic kit: role styles and both view surfaces. Also token-only, theme-agnostic. |
| theme | themes/theme-<slug>.css | Tokens + character: restyles any component with plain rules, no specificity war, no `!important`. |
| talk | the talk's `style:` files | One talk's own look, last: restyles anything above with plain rules. Empty unless the frontmatter names a file. |

Why layers: order-of-source no longer beats intent, and a theme is a
swap, not a patch. Switch the theme file and the whole deck re-skins.

The builder selects the theme from frontmatter (`theme: lecture`). Unknown
or `TBD` themes fall back to `lecture` with one build warning. See
render.py `resolve_theme()`.

## A talk's own stylesheet

For the screens that need special care. The frontmatter names it
(`style: style/talk.css`, relative to talk.md; a list for several); the builder
wraps it in `@layer talk`, so write plain CSS. It reaches every view, so scope
reading-copy rules with `body.view-document` and print rules with `@media print`.
A relative `url(...)` (a font, a texture) is published under `_media/style/talk/`
and goes with the web export. Comments are stripped: write notes there freely.

Hooks to target, all made by the builder, none written in the talk:

| Hook | Where |
|---|---|
| `class:` on a card | added to the slide (`section.animatic-slide`) and the reading-copy figure |
| `data-shot="<slug>"` | the slide |
| `figure.shot[data-slug="<slug>"][data-type="image|video|..."]` | the reading-copy figure |
| `figure.shot-quote`, `blockquote.reading-quote`, `.line`, `cite.reading-cite`, `audio.reading-audio` | a card printed as its words (`reading-copy: {quote: ...}`) |
| `figure.shot.beside` | print: a picture set beside a screen's words |
| `figure.shot.hero` | print: a picture the card wants big (`reading-copy: {hero: true}`) |
| `figure.animated`, `video.reading-animate` | a video that loops on the page (`reading-copy: {animate: true}`) |
| `figure.frames`, `.reading-frames`, `img.reading-frame` | a video printed as a row of frames (`reading-copy: {frames: [...]}`) |
| `header.doc-head`, `figure.doc-cover`, `.logline`, `.meta` | the title block |
| `h2.movement`, `section.movement[data-movement="N"]` | a part |

Example: L02 (`decks/L02-closing-talk/style/covenant.css` in the residency repo)
prints its song cards in Covenant's type, with its own font files beside the
stylesheet.

## Reading-copy type

The document view (web page and handout) reads in Source Serif 4 and labels in
Source Sans 3, bundled in `themes/fonts/` (OFL) and published with each build;
slides keep the theme's fonts. `base.css` sets `--font-display`, `--font-body`
and `--font-ui` on `body.view-document`; a theme or a talk can set them there
again. Fixed weights only (400, 600, italic 400): Chromium prints a variable font
as Type 3, which some PDF viewers draw soft.

## Required tokens

Themes must define every token in base.css `:root` (the fallback block is a
reminder, not a theme). Two token groups, one per surface:

- stage (present view, 1920x1080 projection canvas): `--stage-bg`,
  `--stage-ink`, `--stage-muted`, `--stage-accent`,
  `--stage-accent-contrast`, `--stage-overlay-bg` (chip/lower backing),
  `--quote-panel-bg`, `--quote-panel-shadow` (frosted plate behind quotes
  over media), `--stage-text-glow`, `--stage-dim` (solid scrim tint; the
  dim=N flag supplies opacity), `--stage-alert` (a countdown at zero and in
  overtime: lecture ember `#f0884a`, workshop deep ember `#b23c14`)
- document (paper): `--doc-bg`, `--doc-ink`, `--doc-muted`, `--doc-accent`,
  `--doc-line`, `--doc-callout-bg`
- shared type: `--font-display` (headings, stat), `--font-body` (reading),
  `--font-ui` (lower thirds, credits, placeholders), `--font-mono` (fenced
  code, diagnostics)

No look value lives outside a token or a theme layer.

## Role vocabulary to styles

| Role / block | Present view | Document view |
|---|---|---|
| media shot (full bleed) | `.media-zone` + `.slide-media`, object-fit cover; `fit` = contain on a media-only slide, HERO text (max-size) when the slide carries text; `piece` = the media floats as a framed object (natural size, border + shadow on the image itself, never a container box) | `figure.shot` |
| `kb=in/out` | slow single drift (22 s), reduced-motion off | static |
| `dim=N` | solid `--stage-dim` at opacity N | none |
| `place=top/bottom` | `.place-top` / `.place-bottom` on the slide: `.screen-body` packs to that end, inside its usual padding | none |
| `clear=N` | `.clears` on the slide: `.screen-body` and `.dim` fade to nothing after `--clear-after`, over `--clear-fade` (2.5 s) | none |
| fenced code | `.code-block` `<pre>`: `--font-mono`, left-aligned, a plate from `--quote-panel-bg` + `--quote-panel-shadow` with a hairline edge and an accent rule; shrinks to 75%, `fit=hero` grows it | `pre.code-block`: tinted `--doc-callout-bg` panel, accent rule, wraps |
| timer token (`[Timer: 8:00]`) | `.timer-plate`: `--font-display` digits in fixed cells (block: large in the flow; inline: at its text's size; `corner`: a plate from `--stage-bg` at 90%, hairline edge, `--quote-panel-shadow`, lower right); `--stage-alert` at zero and overtime | one quiet line, `8 minute timer` (`.timer-note`, `--doc-muted`) |
| heading card | `.slide-title`, display serif | `.screen-heading` |
| quote card | centered pull quote with accent rule | bordered blockquote |
| `stat` | one huge line, accent rule under; overlay-merges onto an unvoiced media shot like lower/credits | `.stat-callout` box |
| `lower` | chip, bottom of frame, transient | figcaption |
| `credits` overlay (media screen) | `.credits-line`, corner, persistent | figcaption |
| credits screen (own screen) | `.credits-screen`: title + entries; 3 balanced columns when many (>= 3), centered when few | `.doc-credits` block |
| `black` beat | full-stage black, deliberate | nothing (no prose) |
| placeholders | slug + status + reason (builder transparency) | same, subdued |

## Themes

### lecture — the reference room (default)

Lamp light in the dark. Warm near-black stage, warm ink, brass accent, serif
display. The dark ink-in-water studies and deep aerial shots live here.

- stage: `#12100c` / ink `#f2ecdf` / muted `#a79e8e` / accent `#d8a95c`
- paper (doc): `#f7f2e8` / ink `#26211a` / accent `#8a6a2f`
- character: text glows over media, stat carries a brass rule, lower thirds
  get an accent edge

### workshop — daylight room

The lights are on and the words matter. Warm paper stage, ink text,
olive-clay accent, sans-leaning UI for text-forward cards. Media defaults
to full-bleed atmosphere here too (atmosphere is the default in every theme); the framed "piece" look is opt-in per shot.

- stage: `#f2ecdf` / ink `#262019` / accent `#7d5f2e`; dim tint warm dark
  `#241f18`
- character: centered text (the room's difference is the daylight palette
  and sans-leaning UI, not pinned type), no glow on paper,
  full-bleed atmosphere default, lower thirds as paper chips, quotes over
  media sit on a warm paper plate (`--quote-panel-bg` 0.55 alpha; the blur
  carries the legibility)

## Checking a change: specimens and sheets

`examples/specimens/` holds decks that are not talks: one screen per combination of
on-screen features, each headed with what it shows. `hero/` is every screen as
`fit=hero`; `plain/` is the same screens without it, plus the features that only exist
off hero (lower thirds, credits, black beats, drift, dim, text and ground colour,
`under`, heading levels, a list that has to shrink).

    python3 tools/contact-sheet.py examples/specimens/hero/talk.md hero.png
    python3 tools/contact-sheet.py examples/specimens/plain/talk.md plain.png --theme workshop
    python3 tests/browser_specimens.py

The sheet is every slide as a thumbnail, labelled with its number, heading, flags and
the pager's fit scale, with a red frame on a slide clipped at the fit floor. Videos show
their handout still (still mode, `docs/reference.md`, "Contact sheet"). The test is
the automated half: each specimen deck in both themes at 1920x1080, 1280x720, 1280x800
and 1024x768 fails on a slide at the fit floor, a line of text within 1.5% of the
frame, or a bullet hanging out of the safe area. Given deck paths it checks those
decks instead, in their own theme.

**A new slide feature gets its screens here first**, in every specimen deck where it
can appear, so the next styling change is checked against it too.

## Add a theme

1. Copy `themes/theme-lecture.css` to `themes/theme-<slug>.css`; retitle.
2. Define all required tokens (both surfaces).
3. Add `<slug>` to `KNOWN_THEMES` in render.py.
4. Add the theme's character rules in the same file (layer theme, so they
   may restyle any component with plain selectors).
5. Try it on `examples/roles-demo`, which exercises every role.
