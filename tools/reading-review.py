#!/usr/bin/env python3
"""Look at a talk's reading copy the way a reader will: build the handout PDF and
the web page, then write pictures of both and a short report.

    python3 tools/reading-review.py <talkfile> <out-dir> [--pages 3,9,20] [--per-sheet 12] [--skip-web]

<out-dir> (under $HOME, not hidden: snap Chromium cannot read /tmp) gets:

    handout.pdf            the handout (tools/handout-pdf.py)
    web/                   the web page (tools/web-export.py)
    sheet-01.png ...       every PDF page as a numbered thumbnail, --per-sheet to a sheet
    page-NN.png            the --pages, large enough to read
    web-desktop.png        the page's first 2400 px at 1440 wide
    web-phone.png          the page's first 3200 px at 390 wide
    report.txt             what the summary below prints

The report names: pages, size, fonts not embedded or embedded as Type 3 (some
viewers draw those soft), and pages that are mostly empty (under 30% of the
page's height carries ink: often a chain of keep-together rules pushing a block
over).  Needs chromium, pdftoppm, pdffonts (poppler) and Pillow.
"""
import argparse
import re
import shutil
import subprocess
import sys
from pathlib import Path

from PIL import Image, ImageDraw

ROOT = Path(__file__).resolve().parent.parent
EMPTY_SHARE = 0.30


def run(cmd: list, **kw) -> subprocess.CompletedProcess:
    return subprocess.run([str(c) for c in cmd], **kw)


def chrome() -> str:
    c = shutil.which("chromium") or shutil.which("chromium-browser") or shutil.which("google-chrome")
    if not c:
        sys.exit("error: no chromium / google-chrome on PATH")
    return c


def ink_share(img: Image.Image) -> float:
    """Share of the page's rows (inside the margins, footer excluded) that carry ink."""
    g = img.convert("L")
    w, h = g.size
    box = g.crop((int(w * 0.05), int(h * 0.04), int(w * 0.95), int(h * 0.92)))
    px = box.load()
    bw, bh = box.size
    inked = sum(1 for y in range(bh) if any(px[x, y] < 200 for x in range(0, bw, 3)))
    return inked / bh if bh else 0.0


def sheets(pngs: list, out: Path, per_sheet: int) -> list:
    """Thumbnails, `per_sheet` to a PNG, each labelled with its page number."""
    made = []
    cols = min(per_sheet, 6)
    for start in range(0, len(pngs), per_sheet):
        chunk = pngs[start:start + per_sheet]
        thumbs = [Image.open(p).convert("RGB") for p in chunk]
        tw, th = thumbs[0].size
        rows = -(-len(thumbs) // cols)
        sheet = Image.new("RGB", (cols * (tw + 12) + 12, rows * (th + 34) + 12), "#666")
        d = ImageDraw.Draw(sheet)
        for i, t in enumerate(thumbs):
            x, y = 12 + (i % cols) * (tw + 12), 12 + (i // cols) * (th + 34)
            sheet.paste(t, (x, y + 22))
            d.text((x, y + 4), f"p{start + i + 1}", fill="white")
        path = out / f"sheet-{start // per_sheet + 1:02d}.png"
        sheet.save(path)
        made.append(path)
    return made


def main() -> int:
    ap = argparse.ArgumentParser(description=__doc__.split("\n\n")[0])
    ap.add_argument("talkfile")
    ap.add_argument("out")
    ap.add_argument("--pages", default="", help="pages to render large, e.g. 3,9,20")
    ap.add_argument("--per-sheet", type=int, default=12)
    ap.add_argument("--skip-web", action="store_true", help="the PDF only")
    a = ap.parse_args()
    talk = Path(a.talkfile).resolve()
    out = Path(a.out).resolve()
    out.mkdir(parents=True, exist_ok=True)
    for old in out.glob("*.png"):
        old.unlink()
    pdf = out / "handout.pdf"
    report = []

    if run([sys.executable, ROOT / "tools/handout-pdf.py", talk, pdf, "--work", out / "build"]).returncode:
        return 1
    info = run(["pdfinfo", pdf], capture_output=True, text=True).stdout
    pages = int(re.search(r"Pages:\s+(\d+)", info).group(1))
    report.append(f"pdf       : {pdf} ({pages} pages, {pdf.stat().st_size / 1e6:.1f} MB)")

    fonts = run(["pdffonts", pdf], capture_output=True, text=True).stdout.splitlines()[2:]
    t3 = sorted({ln.split()[0].split("+")[-1] for ln in fonts if " Type 3 " in ln})
    unemb = sorted({ln.split()[0] for ln in fonts if len(ln.split()) > 4 and ln.split()[-5] == "no"})
    report.append("fonts     : " + ", ".join(sorted({ln.split()[0].split("+")[-1] for ln in fonts})))
    if t3:
        report.append(f"type 3    : {', '.join(t3)} (some viewers draw these soft; use fixed-weight files)")
    if unemb:
        report.append(f"not embedded: {', '.join(unemb)}")

    thumbs_dir = out / "build" / "_review"
    shutil.rmtree(thumbs_dir, ignore_errors=True)
    thumbs_dir.mkdir(parents=True)
    run(["pdftoppm", "-r", "30", "-png", pdf, thumbs_dir / "p"], check=True)
    pngs = sorted(thumbs_dir.glob("p-*.png"))
    empty = [(i, s) for i, p in enumerate(pngs, start=1)
             if (s := ink_share(Image.open(p))) < EMPTY_SHARE and i != len(pngs)]
    if empty:
        report.append("mostly empty: " + ", ".join(f"p{i} ({s:.0%})" for i, s in empty))
    for s in sheets(pngs, out, a.per_sheet):
        report.append(f"sheet     : {s}")

    for n in [int(x) for x in a.pages.split(",") if x.strip()]:
        if 1 <= n <= pages:
            run(["pdftoppm", "-r", "80", "-png", "-singlefile", "-f", n, "-l", n,
                 pdf, out / f"page-{n:02d}"], check=True)
            report.append(f"page      : {out / f'page-{n:02d}.png'}")

    if not a.skip_web:
        web = out / "web"
        if run([sys.executable, ROOT / "tools/web-export.py", talk, web, "--work", out / "build-web"]).returncode:
            report.append("web       : web-export refused or failed (see above)")
        else:
            size = sum(f.stat().st_size for f in web.rglob("*") if f.is_file())
            report.append(f"web       : {web} ({size / 1e6:.1f} MB)")
            # chromium writes screenshots relative to its own idea of home: give it the absolute path
            for name, w, h in (("web-desktop", 1440, 2400), ("web-phone", 390, 3200)):
                shot = out / f"{name}.png"
                run([chrome(), "--headless=new", "--no-sandbox", "--disable-gpu", "--hide-scrollbars",
                     f"--window-size={w},{h}", "--virtual-time-budget=8000",
                     f"--screenshot={shot}", (web / "index.html").as_uri()],
                    stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
                report.append(f"{name:<10}: {shot}")

    text = "\n".join(report)
    (out / "report.txt").write_text(text + "\n", encoding="utf-8")
    print(text)
    return 0


if __name__ == "__main__":
    sys.exit(main())
