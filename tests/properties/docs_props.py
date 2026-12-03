"""The docs and the authoring skill keep up with the code (AGENTS.md: "Docs and the
skill change with the code").

- every shot flag (`talkparse.KNOWN_FLAGS`), layout (`talkparse.LAYOUTS`) and
  role (`roles.yaml`) is named in the format spec and in `skills/animatic/SKILL.md`;
- every `animatic` verb (`cli.VERBS`) is named in AGENTS.md, README.md and
  docs/reference.md;
- AGENTS.md's "the canonical check register (1-N)" names the last check;
- every `--option` of a tool in `tools/` is named in AGENTS.md or `docs/`, and
  every tool is named there at all, except the gaps listed in KNOWN_GAPS (that
  list only shrinks: a gap that is fixed fails here until it is removed);
- the skill's example talkfile passes `check --strict` once its slugs have cards.
"""

from __future__ import annotations

import re
import shutil
import subprocess
import sys
import tempfile
from pathlib import Path

import yaml

import check as check_mod
import cli
import talkparse

ROOT = Path(__file__).resolve().parents[2]
SKILL = ROOT / "skills" / "animatic" / "SKILL.md"

# Undocumented as of 2026-12-03.  Document one and delete its line here.
KNOWN_GAPS = {
    "art-gaps.py", "make-fixture-poster.py",
    "contact-sheet.py --thumb", "contact-sheet.py --frames", "contact-sheet.py --jobs",
    "contact-sheet.py --cols", "find-talkfile.py --outdir", "timing-report.py --top",
    "web-video.py --sound",
}

OPT_RE = re.compile(r'add_argument\(\s*"(--[a-z][a-z0-9-]*)"')


CODE_SPAN_RE = re.compile(r"`([^`\n]+)`")


def _named(word: str, text: str) -> bool:
    """`word` appears as a whole word inside some inline code span."""
    pat = re.compile(rf"(?<![\w-]){re.escape(word)}(?![\w-])")
    return any(pat.search(span) for span in CODE_SPAN_RE.findall(text))


def _example(skill_text: str) -> str:
    m = re.search(r"```markdown\n(.*?)\n```\n", skill_text, re.DOTALL)
    return m.group(1) + "\n" if m else ""


def check(errors: list) -> None:
    spec = (ROOT / "docs" / "format-spec-v1.md").read_text()
    skill = SKILL.read_text() if SKILL.exists() else ""
    if not skill:
        errors.append(f"{SKILL.relative_to(ROOT)} is missing")
        return
    agents = (ROOT / "AGENTS.md").read_text()
    readme = (ROOT / "README.md").read_text()
    reference = (ROOT / "docs" / "reference.md").read_text()
    docs = "".join(p.read_text() for p in sorted((ROOT / "docs").glob("*.md")))

    roles = list((yaml.safe_load((ROOT / "roles.yaml").read_text()) or {}).get("roles", {}))
    for kind, names in (("flag", talkparse.KNOWN_FLAGS), ("layout", talkparse.LAYOUTS),
                        ("role", roles)):
        for name in names:
            for label, text in (("the format spec", spec), ("skills/animatic/SKILL.md", skill)):
                if not _named(name, text):
                    errors.append(f"{kind} `{name}` is not named in {label}")

    for verb in cli.VERBS:
        for label, text in (("AGENTS.md", agents), ("README.md", readme),
                            ("docs/reference.md", reference)):
            if f"animatic {verb}" not in text:
                errors.append(f"`animatic {verb}` is not in {label}")

    last = max(n for n, *_ in check_mod.REGISTER)
    if f"(1-{last})" not in agents:
        errors.append(f"AGENTS.md: the check register runs 1-{last}; say so where it lists "
                      f"`check.py --register`")

    seen_gaps = set()
    known = agents + docs
    for tool in sorted((ROOT / "tools").glob("*.py")):
        name = tool.name
        if name not in known:
            if name in KNOWN_GAPS:
                seen_gaps.add(name)
            else:
                errors.append(f"tools/{name} is named in neither AGENTS.md nor docs/")
            continue
        for opt in sorted(set(OPT_RE.findall(tool.read_text()))):
            gap = f"{name} {opt}"
            if opt in known:
                continue
            if gap in KNOWN_GAPS:
                seen_gaps.add(gap)
            else:
                errors.append(f"tools/{name} {opt} is documented in neither AGENTS.md nor docs/")
    for gap in sorted(KNOWN_GAPS - seen_gaps):
        errors.append(f"KNOWN_GAPS lists {gap!r}, which is documented now: delete the line")

    talk = _example(skill)
    if not talk:
        errors.append("skills/animatic/SKILL.md has no ```markdown example talkfile")
        return
    tmp = Path(tempfile.mkdtemp(prefix="animatic-skill-"))
    try:
        deck = tmp / "deck"
        (deck / "media").mkdir(parents=True)
        (deck / "talk.md").write_text(talk)
        slugs = sorted(set(re.findall(r"<!-- shot: ([a-z0-9][a-z0-9-]+[a-z0-9])\b", talk))
                       - set(talkparse.KNOWN_FLAGS) - set(roles)
                       - {"black", "continue", "cont", "live", "do", "reveal"})
        cards = [{"slug": s, "type": "image", "status": "brief", "brief": s, "credit": "test",
                  "licence": "CC BY", "alt": s} for s in slugs]
        (deck / "media" / "cards.yaml").write_text(yaml.safe_dump(cards))
        r = subprocess.run([sys.executable, str(ROOT / "check.py"), str(deck / "talk.md"),
                            "--strict"], capture_output=True, text=True, cwd=ROOT)
        if r.returncode != 0:
            lines = [ln for ln in r.stdout.splitlines()
                     if ln.startswith(("fatal", "warning", "report"))]
            errors.append("the skill's example talkfile fails `check --strict`: "
                          + "; ".join(lines[:4]))
    finally:
        shutil.rmtree(tmp, ignore_errors=True)
