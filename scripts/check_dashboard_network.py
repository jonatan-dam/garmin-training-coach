"""Build check for the dashboard: does a page try to reach anything outside this PC? (M8, D45)

Renders every page on made-up data in headless Chrome and lists the requests the pages attempt.
Nothing can leave the PC meanwhile: the browser maps every host except localhost to NOTFOUND and
the server has a dead proxy. Requests still show up through the DevTools Protocol, so an attempt
is reported, not hidden. Chrome's own background traffic is not counted, only the page's.

    uv run python scripts/check_dashboard_network.py [--shots FOLDER]

Run it after any Streamlit upgrade. `--shots` saves one screenshot per page. This script only ever
reads the made-up athlete it writes to a temporary folder (D11: screenshots of real data must not
enter a conversation). Exit code 0: no outside requests, every page rendered, no page errors.
"""

from __future__ import annotations

import argparse
import base64
import json
import os
import subprocess
import sys
import tempfile
import time
import urllib.parse
import urllib.request
from pathlib import Path

from websockets.sync.client import connect

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))

import pandas as pd  # noqa: E402

from coach.app.launch import dashboard_command  # noqa: E402
from coach.config import Settings  # noqa: E402
from tests.dashboard_data import write_config, write_processed  # noqa: E402

CHROME = Path(r"C:\Program Files\Google\Chrome\Application\chrome.exe")
PORT = 8597
DEBUG_PORT = 9333
# Page address → how many charts it should render.
PAGES = {
    "": 0,  # Today has no charts
    "referee": 0,  # M9: tables only
    "training": 10,
    "recovery": 5,
    "check_ins": 0,
    "nutrition": 6,  # M10: food and recovery, week by week (one chart of five panels)
    "data": 0,
}
OPENER = urllib.request.build_opener(urllib.request.ProxyHandler({}))
COUNT_CHARTS = "document.querySelectorAll('.vega-embed canvas, .vega-embed svg').length"
COUNT_ERRORS = "document.querySelectorAll('[data-testid=stException]').length"
MAIN_HEIGHT = "document.querySelector('[data-testid=stMain]')?.scrollHeight"
WINDOW_WIDTH, WINDOW_HEIGHT = 1400, 1000


def get_json(url: str):
    with OPENER.open(url, timeout=3) as response:
        return json.load(response)


def wait_for(probe, seconds: float, what: str):
    deadline = time.monotonic() + seconds
    while time.monotonic() < deadline:
        try:
            result = probe()
            if result:
                return result
        except OSError:
            pass
        time.sleep(0.5)
    raise TimeoutError(what)


class Browser:
    def __init__(self, ws):
        self.ws = ws
        self.next_id = 0
        self.events: list[dict] = []

    def call(self, method: str, **params):
        self.next_id += 1
        message_id = self.next_id
        self.ws.send(json.dumps({"id": message_id, "method": method, "params": params}))
        while True:
            message = json.loads(self.ws.recv(timeout=60))
            if message.get("id") == message_id:
                if "error" in message:
                    raise RuntimeError(f"{method}: {message['error']}")
                return message["result"]
            self.events.append(message)

    def value(self, expression: str):
        result = self.call("Runtime.evaluate", expression=expression, returnByValue=True)
        return result["result"].get("value")

    def page_requests(self) -> list[str]:
        urls = []
        for event in self.events:
            if event.get("method") == "Network.requestWillBeSent":
                urls.append(event["params"]["request"]["url"])
            elif event.get("method") == "Network.webSocketCreated":
                urls.append(event["params"]["url"])
        return urls


def outside(urls: list[str]) -> list[str]:
    def is_local(url: str) -> bool:
        parts = urllib.parse.urlsplit(url)
        return parts.scheme in ("data", "blob", "about") or parts.hostname in (
            "localhost",
            "127.0.0.1",
        )

    return sorted({url for url in urls if not is_local(url)})


