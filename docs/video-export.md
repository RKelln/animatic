# Video export

`animatic video` makes one `.mp4` of a talk: the slides, each up for as long as its words
take to say, with a generated voice or your own recordings. An `.srt` of the captions is
written beside it; the same captions (off by default) and a chapter per section are in
the file.

    animatic video talk.md                       # <slug>.mp4 in the current directory
    animatic video talk.md --only 1-8            # a preview of some slides
    animatic video talk.md --voice bm_george --speed 0.9
    animatic video talk.md --public --out ~/Videos/

| Option | Use |
|---|---|
| `--out PATH` | the `.mp4`, or a folder to put it in |
| `--voice NAME` · `--speed N` | over `video.yaml` for this run |
| `--only 5-9,12` | these slides only |
| `--live` | keep `live` screens (breaks, questions, hands up); normally they are left out |
| `--public` | a still in place of every clip whose card says `web-video: false`. It checks nothing else: look at the credits and licences yourself before you publish |
| `--size WxH` | frame size, default 1920x1080 |
| `--jobs N` | browsers at once while the slides are shot, default 4 |

It needs Chromium, ffmpeg and a voice. The quick-select shelf is never included.

## video.yaml

An optional file beside the talkfile, for the choices that belong to the talk. An unknown
key is an error. Start from `templates/video.yaml`.

```yaml
schema: animatic.video.v1
voice: af_heart
speed: 0.85
hold: 6                     # seconds for a slide with no words and no clip that ends
fps: 24                     # 24, 25, 30 or 60; default: the rate most of the talk's clips have
read:                       # quotes to read aloud, each named by some of its words
  - We do not want a slave
say:                        # respellings for the voice; captions keep the original
  NYCL: N Y C L
recordings: media/voice     # your own takes: <cue id>.wav (or flac, mp3, m4a, ogg, opus)
tts: "my-tts {input} {output} --voice {voice} --speed {speed}"
```

- **The voice** is any command that reads a text file, `{input}`, and writes a sound file,
  `{output}`. The default is `kokoro-say`, a local wrapper around Kokoro-82M that is not
  part of this repo.
- **Recordings** replace the voice one screen at a time, so you can mix them. A file is
  named after the screen's cue id (`cues.json`). Cue ids are numbered, so adding or
  removing a screen renames the ones after it. Captions inside a recorded screen are
  timed by length, not by listening.

## What is said, and when

- The voice says what the speaker notes have you say: spoken paragraphs, spoken lists, stats.
  A quote is screen text, so it is silent unless `read:` names it.
- A stage note that starts with "Beat", "Silence" or "Pause" is 1.6 seconds of quiet after
  the words before it. Other stage notes do nothing: a line that depends on one ("hands up
  if you're worried") may need its own words.
- A slide with no words stays up for its clip if that has sound or plays once, else `hold`.
- A play-once clip is never cut short by the words, unless its card says `cut: voice`: then a
  silent clip ends with the words on its screen (a long montage under one paragraph). If it
  has sound, the voice waits for it to end; looping sound plays quietly under the voice.
- Reveal steps land on the script's `[next]` marks, else on each spoken list item as it is
  read, else evenly through the screen.
- `clear`, `dim`, `kb`, `under=`, `layout=` and `continue` look as they do on the slide.

A countdown does not run: it shows its full time. A `type: live` screen shows its idle card.

## Making one

1. Choose a voice by ear: render one slide in a few (`--only 3 --voice NAME`). Voices run at
   different paces, so compare run times rather than `speed:` numbers.
2. Preview a section (`--only 1-8`) before the whole talk, and watch it.
3. Rework what only works in the room. The video drops `live` screens and stage notes, so a
   line that leans on them ("hands up if…") needs words that work both ways, or belongs in
   a stage note. Name the quotes the speaker reads aloud in `read:`, put `cut: voice` on a
   long silent clip that should end with its words, and respell names in `say:`.
4. Render the whole talk. Only screens that changed are made again.

To find a stretch with no sound in a finished video:

    ffmpeg -i talk.mp4 -af silencedetect=n=-50dB:d=8 -vn -f null - 2>&1 | grep silence_

## How it works, and the cache

Nothing is screen-recorded. Chromium shoots each slide; over a video or a drifting picture
it shoots only the text and the dim, on a transparent ground, and ffmpeg lays that over the
media file. Each screen starts with the last frame of the one before it fading out, the
pager's own 0.7 s fade.

Voice lines and finished screens are kept in `~/.cache/animatic/video/`, keyed on what went
into them, so changing one slide redoes that slide and the start of the next. A whole run
(no `--only`) deletes the deck's screens it did not use. The folder is safe to delete.
The voice is the only part that may differ between two machines.
