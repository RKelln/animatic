#!/usr/bin/env python3
"""Export a talkfile as one plain-text markdown file a person's own coding agent
can follow to run the hands-on parts of a workshop at home, beside the home page
(`tools/web-export.py --home`), which carries the content.

    python3 tools/agent-export.py <talk.md> <out.md> --core <core.md> \\
        --page-url <url> [--home-url <url>] [--reading-url <url>]
    python3 tools/agent-export.py <talk.md> <out.md> --parts-only [--include-room]

`--parts-only` writes only "The hands-on parts", under a title line, for an agent
that already has its own brief (an agent beside the presented talk);
`--include-room` adds the `{...}` instructions on room (`live`) screens.

The file is: a header, the shared core (verbatim, minus its leading HTML
comment), `## This workshop` (goal, practice person, their own, skills to keep, keep using it), `## Get the
files` (from the talk's frontmatter `agent:` block), `## How this runs` (with
`--home-url`) and `## The hands-on parts`.  There is one `### <N>. <heading>`
section per `do` screen or `{...}` note, in page order, giving the
instruction text (instruction, screen text, spoken text) so the agent knows what each
prompt the person pastes from the page is for.  Room screens (`live`)
and sections whose frontmatter says `agent-export: skip` make none.  The content
is not repeated: the page carries it.

Refuses, like web-export, to write a file that names a local filesystem path
(frontmatter `web-allow:` clears a string).  A missing `agent:` block is a
warning, not a failure.  Spec: docs/format-spec-v1.md, "Agent export".
"""
import argparse
import re
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))
import exercises  # noqa: E402
import talkparse  # noqa: E402

LOCAL_PATH_RE = re.compile(r"/home/\w+[^\"<\s]*|~/(?:Documents|\.)[^\"<\s]*")
GOAL_FIELDS = ("logline", "summary", "description")


def _strip_leading_comment(text: str) -> str:
    return re.sub(r"\A\s*<!--.*?-->\s*", "", text, count=1, flags=re.S).strip()


def export(talk_path: Path, core_path: Path, page_url: str, reading_url: str = "",
           home_url: str = ""):
    """Return (text, warnings, allowed)."""
    talk = talkparse.build_talk(talk_path)
    meta = talk.meta
    warnings = []
    title = str(meta.get("title") or talk_path.parent.name)
    agent = meta.get("agent") if isinstance(meta.get("agent"), dict) else {}
    if not agent:
        warnings.append("frontmatter has no `agent:` block (start, continue, guide); "
                        "'Get the files' will be empty")
    author = str(agent.get("author") or meta.get("author") or "").strip()
    if not author:
        warnings.append("no `agent.author`: the export cannot say whose voice the spoken text is in")
    goal = str(agent.get("goal") or "").strip()
    if not goal:
        for f in GOAL_FIELDS:
            if str(meta.get(f) or "").strip():
                goal = str(meta[f]).strip()
                break
    if not goal:
        warnings.append("no `agent.goal` and no `logline` / `summary` / `description`")

    out = [f"# {title}: run this workshop with your agent", "",
           f"*A guide for a coding agent. A person pasted a message or a link that sent you here. "
           f"Read this whole file, then do what they asked, as 'What they asked for' says. The workshop page is {page_url}."
           + (f" The full reading copy is {reading_url}." if reading_url else "")
           + (f" The workshop was made and led by {author}; the spoken text is in their voice.*" if author else "*"), "",
           _strip_leading_comment(core_path.read_text(encoding="utf-8")), "",
           "## This workshop", "", f"**{title}**", ""]
    if goal:
        out += [re.sub(r"\s+", " ", goal), ""]
    keys = (("practice", "Practice person"), ("own", "Their own"),
            ("skills", "Skills to keep"), ("keep", "Keep using it"))
    for key, label in keys:
        if str(agent.get(key) or "").strip():
            out.append(f"- **{label}:** " + re.sub(r"\s+", " ", str(agent[key]).strip()))
    if any(agent.get(k) for k, _ in keys):
        out.append("")
    out += ["## Get the files", ""]
    for key, label in (("start", "Fresh start"), ("continue", "Continuing from the room"),
                       ("guide", "Guide for the build part")):
        if str(agent.get(key) or "").strip():
            out.append(f"- **{label}:** " + re.sub(r"\s+", " ", str(agent[key]).strip()))
    if not agent:
        out.append("(this workshop has no file instructions)")
    out.append("")
    if home_url:
        out += ["## How this runs", "",
                f"The person reads the workshop page at {home_url} and pastes the grey boxes into this chat "
                "as they reach them. Use 'The hands-on parts' below to know what each one is for. "
                "Answer questions about anything on that page; fetch it if you need to.", ""]
    out += ["## The hands-on parts", ""]
    for card in exercises.collect(talk):
        out += [f"### {card.title}", ""]
        for para in card.instructions():
            out += [para, ""]
    text = "\n".join(out).rstrip() + "\n"
    allowed = [str(x) for x in (meta.get("web-allow") or [])]
    return text, warnings, allowed