def render_page(browser: Browser, path: str, charts: int, shots: Path | None) -> tuple[bool, str]:
    browser.call("Page.navigate", url=f"http://localhost:{PORT}/{path}")
    time.sleep(1.5)
    deadline = time.monotonic() + 90
    found = 0
    while time.monotonic() < deadline:
        found = browser.value(COUNT_CHARTS) or 0
        title = browser.value("document.querySelector('h1')?.innerText || ''")
        running = browser.value("document.querySelector('[data-testid=stStatusWidget]') !== null")
        if title and found >= charts and not running:
            break
        time.sleep(0.5)
    time.sleep(2)
    errors = browser.value(COUNT_ERRORS) or 0
    if shots is not None:
        # The page scrolls inside its own container, so make the window as tall as the content.
        height = browser.value(MAIN_HEIGHT) or WINDOW_HEIGHT
        browser.call(
            "Emulation.setDeviceMetricsOverride",
            width=WINDOW_WIDTH,
            height=height + 80,
            deviceScaleFactor=1,
            mobile=False,
        )
        time.sleep(3)
        shot = browser.call("Page.captureScreenshot", format="png", captureBeyondViewport=True)
        (shots / f"{path or 'today'}.png").write_bytes(base64.b64decode(shot["data"]))
        browser.call(
            "Emulation.setDeviceMetricsOverride",
            width=WINDOW_WIDTH,
            height=WINDOW_HEIGHT,
            deviceScaleFactor=1,
            mobile=False,
        )
    ok = found == charts and errors == 0
    label = path or "today"
    return ok, f"{label}: {found} chart(s), expected {charts}; {errors} page error(s)"


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    parser.add_argument("--shots", type=Path, help="save a screenshot of each page here")
    args = parser.parse_args()
    if args.shots:
        args.shots.mkdir(parents=True, exist_ok=True)
    if not CHROME.exists():
        print(f"Chrome not found at {CHROME}.", file=sys.stderr)
        return 2

    with tempfile.TemporaryDirectory(prefix="coach-network-check-") as temp:
        folder = Path(temp)
        config = write_config(folder)
        settings = Settings(data_dir=folder / "TrainingData", db_dir=folder / "local")
        write_processed(settings, pd.Timestamp.today().normalize())
        home = folder / "home"
        home.mkdir()
        env = dict(
            os.environ,
            COACH_CONFIG=str(config),
            USERPROFILE=str(home),
            HOME=str(home),
            HTTP_PROXY="http://127.0.0.1:9",
            HTTPS_PROXY="http://127.0.0.1:9",
            NO_PROXY="localhost,127.0.0.1",
        )
        command = [*dashboard_command(PORT), "--server.headless=true"]
        with (folder / "server.log").open("w", encoding="utf-8") as log:
            server = subprocess.Popen(
                command, cwd=folder, env=env, stdout=log, stderr=subprocess.STDOUT
            )
        chrome = None
        try:
            wait_for(
                lambda: (
                    OPENER.open(f"http://localhost:{PORT}/_stcore/health", timeout=2).status == 200
                ),
                60,
                "server health",
            )
            chrome = subprocess.Popen(
                [
                    str(CHROME),
                    "--headless=new",
                    "--no-first-run",
                    "--no-default-browser-check",
                    f"--user-data-dir={folder / 'chrome'}",
                    "--host-resolver-rules=MAP * ~NOTFOUND, EXCLUDE localhost, EXCLUDE 127.0.0.1",
                    f"--remote-debugging-port={DEBUG_PORT}",
                    "--window-size=1400,1000",
                    "about:blank",
                ],
                stdout=subprocess.DEVNULL,
                stderr=subprocess.DEVNULL,
            )
            targets = wait_for(
                lambda: [
                    t
                    for t in get_json(f"http://localhost:{DEBUG_PORT}/json")
                    if t.get("type") == "page"
                ],
                30,
                "debug targets",
            )
            with connect(
                targets[0]["webSocketDebuggerUrl"], max_size=None, origin=None, proxy=None
            ) as socket:
                browser = Browser(socket)
                for domain in ("Network", "Page", "Runtime"):
                    browser.call(f"{domain}.enable")
                browser.call(
                    "Emulation.setEmulatedMedia",
                    features=[{"name": "prefers-color-scheme", "value": "light"}],
                )
                results = [
                    render_page(browser, path, charts, args.shots) for path, charts in PAGES.items()
                ]
                # Anything fired after the render (metrics, version checks) has time to show up.
                time.sleep(8)
                browser.value("1")
                attempts = outside(browser.page_requests())
        finally:
            if chrome is not None:
                chrome.terminate()
                try:
                    chrome.wait(timeout=10)
                except subprocess.TimeoutExpired:
                    chrome.kill()
            server.terminate()
            try:
                server.wait(timeout=15)
            except subprocess.TimeoutExpired:
                server.kill()

    for _ok, line in results:
        print(line)
    print(f"Outside requests: {len(attempts)}")
    for url in attempts:
        print(f"  {url}")
    return 0 if all(ok for ok, _ in results) and not attempts else 1


if __name__ == "__main__":
    sys.exit(main())
