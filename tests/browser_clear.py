#!/usr/bin/env python3
"""Browser test for `clear=N`: the slide's text and its `dim` fade out together
after the wait, stay gone while the slide is held under the next one, and are
back when the slide is shown again.

    python3 tests/browser_clear.py            # exit 0 pass, 1 fail, 77 no chromium

It runs in real time (about 10 s): under `--virtual-time-budget`, which the other
browser tests use, Chromium never advances a CSS animation. So the page is served
on localhost and its driver posts the log back when it is done.
"""

from __future__ import annotations

import json
import shutil
import subprocess
import sys
import tempfile
import threading
from functools import partial
from http.server import SimpleHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path

REPO = Path(__file__).resolve().parent.parent
FIXTURE = REPO / "tests" / "fixtures" / "constructs" / "clear-text.talk.md"

DRIVER = r"""
<script>
(function () {
  var A = window.animatic, log = [];
  function snap(label, i) {
    var s = document.querySelectorAll(".animatic-slide")[i], d = s.querySelector(".dim");
    log.push({label: label, text: parseFloat(getComputedStyle(s.querySelector(".screen-body")).opacity),
              dim: d ? parseFloat(getComputedStyle(d).opacity) : null});
  }
  function wait(ms) { return new Promise(function (r) { setTimeout(r, ms); }); }
  (async function () {
    try {
      A.go(1); await wait(900); A.go(0);
      await wait(300); snap("arrive", 0);
      await wait(2000); snap("mid", 0);
      await wait(2000); snap("gone", 0);
      A.go(1); await wait(200); snap("held", 0); snap("next", 1);
      A.go(0); await wait(50); snap("back", 0);
      A.go(1); await wait(4500); snap("next-later", 1);
    } catch (e) { log.push({label: "error", error: String(e)}); }
    fetch("/log", {method: "POST", body: JSON.stringify(log)});
  })();
})();
</script>
"""


def drive(fixture: Path, driver: str):
    """Build `fixture`, play it with `driver` in real time, return the posted log."""
    chromium = shutil.which("chromium-browser") or shutil.which("chromium") or shutil.which("google-chrome")
    if not chromium:
        print("skip: no chromium")
        return None
    got, done = [], threading.Event()

    class Handler(SimpleHTTPRequestHandler):
        def do_POST(self):
            got.append(json.loads(self.rfile.read(int(self.headers["Content-Length"]))))
            self.send_response(204)
            self.end_headers()
            done.set()

        def log_message(self, *args):
            pass

    # in the repo, not /tmp: a snap-packaged chromium cannot use /tmp
    tmp = Path(tempfile.mkdtemp(prefix="clear-scratch-", dir=REPO))
    server = proc = None
    try:
        out = tmp / "out"
        subprocess.run([sys.executable, str(REPO / "build.py"), str(fixture), "--out", str(out),
                        "--no-fit-check"], check=True, capture_output=True, text=True)
        page = (out / "present" / "index.html").read_text()
        (out / "present" / "driven.html").write_text(page.replace("</body>", driver + "</body>"))
        server = ThreadingHTTPServer(("127.0.0.1", 0), partial(Handler, directory=str(out)))
        threading.Thread(target=server.serve_forever, daemon=True).start()
        proc = subprocess.Popen(
            [chromium, "--headless", "--disable-gpu", "--no-sandbox", "--remote-debugging-port=0",
             f"--user-data-dir={tmp / 'profile'}",
             f"http://127.0.0.1:{server.server_port}/present/driven.html"],
            stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
        done.wait(60)
        return got[0] if got else [{"label": "error", "error": "no log within 60 s"}]
    finally:
        if proc:
            proc.terminate()
            proc.wait(10)
        if server:
            server.shutdown()
        shutil.rmtree(tmp, ignore_errors=True)


def main() -> int:
    log = drive(FIXTURE, DRIVER)
    if log is None:
        return 77
    for e in log:
        print(e)
    at = {e["label"]: e for e in log}
    full = lambda e: e["text"] == 1 and e["dim"] == 0.5
    ok = ("error" not in at
          and full(at["arrive"]) and full(at["back"])
          and 0 < at["mid"]["text"] < 1 and 0 < at["mid"]["dim"] < 0.5
          and at["gone"]["text"] == 0 and at["gone"]["dim"] == 0
          and at["held"]["text"] == 0 and at["held"]["dim"] == 0
          and full(at["next"]) and full(at["next-later"]))
    print("PASS" if ok else "FAIL")
    return 0 if ok else 1


if __name__ == "__main__":
    raise SystemExit(main())