def export_parts(talk_path: Path, include_room: bool = False):
    """Only the hands-on parts, for an agent that already has its own brief: a
    title line, one line saying what the file is, then `### N. <heading>` parts.
    Return (text, warnings, allowed)."""
    talk = talkparse.build_talk(talk_path)
    meta = talk.meta
    title = str(meta.get("title") or talk_path.parent.name)
    out = [f"# {title}: the hands-on parts", "",
           "*What each hands-on step of the talk is for, in the order it is presented: the "
           "instruction for the agent and the lines the person is asked to type. "
           "Where your own instructions say otherwise, they win.*", ""]
    for card in exercises.collect(talk, include_room=include_room):
        out += [f"### {card.title}", ""]
        for para in card.brief():
            out += [para, ""]
    text = "\n".join(out).rstrip() + "\n"
    allowed = [str(x) for x in (meta.get("web-allow") or [])]
    return text, [], allowed


def main() -> int:
    ap = argparse.ArgumentParser()
    ap.add_argument("talkfile")
    ap.add_argument("out")
    ap.add_argument("--core", help="the shared core file (required unless --parts-only)")
    ap.add_argument("--page-url", help="the workshop page (required unless --parts-only)")
    ap.add_argument("--parts-only", action="store_true",
                    help="write only the hands-on parts, for an agent that has its own brief")
    ap.add_argument("--include-room", action="store_true",
                    help="also make parts of the `{...}` instructions on room (`live`) screens")
    ap.add_argument("--reading-url", default="", help="optional: the full reading copy")
    ap.add_argument("--home-url", default="", help="where the home page is published")
    ap.add_argument("--allow", action="append", default=[], metavar="TEXT",
                    help="a local-path string cleared to appear (also frontmatter `web-allow:`)")
    a = ap.parse_args()
    if a.parts_only:
        text, warnings, allowed = export_parts(Path(a.talkfile).resolve(), a.include_room)
    else:
        if not (a.core and a.page_url):
            ap.error("--core and --page-url are required unless --parts-only")
        if a.include_room:
            ap.error("--include-room goes with --parts-only: the home export has no room")
        text, warnings, allowed = export(Path(a.talkfile).resolve(), Path(a.core),
                                         a.page_url, a.reading_url, a.home_url)
    for w in warnings:
        print(f"warn      : {w}", file=sys.stderr)
    bad = [m for m in LOCAL_PATH_RE.findall(text)
           if not any(x in m for x in a.allow + allowed)]
    if bad:
        print("refusing to export:\n  " + "\n  ".join(
            f"local path in file: {m}  (author-cleared? add `web-allow:` to the frontmatter)"
            for m in bad[:10]), file=sys.stderr)
        return 1
    out = Path(a.out)
    out.parent.mkdir(parents=True, exist_ok=True)
    out.write_text(text, encoding="utf-8")
    n = len(re.findall(r"^### \d+\. ", text, flags=re.M))
    print(f"agent     : {out} ({n} hands-on parts)")
    return 0


if __name__ == "__main__":
    sys.exit(main())
