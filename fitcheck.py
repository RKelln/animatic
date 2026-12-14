#!/usr/bin/env python3
"""Fit check: load a built deck's present view in headless Chromium and report every
slide whose text does not fit.

  - data-fit="floor": the pager shrank the text to its floor and it still overflows
    (the slide is clipped), or
  - a line of screen text, or a list's bullet, outside the slide's safe area (1.5% in
    from each edge): text the fitter did not see, run into the frame.

One page load per window size: the pager fits every slide at load, hidden ones
included, so one probe reads them all. The page is served over a local HTTP server,
so a snap Chromium (which cannot read /tmp) works on any --out.

Used by `build.py` after every build (projector sizes; `--no-fit-check` skips it) and
by `tests/browser_specimens.py` (all sizes, all specimen decks).

    python3 fitcheck.py OUT_DIR [WxH ...]     # check an existing build
"""
from __future__ import annotations

import functools
import html
import http.server
import json
import re
import shutil
import subprocess
import sys
import threading
from pathlib import Path

SAFE = 0.015
# what build checks: a 1080p projector and a 720p one
PROJECTOR_SIZES = ((1920, 1080), (1280, 720))
# what the specimen test checks: those, a 16:10 laptop and a 4:3 projector
ALL_SIZES = ((1920, 1080), (1280, 720), (1280, 800), (1024, 768))
PROBE_NAME = "_fitcheck.html"

PROBE = r"""
<script>
setTimeout(function () {
  var out = [];
  var slides = document.querySelectorAll("section.animatic-slide");
  for (var i = 0; i < slides.length; i++) {
    var sl = slides[i], body = sl.querySelector(".screen-body");
    var r = sl.getBoundingClientRect();
    var mx = r.width * SAFE_, my = r.height * SAFE_;
    var L = r.left + mx, R = r.right - mx, T = r.top + my, B = r.bottom - my;
    var bad = [];
    if (sl.getAttribute("data-fit") === "floor") bad.push("clipped at the fit floor");
    if (body) {
      var w = document.createTreeWalker(body, NodeFilter.SHOW_TEXT, null), n, range = document.createRange();
      while ((n = w.nextNode()) && bad.length < 4) {
        if (!/\S/.test(n.nodeValue)) continue;
        var el = n.parentElement;
        // text the slide hides on purpose (a reveal step not shown yet) still
        // takes its space, so it is checked like any other
        if (!el || getComputedStyle(el).display === "none") continue;
        range.selectNodeContents(n);
        var rs = range.getClientRects();
        for (var k = 0; k < rs.length; k++) {
          var q = rs[k];
          if (q.width < 1) continue;
          if (q.left < L - 0.5 || q.right > R + 0.5 || q.top < T - 0.5 || q.bottom > B + 0.5) {
            bad.push("text outside the safe area: \"" + n.nodeValue.trim().slice(0, 40) + "\"");
            break;
          }
        }
      }
      // a bullet sits in its list's indent, outside every text box: an item
      // whose marker would start left of the safe area
      var lis = body.querySelectorAll("li");
      for (var j = 0; j < lis.length && bad.length < 4; j++) {
        var li = lis[j], lr = li.getBoundingClientRect();
        if (getComputedStyle(li.parentElement).listStyleType === "none") continue;
        if (li.closest("[data-cols]")) continue;   // cols checks its own cells
        var fs = parseFloat(getComputedStyle(li).fontSize) || 16;
        if (lr.width && lr.left - fs * 0.8 < L - 0.5) { bad.push("bullet outside the safe area"); break; }
      }
    }
    out.push({id: sl.id, n: i + 1, fit: sl.getAttribute("data-fit"), bad: bad});
  }
  var pre = document.createElement("pre");
  pre.id = "clip-probe";
  pre.textContent = JSON.stringify(out);
  document.body.appendChild(pre);
}, 2500);
</script>
""".replace("SAFE_", str(SAFE))


def chromium_path() -> str | None:
    return shutil.which("chromium") or shutil.which("chromium-browser") or shutil.which("google-chrome")


# A build given the waypoint token carries a script that publishes to the room's
# server (docs/waypoints.md). The probe copy drops it: a fit check must never post.
_WAYPOINT_SCRIPT = re.compile(r"<script>(?:(?!</script>).)*?Waypoints \(docs/waypoints\.md\).*?</script>", re.S)


