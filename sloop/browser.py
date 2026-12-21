"""A short-lived, offline Chrome tab for review. DevTools uses private pipes, never a TCP port."""
from __future__ import annotations

import base64
import contextlib
import json
import os
import select
import shutil
import signal
import subprocess
import sys
import tempfile
import time
from pathlib import Path


def chrome_binary():
    for name in ("/Applications/Google Chrome.app/Contents/MacOS/Google Chrome",
                 "/Applications/Chromium.app/Contents/MacOS/Chromium",
                 "google-chrome", "google-chrome-stable", "chromium", "chromium-browser"):
        binary = shutil.which(name)
        if binary:
            return binary
    return None


class _Tab:
    def __init__(self, proc, stopped):
        self.proc, self.stopped = proc, stopped
        self.exceptions = 0
        self.loaded = False
        self.deadline = time.monotonic() + 35
        self.seq, self.session, self.buffer = 0, "", bytearray()
        os.set_blocking(proc.stdin.fileno(), False)

    def _ready(self, reading):
        while time.monotonic() < self.deadline:
            if self.stopped and self.stopped():
                raise InterruptedError("Stopped.")
            r, w, _ = select.select([self.proc.stdout] if reading else [],
                                    [] if reading else [self.proc.stdin], [], 0.2)
            if r or w:
                return
        raise TimeoutError("Chrome timed out")

    def send(self, method, *, session=None, **params):
        self.seq += 1
        msg = {"id": self.seq, "method": method, "params": params}
        if session is None:
            session = self.session
        if session:
            msg["sessionId"] = session
        data = memoryview(json.dumps(msg).encode() + b"\0")
        while data:
            self._ready(False)
            data = data[os.write(self.proc.stdin.fileno(), data):]
        return self.receive(method=method)

    def receive(self, wait_for_load=False, method="Chrome"):
        while True:
            while 0 not in self.buffer:
                self._ready(True)
                part = os.read(self.proc.stdout.fileno(), 65536)
                if not part:
                    raise OSError("Chrome closed the review pipe")
                self.buffer.extend(part)
            line, _, self.buffer = self.buffer.partition(b"\0")
            response = json.loads(line)
            if response.get("method") == "Page.loadEventFired":
                self.loaded = True
                if wait_for_load:
                    return
            if response.get("method") == "Runtime.exceptionThrown":
                self.exceptions += 1
            if response.get("id") == self.seq:
                if "error" in response:
                    raise RuntimeError(f"{method} failed: {response['error'].get('message') or response['error']}")
                return response["result"]

    def js(self, expr, **params):
        reply = self.send("Runtime.evaluate", expression=expr, returnByValue=True, awaitPromise=True, **params)
        if reply.get("exceptionDetails"):
            raise RuntimeError("Chrome could not render the preview")
        return reply["result"].get("value")

    def frame(self):
        """Inspect the sandboxed child in an isolated JS world, including out-of-process frames."""
        tree = self.send("Page.getFrameTree")["frameTree"]
        session = self.session
        if tree.get("childFrames"):
            frame = tree["childFrames"][0]["frame"]["id"]
        else:
            targets = self.send("Target.getTargets", session="")["targetInfos"]
            frame = next((t["targetId"] for t in targets if t.get("type") == "iframe"
                          and t.get("parentFrameId") == tree["frame"]["id"]), None)
            if not frame:
                raise RuntimeError("No preview frame")
            session = self.send("Target.attachToTarget", session="", targetId=frame, flatten=True)["sessionId"]
        self.send("Runtime.enable", session=session)
        world = self.send("Page.createIsolatedWorld", session=session, frameId=frame, worldName="review")
        return lambda expr: self.js(expr, session=session, contextId=world["executionContextId"])

    def size(self, width, height):
        self.send("Emulation.setDeviceMetricsOverride", width=width, height=height, deviceScaleFactor=1, mobile=False)

    def capture(self, path: Path):
        shot = self.send("Page.captureScreenshot", format="jpeg", quality=90)
        path.write_bytes(base64.b64decode(shot["data"]))


# Adapt stdin/stdout to the descriptors Chrome expects, without preexec_fn in the threaded app.
_PIPE = """import os, sys
os.dup2(0, 3)
os.dup2(1, 4)
os.dup2(2, 0)
os.dup2(2, 1)
os.execv(sys.argv[1], sys.argv[1:])
"""


@contextlib.contextmanager
def review_tab(stopped=None):
    chrome = chrome_binary()
    if not chrome:
        raise FileNotFoundError("Chrome is not installed")
    with tempfile.TemporaryDirectory(prefix="sloop-chrome-") as profile:
        cmd = [sys.executable, "-I", "-S", "-c", _PIPE, chrome, "--headless=new", "--remote-debugging-pipe",
               "--user-data-dir=" + profile, "--no-first-run", "--no-default-browser-check", "--disable-sync",
               # a throwaway profile needs no keychain: without these, macOS asks for one (and Linux for a wallet)
               "--use-mock-keychain", "--password-store=basic",
               "--disable-background-networking", "--disable-extensions", "--disable-component-update",
               "--force-webrtc-ip-handling-policy=disable_non_proxied_udp",
               "--proxy-server=http://127.0.0.1:0", "--proxy-bypass-list=<-loopback>",
               "--host-resolver-rules=MAP * ~NOTFOUND", "about:blank"]
        with subprocess.Popen(cmd, stdin=subprocess.PIPE, stdout=subprocess.PIPE,
                              stderr=subprocess.DEVNULL, start_new_session=True) as proc:
            try:
                tab = _Tab(proc, stopped)
                tab.send("Browser.setDownloadBehavior", behavior="deny")
                target = tab.send("Target.createTarget", url="about:blank")
                tab.session = tab.send("Target.attachToTarget", **target, flatten=True)["sessionId"]
                tab.send("Network.enable")
                tab.send("Network.setBlockedURLs", urls=["http://*", "https://*", "file://*", "ws://*", "wss://*", "ftp://*"])
                tab.send("Network.emulateNetworkConditions", offline=True, latency=0, downloadThroughput=0, uploadThroughput=0)
                # Give the host an opaque origin before mounting the sandboxed srcdoc.
                tab.send("Page.enable")
                tab.loaded = False
                policy = "frame-src about:; connect-src 'none'; img-src data: blob:; font-src data:; base-uri 'none'"
                tab.send("Page.navigate", url="data:text/html,<meta http-equiv=Content-Security-Policy "
                         + f'content="{policy}"><body></body>')
                if not tab.loaded:
                    tab.receive(wait_for_load=True)
                yield tab
            finally:
                with contextlib.suppress(ProcessLookupError):
                    os.killpg(proc.pid, signal.SIGTERM)
                    try:
                        proc.wait(timeout=2)
                    except subprocess.TimeoutExpired:
                        os.killpg(proc.pid, signal.SIGKILL)