def _without_waypoints(page_html: str) -> str:
    return _WAYPOINT_SCRIPT.sub("", page_html)


# Video and audio are not needed to measure text, and streaming them is most of a
# probe's time (W02: 21 s a size with them): the probe server answers them with nothing.
_SKIP = re.compile(r"\.(mp4|webm|mov|m4v|mkv|mp3|wav|m4a|ogg|oga|opus|flac)(\?|$)", re.I)


class _Quiet(http.server.SimpleHTTPRequestHandler):
    def log_message(self, *a):
        pass

    def do_GET(self):
        if _SKIP.search(self.path):
            self.send_response(404)
            self.send_header("Content-Length", "0")
            self.end_headers()
            return
        try:
            super().do_GET()
        except (BrokenPipeError, ConnectionResetError):
            pass   # the browser gave up on a file: nothing to report


class _Server(http.server.ThreadingHTTPServer):
    daemon_threads = True

    def handle_error(self, request, client_address):
        pass   # a dropped connection mid-probe is not a fit problem


def _probe_url(chromium: str, url: str, w: int, h: int) -> list[dict] | None:
    try:
        proc = subprocess.run(
            [chromium, "--headless=new", "--no-sandbox", "--disable-gpu", "--mute-audio",
             f"--window-size={w},{h}", "--virtual-time-budget=5000", "--dump-dom", url],
            capture_output=True, text=True, timeout=180)
    except subprocess.TimeoutExpired:
        return None
    m = re.search(r'<pre id="clip-probe">(.*?)</pre>', proc.stdout, re.DOTALL)
    return json.loads(html.unescape(m.group(1))) if m else None


def check(out: Path, sizes=PROJECTOR_SIZES, chromium: str | None = None) -> dict | None:
    """Probe OUT/present at each size. Returns {(w, h): rows or None}, where a row is
    {id, n, fit, bad: [...]}; None when no Chromium is installed. The built page is
    not changed: the probe runs on a copy beside it, removed afterwards."""
    chromium = chromium or chromium_path()
    if not chromium:
        return None
    out = Path(out).resolve()
    page = out / "present" / "index.html"
    probe_page = page.with_name(PROBE_NAME)
    probe_page.write_text(_without_waypoints(page.read_text()).replace("</body>", PROBE + "</body>"))
    handler = functools.partial(_Quiet, directory=str(out))
    srv = _Server(("127.0.0.1", 0), handler)
    threading.Thread(target=srv.serve_forever, daemon=True).start()
    try:
        url = f"http://127.0.0.1:{srv.server_address[1]}/present/{PROBE_NAME}"
        from concurrent.futures import ThreadPoolExecutor
        with ThreadPoolExecutor(max_workers=len(sizes) or 1) as pool:
            futs = {(w, h): pool.submit(_probe_url, chromium, url, w, h) for w, h in sizes}
        return {k: f.result() for k, f in futs.items()}
    finally:
        srv.shutdown()
        srv.server_close()
        probe_page.unlink(missing_ok=True)


def problems(results: dict, cues: dict | None = None) -> list[str]:
    """One line per clipped slide per size, plus one per size the probe never answered."""
    lines = []
    for (w, h), rows in results.items():
        if rows is None:
            lines.append(f"{w}x{h}: the fit probe never reported")
            continue
        for r in rows:
            if r["bad"]:
                title = ((cues or {}).get(r["id"], {}).get("title") or "").strip() or r["id"]
                lines.append(f"{w}x{h} slide {r['n']} ({title}): " + "; ".join(r["bad"]))
    return lines


def load_cues(out: Path) -> dict:
    try:
        return {c["id"]: c for c in json.loads((Path(out) / "cues.json").read_text())["cues"]}
    except (OSError, ValueError, KeyError):
        return {}


def main(argv: list[str]) -> int:
    if not argv:
        print(__doc__)
        return 2
    out = Path(argv[0])
    sizes = [tuple(int(x) for x in s.split("x")) for s in argv[1:]] or PROJECTOR_SIZES
    results = check(out, sizes)
    if results is None:
        print("skip: chromium not found")
        return 77
    bad = problems(results, load_cues(out))
    for line in bad:
        print(f"FAIL  {line}")
    print(f"{'FAIL' if bad else 'PASS'}: {len(bad)} problem(s)")
    return 1 if bad else 0


if __name__ == "__main__":
    sys.exit(main(sys.argv[1:]))
