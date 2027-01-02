#!/usr/bin/env python3
"""Drive the app in headless Chrome with the stand-in herdr: screenshots of the main screens, plus checks of the page.

    uv run --with playwright python dev/test_ui.py [--python /usr/bin/python3] [--ref HEAD] [--out DIR] [--keep]

It needs Google Chrome installed (Playwright drives it with a throwaway profile; nothing is installed). Everything runs
from a copy of the code in a temporary folder, with its own state, settings, port and herdr stand-in, so it never
touches your loops, the app or herdr. --ref copies the code from a git commit instead of the working tree (for
"before" screenshots); --python picks the interpreter for the app and the loop; --out keeps the screenshots there.
"""
import argparse
import base64
import gzip
import hashlib
import json
import re
import os
import shutil
import signal
import subprocess
import sys
import tempfile
import time
import urllib.request
from pathlib import Path

REPO = Path(__file__).resolve().parent.parent
PORT = 18797
FAILS = []


def check(cond, what):
    print(("  ok    " if cond else "  FAIL  ") + what, flush=True)
    if not cond:
        FAILS.append(what)


def open_story(pg, mode="progress"):
    pg.click("#tab-story")
    pg.click(f'[data-story-mode="{mode}"]')


def open_story_page(pg, mode="experiments"):
    if mode in ("activity", "records"):
        open_story(pg, "progress" if mode == "activity" else "how")
        pg.click(f'[data-story-extra="{mode}"]')
    else:
        open_story(pg, mode)


def select_for_advisor(pg, locator):
    if pg.is_visible("#chat"):
        pg.click("#chat-close")
    locator.evaluate("""el => {
        const range = document.createRange();
        range.selectNodeContents(el);
        getSelection().removeAllRanges();
        getSelection().addRange(range);
    }""")
    pg.click("#chat-toggle")
    pg.wait_for_selector("#chat-about:not([hidden])")


def open_workspace(pg, tool):
    pg.click(f"#tab-{tool}")


def held_events(repo: Path, pred, timeout: float = 10) -> bool:
    """Whether the loop holds, for the next checkpoint, a record change that `pred` accepts (waits up to `timeout`)."""
    f, end = Path(repo) / ".herdr-loop" / "record-pending.json", time.time() + timeout
    while True:
        try:
            if any(pred(e) for e in json.loads(f.read_text()).get("events") or []):
                return True
        except (OSError, ValueError):
            pass
        if time.time() > end:
            return False
        time.sleep(0.2)


def copy_code(dest: Path, ref):
    dest.mkdir(parents=True)
    if ref:
        tar = subprocess.run(["git", "archive", ref], cwd=REPO, capture_output=True, check=True).stdout
        subprocess.run(["tar", "-x", "-C", str(dest)], input=tar, check=True)
    else:
        files = subprocess.run(["git", "ls-files", "-co", "--exclude-standard"], cwd=REPO, capture_output=True,
                               text=True, check=True).stdout.splitlines()
        for f in files:
            src = REPO / f
            if src.is_file():
                (dest / f).parent.mkdir(parents=True, exist_ok=True)
                shutil.copy2(src, dest / f)
    # plain words only when the Explorer's button asks (dev/test_record.py checks the loop's own run of them);
    # disable host free-disk thresholds so the suite stays deterministic even on a nearly-full developer SSD
    (dest / "herdr_loop_config.py").write_text(f"NOTIFY_MACOS = False\nCLEAR_WAIT_SEC = 0\nAPP_PORT = {PORT}\n"
                                               "PLAIN_AFTER_CHECKPOINT = False\n"
                                               "DISK_WARN_FREE_GB = 0\nDISK_PAUSE_FREE_GB = 0\n")


def make_repo(path: Path, files: dict) -> None:
    path.mkdir(parents=True)
    for name, text in files.items():
        (path / name).parent.mkdir(parents=True, exist_ok=True)
        (path / name).write_text(text)
    for args in (["init", "-q", "-b", "main"], ["config", "user.name", "test"], ["config", "user.email", "t@example.com"],
                 ["add", "-A"], ["commit", "-q", "-m", "init"]):
        subprocess.run(["git", *args], cwd=path, check=True, capture_output=True)


class App:
    def __init__(self, tmp: Path, code: Path, py: str, rules: dict):
        self.tmp, self.code = tmp, code
        for d in ("s", "c", "f", "home/Downloads", "home/.codex", "home/.claude", "home/.gemini/antigravity-cli"):
            (tmp / d).mkdir(parents=True)
        # Seed fake CLI default configs & Codex models cache in the throwaway HOME so model/effort pickers & Agents tab show realistic concrete models
        (tmp / "home" / ".gemini" / "antigravity-cli" / "settings.json").write_text(json.dumps({"model": "Gemini 4 Neon (XHigh)"}))
        (tmp / "home" / ".claude" / "settings.json").write_text(json.dumps({"model": "opus", "effortLevel": "high"}))
        (tmp / "home" / ".codex" / "config.toml").write_text('model = "gpt-6.3-astra"\nmodel_reasoning_effort = "high"\n')
        (tmp / "home" / ".codex" / "models_cache.json").write_text(json.dumps({"models": [
            {"slug": "gpt-6.3-astra", "display_name": "GPT-6.3-Astra", "visibility": "list", "priority": 0,
             "default_reasoning_level": "medium",
             "supported_reasoning_levels": [{"effort": "low"}, {"effort": "high"}, {"effort": "xhigh"}, {"effort": "medium"}]},
        ]}))
        self.env = dict(os.environ, PATH=f"{code / 'dev' / 'fake-herdr'}{os.pathsep}{os.environ['PATH']}", HOME=str(tmp / "home"),
                        FAKE_DIR=str(tmp / "f"), XDG_STATE_HOME=str(tmp / "s"), XDG_CONFIG_HOME=str(tmp / "c"),
                        HERDR_SOCKET_PATH=str(tmp / "c" / "herdr" / "herdr.sock"), FAKE_DELAY="0.2",
                        FAKE_RULES=json.dumps(rules), FAKE_NL=json.dumps(NL))
        for k in ("HERDR_SESSION", "HERDR_ENV"):
            self.env.pop(k, None)
        self.proc = subprocess.Popen([py, str(code / "herdr_loop.py"), "app", "--serve"], env=self.env,
                                     stdout=subprocess.PIPE, stderr=subprocess.STDOUT, text=True, cwd=tmp)
        self.url = self.proc.stdout.readline().strip()
        if not self.url.startswith("http"):
            raise RuntimeError(f"the app didn't start: {self.url} {self.proc.stdout.read()[:2000]}")
        self.token = json.loads((tmp / "s" / "herdr-loop" / "app.json").read_text())["token"]

    def get(self, path: str):
        sep = "&" if "?" in path else "?"
        with urllib.request.urlopen(f"http://127.0.0.1:{PORT}{path}{sep}t={self.token}", timeout=10) as r:
            return json.loads(r.read())

    def post(self, path: str, body: dict):
        req = urllib.request.Request(f"http://127.0.0.1:{PORT}{path}", data=json.dumps(body).encode(), method="POST",
                                     headers={"Content-Type": "application/json", "X-Token": self.token})
        try:
            with urllib.request.urlopen(req, timeout=60) as r:
                return json.loads(r.read())
        except urllib.error.HTTPError as e:
            return json.loads(e.read() or b"{}")

    def wait_state(self, repo: Path, cond, timeout=120):
        end = time.time() + timeout
        while time.time() < end:
            try:
                r = self.get("/api/state?repo=" + urllib.request.quote(str(repo)))
                if cond(r):
                    return r
            except OSError:
                pass
            time.sleep(0.5)
        return None

    def close(self):
        """Stop the loop, the app and the stand-in herdr server: every process started from this temporary folder."""
        out = subprocess.run(["ps", "-axo", "pid=,command="], capture_output=True, text=True).stdout
        for line in out.splitlines():
            pid, _, cmd = line.strip().partition(" ")
            if str(self.tmp) in cmd and int(pid) != os.getpid():
                try:
                    os.kill(int(pid), signal.SIGTERM)
                except OSError:
                    pass
        try:
            self.proc.wait(10)
        except subprocess.TimeoutExpired:
            self.proc.kill()


RENDER_SAMPLE = r"""## Result
The loss is $\mathcal{L}(\theta) = \sum_i \ell(f_\theta(x_i), y_i)$, and it costs $5 or $6 to run.

$$\hat{\theta} = \arg\min_\theta \mathcal{L}(\theta)$$

| Method | Accuracy | Seeds |
|---|---:|---:|
| Baseline | 0.81 | 3 |
| **Ours** | 0.90 | 3 |

> [!NOTE]
> The held-out split was checked for leakage.

```mermaid
flowchart LR
  A[Data] --> B[Model] --> C{Better?}
```

![a figure](figs/plot.png)

1. first
2. second
   - nested

`code with $dollars$` and a [link](https://example.com).
"""

PLANTED_DECK = """<section class="slide" data-section="method" data-slide-id="Bad_ID!<script>x" data-evil="dropme"><h2>Attack</h2>
<script>window.__pwned = 21</script><img src=x onerror="window.__pwned = 22"><a href="javascript:window.__pwned=23">x</a>
<svg viewBox="0 0 10 10"><script>window.__pwned = 24</script><foreignObject><div onclick="window.__pwned=25">f</div></foreignObject>
<use href="https://tracker.example/s.svg#a"/><image href="https://tracker.example/i.png"/>
<a href="javascript:window.__pwned=26"><text>t</text></a><animate attributeName="href" to="javascript:window.__pwned=27"/>
<defs><marker id="arr"><path d="M0,0 L10,5 L0,10 z"/></marker></defs><line x1="0" y1="0" x2="9" y2="9" marker-end="url(#arr)"/></svg>
<div class="toast dlg on card teal" style="position:fixed;inset:0;background:red;--v:50%"><h3>cover</h3></div>
<div class="poe surprise traj"><p>Predict-Observe-Explain &amp; Trajectory</p></div>
<style>body{display:none}</style><iframe src="javascript:parent.__pwned=28"></iframe><form><button>Approve</button></form>
<div id="msg">clobber</div><img src="https://tracker.example/pixel.png"><p>$\\href{javascript:window.__pwned=29}{x}$</p>
</section>
<section class="slide divider teal" data-section="progress"><div class="band"><p class="kicker">Section 3</p><h1>Progress</h1></div></section>"""

PLANTED = [
    "<script>window.__pwned = 1</script>",
    "<img src=x onerror=\"window.__pwned = 2\">",
    "[click](javascript:window.__pwned=3)",
    "<a href=\"javascript:window.__pwned=4\">x</a>",
    "<svg><script>window.__pwned = 5</script></svg>",
    "<iframe src=\"javascript:parent.__pwned=6\"></iframe>",
    "<form action=\"https://evil.example\"><button>Approve</button></form>",
    "<div style=\"position:fixed;inset:0;background:red\">cover</div>",
    "<style>body{display:none}</style>",
    "<div id=\"msg\">clobber</div>",
    "$\\href{javascript:window.__pwned=7}{x}$",
    "```mermaid\nflowchart LR\n  A[\"<img src=x onerror=window.__pwned=8>\"] --> B\n  click A call window.__pwned()\n```",
    "<details open><summary>s</summary><img src=x onerror=\"window.__pwned=9\"></details>",
    "<math><mi xlink:href=\"javascript:window.__pwned=10\">x</mi></math>",
    "![x](https://tracker.example/pixel.png)",
    "```mermaid\nflowchart LR\n  A --> B\n  click A \"https://tracker.example/c\" \"tip\"\n```",
    "```mermaid\nflowchart LR\n  A --> B\n  style B fill:url(https://tracker.example/s.png)\n```",
]


def ui(app: App, toy: Path, fresh: Path, out: Path) -> None:
    from playwright.sync_api import sync_playwright
    with sync_playwright() as p:
        b = p.chromium.launch(channel="chrome", headless=True)
        ctx = b.new_context(viewport={"width": 1440, "height": 900}, color_scheme="light")
        pg = ctx.new_page()
        errors = []
        pg.on("pageerror", lambda e: errors.append(str(e)))
        pg.on("console", lambda m: errors.append(m.text) if m.type == "error" and "Failed to load resource" not in m.text
              else None)
        failed, outside = [], []
        pg.on("request", lambda r: outside.append(r.url) if not r.url.startswith((f"http://127.0.0.1:{PORT}/", "data:"))
              else None)
        pg.on("response", lambda r: failed.append(f"{r.status} {r.url.split('?')[0]}?{r.url.split('?', 1)[-1][:90]}")
              if r.status >= 400 else None)
        pg.goto(app.url)
        pg.click(f'button.proj[data-proj="{toy}"]')
        pg.wait_for_selector(QSEL, timeout=30000)
        pg.wait_for_timeout(800)
        if pg.locator("#learn-invite").count():
            pg.wait_for_selector("#learn-invite")
            check("reviewed step" in pg.inner_text("#learn-invite") and
                  not (toy / ".herdr-loop" / "skills" / "learning.json").exists(),
                  "An existing Sloop project gets a history invitation without running a model")
            pg.click("#learn-invite [data-history=later]")
            pg.wait_for_selector("#learn-invite", state="hidden")
        pg.screenshot(path=str(out / "overview.png"))
        kinds = pg.evaluate("""() => ["scout","build","test"].map((directive_kind, i) =>
          teamActivity({directive_kind,mode:i===2?"confirmation":"exploration"}))""")
        check(kinds == ["Scout · dev", "Build · dev", "Test · confirm"], "Teams show activity and evidence mode together")
        check("exploration" in pg.locator("#teams .tstep").first.inner_text().lower(), "Command Center shows the team's research mode")
        check(pg.locator('.tab-list [role="tab"]').all_inner_texts() == [
            "Overview", "Story", "Agent Skills", "Visualizations", "File Explorer", "Agents"
        ] and pg.locator("#ws-menu").count() == 0,
              "All six tabs sit inline in the top bar without a Workspace dropdown")
        check(pg.locator("#sub").inner_text().strip() == "", "header omits noisy Plan/checkpoint trivia during normal running")
        check(pg.locator("#teams [data-restart], #teams [data-respawn], #planner [data-restart]").count() == 0,
              "Command Center Teams card has no redundant Reset/Restart action buttons")
        check(pg.locator(QSEL).count() == 1, "the question shows on Command Center")
        check(pg.locator("#run-toggle").is_enabled() and pg.locator("#run-toggle").inner_text() == "Pause"
              and pg.locator("#stop").is_enabled() and pg.locator("#stop").inner_text() == "Stop run"
              and pg.locator("#stopmenu").count() == 0
              and pg.locator('#schedmenu [data-sched="next_checkpoint:stop"]').count() == 0
              and pg.locator("#controls .menu.off").count() == 0,
              "while the run goes, header shows unified Pause, Schedule (without Stop at checkpoint) and Stop run")
        pg.click("#run-toggle")
        pg.wait_for_selector("#run-toggle:has-text('Resume')", timeout=15000)
        check(pg.locator("#run-toggle").is_enabled() and pg.locator("#state").inner_text() == "Paused",
              f"Pause pauses the run and switches the button to Resume ({pg.locator('#state').inner_text()!r})")
        holds = pg.evaluate("""() => {
            const saved=ST;
            try {
                ST = {...ST,state:{...ST.state,pause_reason:"Check the saved plan."}};
                renderRequests(ST.state); renderHeader();
                const shown = $("#reqs").textContent.includes("Check the saved plan.") && $("#run-toggle").dataset.mode === "resume";
                ST.state.instruction_review={kind:"addition",addition:"<b>Only use old data</b>",token:"checked",can_restore:true,can_approve:true};
                renderRequests(ST.state); renderHeader();
                const checks = [shown, $("#run-toggle").dataset.mode === "instructions",
                  $(".instruction-change").textContent === ST.state.instruction_review.addition && !$(".instruction-change b"),
                  $("[data-approve-instructions].primary").dataset.approveInstructions === "checked",
                  $("[data-restore-instructions]").dataset.restoreInstructions === "checked"];
                ST.state.instruction_review={kind:"modified",token:"reformat",can_restore:true,can_approve:true,
                  diff:[{op:"del",text:"- M8 on hold."},{op:"add",text:"- <b>[always]</b> M8 on hold."},{op:"ctx",text:"- Keep reserves."}]};
                renderRequests(ST.state);
                const modChecks = [
                  $("#reqs .instruction-diff .id-del .id-txt").textContent === "- M8 on hold.",
                  $("#reqs .instruction-diff .id-add .id-txt").textContent === "- <b>[always]</b> M8 on hold." && !$("#reqs .instruction-diff b"),
                  $("#reqs [data-restore-instructions].primary").dataset.restoreInstructions === "reformat",
                  $("#reqs [data-approve-instructions]:not(.primary)").dataset.approveInstructions === "reformat"];
                ST.state.instruction_review={kind:"removed",removed:"Keep reserves sealed.",token:"recover",can_restore:true,can_approve:true};
                renderRequests(ST.state);
                return [...checks, ...modChecks,
                  $("#reqs [data-restore-instructions].primary").dataset.restoreInstructions === "recover",
                  $("#reqs [data-approve-instructions]:not(.primary)").dataset.approveInstructions === "recover"];
            } finally { ST=saved; renderRequests(ST.state); renderHeader(); }
        }""")
        check(all(holds) and not pg.locator("[data-approve-instructions]").count(),
              "Checkpoint pauses show exact diffs and offer primary Restore plus secondary Accept instead of repeated Resume")
        pg.click("#planner-toggle")
        check(pg.is_visible("#msg") and "paused" in pg.inner_text("#planner-availability").lower()
              and pg.is_visible("#requests"), "Paused runs accept steering beside the outstanding request")
        pg.click("#planner-close")
        pg.click("#run-toggle")
        pg.wait_for_selector("#run-toggle:has-text('Pause')", timeout=15000)
        check(pg.locator("#run-toggle").is_enabled(), "Resume carries the paused run on and switches back to Pause")
        pg.click("#stop")
        pg.wait_for_selector("#dlg[open]", timeout=5000)
        check(pg.locator("#dlg-title").inner_text() == "Stop this run?"
              and pg.locator("#dlg-ok").inner_text() == "Stop after current turns"
              and pg.locator("#dlg-stop-now").count() == 1,
              "Stop run opens one dialog offering graceful stop plus a Stop immediately link")
        pg.click("#dlg-cancel")
        stopping_ui = pg.evaluate("""() => { const keep = ST;
          ST = {...keep, state: {...keep.state, stopping: true}}; renderHeader();
          const res = {stopTxt: $("#stop").textContent, stopDanger: $("#stop").classList.contains("danger"),
                       rtDisabled: $("#run-toggle").disabled, schedOff: $("#schedmenu").classList.contains("off")};
          ST = keep; renderHeader(); return res; }""")
        check(stopping_ui == {"stopTxt": "Stop now", "stopDanger": True, "rtDisabled": True, "schedOff": True},
              f"while stopping, Stop run becomes danger Stop now and disables Pause/Schedule ({stopping_ui})")
        if pg.locator("#reqs").count():
            check(pg.locator('#reqs [data-key="p:mp1"]').count() == 0, "no new milestone request after conversion")
        open_workspace(pg, "agents")
        pg.wait_for_selector(".xterm", timeout=20000)
        check(pg.locator(".tab-list [role=tab]").all_inner_texts() == [
            "Overview", "Story", "Agent Skills", "Visualizations", "File Explorer", "Agents"
        ] and pg.locator("#tab-agents").get_attribute("aria-selected") == "true",
              "Top bar exposes all inline tabs and marks Agents selected when active")
        pg.wait_for_timeout(1500)
        pg.screenshot(path=str(out / "agents.png"))
        check(pg.locator(".xterm").count() >= 1, "the Agents tab shows a terminal")
        check(pg.locator("#tag-acts [data-restart]").count() == 1 and pg.locator("#tag-acts [data-respawn]").count() == 1,
              "Reset context and Restart process live in one place: the Agents tab header")
        check(pg.evaluate("document.querySelector('.brand .logo').naturalWidth") > 0, "the logo shows next to the name")
        pg.click("#side-toggle")
        pg.wait_for_timeout(400)
        check(pg.evaluate("document.querySelector('aside').getBoundingClientRect().width") < 60
              and not pg.locator("#projects").is_visible(), "the project list folds into a narrow strip")
        pg.screenshot(path=str(out / "sidebar-folded.png"))
        pg.reload()
        pg.wait_for_selector("#side-toggle", timeout=10000)
        check(pg.locator(".app.side-off").count() == 1, "the folded list stays folded after a reload")
        pg.click("#side-toggle")
        pg.wait_for_selector("#projects", state="visible", timeout=5000)
        pg.wait_for_timeout(400)
        check(pg.evaluate("document.querySelector('aside').getBoundingClientRect().width") > 200, "and it unfolds again")
        check(app.get("/api/overview")["herdr"].get("warn") == "" and "herdr:" in pg.locator("#herdr").inner_text()
              and "tested" not in pg.locator("#herdr").inner_text(), "with the tested herdr version, the sidebar has no note")
        pg.evaluate("OV.herdr.warn = 'Sloop was tested with herdr 0.9.5; you have 0.0.1. To check it, run the test.';"
                    "renderSidebar()")
        check("not the tested version" in pg.locator("#herdr").inner_text(), "another herdr version shows in the sidebar")
        pg.click("#herdr")
        pg.wait_for_selector("#dlg[open]")
        check("you have 0.0.1" in pg.locator("#dlg-body").inner_text(), "and clicking it shows the whole note")
        pg.click("#dlg-ok")
        pg.click("#tab-overview")
        pg.click(f'button.proj[data-proj="{fresh}"]')
        pg.wait_for_selector("#start .onboard-step", timeout=20000)
        pg.wait_for_timeout(500)
        pg.screenshot(path=str(out / "start.png"))
        pg.click("#no-ask")
        pg.wait_for_function("() => ST.setup?.no_ask && !document.querySelector('#no-ask').disabled")
        check((fresh / ".herdr-loop" / "no-ask").exists() and not (toy / ".herdr-loop" / "no-ask").exists(),
              "No-ask can be enabled before a run, only for the selected project")
        pg.click("#no-ask")
        pg.wait_for_function("() => ST.setup?.no_ask === false && !document.querySelector('#no-ask').disabled")
        check(not (fresh / ".herdr-loop" / "no-ask").exists(), "the header switch restores normal questions")
        check(pg.locator("#start [data-resetup='setup']").count() == 1
              and pg.locator("#start [data-resetup='import']").count() == 1
              and pg.locator("#start [data-gosetup]").count() == 0
              and pg.locator("#start .quick-start").count() == 1
              and pg.locator("#create-project").is_visible() and pg.locator("#kick").is_visible(),
              "The objective box saves the project separately and keeps optional record setup available")
        pg.click("#create-project")
        check("Enter an objective" in pg.inner_text("#create-busy") and not (fresh / "research/OBJECTIVE.md").exists(),
              "Submitting a blank objective doesn't create a project")
        check(pg.evaluate("""() => {
          const hand = {id: "r:c2", kind: "checkin", text: "Long answer. ".repeat(40) + "Last result."};
          const state = {checkin:true, waiting_checkin: hand, suggested_task:"Measure overhead",
            convo: [{kind:"msg", who:"planner", text:"obsolete"}, hand]};
          renderInstructions(state);
          const ok = $("#handoff").textContent.includes("Last result.") && !!$("#handoff [data-start-task]") &&
            !$("#convo").textContent.includes("obsolete") && !$("#instr select");
          renderInstructions({convo:[]}); return ok;
        }"""), "The active answer is never clamped or dismissed and offers to start the pending task")
        check(pg.locator("#controls").is_visible() and pg.locator("#run-toggle").is_disabled()
              and pg.locator("#stop").is_disabled() and pg.locator("#schedmenu.off").count() == 1
              and pg.is_disabled("#planner-toggle") and pg.is_hidden("#instr"),
              "with no run, Pause, Schedule and Stop run stay in the header, greyed out")
        pg.click("#schedmenu > summary")
        check(pg.locator("#schedmenu[open]").count() == 0, "a greyed-out menu doesn't open")
        got = pg.evaluate("""() => { const keep = ST, r = [];
          ST = {...keep, setup: {...keep.setup, run: {id: "20261216-1200", phase: "plan", teams: []}, starting: false, old_loop: false}};
          renderHeader(); r.push($("#run-toggle").textContent, $("#run-toggle").disabled, $("#stop").disabled);
          ST = {...ST, setup: {...ST.setup, run: {...ST.setup.run, phase: "done"}}}; renderHeader(); r.push($("#run-toggle").disabled);
          ST = keep; renderHeader(); return r; }""")
        check(got == ["Resume", False, True, True], f"a stopped run can be resumed from the header, a finished one can't ({got})")
        # Preflight blocking banner + quiet fallback hint on Start card, and greyed-out uninstalled CLIs in model pickers
        pf_ui = pg.evaluate("""() => {
          const keep = ST, res = {};
          startSig = "";
          const preview = setup => { ST = {...keep, setup}; renderHeader(); renderStart(setup); };
          preview({...keep.setup, record: true, preflight: {ok: false, installed_clis: ["claude"], missing: [{role: "coder"}], fallbacks: [],
            message: "Coder is set to Codex (codex), which isn't installed on PATH.", fallback_note: ""}});
          res.badBanner = ($("#start .banner.bad")?.innerText || "").includes("Coder is set to Codex");
          res.openSetBtn = $("#start [data-open-settings]").length ? true : !!$("#start [data-open-settings]");
          res.startDisabled = $("#run-toggle").disabled && $("#run-toggle").innerText === "Start";
          startSig = "";
          preview({...keep.setup, record: true, record_summary: {total: 1}, preflight: {ok: true, installed_clis: ["claude"], missing: [], fallbacks: [{role: "coder"}],
            message: "", fallback_note: "Antigravity and Codex aren't installed — roles on Default automatically use Claude Code."}});
          res.noBadOnFb = !$("#start .banner.bad");
          res.fbShown = ($("#start").innerText || "").includes("automatically use Claude Code");
          res.startEnabled = !$("#run-toggle").disabled;
          startSig = "";
          preview(keep.setup);
          const origCat = MODEL_CAT;
          MODEL_CAT = {...origCat, groups: origCat.groups.map(g => g.kind === "agy" ? {...g, ok: false, options: g.options.map(o => ({...o, ok: false}))} : g)};
          const html = modelSelectHtml("CODER_MODEL", "", {ariaLabel: "Coder", autoLabel: "Default (Claude Code)"});
          MODEL_CAT = origCat;
          res.keepsGreyedOut = html.includes("Antigravity (not installed)") && html.includes("disabled");
          return res;
        }""")
        check(pf_ui.get("badBanner") and pf_ui.get("openSetBtn") and pf_ui.get("startDisabled")
              and pf_ui.get("noBadOnFb") and pf_ui.get("fbShown") and pf_ui.get("startEnabled")
              and pf_ui.get("keepsGreyedOut"),
              f"Start card surfaces preflight errors/fallback hints cleanly while keeping uninstalled CLIs greyed out ({pf_ui})")
        ctx2 = b.new_context(viewport={"width": 1440, "height": 900}, color_scheme="dark")
        pg2 = ctx2.new_page()
        pg2.goto(app.url)
        pg2.click(f'button.proj[data-proj="{toy}"]')
        pg2.wait_for_selector(QSEL, timeout=30000)
        pg2.wait_for_timeout(800)
        pg2.screenshot(path=str(out / "overview-dark.png"))

        if pg.evaluate("typeof loadExplorer") == "function":
            explorer_checks(pg, app, toy, fresh, out)
        if pg.evaluate("typeof loadSlides") == "function":
            slides_checks(pg, app, toy, out, b)
        if pg.evaluate("typeof loadChat") == "function":
            chat_checks(pg, app, toy, fresh, out)
        if pg.evaluate("typeof loadViz") == "function":
            viz_checks(pg, app, toy, out)
        if pg.evaluate("typeof loadCodeTree") == "function":
            code_checks(pg, app, toy, out)
        if pg.evaluate("typeof loadFeed") == "function":
            overview_checks(pg, app, toy, out)
        if pg.evaluate("typeof openRecordEditor") == "function":
            record_checks(pg, app, toy, fresh, out)
        if pg.locator("#snapshot-btn").count():
            snapshot_checks(pg, app, toy, out, b)
        if pg.evaluate("typeof renderContent") == "function":
            render_checks(pg, out)
        else:
            print("  (this version has no content renderer; skipped its checks)")
        if pg.locator("#learn-invite").count():
            history_invitation_checks(pg, app, out)
        long_history_checks(pg, app, fresh.parent / "long-history", out)
        experiment_chapter_checks(pg, app, fresh.parent / "investigations", out)
        narrow_record_checks(pg, app, fresh.parent / "many-goals", out)
        cached_comparison_checks(pg, app, fresh.parent / "cached-comparison")
        system_part_checks(pg, app, fresh.parent / "comparisons", out)
        task_record_checks(pg, app, fresh.parent / "one-goal")
        initialize_checks(pg, app, fresh.parent / "saved-first", out)
        if pg.locator("#recent").count():
            close_checks(pg, app, toy, fresh, out)   # last: it stops the toy's run
        check(not errors, "no errors in the page" + (": " + " | ".join(errors[:5]) if errors else ""))
        expected = [f for f in failed if f.startswith("404 ") and "/api/file?" in f]  # planted images that don't exist
        rest = [f for f in failed if f not in expected]
        check(not rest, "no failed requests" + (": " + " | ".join(rest[:6]) if rest else ""))
        check(not outside, "the page never contacts anything but the app" + (": " + " | ".join(outside[:4]) if outside else ""))
        b.close()


def memory_model_checks(pg, app, prior, out, log):
    writer = "#settings-memory [data-model-key=MEMORY_MODEL]"
    reviewer = "#settings-memory [data-model-key=MEMORY_REVIEW_MODEL]"
    def select_models():
        pg.select_option(writer, "codex:gpt-6.3-astra")
        pg.select_option("#settings-memory [data-effort-key=MEMORY_MODEL]", "medium")
        pg.select_option(reviewer, "claude:opus")
        pg.select_option("#settings-memory [data-effort-key=MEMORY_REVIEW_MODEL]", "max")

    before = app.get("/api/config")["values"]
    pg.click("#settings-btn")
    pg.wait_for_selector(writer)
    check(pg.input_value(writer) == "claude:opus" and pg.input_value(reviewer) == "agy:gemini-4-neon"
          and pg.input_value("#settings-memory [data-effort-key=MEMORY_MODEL]") == "high"
          and pg.input_value("#settings-memory [data-effort-key=MEMORY_REVIEW_MODEL]") == "high",
          "Memory shows separate Opus High and Gemini High defaults for summaries")
    pg.screenshot(path=str(out / "memory-models.png"))
    select_models()
    pg.click("#settings-cancel")
    check(app.get("/api/config")["values"] == before, "Cancel discards both Memory model and effort changes")
    pg.click("#settings-btn")
    select_models()
    pg.click("#settings-memory > details > summary")
    pg.select_option("#settings-memory .history-preview [data-model-key]", "Codex")
    pg.click("#settings-save")
    pg.wait_for_selector("#settings-dlg", state="hidden")
    saved = app.get("/api/config")["values"]
    check(saved["MEMORY_MODEL"] == "codex:gpt-6.3-astra@medium" and saved["MEMORY_REVIEW_MODEL"] == "claude:opus@max"
          and saved["PLAIN_REVIEW_MODEL"] == before["PLAIN_REVIEW_MODEL"],
          "Saving Memory choices preserves the Milestones reviewer")
    pg.click("#settings-btn")
    pg.click("#settings-memory > details > summary")
    pg.wait_for_selector("#history-start")
    check(pg.input_value(writer) == "codex:gpt-6.3-astra" and pg.input_value(reviewer) == "claude:opus"
          and pg.input_value("#settings-memory .history-preview [data-model-key]") == "claude:opus",
          "Saved summary choices survive reopening while the one-time history choice stays separate")
    pg.click("#settings-cancel")
    count = len(log.read_text().splitlines())
    with (prior / ".herdr-loop" / "NOTEBOOK.md").open("a") as f:
        f.write("\n## Next step\nCheck the baseline again.\n")
    pg.evaluate("() => loadMemory(true)")
    pg.wait_for_function("""() => document.querySelector("#mem-notebook")?.textContent.includes("Check the baseline again.")
                              && !wordingJobs.get(SEL)?.busy && document.querySelector("#mem-words-note").hidden""")
    calls = [json.loads(line) for line in log.read_text().splitlines()[count:]]
    check(not calls, "Editing only notebook prose avoids unnecessary model calls")


def memory_wording_checks(pg, prior, out):
    # Hold the request open while the reader compares both views, then let the fake models finish.
    pg.evaluate("""() => {
        const realPost = post, requests = [];
        const gate = new Promise(resolve => {
            window.releaseWords = () => {
                post = realPost;
                delete window.releaseWords;
                resolve();
                return requests;
            };
        });
        post = async (url, body) => {
            if (url === "/api/skills/words") {
                requests.push(body);
                await gate;
            }
            return realPost(url, body);
        };
    }""")
    root = prior / ".herdr-loop"
    lesson = dict(id="W1", type="warning", scope="project", scope_kind="project", sources=["run/t1/3"],
                  action="Match the administered dose across cohorts. Check the amount each group actually received "
                         "before comparing outcomes, even when the planned doses were identical.",
                  reason="Dose confounds the outcome.",
                  trigger="Before the comparison.", exception="When varying the dose.")
    bank = root / "skills/run/c1.json"
    bank.parent.mkdir(exist_ok=True)
    strategy = dict(lesson, id="S1", type="strategy", action="Compare a second sample.")
    entries = {"S1": strategy, "W1": lesson, "S2": dict(strategy, id="S2"), "W2": dict(lesson, id="W2")}
    bank.write_text(json.dumps(dict(version="run/c1", changes={}, entries=entries)))
    (root / "state.json").write_text(json.dumps(dict(skill_version="run/c1")))
    pg.click("#memory-refresh")
    def lesson_order():
        return pg.locator("#memory-bank .mem-card").evaluate_all("els => els.map(el => el.dataset.lesson)")
    expected = ["lesson/W1", "lesson/W2", "lesson/S1", "lesson/S2"]
    title = pg.locator("#memory-bank .mem-card-title").first
    title.wait_for()
    check(pg.inner_text("#memory-bank .mem-sec-head h3") == "Skill Bank"
          and pg.locator("#memory-bank .mem-kind").all_inner_texts() == ["Mistake to avoid"] * 2 + ["Method to reuse"] * 2,
          "The Skill Bank distinguishes mistakes to avoid from methods to reuse")
    check(lesson_order() == expected, "Plain groups mistakes before methods and preserves order within each group")
    check("Share skills with" in pg.inner_text("#v-memory .mem-mode-row")
          and "Share lessons with" not in pg.inner_text("#v-memory .mem-mode-row"),
          "Agent Skills uses 'Share skills with' wording")
    check("Writing plain wording" in pg.inner_text("#mem-words-note")
          and "Plain summaries are" not in pg.inner_text("#mem-words-note")
          and "Read exact lesson" not in pg.inner_text("#memory-bank")
          and all(lesson[k] in pg.inner_text("#memory-bank") for k in ("action", "trigger", "reason", "exception")),
          "Plain shows the entire skill inline while updating plain wording without confusing summary counts")
    check(title.evaluate("""el => el.scrollWidth <= el.clientWidth && el.scrollHeight <= el.clientHeight
                         && el.clientHeight > parseFloat(getComputedStyle(el).lineHeight)"""),
          "Long lesson text wraps onto multiple lines without clipping")
    pg.click("#mem-original")
    pg.wait_for_selector("#mem-original[aria-pressed=true]")
    check(lesson_order() == expected, "Original keeps the same mistakes-first order")
    check(lesson["action"] in pg.inner_text("#memory-bank") and lesson["reason"] in pg.inner_text("#memory-bank"),
          "Original shows the unabridged approved lesson")
    pg.click("#mem-plain")
    pg.wait_for_selector("#mem-plain[aria-pressed=true]")
    pg.screenshot(path=str(out / "memory-pending.png"))
    pending = pg.evaluate("() => window.releaseWords()")
    check(len(pending) == 1 and pending[0].get("op") != "stop",
          "Switching views does not cancel or duplicate the summary request")
    pg.wait_for_selector("#memory-bank .mem-card-title:has-text('Check that the two groups')")
    pg.wait_for_function("() => !wordingJobs.get(SEL)?.busy")
    check(lesson_order() == expected and list(json.loads(bank.read_text())["entries"]) == list(entries),
          "Summary completion preserves the display order and leaves the saved bank unchanged")
    check(lesson["action"] not in pg.inner_text("#memory-bank") and pg.is_hidden("#mem-words-note")
          and "When the amount itself is what you are testing." in pg.inner_text("#memory-bank"),
          "Plain replaces the full lesson with the complete checked explanation")
    pg.click("#mem-original")
    pg.wait_for_selector("#memory-bank .mem-card-title:has-text('Match the administered dose')")
    pg.click("#mem-plain")
    pg.wait_for_selector("#memory-bank .mem-card-title:has-text('Check that the two groups')")


def memory_scope_checks(pg, prior, out):
    root = prior / ".herdr-loop"
    pg.click("#mem-original")
    pg.wait_for_selector("#mem-original[aria-pressed=true]")
    row = dict(kind="step", run="run", team="t1", step=3, finalized=True, status="STEP_DONE",
               verdicts={"bugs": "CHANGES", "science": "OK"}, objections={"bugs": ["Leaked test labels"]})
    (root / "feed.jsonl").write_text(json.dumps(row) + "\n")
    base = dict(id="A", type="warning", scope="M1", mode="confirmation", audience="both", sources=["run/t1/3"],
                action="Check for exposed labels.", trigger="Before evaluation.", reason="Labels can leak.",
                exception="Skip this for synthetic labels.", tool=dict(path="tools/check.py", usage="python tools/check.py"))
    parent = dict(base, id="B", scope="project", scope_kind="project", audience="planner", builds_on=["A"],
                  action="Plan an independent check.",
                  dependency_hashes={"A": hashlib.sha256(json.dumps(base, sort_keys=True).encode()).hexdigest()})
    del parent["tool"]
    other = dict(parent, id="C", scope="M2", scope_kind="milestone", mode="exploration", builds_on=[])
    bank = dict(version="run/c2", changes={}, entries=dict(A=base, C=other, B=parent))
    (root / "skills/run/c2.json").write_text(json.dumps(bank))
    (root / "state.json").write_text(json.dumps(dict(skill_version="run/c2", teams={"t1": dict(active=True, milestone="M1")})))
    pg.evaluate("() => loadMemory(true)")
    body = pg.inner_text("#memory-bank")
    check(all(t in body for t in ("3 saved", "All skills (3)", "Project-wide", "Active workstreams",
                                   "Confirmation only", "Planner guidance only", "helper changed", "pauses 1 related skill"))
          and not pg.is_visible('[data-lesson="lesson/C"]'), "The active scopes show availability and suspension impact")
    skips = pg.evaluate("""() => skippedSkills({entries:{}, cap:48, capacity_skips:[11, 12],
        skipped:[{checkpoint:12, reason:'skill bank full'}, {checkpoint:13, reason:'Evidence missing'}]})""")
    check("2 proposals" in skips and "Review skipped proposals" in skips and "skill bank full" not in skips
          and "Evidence missing" in skips, "Old capacity skips are grouped separately from recent evidence problems")
    pg.fill("#skill-search", "M2")
    check(pg.locator(".mem-card:visible").count() == 1 and "Exploration only" in pg.inner_text('[data-lesson="lesson/C"]'),
          "Search reaches earlier milestones from Current work")
    pg.click('[data-skill-view="current"]')
    check(not pg.input_value("#skill-search") and pg.locator(".mem-card:visible").count() == 2,
          "Current work clears the search and restores the matching scopes")
    pg.click('[data-skill-view="all"]')
    pg.click('[data-lesson="lesson/A"] summary')
    pg.click('[data-lesson="lesson/B"] summary')
    check("tools/check.py" in pg.inner_text("#memory-bank") and "Builds on A" in pg.inner_text("#memory-bank")
          and "Exploration only" in pg.inner_text('[data-lesson="lesson/C"]'), "Details expose helper and dependencies on demand")
    pg.click('[data-skill="A"]')
    pg.wait_for_selector('[data-skill="A"][data-op="restore"]')
    check("supporting lesson changed" in pg.inner_text('[data-lesson="lesson/B"]')
          and pg.is_visible('[data-lesson="lesson/C"]'), "Suspending a child pauses its parent and preserves All skills")
    pg.screenshot(path=str(out / "memory-scopes.png"))
    pg.click('[data-skill="A"]')
    pg.wait_for_selector('[data-skill="A"][data-op="suspend"]')
    check("supporting lesson changed" not in pg.inner_text('[data-lesson="lesson/B"]'), "Restoring a child releases its parent")
    bank["entries"].update({f"old{i}": dict(other, id=f"old{i}", action=f"Investigate feature {i}.")
                            for i in range(60)})
    (root / "skills/run/c2.json").write_text(json.dumps(bank))
    pg.evaluate("() => loadMemory(true)")
    pg.click('[data-skill-view="all"]')
    pg.wait_for_selector('[data-sk-page="1"]')
    check(pg.locator(".mem-card").count() == 30, "A large library renders one page at a time")
    pg.click('[data-sk-page="1"]')
    pg.fill("#skill-search", "old59")
    check(pg.locator(".mem-card").count() == 1 and "feature 59" in pg.inner_text(".mem-card-title"),
          "Skill search considers entries beyond the current page")
    receipt = pg.evaluate("""() => offerSummary({step:3, team:'t1', offered:['S'],
        trials:{S:'Retest the comparator'}, messages:{S:{action:'Compare the methods.', scope:'M1'}},
        omitted:{W:'Did not fit the reading budget'}})""")
    check(all(s in receipt for s in ("Trial from M1", "Compare the methods.", "reading budget")),
          "Assignment history explains trial advice and omissions")
    folder = root / "checkpoints/c03"
    folder.mkdir(parents=True, exist_ok=True)
    draft = dict(base, id="new", action="Hold back labels until after training.")
    del draft["tool"]
    (folder / "skills-proposal.json").write_text(json.dumps(dict(base_version="run/c2", changes=[draft])))
    state = json.loads((root / "state.json").read_text())
    state["checkpoints"] = [dict(id=3, skill_version="run/c2", skill_error="skill bank full")]
    (root / "state.json").write_text(json.dumps(state))
    pg.evaluate("() => loadMemory(true)")
    pg.click("#memory-bank summary:has-text('Skipped changes')")
    pg.click("[data-recover-skills]")
    pg.wait_for_selector(".recovery-preview button")
    staged = root / "skills/recovered.json"
    check("Hold back labels" in pg.inner_text(".recovery-preview") and not staged.exists(),
          "Previewing skipped proposals is read-only")
    pg.evaluate("() => loadMemory(true)")
    pg.click(".recovery-preview button")
    pg.wait_for_function("() => document.body.innerText.includes('Drafts saved for the next full planner review')")
    check(len(json.loads(staged.read_text())["drafts"]) == 1 and json.loads((root / "skills/run/c2.json").read_text()) == bank,
          "A separate action stages suggestions without approving any lessons")


def history_invitation_checks(pg, app, out):
    prior = app.tmp / "p" / "prior"
    make_repo(prior, {"reports/trial.md": "One dose was unmatched.", "results/metrics.json": '{"n":3}',
                      "docs/sealed-results.md": "unavailable"})
    prior = Path(app.post("/api/projects/add", {"path": str(prior)})["path"])
    pg.evaluate("() => refreshAll()")
    pg.click(f'button.proj[data-proj="{prior}"]')
    pg.click("#tab-overview")
    pg.wait_for_selector("#learn-invite")
    pg.click("#learn-invite summary")
    text = pg.inner_text("#learn-invite")
    check("trial.md" in text and "metrics.json" in text and "sealed" not in text and
          not (prior / ".herdr-loop" / "skills").exists(), "Import previews eligible project sources before consent")
    check("all matching teams" in text and pg.input_value("#learn-invite [data-model-key]") == "claude:opus"
          and pg.input_value("#learn-invite [data-effort-key]") == "high",
          "Import previews automatic delivery and defaults to Claude Opus High")
    pg.screenshot(path=str(out / "history-invitation.png"))
    pg.select_option("#learn-invite [data-model-key]", "Codex")
    pg.click("#learn-invite [data-history=start]")
    pg.wait_for_selector("#v-memory[data-ready='1']:not([hidden])", timeout=15000)
    pg.wait_for_function("""async () => (await get('/api/skills/learn?repo=' + encodeURIComponent(SEL))).phase === 'complete'""")
    pg.wait_for_selector("#mem-history", state="hidden", timeout=15000)
    learned = prior / ".herdr-loop" / "skills" / "learned.json"
    check(json.loads(learned.read_text())["drafts"] and pg.input_value("#memory-mode") == "auto"
          and "No skills yet." in pg.inner_text("#memory-bank") and not pg.locator("#learn-drafts").count(),
          "After import, suggestions are saved for the planner and only approved lessons appear in Memory")
    call_log = app.tmp / "f" / "memory-calls.jsonl"
    calls = [json.loads(line) for line in call_log.read_text().splitlines()]
    check(calls[-1]["kind"] == "codex" and "history review" in calls[-1]["task"],
          "The selected model runs the import without extra summaries for hidden drafts")
    # The optional Settings action preserves a project’s learning mode and starts only on request.
    pg.click("#settings-btn")
    pg.click("#settings-memory > details > summary")
    pg.wait_for_selector("#history-start")
    pg.click("#settings-memory .history-preview summary")
    check("trial.md" in pg.inner_text("#settings-memory") and "sealed" not in pg.inner_text("#settings-memory")
          and pg.input_value("#settings-memory .history-preview [data-model-key]") == "claude:opus",
          "Settings previews the eligible sources again and keeps the default independent of the import override")
    pg.screenshot(path=str(out / "history-settings.png"))
    prior_drafts = learned.read_bytes()
    slow = app.tmp / "f" / "slow-history"
    slow.touch()
    pg.click("#history-start")
    pg.wait_for_selector("#settings-memory:has-text('Review started')")
    pg.click("#settings-cancel")
    pg.click("#learn-run:has-text('Cancel review')")
    pg.wait_for_selector("#learn-run:has-text('Resume review')")
    slow.unlink()
    pg.click("#learn-dismiss")
    pg.evaluate("() => loadMemory(true)")
    check(pg.is_hidden("#mem-history") and learned.read_bytes() == prior_drafts,
          "Dismissing a stopped reanalysis keeps the previous review and hides the reminder across refreshes")
    pg.click("#settings-btn")
    pg.click("#settings-memory > details > summary")
    pg.wait_for_selector("#history-start:has-text('Resume review')")
    pg.click("#history-start")
    pg.wait_for_selector("#settings-memory:has-text('Review started')")
    pg.click("#settings-cancel")
    pg.wait_for_function("""async () => (await get('/api/skills/learn?repo=' + encodeURIComponent(SEL))).phase === 'complete'""")
    pg.wait_for_selector("#mem-history", state="hidden", timeout=15000)
    check(pg.input_value("#memory-mode") == "auto" and not pg.is_visible("#learn-run"),
          "A completed reanalysis leaves sharing unchanged and removes progress controls")
    # Planner notebook & Working hypotheses render in Memory; Human constraints live under Project instructions on Command Center
    (prior / ".herdr-loop" / "NOTEBOOK.md").write_text(
        "# Notebook\n\n## Human constraints\n- [confirmation-only] Never touch held-out split Z before the final test.\n"
        "- [always] **Compute costs (`q42` — COPY INTO EVERY ACTIVE DIRECTIVE):**\n"
        "  - Cumulative overnight cap across all teams: $25.\n\n## Notes\nTesting notebook render.\n"
        "## Working hypotheses\nH1: input overhead. Test on cached inputs.\n\n"
        "| ID | Explanation & scope | Status | Evidence | Next distinguishing test |\n"
        "|---|---|---|---|---|\n"
        "| `H2` | **Expensive** reads | favored | `" + "long_path_" * 14 + "` | Compare A \\| B. |\n"
        "| H3 | Slow cleanup | weakened | step 12 | Repeat on cached inputs. |\n"
    )
    pg.click("#memory-refresh")
    pg.click("#mem-original")
    pg.wait_for_function("() => document.querySelector('#mem-notebook').textContent.includes('Testing notebook render')")
    check(not pg.locator("#mem-hypotheses").count() and not pg.is_visible("#mem-notebook")
          and pg.locator("#tab-memory").get_attribute("aria-selected") == "true",
          "Agent Skills has one collapsed notebook and no duplicate ledger")
    pg.click("#mem-nb-panel > summary")
    pg.click("#mem-plain")
    pg.wait_for_function("() => !wordingJobs.get(SEL)?.busy")
    check("Testing notebook render" in pg.inner_text("#mem-notebook") and "H1: input overhead" in pg.inner_text("#mem-notebook"),
          "Audit drawer preserves original notes and tentative hypotheses in either wording mode")
    # Project instructions render on Command Center (collapsed by default with count, scope badges, and exact wording)
    pg.click("#tab-overview")
    pg.wait_for_selector("#proj-inst-box > summary:has-text('2 active')", timeout=15000)
    check(not pg.locator("#proj-inst-box").evaluate("el => el.open")
          and "1 confirmation-only" in pg.inner_text("#proj-inst-box > summary"),
          "Project instructions starts collapsed by default with active and confirmation-only counts")
    pg.click("#proj-inst-box > summary")
    pg.wait_for_selector("#proj-inst-box .inst-item")
    inst_txt = pg.inner_text("#proj-inst-box")
    check("Spend at most $25" in inst_txt and "Keep split Z untouched" in inst_txt
          and "COPY INTO" not in inst_txt and "NOTEBOOK.md" in inst_txt
          and "Confirmation only" in inst_txt and "Always" in inst_txt,
          "Project instructions shows plain rules with Always / Confirmation only badges and hides bookkeeping")
    pg.click("#proj-inst-exact > summary")
    pg.evaluate("() => refreshProject()")
    pg.wait_for_timeout(200)
    check("Cumulative overnight cap" in pg.inner_text("#proj-inst-box")
          and pg.locator("#proj-inst-exact").evaluate("el => el.open")
          and "Never touch held-out split Z" in (prior / ".herdr-loop" / "NOTEBOOK.md").read_text(),
          "Read exact wording stays open across refreshes without mutating NOTEBOOK.md")
    pg.click("#proj-inst-exact > summary")
    open_workspace(pg, "memory")
    pg.wait_for_selector("#mem-notebook")
    pg.evaluate("""async () => {
        const data = await get('/api/skills?repo=' + encodeURIComponent(SEL));
        renderNotebookPanel({...data, words: {items: {}}});
    }""")
    check("Testing notebook render" in pg.inner_text("#mem-notebook"), "No summary is required to inspect the notebook")
    pg.evaluate(r"""() => renderNotebookPanel({words:{items:{}}, notebook:"## Working hypotheses\n- Test one"})""")
    check(pg.inner_text("#mem-notebook li") == "Test one", "A hypothesis-only notebook remains available as written")
    pg.evaluate('renderNotebookPanel({words:{items:{}}, notebook:""})')
    check(pg.is_hidden("#mem-nb-panel"), "An empty notebook has no drawer")
    pg.evaluate("() => loadMemory(true)")
    calls = [json.loads(line) for line in call_log.read_text().splitlines()]
    check(all(any(task in c["task"] and c["model"] == "opus" and c["effort"] == "high" for c in calls)
              for task in ("history review", "plain words")) and any("wording review" in c["task"] for c in calls),
          "The default review and instructions use Opus High with independent wording review")
    memory_model_checks(pg, app, prior, out, call_log)
    memory_wording_checks(pg, prior, out)
    # Exercise two adjacent approved lessons without promoting any of the import drafts.
    separated = pg.evaluate("""() => {
        const rows = document.querySelector("#memory-bank .mem-cards");
        const first = {id:"W1", type:"warning", action:"Give both groups the same amount.",
          reason:"Different amounts can change the result.", trigger:"Before comparing two methods.",
          exception:"When you are testing the amount itself.", scope:"project", sources:["run/t1/3"]};
        const second = {...first, id:"S2", type:"strategy", action:"Repeat the test with a second sample.",
          reason:"The original sample may be unusual.", trigger:"Before choosing the better method.",
          exception:"When you are still checking the test code."};
        const opts = {words:{items:{"lesson/W1":first, "lesson/S2":second}}};
        rows.innerHTML = memoryCardHtml(first, opts) + memoryCardHtml(second, opts);
        const [a,b] = rows.children;
        const tint = el => getComputedStyle(el).backgroundColor;
        const warning = tint(a), strategy = tint(b), sheet = tint(rows.closest(".mem-panel"));
        rows.append(a);
        const stable = tint(a) === warning && tint(b) === strategy;
        rows.prepend(a);
        return stable && warning !== strategy && [a,b].every(el =>
            ![sheet, "rgba(0, 0, 0, 0)"].includes(tint(el)) && parseFloat(getComputedStyle(el).borderTopWidth) > 0)
            && b.getBoundingClientRect().top - a.getBoundingClientRect().bottom >= 8
            && a.querySelector(".mem-kind").innerText === "Mistake to avoid"
            && b.querySelector(".mem-kind").innerText === "Method to reuse";
    }""")
    check(separated and not pg.is_visible(".mem-card .mem-source ul") and "When to skip it" in pg.inner_text("#memory-bank"),
          "Lesson colors follow their labels in either order, with contrasting gaps and borders")
    pg.screenshot(path=str(out / "memory-plain.png"))
    pg.locator(".mem-card .mem-source summary").first.click()
    check("Step 3" in pg.inner_text(".mem-card .mem-source") and "Entire project" in pg.inner_text(".mem-card .mem-source"),
          "Approved lesson evidence and scope are available on demand")
    memory_scope_checks(pg, prior, out)
    pg.click("#tab-overview")
    check(pg.is_hidden("#learn-invite") and not app.post("/api/skills/invite",
          {"repo": str(prior), "op": "check"}).get("offer"), "Processed projects keep their choices")


def initialize_checks(pg, app, repo, out):
    make_repo(repo, {"README.md": "# Existing research project\n"})
    repo = Path(app.post("/api/projects/add", {"path": str(repo)})["path"])
    pg.evaluate("() => refreshAll()")
    pg.click(f'button.proj[data-proj="{repo}"]')
    pg.wait_for_selector("#create-project")
    pg.fill("#kick", "Understand this dataset")
    pg.click("#create-project")
    pg.wait_for_selector('#v-overview:not([hidden]) .start-rec:has-text("Understand this dataset")')
    pg.wait_for_selector('#run-toggle[data-mode="start"]:enabled')
    branch = subprocess.check_output(["git", "branch", "--show-current"], cwd=repo, text=True).strip()
    check(branch.startswith("loop/") and "research/OBJECTIVE.md" not in subprocess.check_output(
          ["git", "ls-tree", "-r", "main"], cwd=repo, text=True), "Creation commits the objective on the selected branch")
    pg.reload()
    pg.wait_for_selector('#run-toggle[data-mode="start"]:enabled')
    state = repo / ".herdr-loop" / "state.json"
    check(not state.exists() and not pg.evaluate("ST.running") and pg.inner_text("#state") == "Ready to start"
          and pg.inner_text("#run-toggle") == "Start" and pg.is_disabled("#stop") and not pg.is_checked("#branch")
          and pg.input_value("#start-cadence") == "off" and not pg.input_value("#kick"),
          "Reopening lands on Command Center with no run, a single Start control and the selected branch")
    pg.screenshot(path=str(out / "objective-ready.png"))
    open_story_page(pg, "records")
    pg.click('#explorer [data-xsel="goals"]')
    pg.wait_for_selector('#explorer .xdetail h2')
    pg.screenshot(path=str(out / "objective-details.png"))
    check("Scientific objective" in pg.inner_text("#explorer .xdetail")
          and not pg.locator("#xp-ms-group").count()
          and not state.exists() and not (repo / "research/MILESTONES.md").exists(),
          "Reading the objective preserves the idle state and creates no milestone record")
    pg.click("#tab-overview")
    pg.fill("#kick", "Check the missing labels first.")
    pg.select_option("#start-cadence", "on")
    pg.click("#run-toggle")
    pg.wait_for_function("() => ST?.running && ST.state.checkin", timeout=30000)
    check(pg.inner_text("#run-toggle") == "Pause" and state.exists() and
          "missing labels" in (repo / ".herdr-loop/KICKOFF.md").read_text() and
          json.loads(state.read_text())["branch"] == branch,
          "Start launches the controller once with the requested cadence and note, on the existing project branch")


def history_outline_checks(pg):
    # Independent one-chapter arcs should disappear into their published eras.
    pg.evaluate("""() => {
        window.savedTimeline = tlData;
        const cs = timelineChapters().slice(-3);
        const arcs = cs.map((c,i) => ({title:'Arc '+i, chapters:[{...c, title:'Chapter '+i}]}));
        tlData = {...tlData, arcs, eras:[
            {id:'start', title:'Getting started', chapter_refs:[]},
            {id:'first', title:'Initial tests', chapter_refs:[cs[0].ref]},
            {id:'recent', title:'Follow-up tests', chapter_refs:[cs[1].ref,cs[2].ref]}
        ]};
        chooseChapter('');
    }""")
    try:
        nav = pg.locator("#tl-index")
        check(nav.locator(".tl-era [data-era] .xt").all_text_contents() ==
              ["Follow-up tests", "Initial tests", "Getting started"] and
              nav.locator("[data-chapter]:not([data-chapter=history]) .xt").all_text_contents() ==
              ["Chapter 1", "Chapter 2", "Chapter 0"] and not nav.locator("details").count(),
              "Eras contain each chapter once, with the newest era first and chapters in reading order")
        check(nav.locator(".tl-toggle").count() == 2 and
              nav.locator(".tl-chapters:visible [data-chapter] .xt").all_text_contents() ==
              ["Chapter 1", "Chapter 2"] and nav.evaluate("n => n.scrollWidth <= n.clientWidth"),
              "Only the current era opens automatically and empty eras have no disclosure")
        nav.locator(".tl-toggle").first.press("Enter")
        check(not nav.locator(".tl-chapters:visible").count() and pg.inner_text(".tl-reader h2") == "Chapter 2",
              "Collapsing an era preserves the current chapter")
        nav.locator("[data-era=first]").click()
        check(pg.inner_text(".tl-reader h2") == "Initial tests" and
              nav.locator(".tl-toggle").last.get_attribute("aria-expanded") == "true",
              "An era title opens the overview and reveals its chapters")
        nav.locator(".tl-chapters:visible [data-chapter]").click()
        check(pg.inner_text(".tl-reader h2") == nav.locator("[aria-current=page] .xt").inner_text() == "Chapter 0"
              and not pg.locator(".tl-arc-title").count(), "Sidebar and reader use one chapter title")
        pg.click(".tl-reader [data-era=first]")
        nav.locator("[data-chapter=history]").click()
        check(pg.locator(".tl-reader h3 button").all_text_contents() ==
              nav.locator("[data-era] .xt").all_text_contents(), "Project history follows the same era outline")
        pg.evaluate("() => { tlData.eras = []; chooseChapter(''); }")
        check(not nav.locator("details").count() and nav.locator("[data-chapter]").count() == 4,
              "Without eras, single chapters open directly")
    finally:
        pg.evaluate("() => { tlData = window.savedTimeline; delete window.savedTimeline; chooseChapter(''); }")


def long_history_checks(pg, app, repo, out):
    make_repo(repo, {"research/OBJECTIVE.md":"# Goal\nCheck a treatment on development data.\n"})
    state = repo / ".herdr-loop"
    state.mkdir(exist_ok=True)
    rows = [dict(run="first", step=i, t=i, team="t1" if i % 2 else "t2", kind="step", finalized=True,
                 summary=f"Tested treatment {i}.", verdicts={"science":"OK","bugs":"OK"}) for i in range(1, 651)]
    rows[0].update(summary="Tried an early shortcut.", verdicts={"science":"CHANGES","bugs":"OK"},
                   objections={"science":["The cinnamon baseline was omitted."]})
    title = ("Tested treatment 650 against a much simpler rule to learn whether both methods "
             "would still choose the same answer on the hardest examples")
    rows[-1].update(summary=title, record=["CLAIM_NEW: pending: Private draft"], results=["final"])
    (state / "feed.jsonl").write_text("".join(json.dumps(e)+"\n" for e in rows))
    (state / "steering.jsonl").write_text('{"prompt":"Private steering"}\n')
    (state / "results.jsonl").write_text(json.dumps(dict(id="final", step=650, run="first",
        team="t2", mode="exploration", split="dev", metrics={"accuracy":.70})) + "\n")
    repo = Path(app.post("/api/projects/add", {"path":str(repo)})["path"])
    pg.evaluate("() => refreshAll()")
    pg.click(f'button.proj[data-proj="{repo}"]')
    pg.click("#tab-overview")
    open_story(pg, "progress")
    pg.wait_for_selector(".tl-reader h2")
    pg.screenshot(path=str(out / "timeline-history.png"))
    check("treatment 650" in pg.inner_text(".tl-reader"), "Story opens at the latest chapter")
    check(pg.inner_text(".tl-reader h2") == title and pg.locator(".tl-reader h2").evaluate(
        "h => h.scrollHeight <= h.clientHeight + 1 && h.scrollWidth <= h.clientWidth + 1"),
        "Long Timeline titles wrap in full in the reading pane")
    history_outline_checks(pg)
    pg.click(".tl-reader [data-tl-history]")
    pg.wait_for_selector("#tl-from")
    pg.click("#dlg-ok")
    pg.wait_for_function("document.querySelector('#dlg-title').textContent.includes('Review this update')")
    check("model turns" in pg.inner_text("#dlg-body") and not (state/"plain.json").exists(),
          "Reading history shows scope and cost before starting a model")
    pg.click("#dlg-cancel")
    old = pg.evaluate("""pairedMeasures([1,2].map(i => ({primary_metric:'success', arm:'candidate '+i,
        metrics:{success:i, stable_count:3-i}, ranking_unknown:true})))""")
    check("Stable count" in old and "ranking" in old and "Required" not in old,
          "Older comparisons show both measures without inventing eligibility")
    pg.locator(".tl-reader [data-story-step]").last.press("Enter")
    pg.wait_for_selector('.tl-event.target [data-step-key="t2:650"] details[open]')
    check(pg.evaluate("document.activeElement.classList.contains('tl-event')"), "The requested source gets focus")
    pg.click('.tl-event.target [data-xexp="final"]')
    pg.wait_for_selector('.exp-card[data-exp="final"]')
    pg.click('.exp-card[data-exp="final"] [data-story-step]')
    pg.wait_for_selector('.tl-event.target [data-step-key="t2:650"] details[open]')
    pg.click('.tl-reader [data-xback]')
    pg.wait_for_selector('.exp-card[data-exp="final"]')
    pg.click('.xdetail [data-xback]')
    pg.wait_for_selector('.tl-event.target [data-step-key="t2:650"]')
    check("treatment 650" in pg.inner_text(".tl-event.target"), "Experiment and Story share one step and restore the reader")
    pg.click("#tl-catch")
    check("early shortcut" in pg.inner_text(".tl-reader"), "Catch up finds the first unread development")
    pg.click("[data-tl-read]")
    pg.click("#tl-latest")
    pg.click("#tl-catch")
    check("treatment 11" in pg.inner_text(".tl-reader"), "Jumping ahead preserves intervening unread work")
    open_story_page(pg, "activity")
    pg.wait_for_function("FD?.matching === 650 && !fdLoading")
    check(pg.locator("#feed .fe").count() == 60 and pg.locator('#feed [data-step-key="t2:650"]').is_visible(),
          "Activity opens the latest page of the run timeline cleanly")
    pg.click("#feed-more")
    pg.wait_for_selector("[data-feed-newer]")
    check(pg.locator("#feed .fe.step").first.get_attribute("data-step-key") == "t2:590",
          "Older moves one page without a repeated boundary")
    pg.click("[data-feed-newer]")
    pg.wait_for_selector('[data-step-key="t2:650"]')
    pg.fill("#f-query", "cinnamon")
    pg.wait_for_function("FD?.matching === 1")
    check(pg.is_visible('#feed [data-step-key="t1:1"]'), "Activity search reaches older reviewer explanations")
    pg.fill("#f-query", "")
    pg.click("#feed-filter")
    pg.select_option("#f-team", "t2")
    pg.wait_for_function("FD?.matching === 325")
    open_story_page(pg, "records")
    if not pg.is_visible("#chat"):
        pg.click("#chat-toggle")
    pg.locator('[data-xsel="goals"]').press("Enter")
    check("Scientific objective" in pg.inner_text(".xdetail") and pg.is_visible("#tab-story")
          and not pg.locator("#xp-ms-group").count(),
          "Objective-led projects show the goal beside Advisor without an empty milestone list")
    pg.click("#chat-close")
    pg.click("#search-btn")
    pg.fill("#search-q", "cinnamon")
    pg.locator('#search-res button.s-hit[data-stab="feed"]').first.click()
    pg.wait_for_selector('.tl-event.target [data-step-key="t1:1"] details[open]')
    check("cinnamon" in pg.inner_text('.tl-event.target') and
          pg.evaluate("document.activeElement.classList.contains('tl-event')"),
          "Search opens the exact Story objection beyond 500 events, even after filtering")
    open_story_page(pg, "activity")
    pg.wait_for_function("!fdLoading && document.querySelectorAll('#feed .fe').length > 0")
    if pg.is_visible("#feed-less"):
        pg.click("#feed-less")
    elif pg.is_visible("#feed-clear"):
        pg.click("#feed-clear")
    pg.wait_for_function("!fdLoading && document.querySelectorAll('#feed .fe').length===60")
    check(pg.locator('#feed [data-step-key="t2:650"]').count() == 1, "Latest returns to the live preview")
    saved = app.post("/api/snapshot", {"repo":str(repo),"op":"save"})
    dest = app.tmp / "home" / "Downloads" / saved["name"]
    sp = pg.context.browser.new_page()
    try:
        sp.goto(dest.as_uri())
        open_story(sp, "progress")
        sp.wait_for_selector(".tl-reader h2")
        sp.locator(".tl-reader [data-story-step]").last.click()
        sp.wait_for_selector('.tl-event.target [data-step-key="t2:650"]')
        check(not sp.locator("[data-tl-history]").count(), "Offline step inspection has no model controls")
        sp.click(".tl-reader [data-tl-experiments]")
        sp.wait_for_selector(".exp-card [data-story-step]")
        check(sp.inner_text(".exp-card [data-story-step]") == "Step 650" and not sp.locator(".exp-explain").count(),
              "Offline chapter links use the exported steps and omit Advisor actions")
        open_story_page(sp, "activity")
        sp.wait_for_selector("#feed .fe")
        check("latest 500" in sp.inner_text("#feed") and "Private" not in sp.inner_text("#feed"),
              "Long snapshots disclose the export window and omit private edits")
        sp.click("#feed-more")
        sp.wait_for_selector("#feed [data-feed-newer]")
        check(sp.locator("#feed .fe").count() == 60, "Shared history can also page backward and forward")
    finally:
        sp.close()



def experiment_chapter_checks(pg, app, repo, out):
    make_repo(repo, {"research/OBJECTIVE.md": "# Objective\nTest which cues predict a choice.\n"})
    state = repo / ".herdr-loop"
    (state / "slides").mkdir(parents=True)
    feed, runs = [], []
    for step in range(701, 713):
        data = dict(run="a", team="t1", step=step, mode="exploration", directive_kind="test", t=1800000000+step)
        rows = [dict(data, id=f"{step}-{method}-{arm}", arm=arm, is_baseline=arm=="baseline",
                     primary_metric="accuracy", metric_direction="higher", split="development",
                     comparison_group=f"{step}-{method}", metrics=dict(accuracy=score))
                for method in ("word order", "word frequency")
                for arm, score in [("baseline", .6), ("candidate", .72)]]
        runs.extend(rows)
        feed.append(dict(data, kind="step", finalized=True, verdicts=dict(bugs="OK", science="OK"),
                         results=[r["id"] for r in rows],
                         summary="Word order mattered more than frequency." if step > 710 else "The simplest rule was hard to beat."))
    for name, rows in [("results", runs), ("feed", feed)]:
        (state / (name+".jsonl")).write_text("".join(json.dumps(r)+"\n" for r in rows))
    (state/"slides"/"storyline.json").write_text(json.dumps(dict(eras=[
        dict(id="rules", title="Establishing a baseline", evidence=["result:701-word order-candidate"]),
        dict(id="cues", title="Understanding the cues", evidence=["result:712-word order-candidate"])])))
    repo = Path(app.post("/api/projects/add", {"path":str(repo)})["path"])
    pg.evaluate("() => refreshAll()")
    pg.click(f'button.proj[data-proj="{repo}"]')
    open_story(pg)
    pg.wait_for_selector(".tl-reader [data-tl-experiments]")
    check(pg.locator(".story-bar nav button").all_inner_texts() == ["Progress", "Capabilities", "Experiments", "Slides"],
          "Story houses the four reading views")
    pg.click(".tl-reader [data-tl-experiments]")
    pg.wait_for_selector(".exp-step-group")
    group = pg.locator(".exp-step-group").first
    header = group.locator(":scope > .exp-h")
    check(header.inner_text().split() == ["Step", "712", "Explain", "this", "experiment"]
          and group.locator("[data-story-step]").count() == 1
          and group.locator(".exp-sub-cmp").count() == group.locator(".exp-paired table").count() == 2
          and group.locator("[data-explain-exp]").count() == 1,
          "One linked step and one explanation action head a set of distinct tests")
    pg.screenshot(path=str(out / "experiment-chapter.png"))
    header.locator("[data-story-step]").click()
    pg.wait_for_selector('.tl-event.target [data-step-key="t1:712"]')
    pg.click(".tl-reader [data-xback]")
    pg.wait_for_selector("#experiment-index .tl-chapters .sel")
    check(pg.locator(".exp-step-group").count() == 2, "Returning from Progress restores the selected chapter")
    pg.click('[data-exp-scope="era:rules"]')
    pg.wait_for_function("xpExpMeta.scope === 'era:rules'")
    check(pg.locator(".exp-step-group").count() == 10 and "Step 712" not in pg.inner_text(".xdetail"),
          "A whole era filters the scientific comparisons")
    pg.click('[data-exp-scope=""]')
    pg.wait_for_function("xpExpMeta.scope === '' && !xpLoading")
    check(pg.locator(".exp-step-group").count() == 12, "All experiments restores the whole registry")
    pg.evaluate('() => {store.set("view:"+SEL, "evidence"); store.set("evMode:"+SEL, "experiments")}')
    pg.reload()
    pg.wait_for_selector("#st-experiments .exp-step-group")
    check(pg.is_visible("#experiment-index") and not pg.locator("#tab-evidence").count(),
          "Reopening the old Evidence tab restores Experiments in Story")
    old = pg.viewport_size
    pg.set_viewport_size({"width": 740, "height": 810})
    pg.click("#st-experiments .tl-contents")
    pg.locator("#experiment-index .tl-toggle").first.click()
    pg.evaluate("renderExplorer()")
    check(pg.locator("#experiment-index .tl-chapters .xi").first.is_visible(),
          "A refresh preserves the open chapter list on narrow screens")
    pg.set_viewport_size(old)


def narrow_record_checks(pg, app, repo, out):
    old = pg.viewport_size
    pg.set_viewport_size({"width":1280, "height":830})
    make_repo(repo, {"research/OBJECTIVE.md":"# Objective\nFind a faster method.\n",
                     "research/MILESTONES.md":"".join(
                         f"## M{i}: Measure approach {i}\n- Status: active\n- Objective: Test it.\n" for i in range(1,26))})
    history = repo / ".herdr-loop"
    history.mkdir(exist_ok=True)
    events, runs = [], []
    for step in range(1,8):
        data = dict(step=step, t=step, run="a", team="t1", milestone="M1", mode="exploration")
        ids = [f"run-{step}-a", f"run-{step}-b"]
        events.append(dict(data, kind="step", results=ids, finalized=True, verdicts=dict(bugs="OK",science="OK"),
                           summary="A simpler rule matched the full model on shorter sentences.\n\nThe change concerned word order."))
        runs.extend(dict(data, id=rid, metrics={"accuracy":.6}, notes="sample") for rid in ids)
    for filename, data in (("feed",events), ("results",runs)):
        (history / (filename + ".jsonl")).write_text("".join(json.dumps(e)+"\n" for e in data))
    repo = Path(app.post("/api/projects/add", {"path":str(repo)})["path"])
    pg.evaluate("() => refreshAll()")
    pg.click(f'button.proj[data-proj="{repo}"]')
    open_story_page(pg, "experiments")
    pg.wait_for_selector("#exp-q")
    if not pg.is_visible("#chat"):
        pg.click("#chat-toggle")
    pg.wait_for_selector("#chat:not([hidden]) .drawer-grip")
    grip = pg.locator("#chat .drawer-grip")
    grip.press("Enter")
    pg.wait_for_function("document.querySelector('#chat').clientWidth >= 398")
    pg.evaluate("document.fonts.ready")
    layout = pg.evaluate("""() => {
      const pane = document.querySelector(".xdetail");
      const row = [...document.querySelectorAll("[data-story-mode]")].map(el => el.offsetTop);
      return [pane.clientWidth, pane.scrollWidth, new Set(row).size, [...pane.querySelectorAll(".exp-group")].filter(
        e => e.getBoundingClientRect().bottom<=innerHeight).length];
    }""")
    check(layout[0] >= 600 and layout[0] == layout[1] and layout[2] == 1 and layout[3] >= 3,
          f"Advisor leaves one row of navigation and space for three comparisons ({layout})")
    pg.screenshot(path=str(out/"narrow-record.png"))
    toggle = pg.locator('[data-exp-toggle="exp-filters"]')
    check(not pg.is_visible("#exp-mode") and pg.is_visible("#exp-q") and pg.is_visible('[data-expf="key"]'),
          "Search and Key evidence stay in reach on a narrow record")
    toggle.press("Enter")
    pg.focus("#exp-mode")
    pg.select_option("#exp-mode", "exploration")
    pg.wait_for_function('document.getElementById("exp-mode").value === "exploration"')
    check(pg.evaluate("document.activeElement.id") == "exp-mode", "Filter selection keeps keyboard focus")
    toggle.press("Space")
    check(pg.is_hidden("#exp-mode") and "exploration" in pg.inner_text(".exp-applied"),
          "Applied filters remain visible when controls fold away")
    pg.fill("#exp-q", "run-4-a")
    pg.click("[data-full-group]")
    pg.wait_for_selector('[data-exp="run-4-a"]')
    pg.locator("[data-xback]").press("Enter")
    check(pg.input_value("#exp-q") == "run-4-a" and pg.evaluate("!!document.activeElement.dataset.fullGroup"),
          "Returning from a result restores filters and keyboard position")
    grip.press("End")
    open_story_page(pg, "records")
    pg.wait_for_function("document.querySelector('.xdetail').clientWidth < 510")
    if not pg.locator('#xp-ms-group').evaluate("d => d.open"):
        pg.locator('#xp-ms-group summary').click()
    pg.locator('[data-xsel="M25"]').press("Enter")
    check("M25" in pg.inner_text(".xdetail .xh") and
          pg.evaluate("document.querySelector('.xdetail').scrollWidth <= document.querySelector('.xdetail').clientWidth"),
          "A long Plan remains reachable at the widest drawer setting")
    grip.press("Enter")
    pg.click("#chat-close")
    pg.locator('[data-story-mode="experiments"]').press("Enter")
    check(pg.is_visible('[data-exp-toggle="exp-filters"]') and pg.input_value("#exp-q") == "run-4-a",
          "The wide record keeps Filters tidy without losing the search")
    pg.set_viewport_size(old)



def cached_comparison_checks(pg, app, repo):
    """An older arm can be in the chapter preview while absent from the first Evidence page."""
    make_repo(repo, {"research/OBJECTIVE.md": "# Objective\nCompare methods.\n",
                     "research/CAPABILITIES.md": "## C1: Measure accuracy\n- Idea: Compare accuracy.\n"})
    state = repo / ".herdr-loop"
    state.mkdir(exist_ok=True)
    rows = [dict(run="r", step=1, team="t1", mode="exploration", arm=arm, id=arm, metrics={"score": score},
                 primary_metric="score", metric_direction="max", comparison_group="older",
                 is_baseline=arm == "old-base") for arm, score in (("old-base", 9), ("old-arm", 10))]
    rows[1].update(capabilities=["C1"], command="run-test --arm", notes="Details of the older arm")
    (state / "directives").mkdir(exist_ok=True)
    (state / "directives/D1-t1.md").write_text("### In plain words\nDoes order matter?\n"
                                              "The earlier test left word order unexplained.\n")
    (state / "feed.jsonl").write_text(json.dumps(dict(
        run="r", step=1, team="t1", kind="step", finalized=True, t=1704110400, directive="D1",
        summary="A new ordering changed the score.", results=["old-arm","old-base"],
        verdicts={"science":"OK", "bugs":"OK"})) + "\n")
    rows.extend(dict(run="r", step=i, team="t1", id=f"later-{i}", metrics={"score": i}) for i in range(2, 36))
    (state / "results.jsonl").write_text("".join(json.dumps(r)+"\n" for r in rows))
    (state / "plain.json").write_text(json.dumps({"curated_links": [
        dict(part="C1", result="old-arm", test="Older test", why="Compare both methods.")]}))
    repo = Path(app.post("/api/projects/add", {"path":str(repo)})["path"])
    pg.evaluate("() => refreshAll()")
    pg.click(f'button.proj[data-proj="{repo}"]')
    open_story_page(pg)
    pg.wait_for_selector("[data-exp-more]")
    open_story(pg, "how")
    pg.click('.q-row[data-xpart="C1"]')
    pg.wait_for_selector('.part-curated [data-story-result="old-arm"]')
    check("Most recent progress made on" in pg.inner_text(".research") and
          "2024" in pg.inner_text(".part-curated"), "Capability and step dates refer to the published report")
    pg.click('.part-curated [data-xexp="old-arm"]')
    pg.wait_for_selector('.exp-group [data-exp-group]')
    pg.click('.exp-group [data-exp-group]')
    check(pg.locator('.exp-group [data-exp="old-base"]').count() == 1 and
          "run-test --arm" in pg.text_content('.exp-group [data-exp="old-arm"]'),
          "An earlier chapter link fetches the complete group and run details after visiting Experiments")
    pg.evaluate("document.querySelector('#chat-text').value = 'Unsent question'")
    pg.click('.exp-group [data-exp="old-arm"] [data-explain-exp]')
    pg.wait_for_selector('#chat-msgs [data-experiment-chart]', timeout=25000)
    about = pg.evaluate("CH.thread.msgs[0].about")
    check(about["id"] == "old-arm" and "old-base" in about["detail"] and "run-test" not in about["detail"]
          and pg.input_value("#chat-text") == "Unsent question",
          "Advisor explains the exact earlier arm in context without sending or clearing the draft")
    pg.click('#chat-msgs [data-experiment-chart]')
    pg.wait_for_selector("#vz-prompt")
    check("old-arm" in pg.input_value("#vz-prompt") and pg.evaluate("vzRef.id") == "old-arm",
          "Visualization is an editable experiment draft")
    pg.click("#chat-toggle")
    open_story(pg, "progress")
    pg.wait_for_selector(".tl-event")
    check("Does order matter?" in pg.inner_text(".tl-reader") and
          "earlier test left word order" in pg.inner_text(".tl-reader"),
          "Progress shows the original motivation before the editorial pass")


def system_part_checks(pg, app, repo, out):
    make_repo(repo, {"research/OBJECTIVE.md":"# Objective\nMeasure how much word order matters.\n",
                     "research/CAPABILITIES.md":"## C1: Compare methods\n- Status: partial\n- Idea: Test both methods.\n",
                     "research/knowledge.jsonl":json.dumps(dict(id="change", order=1, parent="",
                         capabilities=["C1"], question="Does order matter?", experiments=["candidate"],
                         key_results=["candidate"])) + "\n"})
    history = repo / ".herdr-loop"
    history.mkdir(exist_ok=True)
    events, rows = [], []
    for step, (rid, value) in enumerate([("baseline",.30), ("candidate",.85), ("disputed",.95), ("new",.99)], 1):
        data = dict(run="a", team="t1", step=step, t=step, mode="exploration")
        rows.append(dict(data, id=rid, metrics={"accuracy":value}, arm=rid.title(), comparison_group="similarity",
                         is_baseline=rid=="baseline", metric_direction="max", primary_metric="accuracy", split="practice"))
        if rid != "new":
            events.append(dict(data, kind="step", finalized=True, results=[rid],
                               verdicts=dict(bugs="OK", science="CHANGES" if rid == "disputed" else "OK"),
                               objections={"science":["The comparator is missing."]} if rid == "disputed" else {},
                               summary="## Summary\n- t1-coder tested word order."))
    for name, data in (("feed", events), ("results", rows)):
        (history / (name + ".jsonl")).write_text("".join(json.dumps(e)+"\n" for e in data))
    repo = Path(app.post("/api/projects/add", {"path":str(repo)})["path"])
    pg.evaluate("() => refreshAll()")
    pg.click(f'button.proj[data-proj="{repo}"]')
    open_story(pg, "how")
    pg.click('.q-row[data-xpart="C1"]')
    review = pg.locator(".part-comparison")
    part_txt = pg.inner_text(".research")
    check("Compare methods" in pg.inner_text(".research h2") and "Development" in review.inner_text()
          and "Current approach" in part_txt and "What we’ve learned" in part_txt and "What’s happening now" in part_txt
          and "development data" in part_txt and
          all(t in review.inner_text() for t in ("0.85", "0.3", "Challenged in review", "0.95", "Awaiting review", "0.99")),
          "System part shows 3-layer sections and a reviewed pair alongside its stronger disputed and unreviewed alternatives")
    pg.screenshot(path=str(out/"system-part.png"))
    review.locator("[data-story-result]").click()
    pg.wait_for_selector(".tl-event.target")
    check("Step 2" in pg.inner_text(".tl-event.target"), "A capability opens its actual evidence in the Timeline")
    pg.click(".tl-reader [data-xpart]")
    pg.wait_for_selector(".part-comparison")
    review.locator('[data-xexp="disputed"]').click()
    pg.wait_for_selector('[data-exp="disputed"]')
    check("comparator is missing" in pg.inner_text('[data-exp="disputed"]'),
          "A reader can open the strongest review objection from the part")
    pg.click("[data-xback]")
    check(review.is_visible() and pg.evaluate("document.activeElement.dataset.xexp") == "disputed",
          "The return path stays on the same comparison")
    fallback = pg.evaluate("""() => {
      const before = BR, previous = ST;
      try {
        BR = {brief:{t:3650000}, status:{text:"Team 1 is running a swap test.", controller:"running"}};
        ST = {running:true, state:{}};
        const first = statusPanelHtml();
        ST = {running:false};
        const second = statusPanelHtml();
        return [!first.includes("<time"), first.includes("swap test"),
                !second.includes("swap test"), second.includes("Nothing is running right now")];
      } finally { BR = before; ST = previous; }
    }""")
    check(all(fallback), "Currently running never borrows the Brief’s date or shows running text after a stop")


def task_record_checks(pg, app, repo):
    make_repo(repo, {"research/OBJECTIVE.md": "# Objective\n\nFind a faster configuration\n",
                     "research/MILESTONES.md": "# Goal\n\n## M1: Faster\n- Status: active\n- Kind: open-ended\n- Objective: Faster\n"})
    repo = Path(app.post("/api/projects/add", {"path": str(repo)})["path"])
    pg.evaluate("() => refreshAll()")
    pg.click(f'button.proj[data-proj="{repo}"]')
    open_story_page(pg, "records")
    pg.wait_for_selector("#explorer [data-reedit]")
    path = repo / "research" / "MILESTONES.md"
    old = path.read_text()
    if not pg.locator("#xp-ms-group[open]").count():
        pg.click("#xp-ms-group > summary")
    check(pg.locator("#explorer [data-xsel=M1]").is_visible() and "- Kind: open-ended" in old,
          "Legacy tasks display as history without rewriting the record")
    pg.click("#explorer [data-reedit]")
    pg.wait_for_selector("#re-goals")
    check(not pg.locator("#re-ms").count(), "No editor can overwrite an old milestone")
    pg.click("#re-cancel")
    pg.wait_for_function("() => !RE")
    check(path.read_text() == old, "Cancel preserves the legacy milestone")
    pg.click("#explorer [data-reedit]")
    pg.fill("#re-goals", "Cut latency on CPU")
    pg.click("#re-save")
    pg.wait_for_selector("#dlg[open]:has-text('Cut latency')")
    pg.click("#dlg-ok")
    pg.wait_for_function("() => !RE && XP?.on && XP.milestones.length === 1")
    check(path.read_text() == old and "Cut latency" in (path.parent / "OBJECTIVE.md").read_text(),
          "Updating the objective preserves historical records")
    (path.parent / "claims.jsonl").write_text(json.dumps(dict(id="speed", statement="Faster on CPU",
        status="proposed", milestone="", history=[], evidence=[])) + "\n")
    (path.parent / "findings.jsonl").write_text(json.dumps(dict(id="time", statement="CPU time matters",
        milestone="", claims=["speed"], history=[])) + "\n")
    pg.evaluate("() => loadExplorer(true)")
    pg.click("#explorer [data-xsel=unlinked]")
    pg.click('[data-open="claims:project"] > summary')
    pg.wait_for_selector('#explorer .claim[data-claim="speed"]')
    pg.click('[data-open="earlier:project"] > summary')
    pg.wait_for_selector("#explorer .finding:has-text('CPU time matters')")
    check(pg.locator("#explorer .plbar").is_visible() and path.read_text() == old,
          "Project-scoped claims and earlier findings are available alongside historical milestones")


def close_checks(pg, app: App, toy: Path, fresh: Path, out: Path) -> None:
    """× closes a project onto Recently closed, from where one click opens it again; a running project stops first."""
    listed = lambda: pg.locator(f'#projects button.proj[data-proj="{fresh}"]').count()
    pg.locator(f'#projects li:has(button.proj[data-proj="{fresh}"])').hover()
    pg.click(f'#projects [data-rm="{fresh}"]')
    pg.wait_for_function(f"() => !document.querySelector('#projects button.proj[data-proj=\"{fresh}\"]')", timeout=10000)
    check(pg.locator("#dlg[open]").count() == 0 and listed() == 0 and pg.locator("#recent").is_visible()
          and pg.locator(f'#recent [data-reopen="{fresh}"]').count() == 1,
          "× closes a project with no run at once, and it moves to Recently closed")
    pg.click("#recent > summary")
    pg.wait_for_timeout(200)
    pg.screenshot(path=str(out / "recently-closed.png"))
    pg.click(f'#recent [data-reopen="{fresh}"]')
    pg.wait_for_selector(f'#projects button.proj.sel[data-proj="{fresh}"]', timeout=10000)
    check(pg.locator("#recent").is_hidden(), "one click on it opens it again and takes it off Recently closed")
    # a running project: × asks, then the run stops after its current turns, and the list doesn't take it back meanwhile
    pg.locator(f'#projects li:has(button.proj[data-proj="{toy}"])').hover()
    pg.click(f'#projects [data-rm="{toy}"]')
    pg.wait_for_selector("#dlg[open]", timeout=5000)
    title = pg.locator("#dlg-title").inner_text()
    check(title == "Stop the run and close toy?" and pg.locator("#dlg-ok").inner_text() == "Stop and close",
          f"closing a running project asks first ({title!r})")
    pg.click("#dlg-ok")
    pg.wait_for_function(f"() => !document.querySelector('#projects button.proj[data-proj=\"{toy}\"]')", timeout=15000)
    log = toy / ".herdr-loop" / "logs" / "loop.log"
    stopped, back = False, False
    end = time.time() + 120
    while time.time() < end and not stopped:
        ov = app.get("/api/overview")
        back = back or any(x["path"] == str(toy) for x in ov["projects"])
        stopped = "stopped (stop requested)" in (log.read_text() if log.exists() else "")
        time.sleep(1)
    ov = app.get("/api/overview")
    check(stopped and not back and not any(x["path"] == str(toy) for x in ov["projects"])
          and [c["name"] for c in ov["closed"]] == ["toy"],
          f"its run stops, and it stays on Recently closed while that happens (stopped={stopped}, came back={back})")
    pg.click(f'#recent [data-reopen="{toy}"]')
    pg.wait_for_selector(f'#projects button.proj.sel[data-proj="{toy}"]', timeout=10000)
    pg.wait_for_function(f"() => document.querySelector('#projects button.proj[data-proj=\"{toy}\"] .ps')?.textContent.includes('Stopped')", timeout=15000)
    pg.wait_for_selector("#resume-btn", timeout=15000)
    check(pg.locator("#resume-btn").is_enabled(), "reopened, the stopped run is ready to resume")


QUESTION_FIXTURE = "".join(json.dumps(q) + "\n" for q in [
    dict(id="generalize", question="Does the method work on new examples?", parent="", order=1),
    dict(id="accuracy", question="How often is the baseline right?", parent="generalize", order=2,
         claims=["base-acc"], experiments=["exp-1"], milestones=["M1"])])


def snapshot_checks(pg, app: App, toy: Path, out: Path, browser) -> None:
    """Export a snapshot from the app, then open the file on its own, as whoever gets it would."""
    pg.click(f'button.proj[data-proj="{toy}"]')
    pg.click("#tab-overview")
    fixture = toy / "research" / "knowledge.jsonl"
    fixture.write_text(QUESTION_FIXTURE)
    pg.click("#snapshot-btn")
    pg.wait_for_selector("#dlg[open] #dlg-body:has-text('It includes')", timeout=60000)
    body = pg.locator("#dlg-body").inner_text()
    check("Timeline" in body and "milestones" in body and "visualization" in body and "slides" in body
          and "It leaves out" in body and "can't take it back" in body,
          f"Export snapshot says what the file includes and leaves out ({body[:300]!r})")
    pg.screenshot(path=str(out / "snapshot-dialog.png"))
    pg.click("#dlg-ok")
    pg.wait_for_selector("#dlg[open] #dlg-title:has-text('Snapshot saved')", timeout=30000)
    pg.click("#dlg-cancel")
    saved = sorted((app.tmp / "home" / "Downloads").glob("toy-snapshot-*.html"))
    check(len(saved) == 1, f"Save puts one file in Downloads ({[f.name for f in saved]})")
    if not saved:
        return
    again = app.post("/api/snapshot", {"repo": str(toy), "op": "save"})
    check(again.get("ok") and again.get("name", "").endswith("-2.html")
          and len(list((app.tmp / "home" / "Downloads").glob("toy-snapshot-*.html"))) == 2,
          f"saving again never overwrites the first file ({again})")
    fixture.unlink()
    doc = saved[0].read_text()
    packed = re.search(r'<script type="text/plain" id="snap-data">([^<]+)</script>', doc)
    text = doc + (gzip.decompress(base64.b64decode(packed.group(1))).decode() if packed else "")
    check(packed and "work/t1-coder-1.txt" in text and app.token not in text and str(toy) not in text
          and str(app.tmp / "home") not in text, "the file holds neither the app's token nor this computer's paths")
    check(saved[0].stat().st_size < 4_000_000, f"its data and big libraries are packed ({saved[0].stat().st_size} bytes)")
    markup = re.sub(r"<script\b[^>]*>.*?</script>", "<script></script>", doc, flags=re.S)  # the page, not its scripts' text
    check(not re.search(r'(src|href)="/', markup) and "url(fonts/" not in doc and markup.count("<script>") > 10,
          "every script, style, font and image is inside the file")

    ctx = browser.new_context(viewport={"width": 1440, "height": 900}, color_scheme="light")
    sp = ctx.new_page()
    errors, outside = [], []
    sp.on("pageerror", lambda e: errors.append(str(e)))
    sp.on("console", lambda m: errors.append(m.text) if m.type == "error" else None)
    sp.on("request", lambda r: outside.append(r.url) if not r.url.startswith(("file:", "data:", "about:", "blob:")) else None)
    sp.goto(saved[0].as_uri())
    sp.wait_for_selector("#briefing-slot .briefing", timeout=10000)
    snap_st = sp.locator("#briefing-slot .br-now").bounding_box()
    snap_br = sp.locator("#briefing-slot .briefing").bounding_box()
    check(snap_st and snap_br and snap_st["y"] >= snap_br["y"] and snap_st["y"] + snap_st["height"] <= snap_br["y"] + snap_br["height"] + 2
          and sp.locator("#briefing-slot .br-now .br-lead").is_visible() and not sp.locator("[data-status-refresh]").count(),
          "Currently running sits inside Project Brief without a refresh control in snapshots")
    sp.screenshot(path=str(out / "snapshot-overview.png"))
    check(sp.locator("#pname").inner_text() == "toy" and sp.locator("#state").inner_text() == "Read-only snapshot"
          and sp.locator("#sub").inner_text().startswith("taken "), "the snapshot opens on its own, saying what it is")
    hidden = ["aside #projects", "#tab-memory", "#tab-agents", "#tab-code", "#chat-toggle", "#planner-toggle", "#instr", "#controls-off", "#steer-wrap", "#dash", "#start", "#snapshot-btn"]
    check(not [h for h in hidden if sp.locator(h).first.is_visible()] and sp.locator("#tab-overview").is_visible()
          and sp.locator("#tab-story").is_visible() and not sp.locator("#tab-evidence").count()
          and sp.locator("#tab-viz").is_visible(),
          f"snapshot shows Overview, Story and Visualizations inline, and none of the app's private controls "
          f"({[h for h in hidden if sp.locator(h).first.is_visible()]})")
    open_story_page(sp, "activity")
    sp.wait_for_selector("#feed .fe", timeout=20000)
    if sp.is_visible("#feed-more"):
        sp.click("#feed-more")
    n_all = sp.locator("#feed .fe").count()
    sp.click("#feed-filter")
    sp.select_option("#f-kind", "checkpoints")
    sp.wait_for_function("n => document.querySelectorAll('#feed .fe').length < n", arg=n_all, timeout=5000)
    check(sp.locator("#feed .fe.step").count() == 0 and sp.locator("#feed .fe").count() > 0,
          "the feed's filters work in the snapshot")
    sp.click("#feed-checkpoints")
    sp.wait_for_selector('#feed-checkpoints[aria-pressed="false"]')
    check(sp.evaluate("post('/api/cmd', {cmd: 'stop'}).then(r => r.ok)") is False, "nothing in it can act")
    sp.click("#tab-overview")
    sp.wait_for_selector("#briefing-slot .term", timeout=10000)
    # Scrolling closes the popover. Finish scrolling back from the feed before hovering.
    term = sp.locator("#briefing-slot .term").first
    term.scroll_into_view_if_needed()
    sp.evaluate("new Promise(resolve => requestAnimationFrame(() => requestAnimationFrame(resolve)))")
    term.hover()
    sp.wait_for_selector("#term-pop:not([hidden])", timeout=5000)
    pop = sp.locator("#term-pop").inner_text()
    sp.evaluate("""() => { const n = document.querySelector('#briefing-slot .br-done .br-md') || document.querySelector('#briefing-slot .br-lead'); const r = document.createRange();
      r.selectNodeContents(n.querySelector('.term') || n); getSelection().removeAllRanges(); getSelection().addRange(r);
      n.dispatchEvent(new MouseEvent('mouseup', {bubbles: true})); }""")
    sp.wait_for_timeout(300)
    check(bool(pop.strip()) and sp.locator("#term-pop [data-ask-term]:visible, #explain-pill:visible").count() == 0,
          f"the glossary explains terms on hover, with no Ask Advisor or Explain ({pop[:60]!r})")
    sp.mouse.move(0, 0)
    sp.keyboard.press("Escape")

    open_story(sp, "how")
    sp.click('[data-xsel="research"]')
    sp.click('[data-open="all-questions"] > summary')
    sp.click('[data-open="all-questions"] .q-row[data-xquestion="generalize"]')
    check(sp.locator('.q-row[data-xquestion="accuracy"]').count() == 1
          and not sp.locator("[data-organize], [data-plain]").count(), "The snapshot keeps the read-only research outline")
    open_story_page(sp, "records")
    sp.click('[data-xsel="unlinked"]')
    sp.click('[data-open="claims:project"] > summary')
    claim = sp.locator('.claim[data-claim="base-acc"]')
    claim.locator("summary").click()
    sp.wait_for_selector('.claim[data-claim="base-acc"] [data-src]', timeout=5000)
    check(sp.locator(".xdetail .askit:visible, .xdetail [data-code]:visible, .xdetail [data-viz]:visible, [data-reedit]:visible").count() == 0,
          "the Explorer has no Ask, Code, Visualize or Edit buttons")
    if pg.evaluate("typeof plainBar") == "function":
        check(sp.locator(".plbar, [data-plain], .pl-toggle, [data-xplain]").count() == 0
              and any(t.startswith("In plain words") for t in sp.locator(".cstate").all_inner_texts()),
              "the snapshot's Explorer shows plain summaries with no Original toggle and nothing to write or stop")
    srcs = claim.locator("[data-src]")
    for i in range(srcs.count()):
        if srcs.nth(i).inner_text() == "file" or ".txt" in (srcs.nth(i).get_attribute("title") or ""):
            srcs.nth(i).click()
            break
    sp.locator(".x-inline [data-preview-file]").first.click()
    sp.wait_for_selector("#dlg[open] .prev-code", timeout=5000)
    check(sp.locator("#dlg-title").inner_text().startswith("work/") and sp.locator("#dlg .prev-code").inner_text().strip() != "",
          f"a file the record points to opens as a preview ({sp.locator('#dlg-title').inner_text()!r})")
    sp.click("#dlg-ok")
    sp.screenshot(path=str(out / "snapshot-explorer.png"))

    open_story(sp, "slides")
    sp.wait_for_selector(".sl .dpage", timeout=20000)
    sp.click(".sli:has-text('The numbers')")
    sp.wait_for_function("() => { const i = document.querySelector('.dpage img'); return i && i.complete && i.naturalWidth > 0 }",
                         timeout=10000)
    check(sp.locator("#sl-ver option").count() >= 2, "the slides show, with their figure and every version")
    sp.screenshot(path=str(out / "snapshot-slides.png"))

    open_workspace(sp, "viz")
    sp.click("[data-vz-sel]:has-text('Experiment accuracy comparison')")
    sp.wait_for_selector("#vz-stage iframe.viz-frame", timeout=10000)
    sp.frame_locator("#vz-stage iframe.viz-frame").locator("#viz-plot .main-svg").first.wait_for(timeout=20000)
    check(sp.locator(".vz-acts button:visible, #vz-new:visible").count() == 0 and sp.locator("#vz-ver option").count() == 2,
          "a chart draws inside the file, with its versions and no Refine, Delete or New buttons")
    sp.select_option("#vz-ver", sp.locator("#vz-ver option").nth(1).get_attribute("value"))
    sp.wait_for_function("() => !(document.querySelector('.vz-head h2') || {}).textContent.includes('refined')", timeout=10000)
    sp.frame_locator("#vz-stage iframe.viz-frame").locator("#viz-plot .main-svg").first.wait_for(timeout=20000)
    check(True, "and its earlier version draws too")
    sp.screenshot(path=str(out / "snapshot-viz.png"))
    sp.reload()
    sp.wait_for_selector("#vz-stage iframe.viz-frame", timeout=10000)
    check(True, "a reload comes back to the same tab")
    check(not errors, "no errors in the snapshot" + (": " + " | ".join(errors[:5]) if errors else ""))
    check(not outside, "the snapshot never reaches the network" + (": " + " | ".join(outside[:4]) if outside else ""))
    ctx.close()


def render_checks(pg, out: Path) -> None:
    pg.evaluate("""(src) => { const d = document.createElement('div'); d.id = 'rtest'; d.className = 'prose';
        d.style.cssText = 'position:fixed;inset:20px;z-index:99;overflow:auto;background:var(--sheet);padding:20px';
        d.innerHTML = md(src, {base: 'results/'}); document.body.appendChild(d); }""", RENDER_SAMPLE)
    pg.wait_for_selector("#rtest svg[id^='mmd']", timeout=20000)
    pg.wait_for_timeout(300)
    pg.screenshot(path=str(out / "render.png"))
    r = pg.evaluate("""() => { const d = document.getElementById('rtest'); return {
        inlineMath: d.querySelectorAll('.katex').length, display: d.querySelectorAll('.katex-display').length,
        table: d.querySelectorAll('table td').length, callout: d.querySelectorAll('.callout.note').length,
        mermaid: d.querySelectorAll('svg[id^="mmd"]').length, img: (d.querySelector('img') || {}).src || '',
        ol: d.querySelectorAll('ol > li').length, nested: d.querySelectorAll('ol ul li').length,
        codeDollar: (d.querySelector('code') || {}).textContent || '',
        link: (d.querySelector('a[href^="https"]') || {}).target || '',
        dollars: d.textContent.includes('$5 or $6')}; }""")
    check(r["inlineMath"] >= 2 and r["display"] == 1, f"math renders (inline {r['inlineMath']}, display {r['display']})")
    check(r["dollars"], "prices like $5 or $6 stay plain text")
    check(r["table"] == 6, "tables render")
    check(r["callout"] == 1, "a [!NOTE] callout renders")
    check(r["mermaid"] == 1, "a Mermaid diagram renders")
    check("/api/file?" in r["img"] and "results%2Ffigs%2Fplot.png" in r["img"],
          "a relative image loads from the project, relative to the document")
    check(r["ol"] == 2 and r["nested"] == 1, "numbered and nested lists")
    check(r["codeDollar"] == "code with $dollars$", "no math inside code")
    check(r["link"] == "_blank", "web links open outside the app")
    pg.evaluate("document.getElementById('rtest').remove()")

    for i, bad in enumerate(PLANTED):
        pg.evaluate("""(src) => { const d = document.createElement('div'); d.className = 'prose planted';
            d.innerHTML = md(src); document.body.appendChild(d); }""", bad)
    pg.wait_for_timeout(2500)  # let images fail and Mermaid render
    r = pg.evaluate("""() => { const all = [...document.querySelectorAll('.planted, .planted *')];
        return {pwned: window.__pwned === undefined ? null : window.__pwned,
            handlers: all.filter(e => [...e.attributes].some(a => /^on/i.test(a.name))).length,
            js: all.filter(e => [...e.attributes].some(a => /javascript:/i.test(a.value))).length,
            bad: document.querySelectorAll('.planted :is(script,iframe,form,button,input), .planted style:not(.mmd svg style)').length,
            styled: all.filter(e => e.closest('.katex, .mmd') === null && e.hasAttribute('style')).length,
            clobber: document.querySelectorAll('#msg').length,
            remote: document.querySelectorAll('.planted img[src^="https://tracker"]').length,
            hidden: getComputedStyle(document.body).display}; }""")
    check(r["pwned"] is None, f"no planted script ran (got {r['pwned']})")
    check(r["handlers"] == 0 and r["js"] == 0, "no event handlers or javascript: links survive")
    check(r["bad"] == 0, "no scripts, frames, forms, buttons or style sheets survive")
    check(r["styled"] == 0 and r["hidden"] != "none", "agent content can't restyle the page")
    check(r["clobber"] == 1, "agent content can't take over the page's element ids")
    check(r["remote"] == 0, "remote images aren't loaded")

    # the same attacks in an HTML slide deck, which keeps more (SVG, its kit's classes, two style values) than Markdown
    pg.evaluate("""(src) => { const sl = deckSlides(src), box = document.createElement('div'); box.className = 'planted-deck';
        box.dataset.firstId = (sl[0] && sl[0].id) || '';
        box.style.width = '600px'; document.body.appendChild(box);
        for (const x of sl) { const st = deckStage(x, {repo: '', n: 1, total: 1, foot: ''}); box.appendChild(st); deckShow(st); } }""",
                PLANTED_DECK)
    pg.wait_for_timeout(1500)
    r = pg.evaluate("""() => { const all = [...document.querySelectorAll('.planted-deck .dbody *')];
        const ours = /^(k-[\\w-]+|math|display|katex[\\w-]*|xlink|file|img-off|m[a-z]+|[a-z]+(-[a-z]+)*)$/;
        return {pwned: window.__pwned === undefined ? null : window.__pwned,
            handlers: all.filter(e => [...e.attributes].some(a => /^on/i.test(a.name))).length,
            js: all.filter(e => [...e.attributes].some(a => /javascript:/i.test(a.value))).length,
            bad: document.querySelectorAll('.planted-deck :is(script,iframe,form,button,input,style,foreignObject,use,image,animate,set)').length,
            styled: all.filter(e => e.closest('.katex') === null && e.hasAttribute('style')
                && !/^(\\s*--[vt]\\s*:\\s*[\\d.]+%\\s*;?)*$/.test(e.getAttribute('style'))).length,
            fixed: all.filter(e => getComputedStyle(e).position === 'fixed').length,
            foreign: all.filter(e => e.closest('.katex') === null && [...e.classList].some(c => !c.startsWith('k-') && !['math', 'display', 'xlink', 'file', 'img-off'].includes(c))).length,
            kit: document.querySelectorAll('.planted-deck .k-card.k-teal').length,
            pedKit: document.querySelectorAll('.planted-deck .k-poe.k-surprise.k-traj').length,
            secTag: (document.querySelector('.planted-deck .dsec-tag') || {}).textContent || '',
            slideId: (document.querySelector('.planted-deck') || {dataset: {}}).dataset.firstId || '',
            divSlide: document.querySelectorAll('.planted-deck .dpage.divider.div-teal').length,
            evilAttr: document.querySelectorAll('.planted-deck [data-evil]').length,
            marker: (document.querySelector('.planted-deck line') || {getAttribute: () => ''}).getAttribute('marker-end'),
            markerId: (document.querySelector('.planted-deck marker') || {id: ''}).id,
            clobber: document.querySelectorAll('#msg').length,
            remote: document.querySelectorAll('.planted-deck img[src^="https://tracker"]').length,
            hidden: getComputedStyle(document.body).display}; }""")
    check(r["pwned"] is None, f"no script planted in a deck ran (got {r['pwned']})")
    check(r["handlers"] == 0 and r["js"] == 0, "a deck keeps no event handlers or javascript: links")
    check(r["bad"] == 0, "a deck keeps no scripts, frames, forms, style sheets or active SVG")
    check(r["styled"] == 0 and r["fixed"] == 0 and r["hidden"] != "none", "a deck can't restyle or cover the page")
    check(r["foreign"] == 0 and r["kit"] == 1 and r["pedKit"] == 1,
          "a deck keeps only its kit's classes (including poe/surprise/traj), prefixed so the page's own don't apply")
    check(r["secTag"] == "Technical Explanations" and r["divSlide"] == 1 and r["evilAttr"] == 0
          and r["slideId"] == "bad_idscriptx",
          f"a deck preserves data-section categories, sanitizes data-slide-id, and strips arbitrary data-* attrs ({r['secTag']!r}, id={r['slideId']!r})")
    check(r["marker"] == "url(#user-content-arr)" and r["markerId"] == "user-content-arr",
          "a drawing's marker still points at its own (prefixed) id")
    check(r["clobber"] == 1 and r["remote"] == 0, "a deck can't take over the page's ids or load remote images")
    pg.evaluate("document.querySelector('.planted-deck').remove()")


def api_checks(app: App, toy: Path) -> None:
    def fetch(path, token=True):
        url = f"http://127.0.0.1:{PORT}{path}" + (f"&t={app.token}" if token else "")
        try:
            with urllib.request.urlopen(url, timeout=10) as r:
                return r.status, r.headers, r.read()
        except urllib.error.HTTPError as e:
            return e.code, e.headers, b""
    q = "/api/file?repo=" + urllib.request.quote(str(toy)) + "&path="
    st, h, body = fetch(q + "figs/plot.png")
    check(st == 200 and h.get("Content-Type") == "image/png" and body.startswith(b"\x89PNG"), "a project image is served")
    check("sandbox" in (h.get("Content-Security-Policy") or ""), "files are served sandboxed")
    st, h, _ = fetch(q + "figs/evil.svg")
    check(st == 200 and "sandbox" in (h.get("Content-Security-Policy") or ""), "an SVG is served, sandboxed")
    check(fetch(q + "figs/plot.png", token=False)[0] == 403, "no token, no file")
    check(fetch(q + "../outside.png")[0] == 404, "no files outside the project")
    check(fetch(q + "README.md")[0] == 404, "only images")
    check(fetch(q + ".git/config")[0] == 404, "nothing from .git")
    os.symlink(app.tmp / "outside.png", toy / "figs" / "link.png")
    check(fetch(q + "figs/link.png")[0] == 404, "no links that lead outside the project")
    check(fetch("/web/../herdr_app.py?x=1", token=False)[0] == 404 and fetch("/vendor/../herdr_loop.py?x=1")[0] == 404,
          "the page's folders can't be escaped")
    st, h, _ = fetch("/vendor/katex/fonts/KaTeX_Main-Regular.woff2?x=1", token=False)
    check(st == 200 and h.get("Content-Type") == "font/woff2", "math fonts are served")
    other = "/api/file?repo=" + urllib.request.quote(str(app.tmp)) + "&path=outside.png"
    check(fetch(other)[0] in (400, 404), "only projects on the list")

    # /api/preview security & functionality (files, commits, traversal, .git, secrets)
    pq = "/api/preview?repo=" + urllib.request.quote(str(toy))
    st, _, body = fetch(pq + "&kind=file&ref=README.md")
    pj = json.loads(body) if st == 200 else {}
    check(st == 200 and pj.get("kind") == "file" and pj.get("markdown") and "Toy project" in pj.get("content", ""),
          "preview serves project text/markdown files")
    head_sha = subprocess.run(["git", "rev-parse", "HEAD"], cwd=toy, capture_output=True, text=True, check=True).stdout.strip()
    st, _, body = fetch(pq + f"&kind=commit&ref={head_sha}")
    cj = json.loads(body) if st == 200 else {}
    check(st == 200 and cj.get("kind") == "commit" and "patch" in cj, "preview serves git commit diffs")
    check(fetch(pq + "&kind=commit&ref=HEAD")[0] == 400, "preview commit endpoint accepts only hex SHAs")
    check(fetch(pq + "&kind=file&ref=../outside.png")[0] == 404, "preview blocks path traversal outside the project")
    check(fetch(pq + "&kind=file&ref=.git/config")[0] == 404, "preview blocks .git files")
    env_file = toy / ".env"
    env_file.write_text("API_KEY=secret\n")
    try:
        check(fetch(pq + "&kind=file&ref=.env")[0] == 403, "preview refuses .env secret files")
    finally:
        env_file.unlink(missing_ok=True)

    # /api/search & /api/briefing
    sr = app.get("/api/search?repo=" + urllib.request.quote(str(toy)) + "&q=baseline")
    kinds = {h.get("kind") for h in sr.get("hits", [])}
    check(sr.get("hits") and {"milestone", "claim"}.issubset(kinds),
          f"global search returns structured hits across the record ({kinds})")
    br = app.get("/api/briefing?repo=" + urllib.request.quote(str(toy)) + "&since=0")
    check(br.get("has_delta") and br.get("steps", 0) >= 4 and br.get("checkpoints", 0) >= 1,
          f"welcome-back briefing summarizes recent steps and checkpoints ({br.get('steps')}, {br.get('checkpoints')})")

    # /api/config (Mac-only safe config editor)
    cfg = app.get("/api/config")
    vals = cfg.get("values") or {}
    check("MAX_TEAMS" in vals and "TEAM_LOCAL_REPLAN" in vals, f"config API exposes editable settings ({sorted(vals)})")
    orig_mt = vals.get("MAX_TEAMS", 3)
    saved = app.post("/api/config", {"values": {"MAX_TEAMS": 2}})
    check(saved.get("ok") and app.get("/api/config")["values"]["MAX_TEAMS"] == 2,
          "config API updates herdr_loop_config.py safely")
    app.post("/api/config", {"values": {"MAX_TEAMS": orig_mt}})


GOALS = """# Scientific objective
## Question
Does the new loss $\\mathcal{L}_{new}$ beat the baseline on held-out data?
## What success looks like
- A clear, replicated improvement, or a clear negative result.
## Terms
- **held-out data**: examples kept aside during training so accuracy reflects generalization.
"""
MILESTONES = """# Milestones

## M1: A trustworthy baseline
- Status: planned
- Objective: Measure the baseline on held-out data.
- Done when:
  - held-out accuracy is reported with three seeds
  - the split is checked for leakage

## M2: An ablation
- Status: planned
- Objective: Find which part of the model matters.
- Done when: the ablation is run
"""
RULES = {
    "planner:c0": "PLAN:baseline|MODE:confirmation",
    "t1-coder:1": "RESULT:exp-1|EXTERNAL|CLAIM_NEW: project: base-acc: The baseline reaches $0.90$ held-out accuracy"
                  "|CLAIM_EVIDENCE: base-acc: exp-1: Three seeds reach 90% on held-out data"
                  "|CLAIM_EVIDENCE: base-acc: work/t1-coder-1.txt: The run log",
    "t1-science:1": "CLAIM_STATUS: base-acc: supported: the held-out split is clean",
    "t1-coder:2": "RESULT:exp-2|EXTERNAL|CLAIM_EVIDENCE: base-acc: exp-2: Three seeds reach 90% on held-out data"
                  "|CLAIM_NEW: project: split-clean: The test split shares no examples with training",
    "t1-science:2": "CLAIM_JSON:" + json.dumps([dict(do="CLAIM_STATUS", claim="base-acc", status="supported",
        why="the held-out split is clean, external registry times checked and independent rerun agrees", replication_ids=["exp-1", "exp-2"],
        external_registration_ids=["exp-1", "exp-2"])]),
    "planner:c1": "PLAN:baseline,ablation",
    "t2-coder:*": "CLAIM_NEW: project: abl-{step}: Removing the attention layer drops accuracy"
                  "|CLAIM_EVIDENCE: abl-{step}: work/t2-coder-{step}.txt: The ablation's log",
    "planner:c2": "PLAN:baseline,ablation",
    # steps are numbered across teams, and the run checkpoints every 3 steps: c02 is due when the first team has taken
    # 3 steps since c01 (at worst t1 takes 4, 6, 8 and t2 5, 7, 9, finishing its step), so the last step before c02 is
    # at most 9, and a question from step 10 on comes after c02
    **{f"t1-coder:{n}": "NEEDS_HUMAN: which benchmark should the baseline use?" for n in range(10, 20)},
}


def record_api_checks(app: App, toy: Path, fresh: Path) -> None:
    v = app.get("/api/record?repo=" + urllib.request.quote(str(toy)))
    b = v.get("claims", {}).get("base-acc", {})
    check(v.get("on") and [m["id"] for m in v["milestones"]] == ["M1", "M2"], "the record view lists the milestones")
    check(v["goals"].startswith("# Scientific objective") and (toy / "research" / "OBJECTIVE.md").exists()
          and not (toy / "research" / "GOALS.md").exists(), "the objective survives conversion and startup")
    check(b.get("status") == "supported"
          and {"pre-registered", "independently reviewed", "replicated"}.issubset(set(b.get("badges", []))),
          f"base-acc is supported with all three badges ({b.get('badges')})")
    exps = {e["id"]: e for e in v.get("experiments", [])}
    check({"exp-1", "exp-2"}.issubset(set(exps)) and exps["exp-1"].get("preregistered")
          and exps["exp-1"].get("mode") == "confirmation",
          f"record_view exposes structured experiments ({sorted(exps)})")
    check(any("held-out data" in t.get("term", "").lower() and t.get("example") == "" for t in v.get("terms", [])),
          f"record_view parses glossary terms ({v.get('terms')})")
    ev = {e["ref"]: e for e in b.get("evidence", [])}
    check(ev.get("exp-1", {}).get("result", {}).get("hypothesis") == "the new loss helps"
          and ev.get("work/t1-coder-1.txt", {}).get("exists"), "evidence carries the experiment's details and files")
    check(ev.get("exp-1", {}).get("shows") == "Three seeds reach 90% on held-out data", "and what each source shows")
    m1 = v["milestones"][0]
    subs = [s for s in v["subgoals"].values() if s["team"] == "t1"]
    check(sorted(s["status"] for s in subs) == ["active", "replaced", "replaced"] and all(s["objective"] for s in subs),
          f"two earlier directives, one in progress ({[s['status'] for s in subs]})")
    check(all(s.get("title") == "Get the baseline right" and s.get("summary") == "So the baseline result can be trusted."
              for s in subs), "each sub-goal has the planner's plain title and summary")
    check(not m1.get("now") and not m1.get("steps") and not b.get("milestone"),
          "new work does not advance an earlier milestone")
    check(any(s["team"] == "t2" for s in v["subgoals"].values()), "parallel assignments are recorded")
    o = b.get("origin") or [{}]
    check(o[0].get("title") == "Get the baseline right" and o[0].get("team") == "t1" and 1 in o[0].get("steps", []),
          f"base-acc knows the work it came from ({o})")
    check(not v["proposals"], "no staged roadmap proposals")
    check(app.get("/api/record?repo=" + urllib.request.quote(str(fresh))) == {"on": False, "candidates": ["MILESTONES.md", "README.md"]},
          "no record: no view, but the documents a record could be imported from")


QSEL = "#needs:not([hidden]) .q, #reqs .rq"  # the open question, before and after the requests center
NL = {"remind the planner": [{"do": "tell", "to": "planner", "text": "Keep the ablation small."}]}


def fake_calls(app: App) -> list:
    p = app.tmp / "f" / "calls.jsonl"
    return [json.loads(x) for x in p.read_text().splitlines()] if p.exists() else []


def check_slide_update(pg, repo, mode):
    root = Path(repo) / ".herdr-loop"
    deck = root / "slides" / "deck.html"
    def sections():
        return re.findall(r"<section\b.*?</section>", deck.read_text(), re.S)
    before = sections()
    count = pg.locator("#sl-ver option").count()
    with (root / "NOTEBOOK.md").open("a") as f:
        f.write("\nA new benchmark result is ready for the slides.\n")
    pg.wait_for_selector("#slides [data-slupdate].primary:enabled", timeout=12000)
    pg.click("#slides [data-slupdate]")
    pg.wait_for_function(f"() => document.querySelectorAll('#sl-ver option').length > {count}", timeout=60000)
    pg.wait_for_selector("#slides [data-slupdate]:disabled", timeout=10000)
    after = sections()
    changed = [a for a, b in zip(after, before) if a != b]
    check(len(before) == len(after) and len(changed) == 1 and "where-things-stand" in changed[0]
          and pg.locator("#slides [data-slupdate]").inner_text() == "Up to date",
          f"Update ({mode}) picks up new work, changes just the progress slide and disables itself")


def slides_checks(pg, app: App, toy: Path, out: Path, browser) -> None:
    pg.click(f'button.proj[data-proj="{toy}"]')
    open_story(pg, "slides")
    pg.wait_for_selector(".sl .dpage", timeout=60000)
    titles = pg.locator(".sli .slt").all_inner_texts()
    check(titles[:5] == ["The question", "How it works", "Where things stand", "The numbers", "Roadmap"],
          f"the deck's slides are listed ({titles})")
    sec_heads = pg.locator(".sllist .slsec-h").all_inner_texts()
    check([s.upper() for s in sec_heads] == ["MAIN STORY", "TECHNICAL EXPLANATIONS", "PROGRESS & EXPERIMENTS", "UPCOMING WORK"],
          f"the Slides sidebar groups slides under clear category headings ({sec_heads})")
    vers = pg.locator("#sl-ver option").count() - 1
    check(vers >= 2, f"each checkpoint made a version of the deck ({vers})")
    check(pg.locator(".sli:has-text('Where things stand') .slbadge").inner_text() == "changed",
          "the slide that changed in the latest version is marked")
    pg.click(".sli:has-text('The question')")
    check(pg.locator(".dpage .katex").count() == 1, "a slide renders math")
    pg.keyboard.press("ArrowRight")
    pg.wait_for_selector(".dpage svg line", state="attached", timeout=20000)
    check(pg.locator(".sli.sel .slt").inner_text() == "How it works"
          and pg.locator(".dpage .dsec-tag").inner_text().upper() == "TECHNICAL EXPLANATIONS"
          and pg.locator(".slnav-sec").inner_text().upper() == "TECHNICAL EXPLANATIONS",
          "the arrow keys move between slides, showing its category badge and drawing")
    pg.keyboard.press("ArrowRight")
    pg.keyboard.press("ArrowRight")
    pg.wait_for_function("() => { const i = document.querySelector('.dpage img'); return i && i.complete && i.naturalWidth > 0 }",
                         timeout=10000)
    check(pg.locator(".dpage table").count() == 1, "a slide shows a table, and a figure from the repository")
    pg.screenshot(path=str(out / "slides.png"))
    st_tag = pg.add_style_tag(content=".sllist{max-height:160px}")   # a list that scrolls: choosing a slide keeps its place
    pg.evaluate("() => { document.querySelector('.sllist').scrollTop = 40 }")
    top = pg.evaluate("() => document.querySelector('.sllist').scrollTop")
    seen = pg.evaluate("""() => { const l = document.querySelector('.sllist'), b = l.getBoundingClientRect();
      return [...l.querySelectorAll('.sli')].findIndex(x => { const r = x.getBoundingClientRect();
        return !x.classList.contains('sel') && r.top >= b.top && r.bottom <= b.bottom; }); }""")
    pg.locator(".sli").nth(seen).click()
    pg.wait_for_timeout(200)
    after = pg.evaluate("() => document.querySelector('.sllist').scrollTop")
    check(seen >= 0 and top > 0 and after == top, f"choosing a slide in a scrolled list keeps the list where it was ({seen}: {top}, {after})")
    st_tag.evaluate("el => el.remove()")
    check(not pg.locator("[data-ask]").count() and f"slide {seen+1} of" in pg.evaluate("chatLooking()"),
          "The main Advisor knows the selected slide without an extra button")
    pg.select_option("#sl-ver", "1")
    pg.wait_for_function("() => document.querySelector('#sl-ver').value === '1' && document.querySelector('.dpage')", timeout=10000)
    pg.click(".sli:has-text('Where things stand')")
    check("Update 1." in pg.locator(".dpage").inner_text(), "an earlier version of the deck can be shown")
    position = pg.evaluate("() => slIdx")
    # Visit the very same destination twice, leaving the first visit scrolled down.
    pg.click("[data-slresearch]")
    pg.wait_for_selector("#st-how:not([hidden]) [data-xback]")
    pg.evaluate("""() => {
        const box = document.querySelector('#explorer .xdetail');
        const spacer = document.createElement('div');
        spacer.style.height = '3000px'; box.append(spacer);
        box.scrollTop = 700;
        if (!box.scrollTop) throw Error("Missing initial scroll position");
        box.querySelector("[data-xback]").click();
    }""")
    pg.wait_for_function("() => inStorySlides() && !slLoading && !slDestination")
    pg.locator("#explorer .xdetail").evaluate("el => el.dataset.old = 'yes'")
    pg.click("[data-slresearch]")
    pg.wait_for_selector("#st-how:not([hidden]) .xdetail:not([data-old]) [data-xback]")
    check(pg.locator("#explorer .xdetail").evaluate("el => el.scrollTop") == 0,
          "Reopening the same research section from a slide starts at the top")
    pg.click("#st-how:not([hidden]) [data-xback]")
    pg.wait_for_function("() => inStorySlides() && !slLoading && !slDestination")
    check(pg.evaluate("() => [SL.v, slIdx]") == [1, position] and "Update 1." in pg.inner_text(".dpage"),
          "Research returns to the originating slide in an older deck")
    pg.select_option("#sl-ver", "0")
    pg.wait_for_function("() => document.querySelector('#sl-ver').value === '0'", timeout=10000)
    pg.click(".sli:has-text('Where things stand')")
    check(pg.locator("[data-slcmp]").is_visible() and pg.locator("[data-slexport]").is_visible(),
          "changed slide offers Compare with previous version and Export HTML")
    pg.click("[data-slcmp]")
    pg.wait_for_selector(".slcmp .sldiff-box, .sldiff-box", timeout=5000)
    check(pg.locator(".slcmp .slcmp-col").count() == 2 and pg.locator(".sldiff-box").is_visible(),
          "slide diff shows side-by-side comparison and text changes")
    pg.click("[data-slcmp]")
    # standalone single-file HTML export endpoint (default: Start here + Terms, no quiz; ?quiz=1 adds Check yourself)
    exp_url = f"http://127.0.0.1:{PORT}/api/slides/export?repo={urllib.request.quote(str(toy))}&t={app.token}"
    with urllib.request.urlopen(exp_url, timeout=10) as er:
        exp_cd, exp_html = er.headers.get("Content-Disposition") or "", er.read().decode("utf-8", errors="replace")
    check("attachment" in exp_cd and "<section class=\"slide\"" in exp_html and ".dpage" in exp_html
          and "Start here: what you will be able to answer" in exp_html
          and "Terms used in this deck" in exp_html and "Check yourself" not in exp_html,
          "standalone HTML slide export includes Start here and Terms used in this deck, omitting Check yourself by default")
    with urllib.request.urlopen(exp_url + "&quiz=1", timeout=10) as qer:
        q_html = qer.read().decode("utf-8", errors="replace")
    check("Check yourself" in q_html and "Check yourself: answers" in q_html,
          "export with ?quiz=1 appends the optional Check yourself retrieval-practice slides")
    pg.click('.dpage a.xlink[data-xclaim="base-acc"]')
    pg.wait_for_selector('#st-records:not([hidden]) .claim details[open] [data-challenge], #st-records:not([hidden]) .claim details[open] .trail',
                         timeout=10000)
    check(pg.locator('#explorer .claim[data-claim="base-acc"] details[open]').count() == 1, "a claim link in a slide opens the claim in Records")
    check("Return to Slides" in pg.inner_text("#explorer .q-back"),
          "An inline claim link offers the same return path as Explore in Capabilities")
    pg.click("#explorer .q-back")
    pg.wait_for_selector(".sl .dpage", timeout=10000)
    n0 = pg.locator("#sl-ver option").count()
    # Slides tab exposes inline Writer (REPORTER_MODEL) + Reviewer (SLIDES_REVIEW_MODEL) dropdowns and Regenerate button
    pg.click("#slides .slgen .writing-options > summary")
    pg.wait_for_selector("#slides .slgen select[data-model-key='REPORTER_MODEL']", timeout=10000)
    check(pg.locator("#slides .slgen select[data-model-key='SLIDES_REVIEW_MODEL']").count() == 1
          and pg.locator("#slides [data-slregen]").is_visible(),
          "Overview Slides toolbar includes Writer + Reviewer model pickers and Regenerate button")
    pg.select_option("#slides select[data-model-key='REPORTER_MODEL']", "claude:opus")
    pg.wait_for_selector("#slides select[data-effort-key='REPORTER_MODEL']", timeout=5000)
    pg.select_option("#slides select[data-effort-key='REPORTER_MODEL']", "high")
    pg.wait_for_function("() => !document.querySelector('#slides select[data-effort-key=\"REPORTER_MODEL\"]')?.disabled && document.querySelector('#slides select[data-effort-key=\"REPORTER_MODEL\"]')?.value === 'high'", timeout=5000)
    pg.select_option("#slides select[data-model-key='SLIDES_REVIEW_MODEL']", "codex:gpt-6.3-astra")
    pg.wait_for_selector("#slides select[data-effort-key='SLIDES_REVIEW_MODEL']", timeout=5000)
    pg.select_option("#slides select[data-effort-key='SLIDES_REVIEW_MODEL']", "high")
    pg.wait_for_function("() => !document.querySelector('#slides select[data-effort-key=\"SLIDES_REVIEW_MODEL\"]')?.disabled && document.querySelector('#slides select[data-effort-key=\"SLIDES_REVIEW_MODEL\"]')?.value === 'high'", timeout=5000)
    rev_file = app.tmp / "f" / "slides-review-calls.jsonl"
    cold_file = app.tmp / "f" / "slides-cold-read-calls.jsonl"
    rev_before = len(rev_file.read_text().splitlines()) if rev_file.exists() else 0
    cold_before = len(cold_file.read_text().splitlines()) if cold_file.exists() else 0
    pg.click("#slides [data-slregen]")
    pg.wait_for_function(f"() => document.querySelectorAll('#sl-ver option').length > {n0}", timeout=60000)
    # Verify running loop restarted the reporter with the newly selected model & effort AND ran blind cold-read + accuracy review
    rep_starts = [json.loads(x) for x in (app.tmp / "f" / "calls.jsonl").read_text().splitlines()
                  if '"cmd": "agent start"' in x and "-reporter" in x]
    rev_calls = [json.loads(x) for x in rev_file.read_text().splitlines()] if rev_file.exists() else []
    cold_calls = [json.loads(x) for x in cold_file.read_text().splitlines()] if cold_file.exists() else []
    check(bool(rep_starts) and "--kind" in rep_starts[-1]["args"]
          and rep_starts[-1]["args"][rep_starts[-1]["args"].index("--kind") + 1] == "claude"
          and "opus" in rep_starts[-1]["args"] and "high" in rep_starts[-1]["args"]
          and len(cold_calls) > cold_before and cold_calls[-1]["cwd"] != str(toy) and cold_calls[-1]["cwd_entries"] == []
          and len(rev_calls) > rev_before and rev_calls[-1]["kind"] == "codex"
          and rev_calls[-1]["model"] == "gpt-6.3-astra" and rev_calls[-1]["effort"] == "high"
          and rev_calls[-1].get("saw_cold_read") is True,
          f"Regenerate uses the selected Slides Writer, runs a blind cold read in an empty folder, and accuracy-reviews with the selected Slides Reviewer ({rep_starts[-1:]}, {cold_calls[-1:]}, {rev_calls[-1:]})")
    pg.select_option("#slides select[data-model-key='REPORTER_MODEL']", "")
    pg.wait_for_selector("#slides select[data-effort-key='REPORTER_MODEL']", state="detached", timeout=5000)
    pg.select_option("#slides select[data-model-key='SLIDES_REVIEW_MODEL']", "")
    pg.wait_for_selector("#slides select[data-effort-key='SLIDES_REVIEW_MODEL']", state="detached", timeout=5000)
    n1 = pg.locator("#sl-ver option").count()
    pg.click("[data-slask]")
    pg.fill("#dlg-input", "Add a slide that sums up the open questions.")
    pg.click("#dlg-ok")
    pg.wait_for_function(f"() => document.querySelectorAll('#sl-ver option').length > {n1}", timeout=60000)
    pg.wait_for_selector(".sli:has-text('Your request')", timeout=10000)
    pg.click(".sli:has-text('Your request')")
    check("sums up the open questions" in pg.locator(".dpage").inner_text()
          and "sums up the open questions" in pg.locator(".slchg").text_content(),
          "a change you ask for reaches the reporter, and the new version says what you asked")
    # A saved last-seen version from an older client should no longer add a banner or dots.
    pg.evaluate("repo => { store.set('slseen:' + repo, 1); renderSlides(); }", str(toy))
    check(pg.locator("#slides .sl-since, #slides [data-slseen], #slides .sli-dot").count() == 0
          and "Since version" not in pg.locator("#slides").inner_text()
          and pg.locator("#slides .slchg > summary").is_visible()
          and pg.locator("#sl-ver option").count() > 1,
          "Slides keeps version details available without the last-seen banner or dots")
    check_slide_update(pg, toy, "running loop")
    # Phase 4: Storyline ghost-deck view + clickable headline jump + Edit story modal
    pg.click('[data-slview="storyline"]')
    pg.wait_for_selector(".sl-storyline", timeout=5000)
    check(pg.locator(".sl-storyline .sl-st-sec").count() >= 1
          and pg.locator(".sl-storyline [data-slstory-edit]").is_visible()
          and pg.locator(".sl-storyline [data-slexport-quiz]").is_visible(),
          "Storyline view renders grouped headlines with Edit story and optional quiz export")
    pg.screenshot(path=str(out / "slides-storyline.png"))
    pg.locator(".sl-storyline .sl-st-link").last.click()
    pg.wait_for_selector(".sl .dpage", timeout=5000)
    check(pg.locator('[data-slview="slides"]').get_attribute("aria-pressed") == "true",
          "clicking a headline in Storyline view opens that slide directly")
    pg.click('[data-slview="storyline"]')
    pg.wait_for_selector(".sl-storyline [data-slstory-edit]", timeout=5000)
    pg.click("[data-slstory-edit]")
    pg.wait_for_selector("#story-dlg[open]", timeout=5000)
    orig_story_val = pg.locator("#story-text").input_value()
    pg.fill("#story-text", "## Readers\nOnly one heading.")
    pg.click("#story-save")
    pg.wait_for_selector("#story-err:not([hidden])", timeout=5000)
    check("Missing or empty section" in pg.locator("#story-err").inner_text() and pg.locator("#story-dlg").get_attribute("open") is not None,
          "Edit story refuses contracts with missing ## headings and shows an inline error")
    n_before_story = pg.locator("#sl-ver option").count()
    edited_val = orig_story_val.replace("## The main point\n", "## The main point\nEdited by human: ", 1)
    if "Edited by human:" not in edited_val:
        edited_val = orig_story_val + "\n"
    pg.fill("#story-text", edited_val)
    pg.click("#story-save")
    pg.wait_for_function("() => !document.querySelector('#story-dlg').open", timeout=10000)
    pg.wait_for_function(f"() => document.querySelectorAll('#sl-ver option').length > {n_before_story}", timeout=60000)
    st_saved = (toy / ".herdr-loop" / "slides" / "story.md").read_text()
    st_meta = json.loads((toy / ".herdr-loop" / "slides" / "story-state.json").read_text())
    check("Edited by human:" in st_saved and st_meta.get("human_edited") is True,
          f"saving Edit story writes story.md with human_edited=True and queues a fresh slides update ({st_meta})")
    pg.click('[data-slview="slides"]')
    pg.wait_for_selector(".sl .dpage", timeout=5000)
    # Phase 5: rendering HTML slides silently posts fit metrics to .herdr-loop/slides/fit.json
    pg.wait_for_function("() => true", timeout=2000)
    fit_p = toy / ".herdr-loop" / "slides" / "fit.json"
    t_fit = time.time() + 10
    while not fit_p.exists() and time.time() < t_fit:
        time.sleep(0.1)
    fit_data = json.loads(fit_p.read_text()) if fit_p.exists() else {}
    fit_vers = fit_data.get("versions") or {}
    check(bool(fit_vers) and any(isinstance(v, dict) and v for v in fit_vers.values()),
          f"rendering Overview Slides posts browser fit metrics to slides/fit.json ({fit_data})")
    open_workspace(pg, "agents")
    pg.wait_for_selector('#alist h3', timeout=10000)
    heads = pg.locator("#alist h3").all_inner_texts()
    am_texts = pg.locator("#alist .ag .am").all_inner_texts()
    check(pg.locator('.ag[data-agent="reporter"]').count() == 0
          and pg.locator('.ag[data-agent="plan-critic"]').count() == 0
          and heads.count("Planner") == 1
          and any(h.startswith("Team 1") for h in heads)
          and not any("t1" in h.lower() for h in heads),
          f"the Agents tab hides the background reporter and headless Plan Critic, and shows Team 1 / Team 2 cleanly ({heads})")
    check("Gemini 4 Neon (XHigh)" in am_texts and "GPT-6.3-Astra (High)" in am_texts
          and "Gemini 4 Neon (High)" in am_texts and "Claude Opus (XHigh)" in am_texts
          and "Gemini 4 Neon (XHigh)" in pg.locator("#tact").inner_text()
          and "turn" in pg.locator("#tact").inner_text(),
          f"the Agents tab lists the active model and quiet turn age for every agent ({am_texts}, header={pg.locator('#tact').inner_text()!r})")
    pg.screenshot(path=str(out / "agents.png"))
    open_story(pg, "slides")
    # the print view: every slide, diagrams drawn, then the print dialog
    pp = browser.new_page(viewport={"width": 1280, "height": 900})
    pp.add_init_script("window.print = () => { window.__printed = true; }")
    pp.goto(app.url + "&print=slides&repo=" + urllib.request.quote(str(toy), safe=""))
    pp.wait_for_function("() => window.__printed === true", timeout=30000)
    check(pp.locator("#print-deck .dpage").count() == len(pg.locator(".sli").all()) and
          pp.locator("#print-deck .dpage svg line").count() == 1 and pp.locator(".app").is_hidden(),
          "the print view has every slide, with its drawing, and nothing else")
    pp.screenshot(path=str(out / "slides-print.png"))
    pp.close()
    pg.click("#tab-overview")


PHONE_HOLDER = """
import os, signal, sys, time
sys.path.insert(0, sys.argv[1])
from sloop import phone
f = phone.take_lock("Sloop")
signal.signal(signal.SIGTERM, lambda *a: sys.exit(0))
phone.write_lock(f, {"pid": os.getpid(), "list": "Sloop", "ready": True})
time.sleep(120)
"""


def phone_checks(pg, app: App, out: Path) -> None:
    """The phone remote's on/off switch at the top of Settings. A running remote is a stand-in that holds the remote's
    lock, so the real Reminders app is never touched; switching it off really stops it."""
    sw = "() => { const t = document.querySelector('#phone-set [data-phone-toggle]'); return t && [t.checked, t.disabled]; }"
    settled = ("() => { const t = document.querySelector('#phone-set [data-phone-toggle]');"
               " return t && !t.checked && !document.querySelector('#phone-set .phone-busy'); }")
    mac = sys.platform == "darwin"
    pg.click("#settings-btn")
    pg.wait_for_selector("#settings-dlg[open] #phone-set [data-phone-toggle]", timeout=5000)
    first = pg.evaluate("() => document.querySelector('#settings-body .set-row strong')?.textContent")
    check(first == "Phone remote" and pg.evaluate(sw) == [False, not mac]
          and pg.locator("#phone-set button").count() == 0,
          f"Settings opens with the phone remote's switch on top, off ({first}, {pg.evaluate(sw)})")
    pg.click("#settings-cancel")
    holder = subprocess.Popen([sys.executable, "-c", PHONE_HOLDER, str(app.code)], env=app.env, cwd=app.tmp,
                              stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
    try:
        for _ in range(50):
            if app.get("/api/phone").get("state") == "on":
                break
            time.sleep(0.2)
        pg.click("#settings-btn")
        pg.wait_for_selector("#settings-dlg[open] #phone-set [data-phone-toggle]:checked", timeout=5000)
        check(pg.evaluate(sw) == [True, False] and "watching" not in pg.inner_text("#phone-set"),
              f"While the remote runs, the switch is on ({pg.evaluate(sw)})")
        pg.locator("#settings-dlg").screenshot(path=str(out / "settings-phone-on.png"))
        pg.click("#phone-set [data-phone-toggle]")
        pg.wait_for_function(settled, timeout=15000)
        check(pg.evaluate(sw) == [False, not mac] and holder.wait(timeout=10) is not None
              and app.get("/api/phone").get("state") == "off",
              f"Switching it off stops the running remote ({pg.evaluate(sw)})")
        pg.click("#settings-cancel")
        pg.wait_for_selector("#settings-dlg", state="hidden", timeout=5000)
    finally:
        if holder.poll() is None:
            holder.kill()


def chat_checks(pg, app: App, toy: Path, fresh: Path, out: Path) -> None:
    def set_advisor_model(model: str, effort: str = ""):
        pg.wait_for_selector("#chat-model-slot select[data-model-key='ADVISOR_MODEL']", timeout=10000)
        pg.select_option("#chat-model-slot select[data-model-key='ADVISOR_MODEL']", model)
        pg.wait_for_function(f"() => (document.querySelector('#chat-model-slot select[data-model-key=\"ADVISOR_MODEL\"]') || {{}}).value === {model!r}", timeout=10000)
        pg.wait_for_timeout(200)
        if effort:
            pg.wait_for_selector("#chat-model-slot select[data-effort-key='ADVISOR_MODEL']", timeout=5000)
            pg.select_option("#chat-model-slot select[data-effort-key='ADVISOR_MODEL']", effort)
            pg.wait_for_function(f"() => (document.querySelector('#chat-model-slot select[data-effort-key=\"ADVISOR_MODEL\"]') || {{}}).value === {effort!r}", timeout=5000)
            pg.wait_for_timeout(200)

    def ask(text, model=None, effort=""):
        n = pg.locator("#chat-msgs .cm:not(.me):not(.empty)").count()
        if model is not None:
            set_advisor_model(model, effort)
        pg.fill("#chat-text", text)
        pg.press("#chat-text", "Enter")
        pg.wait_for_function(f"() => document.querySelectorAll('#chat-msgs .cm:not(.me):not(.empty)').length > {n}"
                             " && !document.querySelector('#chat-msgs .thinking')", timeout=30000)
        return pg.locator("#chat-msgs .cm:not(.me):not(.empty)").last

    pg.click(f'button.proj[data-proj="{toy}"]')
    open_story(pg, "slides")
    pg.wait_for_selector(".sl .dpage", timeout=10000)
    pg.click(".sli:has-text('Where things stand')")
    pg.click("#chat-toggle")
    pg.wait_for_selector("#chat:not([hidden]) #chat-model-slot select[data-model-key='ADVISOR_MODEL']", timeout=10000)
    opt_vals = pg.locator("#chat-model-slot select[data-model-key='ADVISOR_MODEL'] option").evaluate_all("els => els.map(e => e.value)")
    agy_vals = [v for v in opt_vals if v.startswith("agy:")]
    check("claude:opus" in opt_vals and "codex:gpt-6.3-astra" in opt_vals
          and agy_vals == ["agy:gemini-4-neon", "agy:gemini-4-carbon"]
          and not any("claude" in v for v in agy_vals) and not any("orchestrator" in v for v in agy_vals),
          f"Model picker groups base models cleanly with Gemini-only Antigravity models ({opt_vals})")
    # Settings contains Memory, loop and swarm pickers. Other tab-specific controls stay inline.
    pg.click("#settings-btn")
    pg.wait_for_selector("#settings-dlg[open] .set-role-row select[data-model-key='CODER_MODEL']", timeout=5000)
    role_keys = pg.locator("#settings-dlg .set-role-row select[data-model-key]").evaluate_all("els => els.map(e => e.dataset.modelKey)")
    swarm_keys = [f"SWARM_EXPLORER_{i}_MODEL" for i in range(1, 7)] + ["SWARM_SYNTH_MODEL"]
    memory_keys = ["MEMORY_MODEL", "MEMORY_REVIEW_MODEL"]
    check(role_keys == memory_keys + ["PLANNER_MODEL", "CODER_MODEL", "BUGS_MODEL", "SCIENCE_MODEL", "PLAN_CRITIC_MODEL"] + swarm_keys
          and pg.locator("#settings-dlg [data-setk='PLAN_CRITIC_ENABLED']").count() == 1
          and pg.locator("#settings-dlg [data-setk='PLAN_CRITIC_TIMEOUT_SEC']").count() == 1
          and pg.locator("#settings-dlg [data-setk$='_MODEL']").count() == 0
          and pg.locator("#settings-dlg select[data-model-key='REPORTER_MODEL']").count() == 0
          and pg.locator("#settings-dlg select[data-model-key='SLIDES_REVIEW_MODEL']").count() == 0
          and pg.locator("#settings-dlg select[data-model-key='DATAVIZ_REVIEW_MODEL']").count() == 0
          and pg.locator("#settings-dlg select[data-model-key='BRIEFING_MODEL']").count() == 0
          and pg.locator("#settings-dlg select[data-model-key='ADVISOR_MODEL']").count() == 0
          and pg.locator("#settings-dlg [data-setk='PLANNER_COMPACT_CHECKPOINTS']").count() == 1
          and pg.locator("#settings-dlg [data-setk='PLANNER_RESET_CHECKPOINTS']").count() == 1
          and pg.locator("#settings-dlg [data-setk='CODER_COMPACT_TURNS']").count() == 1
          and pg.locator("#settings-dlg [data-setk='CODER_RESET_TURNS']").count() == 1
          and pg.locator("#settings-dlg [data-setk='REVIEWER_RESET_TURNS']").count() == 1
          and pg.locator("#settings-dlg [data-setk='DISK_WARN_FREE_GB']").count() == 1
          and pg.locator("#settings-dlg [data-setk='DISK_PAUSE_FREE_GB']").count() == 1
          and pg.locator("#settings-storage-btn").count() == 0,
          f"Settings includes Memory, loop and swarm models and disk guardrails, with no duplicate inline models ({role_keys})")
    # Verify boolean settings stack their bold title cleanly above the description text (never smashed inline)
    bool_ok = pg.evaluate("""() => {
      const rows = [...document.querySelectorAll('#settings-dlg .set-bool')];
      return rows.length > 0 && rows.every(r => {
        const s = r.querySelector('strong'), h = r.querySelector('.hint');
        if (!s || !h) return false;
        const sr = s.getBoundingClientRect(), hr = h.getBoundingClientRect();
        return hr.top >= sr.bottom - 1;
      });
    }""")
    check(bool_ok, "Settings boolean rows stack bold heading cleanly above its description text")
    side = pg.evaluate("""() => ['#settings-dlg', '#settings-body'].map(q => {
      const e = document.querySelector(q); return [getComputedStyle(e).overflowX, e.scrollWidth <= e.clientWidth]; })""")
    check(all(o == "hidden" and fits for o, fits in side), f"Settings never scrolls sideways ({side})")
    network = pg.locator("#settings-dlg [data-network-role='coder']")
    swarm_net = pg.locator("#settings-dlg [data-network-role='swarm']")
    net_url = "/api/config?repo=" + urllib.request.quote(str(toy))
    defaults = {"coder": True, "planner": True, "reviewer": False, "swarm": False}
    planner_net = pg.locator("#settings-dlg [data-network-role='planner']")
    minutes = pg.locator("#settings-dlg [data-setk='BRIEFING_STATUS_MIN']")
    check(minutes.input_value() == "15", "Current status defaults to a 15-minute refresh interval")
    check(network.get_attribute("data-network-repo") == str(toy)
          and pg.locator("#settings-dlg [data-network-role]").count() == 4
          and network.is_checked() and planner_net.is_checked()
          and pg.locator("#settings-dlg [data-network-role]:checked").count() == 2
          and "may still connect when off" in pg.inner_text("#settings-dlg"),
          "Settings enables only coder and planner networking by default and explains provider limits")
    network.uncheck()
    # Changing a role model in Settings updates its paired effort picker without saving on Cancel
    pg.select_option("#settings-dlg select[data-model-key='CODER_MODEL']", "claude:opus")
    pg.wait_for_selector("#settings-dlg select[data-effort-key='CODER_MODEL']", timeout=5000)
    pg.select_option("#settings-dlg select[data-effort-key='CODER_MODEL']", "high")
    pg.click("#settings-cancel")
    pg.wait_for_selector("#settings-dlg", state="hidden", timeout=5000)
    cfg_after_cancel = app.get("/api/config")
    check(app.get(net_url)["network"]["enabled"] == defaults, "Cancel keeps the network defaults")
    check(cfg_after_cancel.get("values", {}).get("CODER_MODEL", "") == "codex:gpt-6.3-astra@high",
          f"Cancelling Settings does not persist role model edits ({cfg_after_cancel.get('values', {}).get('CODER_MODEL')!r})")
    phone_checks(pg, app, out)
    # Re-open Settings, set Coder / Bug reviewer / Science reviewer models, screenshot, Save, verify, then reset
    pg.click("#settings-btn")
    pg.wait_for_selector("#settings-dlg[open] select[data-model-key='CODER_MODEL']", timeout=5000)
    pg.select_option("#settings-dlg select[data-model-key='CODER_MODEL']", "agy:gemini-4-neon")
    pg.wait_for_selector("#settings-dlg select[data-effort-key='CODER_MODEL']", timeout=5000)
    pg.select_option("#settings-dlg select[data-effort-key='CODER_MODEL']", "xhigh")
    pg.select_option("#settings-dlg select[data-model-key='BUGS_MODEL']", "codex:gpt-6.3-astra")
    pg.wait_for_selector("#settings-dlg select[data-effort-key='BUGS_MODEL']", timeout=5000)
    pg.select_option("#settings-dlg select[data-effort-key='BUGS_MODEL']", "high")
    pg.select_option("#settings-dlg select[data-model-key='SCIENCE_MODEL']", "claude:opus")
    pg.wait_for_selector("#settings-dlg select[data-effort-key='SCIENCE_MODEL']", timeout=5000)
    pg.select_option("#settings-dlg select[data-effort-key='SCIENCE_MODEL']", "max")
    terminals = pg.locator("#settings-dlg [data-setk='ADVISOR_TERMINALS']")
    check(terminals.is_checked(), "Advisor terminal excerpts start enabled")
    terminals.uncheck()
    planner_net.uncheck()
    swarm_net.check()
    minutes.fill("45")
    pg.screenshot(path=str(out / "settings.png"))
    pg.click("#settings-form button[type='submit']")
    pg.wait_for_selector("#settings-dlg", state="hidden", timeout=5000)
    cfg_saved = app.get("/api/config").get("values", {})
    check(cfg_saved.get("BRIEFING_STATUS_MIN") == 45, "Settings saves the separate status interval")
    fresh_url = "/api/config?repo=" + urllib.request.quote(str(fresh))
    check(cfg_saved.get("ADVISOR_TERMINALS") is False
          and app.get(fresh_url)["values"]["ADVISOR_TERMINALS"] is False,
          "Disabling Advisor terminal excerpts applies across projects")
    check(app.get(net_url)["network"]["enabled"] == dict(defaults, planner=False, swarm=True)
          and app.get(fresh_url)["network"]["enabled"] == defaults,
          "Saving network permissions affects only the selected roles and project")
    check(cfg_saved.get("CODER_MODEL") == "agy:gemini-4-neon@xhigh"
          and cfg_saved.get("BUGS_MODEL") == "codex:gpt-6.3-astra@high"
          and cfg_saved.get("SCIENCE_MODEL") == "claude:opus@max",
          f"Saving Settings persists Coder, Bug reviewer, and Science reviewer models ({cfg_saved})")
    # Reset role models back to defaults and open Storage Inspector from Settings
    app.post("/api/config", {"values": {
        "PLANNER_MODEL": "agy:gemini-4-neon@xhigh",
        "CODER_MODEL": "codex:gpt-6.3-astra@high",
        "BUGS_MODEL": "agy:gemini-4-neon@high",
        "SCIENCE_MODEL": "claude:opus@xhigh",
    }})
    # Swarm: a picker per explorer the swarm may have (following "Max explorers"), Auto saying what it stands for
    pg.click("#settings-btn")
    pg.wait_for_selector("#settings-dlg[open] select[data-model-key='SWARM_EXPLORER_1_MODEL']", timeout=5000)
    check(network.is_checked() and not planner_net.is_checked() and swarm_net.is_checked(),
          "network settings survive model and provider changes")
    terminals.check()
    network.uncheck()
    shown = lambda: pg.locator("#settings-dlg [data-swslot]:visible").count()
    n_before = shown()
    pg.fill("#settings-dlg [data-setk='SWARM_MAX_EXPLORERS']", "5")
    n_after = shown()
    auto1 = pg.locator("#settings-dlg select[data-model-key='SWARM_EXPLORER_1_MODEL'] option[value='']").inner_text()
    pg.select_option("#settings-dlg select[data-model-key='SWARM_EXPLORER_2_MODEL']", "claude:opus")
    pg.wait_for_selector("#settings-dlg select[data-effort-key='SWARM_EXPLORER_2_MODEL']", timeout=5000)
    pg.select_option("#settings-dlg select[data-effort-key='SWARM_EXPLORER_2_MODEL']", "high")
    pg.locator("#settings-dlg [data-swslot='1']").scroll_into_view_if_needed()
    pg.locator("#settings-dlg").screenshot(path=str(out / "settings-swarm.png"))
    pg.click("#settings-form button[type='submit']")
    pg.wait_for_selector("#settings-dlg", state="hidden", timeout=5000)
    sw_saved = app.get("/api/config").get("values", {})
    check(app.get(net_url)["network"]["enabled"] == dict(defaults, coder=False, planner=False, swarm=True),
          "Revoking coder access preserves the planner and swarm preferences")
    check(not app.post("/api/config", {"values": {"NETWORK_ACCESS": {"coder": True}}}).get("ok")
          and not app.post("/api/config", {"repo": str(toy), "values": {"NETWORK_ACCESS": {"coder": "false"}}}).get("ok")
          and not app.post("/api/config", {"repo": str(toy), "values": {"NETWORK_ACCESS": {"other": True}}}).get("ok"),
          "Network access needs a selected project, valid roles and explicit booleans")
    app.post("/api/config", {"repo": str(toy), "values": {"NETWORK_ACCESS": defaults}})
    check(n_before == 3 and n_after == 5 and auto1.startswith("Auto: ") and "Astra" in auto1
          and sw_saved.get("SWARM_EXPLORER_2_MODEL") == "claude:opus@high" and sw_saved.get("SWARM_EXPLORER_1_MODEL") == ""
          and sw_saved.get("SWARM_MAX_EXPLORERS") == 5,
          f"Settings sets each swarm explorer's model; the pickers follow Max explorers ({n_before}, {n_after}, {auto1!r}, "
          f"{ {k: sw_saved.get(k) for k in swarm_keys + ['SWARM_MAX_EXPLORERS']} })")
    app.post("/api/config", {"values": {"SWARM_EXPLORER_2_MODEL": "", "SWARM_MAX_EXPLORERS": 3}})
    r = ask("What does this slide mean? Also, write a file.")
    t = r.inner_text()
    check("question 1" in t and "slide 3 of" in t and "Where things stand" in t,
          "the chat answers, knowing which slide you're looking at")
    check("couldn't write" in t and not (toy / "wrote.txt").exists(), "the chat can't change the project")
    t = ask("And what comes next?").inner_text()
    check("question 2" in t and "Earlier you asked" in t, "the chat remembers the conversation")
    # Pick Antigravity Gemini 4 Neon -> verify thinking effort picker appears strictly ordered highest->lowest (xhigh..low)
    set_advisor_model("agy:gemini-4-neon")
    agy_effs = pg.locator("#chat-model-slot select[data-effort-key='ADVISOR_MODEL'] option").evaluate_all("els => els.map(e => e.value)")
    check(agy_effs == ["", "xhigh", "high", "medium", "low"],
          f"Antigravity thinking effort picker orders efforts cleanly highest-to-lowest ({agy_effs})")
    t = ask("Same question, from you.", "agy:gemini-4-neon", "xhigh").inner_text()
    check("agy" in t and "question 1" in t and "conversation so far" in t,
          "switching Advisor to Gemini 4 Neon (XHigh) inline lets it pick up the conversation so far")
    # Pick Codex GPT-6.3-Astra + xhigh -> verify effort ordering & -c model_reasoning_effort
    set_advisor_model("codex:gpt-6.3-astra")
    cx_effs = pg.locator("#chat-model-slot select[data-effort-key='ADVISOR_MODEL'] option").evaluate_all("els => els.map(e => e.value)")
    check(cx_effs == ["", "xhigh", "high", "medium", "low"],
          f"Codex thinking effort picker orders efforts highest-to-lowest ({cx_effs})")
    ask("And from Codex?", "codex:gpt-6.3-astra", "xhigh")
    calls = [json.loads(x) for x in (app.tmp / "f" / "chat-calls.jsonl").read_text().splitlines()]
    check([c["kind"] for c in calls] == ["claude", "claude", "agy", "codex"]
          and calls[2].get("model") == "gemini-4-neon-xhigh"
          and calls[3].get("model") == "gpt-6.3-astra" and calls[3].get("effort") == "xhigh"
          and calls[1]["session"] and calls[0]["first"]
          and not calls[1]["first"] and all(Path(c["cwd"]).resolve() == toy.resolve() for c in calls),
          f"concrete model + thinking effort flags reach agy and codex cleanly ({calls})")
    set_advisor_model("")

    # a change to the slides: a draft, sent to the reporter
    vers = pg.locator("#sl-ver option").count()
    r = ask("Please add a slide about the open questions.")
    check(r.locator(".draft").count() == 1 and "for the reporter" in r.locator(".draft .dhead").inner_text(),
          "a change to the slides comes back as a draft for the reporter")
    pg.screenshot(path=str(out / "chat.png"))
    r.locator("[data-chsend]").click()
    pg.wait_for_selector("#chat-msgs .draft .hint:has-text('Sent at')", timeout=10000)
    pg.wait_for_function(f"() => document.querySelectorAll('#sl-ver option').length > {vers}", timeout=60000)
    pg.click(".sli:has-text('Your request')")
    check("open questions" in pg.locator(".dpage").inner_text(), "the draft reaches the reporter, and the slides change")
    # a change to the work: a draft for the planner, edited, then sent
    r = ask("Should we add a milestone for robustness?")
    r.locator("[data-chedit]").click()
    pg.fill("#dlg-input", "Please add a milestone for robustness checks.")
    pg.click("#dlg-ok")
    pg.wait_for_selector("#chat-msgs .draft .hint:has-text('Sent at') >> nth=1", timeout=60000)
    pg.wait_for_selector("#planner-note:has-text('New reply')", timeout=15000)
    pg.fill("#chat-text", "Advisor draft")
    pg.click("#planner-toggle")
    pg.wait_for_selector("#convo .m:has-text('milestone for robustness checks')", timeout=60000)
    check(pg.is_hidden("#chat") and pg.is_visible("#st-slides") and not pg.text_content("#planner-note"),
          "A Planner reply to an Advisor draft signals unread until opened alongside the current slide")
    pg.fill("#msg", "Planner draft")
    grip = pg.get_by_role("separator", name="Planner panel width").bounding_box()
    start = pg.evaluate('$("#instr").offsetWidth')
    x, y = grip["x"] + grip["width"] / 2, grip["y"] + grip["height"] / 2
    pg.mouse.move(x, y)
    pg.mouse.down()
    pg.mouse.move(x - 120, y, steps=4)
    pg.mouse.up()
    check(pg.evaluate('$("#instr").offsetWidth === store.get("drawerWidth")') and
          pg.evaluate('$("#instr").offsetWidth') == start + 120, "Dragging Planner's edge widens it and saves the width")
    pg.click("#chat-toggle")
    advisor_grip = pg.get_by_role("separator", name="Advisor panel width")
    slide = pg.evaluate("slIdx")
    check(pg.evaluate('$("#chat").offsetWidth') == start + 120, "Advisor shares Planner's chosen width")
    advisor_grip.press("ArrowRight")
    check(pg.evaluate('$("#chat").offsetWidth') == start + 104 and pg.evaluate("slIdx") == slide,
          "Keyboard resizing leaves the current slide alone")
    advisor_grip.dblclick()
    check(pg.evaluate('$("#chat").offsetWidth') == start and pg.evaluate('store.get("drawerWidth")') is None,
          "Double-clicking the divider restores responsive defaults")
    check(pg.is_hidden("#instr") and pg.input_value("#chat-text") == "Advisor draft",
          "Switching to Advisor restores its own draft and hides Planner")
    pg.click("#planner-toggle")
    check(pg.input_value("#msg") == "Planner draft" and pg.evaluate('store.get("drawer:" + SEL) === "planner"'),
          "The Planner drawer and draft survive switching to Advisor")
    pg.fill("#msg", "")
    pg.click("#chat-toggle")
    pg.click("#tab-overview")
    lookup = ask("Check the planner terminal.").inner_text()
    check("The planner appears ready." in lookup and "Provisional terminal output from the planner" in lookup
          and "SLOOP_READ_TERMINAL" not in lookup, "Advisor labels its on-demand terminal source")
    # stopping a reply; a new conversation; going back to an earlier one
    pg.fill("#chat-text", "Answer slowly, please.")
    pg.press("#chat-text", "Enter")
    pg.wait_for_selector("#chat-msgs [data-chstop]", timeout=10000)
    pg.click("#chat-msgs [data-chstop]")
    pg.wait_for_selector("#chat-msgs .cm .err:has-text('Stopped')", timeout=15000)
    check(True, "a reply can be stopped")
    pg.click("#chat-new")
    pg.wait_for_function("() => document.querySelectorAll('#chat-msgs .cm:not(.empty)').length === 0", timeout=10000)
    ask("A fresh start?")
    check(pg.locator("#chat-thread option").count() == 3, "a new conversation starts, and the earlier one is kept")
    pg.select_option("#chat-thread", index=2)
    pg.wait_for_selector("#chat-msgs .cm:has-text('What does this slide mean')", timeout=10000)
    pg.reload()
    pg.wait_for_selector("#chat:not([hidden]) #chat-msgs .cm:has-text('What does this slide mean')", timeout=20000)
    check(True, "you can go back to an earlier conversation, and the chat stays open across reloads")
    # Plain / Technical depth toggle (and no prompt-chip clutter above the Advisor composer)
    check(pg.locator("#chat-chips").count() == 0, "the Advisor omits prompt-chip bubbles above the composer")
    pg.click("#depth-tech")
    check(pg.locator("#depth-tech").get_attribute("aria-pressed") == "true", "Technical depth toggle activates")
    t_tech = ask("Give me the exact numbers.").inner_text()
    check("Depth: technical." in t_tech, "Technical depth is forwarded to the Research Advisor")
    # Independent per-project UI state: switching from toy (Advisor open, Technical, Slides tab) to fresh keeps fresh closed & on its own tab
    open_story(pg, "slides")
    pg.click("#planner-toggle")
    pg.fill("#msg", "Unsent instruction for toy")
    pg.click("#chat-toggle")
    pg.fill("#chat-text", "Unsent note for toy")
    pg.click(f'button.proj[data-proj="{fresh}"]')
    pg.wait_for_selector("#chat", state="hidden", timeout=5000)
    check(pg.locator("#tab-overview").get_attribute("aria-selected") == "true"
          and pg.locator("#chat").is_hidden() and not pg.input_value("#msg"),
          "switching projects preserves independent active tab and Research Advisor open/closed state")
    pg.click("#chat-toggle")
    pg.wait_for_selector("#chat:not([hidden])", timeout=5000)
    check(pg.locator("#depth-plain").get_attribute("aria-pressed") == "true"
          and pg.input_value("#chat-text") == "",
          "opening Advisor on another project starts with its own depth and empty draft box")
    pg.wait_for_function("() => !document.querySelector('#chat-msgs .cm:not(.empty)')", timeout=10000)
    r_pl = ask("Should we add a milestone for ablations?")
    check(r_pl.locator("[data-chsend]").is_disabled() and "Start or resume the loop" in r_pl.locator(".draft").inner_text(),
          "each project has its own conversations; planner drafts wait for a running loop")
    r_sl = ask("Can you add a slide?")
    check(r_sl.locator("[data-chsend]").is_disabled() and "need a project record" in r_sl.locator(".draft").inner_text(),
          "slide drafts only require a project record (and work even without a running loop)")
    pg.click("#chat-close")
    pg.click(f'button.proj[data-proj="{toy}"]')
    pg.wait_for_selector("#chat:not([hidden])", timeout=5000)
    check(pg.locator("#tab-story").get_attribute("aria-selected") == "true"
          and pg.locator('[data-story-mode="slides"]').get_attribute("aria-pressed") == "true"
          and pg.locator("#depth-tech").get_attribute("aria-pressed") == "true"
          and pg.input_value("#chat-text") == "Unsent note for toy",
          "returning to the first project restores its own tab, Story lens, open Advisor, depth, and unsent draft")
    pg.fill("#chat-text", "")
    pg.click("#depth-plain")
    pg.click("#planner-toggle")
    check(pg.input_value("#msg") == "Unsent instruction for toy",
          "Returning to the project also restores its separate Planner draft")
    pg.fill("#msg", "")
    pg.click("#planner-close")
    pg.click("#tab-overview")


def viz_checks(pg, app: App, toy: Path, out: Path) -> None:
    def viz_call_count() -> int:
        p = app.tmp / "f" / "viz-calls.jsonl"
        return len(p.read_text().splitlines()) if p.exists() else 0

    pg.click(f'button.proj[data-proj="{toy}"]')
    # 1. Invoke Visualization directly from Story -> Experiments with reference attached
    open_story_page(pg, "experiments")
    pg.wait_for_selector("#st-experiments .exp-details > summary")
    details = pg.locator("#st-experiments .exp-card .exp-details").first
    if not details.evaluate("d => d.open"):
        details.locator(":scope > summary").click()
    pg.wait_for_selector(".exp-card [data-viz='experiment']", timeout=10000)
    pg.locator(".exp-card [data-viz='experiment']").first.click()
    pg.wait_for_selector("#v-viz:not([hidden]) .vz-refbar", timeout=10000)
    check("Referencing" in pg.locator(".vz-refbar").inner_text() and pg.locator(".vz-chips .qchip").count() >= 2,
          "clicking Visualize on an Explorer experiment opens Visualization with reference attached and starter chips")

    # 2. Create a verified data-backed Plotly chart via starter chip (runs extract.py read-only against results.jsonl)
    pg.locator(".vz-chips .qchip").first.click()
    pg.wait_for_selector("#vz-stage iframe.viz-frame", timeout=30000)
    sb = pg.locator("#vz-stage iframe.viz-frame").get_attribute("sandbox") or ""
    check("allow-scripts" in sb and "allow-same-origin" not in sb,
          f"Visualization renders in an opaque-origin sandboxed iframe without allow-same-origin ({sb!r})")
    fr = pg.frame_locator("#vz-stage iframe.viz-frame")
    fr.locator("#viz-plot .main-svg").first.wait_for(timeout=15000)
    check("Experiment accuracy comparison" in pg.locator(".vz-head h2").inner_text()
          and pg.locator(".vz-explain .vz-cap").is_visible()
          and "how to read this" in pg.locator(".vz-explain").inner_text().lower()
          and pg.locator(".vz-used").is_visible()
          and "Held-out accuracy" in pg.locator(".vz-used").inner_text()
          and pg.locator(".vz-prov").get_attribute("open") is None,
          "data-backed Plotly chart renders with plain-language caption, How to read this, visible Data used table, and collapsed raw provenance")
    pg.screenshot(path=str(out / "dataviz-chart.png"))

    # Inspect Data & provenance + export standalone HTML
    pg.click(".vz-prov > summary")
    prov_txt = pg.locator(".vz-prov").inner_text()
    check("results.jsonl" in prov_txt and "Re-run data" in prov_txt and pg.locator(".vz-prov .vz-tbl tbody tr").count() >= 1,
          "Data & provenance shows source files, extracted summary table, and Re-run data")
    vid = pg.locator("[data-vz-del]").get_attribute("data-vz-del")
    with urllib.request.urlopen(f"http://127.0.0.1:{PORT}/api/viz/export?repo={urllib.request.quote(str(toy))}&id={vid}&t={app.token}", timeout=10) as r:
        exp_html = r.read().decode("utf-8", "replace")
        check(r.status == 200 and "Plotly.newPlot" in exp_html and "Experiment accuracy comparison" in exp_html
              and "How to read this:" in exp_html and "Data used" in exp_html,
              "Export HTML returns a self-contained offline HTML visualization with caption and Data used table")

    # 3. Staleness detection + instant zero-LLM Re-run data
    calls_before = viz_call_count()
    res_f = toy / ".herdr-loop" / "results.jsonl"
    res_before = res_f.read_text()
    res_f.write_text(res_before + json.dumps({"id": "exp-viz-extra", "milestone": "M1", "metrics": {"acc": 0.96}}) + "\n")
    pg.click("#tab-overview")
    open_workspace(pg, "viz")
    pg.wait_for_selector(".vz-stale", timeout=10000)
    check("Source data changed" in pg.locator(".vz-stale").inner_text(),
          "Visualization surfaces a staleness notice when source files change")
    pg.locator(".vz-stale [data-vz-rerun]").click()
    pg.wait_for_selector(".vz-stale", state="detached", timeout=15000)
    pg.click(".vz-prov > summary")
    check(viz_call_count() == calls_before and "exp-viz-extra" in pg.locator(".vz-prov .vz-tbl").inner_text(),
          "Re-run data refreshes the chart from disk with zero LLM calls")
    res_f.write_text(res_before)

    # 4. Iterative refinement creates v2 and reveals version switcher; Edit sources pre-selects sources
    pg.click("#vz-refine-btn")
    pg.fill("#vz-refine-text", "Switch y-axis to log scale")
    pg.click("#vz-refine-go")
    pg.wait_for_selector("#vz-ver", timeout=30000)
    check("refined" in pg.locator(".vz-head h2").inner_text() and pg.locator("#vz-ver option").count() == 2,
          "Refining a visual creates v2 and shows a version switcher")
    pg.click("#vz-edit-sources")
    pg.wait_for_selector("#vz-refine-form .vz-picker", timeout=5000)
    check(pg.locator("#vz-refine-scope-mode").input_value() == "selected"
          and pg.locator('#vz-refine-form .vz-picker input[type="checkbox"]:checked').count() >= 1,
          "Edit sources opens Refine pre-locked to the visual's current sources")

    # 4b. Manual source allowlist + omitted incomparable data notice
    pg.click("#vz-new")
    pg.wait_for_selector("#vz-scope-mode", timeout=5000)
    pg.select_option("#vz-scope-mode", "selected")
    pg.wait_for_selector(".vz-create .vz-picker input[type='checkbox']", timeout=5000)
    pg.locator(".vz-create .vz-picker input[type='checkbox']").first.check()
    pg.screenshot(path=str(out / "dataviz-sources.png"))
    pg.fill("#vz-prompt", "Compare M1 runs with missing comparable follow-up")
    pg.click("#vz-go")
    pg.wait_for_selector(".vz-omit", timeout=30000)
    check("Not shown" in pg.locator(".vz-omit").inner_text()
          and "Unfinished follow-up ablation" in pg.locator(".vz-omit").inner_text()
          and "Selected sources" in pg.locator(".vz-meta").inner_text(),
          "manual selected scope passes allowlist and surfaces honest omitted-data notice clearly")
    vz_cls = pg.evaluate("""() => {
      const a = classifyVizWarnings([
        "Extraction read file(s) not listed in the chart's declared sources (added automatically): .herdr-loop/results.jsonl.",
        "Reads unlinked file(s) not tied to the experiment record (results/eval.json) — verify they belong to the current protocol.",
      ]);
      const b = classifyVizWarnings(["Combines data from multiple milestones (M0, M1) — confirm they share the same evaluation setup."]);
      const c = classifyVizWarnings(["Uses experiment 'exp-old', whose linked claim(s) were retracted."]);
      return {a, b, c};
    }""")
    check(not vz_cls["a"]["severe"] and not vz_cls["a"]["notes"]
          and not vz_cls["b"]["severe"] and len(vz_cls["b"]["notes"]) == 1
          and len(vz_cls["c"]["severe"]) == 1 and not vz_cls["c"]["notes"]
          and "Data comparability notice" not in pg.locator("#viz").inner_text(),
          f"Visualization suppresses noisy plumbing warnings, tucks caveats into collapsed Data notes, and reserves alerts for retracted/superseded data ({vz_cls})")
    pg.screenshot(path=str(out / "dataviz-omitted.png"))

    # 5. Switch DATAVIZ_MODEL inline in Visualization composer (including from claude:opus@xhigh, effort changes, and while a background poll is active)
    app.post("/api/config", {"values": {"DATAVIZ_MODEL": "claude:opus@xhigh"}})
    pg.click("#vz-new")
    pg.evaluate("() => loadViz(true)")
    pg.wait_for_function("() => (document.querySelector('.vz-create select[data-model-key=\"DATAVIZ_MODEL\"]') || {}).value === 'claude:opus'", timeout=10000)
    pg.wait_for_function("() => (document.querySelector('.vz-create select[data-effort-key=\"DATAVIZ_MODEL\"]') || {}).value === 'xhigh'", timeout=10000)
    check(pg.evaluate("() => !document.querySelector('.vz-create select[data-model-key=\"DATAVIZ_MODEL\"]').closest('label')")
          and pg.locator(".vz-create select[data-model-key='DATAVIZ_REVIEW_MODEL']").count() == 1
          and pg.evaluate("() => !document.querySelector('.vz-create select[data-model-key=\"DATAVIZ_REVIEW_MODEL\"]').closest('label')"),
          "Visualization composer exposes Model + Reviewer pickers without <label> wrappers that hijack effort-select clicks")
    # Simulate an active busy poll while user has the composer open: .vz-main / <select> must NOT be torn down
    pg.evaluate("() => { document.querySelector('.vz-create select[data-model-key=\"DATAVIZ_MODEL\"]').__sameSel = 1; }")
    pg.evaluate("() => loadViz(false)")
    pg.wait_for_timeout(400)
    check(pg.evaluate("() => !!(document.querySelector('.vz-create select[data-model-key=\"DATAVIZ_MODEL\"]') || {}).__sameSel"),
          "background Visualization poll preserves the composer <select> DOM node instead of slamming the menu shut")
    # Switch from claude:opus@xhigh -> agy:gemini-4-neon (retains @xhigh), then change effort -> high, and pick an explicit Reviewer
    pg.select_option(".vz-create select[data-model-key='DATAVIZ_MODEL']", "agy:gemini-4-neon")
    pg.wait_for_function("() => (document.querySelector('.vz-create select[data-model-key=\"DATAVIZ_MODEL\"]') || {}).value === 'agy:gemini-4-neon'", timeout=5000)
    pg.wait_for_function("() => (document.querySelector('.vz-create select[data-effort-key=\"DATAVIZ_MODEL\"]') || {}).value === 'xhigh'", timeout=5000)
    pg.select_option(".vz-create select[data-effort-key='DATAVIZ_MODEL']", "high")
    pg.wait_for_function("() => (document.querySelector('.vz-create select[data-effort-key=\"DATAVIZ_MODEL\"]') || {}).value === 'high'", timeout=5000)
    pg.select_option(".vz-create select[data-model-key='DATAVIZ_REVIEW_MODEL']", "agy:gemini-4-neon")
    pg.wait_for_function("() => (document.querySelector('.vz-create select[data-model-key=\"DATAVIZ_REVIEW_MODEL\"]') || {}).value === 'agy:gemini-4-neon'", timeout=5000)
    pg.select_option(".vz-create select[data-effort-key='DATAVIZ_REVIEW_MODEL']", "high")
    pg.wait_for_function("() => (document.querySelector('.vz-create select[data-effort-key=\"DATAVIZ_REVIEW_MODEL\"]') || {}).value === 'high'", timeout=5000)
    pg.select_option("#vz-scope-mode", "historical")
    check(pg.locator(".vz-create select[data-model-key='DATAVIZ_MODEL']").input_value() == "agy:gemini-4-neon"
          and pg.locator(".vz-create select[data-effort-key='DATAVIZ_MODEL']").input_value() == "high"
          and pg.locator(".vz-create select[data-model-key='DATAVIZ_REVIEW_MODEL']").input_value() == "agy:gemini-4-neon"
          and pg.locator(".vz-create select[data-effort-key='DATAVIZ_REVIEW_MODEL']").input_value() == "high"
          and app.get("/api/config")["values"]["DATAVIZ_MODEL"] == "agy:gemini-4-neon@high"
          and app.get("/api/config")["values"]["DATAVIZ_REVIEW_MODEL"] == "agy:gemini-4-neon@high",
          "changing Visualization model, reviewer & effort persists across local re-renders and config")
    pg.select_option("#vz-scope-mode", "strict")
    pg.select_option(".vz-create select[data-model-key='DATAVIZ_MODEL']", "Codex")
    pg.wait_for_function("() => (document.querySelector('.vz-create select[data-model-key=\"DATAVIZ_MODEL\"]') || {}).value === 'Codex'", timeout=5000)
    pg.wait_for_timeout(300)
    rev_log = app.tmp / "f" / "viz-review-calls.jsonl"
    rev_before = len(rev_log.read_text().splitlines()) if rev_log.exists() else 0
    pg.fill("#vz-prompt", "Build a conceptual explainer of direct vs MLP paths")
    pg.click("#vz-go")
    pg.wait_for_selector(".vz-kind-note:has-text('Conceptual explainer')", timeout=30000)
    fr2 = pg.frame_locator("#vz-stage iframe.viz-frame")
    fr2.locator("#iso-status:has-text('isolated:SecurityError')").wait_for(timeout=15000)
    loc_txt = fr2.locator("#loc-status").inner_text()
    rev_calls = [json.loads(l) for l in rev_log.read_text().splitlines()[rev_before:] if l.strip()] if rev_log.exists() else []
    check("about:srcdoc" in loc_txt and app.token not in loc_txt and "Codex" in pg.locator(".vz-meta").inner_text()
          and len(rev_calls) >= 1 and rev_calls[-1]["kind"] == "agy" and rev_calls[-1]["model"] == "gemini-4-neon-high",
          f"switching Visualization model & reviewer inline runs Codex + Gemini reviewer and renders isolated explainer ({loc_txt!r}, {rev_calls})")
    pg.screenshot(path=str(out / "dataviz-explainer.png"))

    # 5b. Inline Model + Reviewer + Regenerate bar inside each visualization view (and no duplicate pickers when Refine is open)
    pg.wait_for_selector(".vz-genbar [data-vz-regen]", timeout=5000)
    pg.click("#vz-refine-btn")
    pg.wait_for_selector("#vz-refine-form", timeout=5000)
    check(pg.locator(".vz-genbar select[data-model-key='DATAVIZ_MODEL']").count() == 1
          and pg.locator(".vz-genbar select[data-model-key='DATAVIZ_REVIEW_MODEL']").count() == 1
          and pg.locator("#viz select[data-model-key='DATAVIZ_MODEL']").count() == 1
          and pg.locator("#viz select[data-model-key='DATAVIZ_REVIEW_MODEL']").count() == 1,
          "Visualization view shows inline Model + Reviewer + Regenerate bar with no duplicate pickers in Refine")
    pg.click(".vz-genbar .writing-options > summary")
    pg.select_option(".vz-genbar select[data-model-key='DATAVIZ_MODEL']", "Claude Code")
    pg.wait_for_function("() => (document.querySelector('.vz-genbar select[data-model-key=\"DATAVIZ_MODEL\"]') || {}).value === 'Claude Code'", timeout=5000)
    pg.click(".vz-genbar [data-vz-regen]")
    pg.wait_for_selector("#vz-ver", timeout=30000)
    pg.wait_for_function("() => (document.querySelector('.vz-meta') || {}).innerText.includes('Claude Code')", timeout=15000)
    check(pg.locator("#vz-ver option").count() == 2 and "Claude Code" in pg.locator(".vz-meta").inner_text(),
          "Regenerate inside a visualization rebuilds it as a new version with the newly selected model")

    check(not pg.locator(".vz-acts [data-ask]").count() and "Visualizations, viewing" in pg.evaluate("chatLooking()"),
          "The main Advisor knows the open visualization")
    pg.click("#search-btn")
    pg.wait_for_selector("#search-dlg[open]", timeout=5000)
    pg.fill("#search-q", "Experiment accuracy comparison")
    pg.wait_for_selector("#search-res .s-hit[data-stab='viz']", timeout=10000)
    check(pg.locator("#search-res .s-hit[data-stab='viz'] .s-kind").first.text_content() == "Visualization",
          "Search labels the saved figure with its full tab name")
    pg.locator("#search-res .s-hit[data-stab='viz']").first.click()
    pg.wait_for_selector(".vz-head h2:has-text('Experiment accuracy comparison')", timeout=10000)
    check(True, "Global Search opens the matching visualization")
    open_story(pg, "how")
    pg.wait_for_selector(".story-viz-box > summary", timeout=10000)
    pg.locator(".story-viz-box > summary").first.click()
    pg.wait_for_selector(".story-viz-stage iframe.viz-frame", timeout=10000)
    sb_emb = pg.locator(".story-viz-stage iframe.viz-frame").first.get_attribute("sandbox") or ""
    check("allow-scripts" in sb_emb and "allow-same-origin" not in sb_emb,
          "Story → Capabilities embeds relevant visualizations lazily in an opaque-origin sandboxed iframe")
    app.post("/api/config", {"values": {"DATAVIZ_MODEL": "", "DATAVIZ_REVIEW_MODEL": ""}})
    pg.click("#tab-overview")


def code_checks(pg, app: App, toy: Path, out: Path) -> None:
    pg.click(f'button.proj[data-proj="{toy}"]')
    # 1. Browse project code directly: file tree, filter, syntax highlighting, line-range selection, Ask Advisor
    open_workspace(pg, "code")
    pg.wait_for_selector("#v-code:not([hidden]) #cd-filter", timeout=10000)
    file_explorer_top_checks(pg, app, toy, out)
    pg.fill("#cd-filter", "baseline.py")
    pg.wait_for_selector(".cd-file[data-cd-file='src/baseline.py']", timeout=5000)
    pg.click(".cd-file[data-cd-file='src/baseline.py']")
    pg.wait_for_selector(".code-tbl .tok-k", timeout=10000)
    check("src" in pg.locator(".cd-crumb").inner_text() and "baseline.py" in pg.locator(".cd-crumb").inner_text()
          and pg.locator(".code-tbl .tok-k").count() >= 1,
          "Code tab browses repository files with filtering and syntax highlighting")
    pg.fill("#cd-filter", "")
    pg.locator(".code-tbl td[data-cd-ln='1']").click()
    pg.locator(".code-tbl td[data-cd-ln='3']").click(modifiers=["Shift"])
    check(pg.locator(".code-tbl tr.hl-line").count() == 3 and "L1–L3" in pg.locator(".cd-hlbar").inner_text(),
          "clicking and Shift-clicking line numbers highlights a line range in Code tab")
    check(not pg.locator(".cd-acts [data-ask]").count() and "L1–L3" in pg.evaluate("chatLooking()"),
          "The main Advisor knows the file and highlighted lines")
    pg.click("#cd-hl-clear")

    # 2. Jump from Evidence -> Records -> Claim ("View code") highlights linked files, commits, and reverse backlinks
    open_story_page(pg, "records")
    pg.wait_for_function("!xpLoading && xpSel !== 'experiments'")
    pg.click("#explorer [data-xsel=unlinked]")
    if pg.locator('[data-open="claims:project"]').get_attribute("open") is None:
        pg.click('[data-open="claims:project"] > summary')
    cl = pg.locator(".claim[data-claim='base-acc']")
    cl.wait_for(timeout=10000)
    if cl.locator("details").get_attribute("open") is None:
        cl.locator("details > summary").click()
    cl.locator("[data-code='claim']").click()
    pg.wait_for_selector("#v-code:not([hidden]) .cd-ctx", timeout=10000)
    ctx_txt = pg.locator(".cd-ctx").inner_text()
    check("Code for claim base-acc" in ctx_txt and pg.locator(".cd-ctx .cd-ctx-item").count() >= 1
          and pg.locator(".cd-file.hl").count() >= 1,
          f"View code on a claim opens Code tab with highlighted context files ({ctx_txt[:90]!r})")
    pg.screenshot(path=str(out / "code-claim.png"))
    if pg.locator(".cd-ctx [data-cd-commit]").count():
        pg.locator(".cd-ctx [data-cd-commit]").first.click()
        pg.wait_for_selector(".cd-view .diff-view", timeout=10000)
        check(pg.locator(".cd-cfiles .cd-cf-row").count() >= 1,
              "clicking a commit in Code tab displays its diff and clickable changed files")
        pg.locator(".cd-cfiles [data-cd-cfile]").first.click()
        pg.wait_for_selector(".code-tbl tr.hl-line", timeout=10000)
        check(True, "clicking a file in a commit diff jumps to the file with its changed lines highlighted")
    if pg.locator(".cd-refs [data-cd-back]").count():
        pg.locator(".cd-refs [data-cd-back]").first.click()
        pg.wait_for_selector("#st-records:not([hidden]), #st-experiments:not([hidden])", timeout=10000)
        check(True, "Referenced by in File Explorer returns to the claim or experiment")

    # 3. Jump from Story -> Experiments ("Code") + Global Search (Cmd-K) for code files
    open_story_page(pg, "experiments")
    pg.wait_for_selector("#st-experiments .exp-details > summary")
    details = pg.locator("#st-experiments .exp-card .exp-details").first
    if not details.evaluate("d => d.open"):
        details.locator(":scope > summary").click()
    pg.wait_for_selector(".exp-card [data-code='experiment']", timeout=10000)
    pg.locator(".exp-card [data-code='experiment']").first.click()
    pg.wait_for_selector("#v-code:not([hidden]) .cd-ctx:has-text('experiment')", timeout=10000)
    check(True, "Code button on an Explorer experiment highlights its code and commits in Code tab")
    pg.click("#search-btn")
    pg.wait_for_selector("#search-dlg[open]", timeout=5000)
    pg.fill("#search-q", "baseline.py")
    pg.wait_for_selector("#search-res .s-hit[data-stab='code']", timeout=10000)
    pg.locator("#search-res .s-hit[data-stab='code']").first.click()
    pg.wait_for_selector("#v-code:not([hidden]) .cd-crumb:has-text('baseline.py')", timeout=10000)
    check(True, "Global Search indexes project code files and opens them in Code tab")
    pg.click("#tab-overview")


def file_explorer_top_checks(pg, app: App, toy: Path, out: Path) -> None:
    """The File Explorer's top line, its storage cleanup, and the code cleanup's dialog and suggestion."""
    check(pg.locator("#tab-code").get_attribute("aria-selected") == "true", "File Explorer tab is selected")
    pg.wait_for_selector("#cd-top .cd-stats", timeout=20000)
    top = pg.locator("#cd-top").inner_text()
    stats = app.get("/api/code/stats?repo=" + urllib.request.quote(str(toy)))
    check(f"{stats['lines']:,} lines of code" in top and "on disk" in top and stats["bytes"] > 0
          and isinstance(stats.get("breakdown"), dict) and {"core", "experiments", "tests"} <= set(stats["breakdown"])
          and pg.locator("#cd-top [data-open-storage]").count() == 1 and pg.locator("#cd-clean-btn").count() == 1,
          f"File Explorer's top line shows the lines of code with breakdown and size on disk, with both cleanups ({top!r})")
    bd_html = pg.evaluate("""() => {
      const prev = cdStats, prevR = cdStatsRepo;
      cdStatsRepo = SEL;
      cdStats = {lines: 362138, files: 988, bytes: 1024, breakdown: {core: {lines: 39867, files: 229}, experiments: {lines: 174080, files: 314}, tests: {lines: 148191, files: 445}}};
      const h = codeTopHtml();
      cdStats = prev; cdStatsRepo = prevR;
      return h;
    }""")
    check("40k core" in bd_html and "174k exp/scripts" in bd_html and "148k tests" in bd_html,
          f"File Explorer top line renders compact core / exp/scripts / tests breakdown ({bd_html[:220]!r})")
    cancel_html = pg.evaluate("""() => {
      const prev = ST;
      ST = {running: true, state: {cleanup: {now: {status: "running", team: "t1"}}}};
      const runH = cleanupCtlHtml();
      ST = {running: true, state: {cleanup: {now: {status: "queued"}}}};
      const qH = cleanupCtlHtml();
      ST = {running: true, state: {cleanup: {now: {mode: "refactor", stage: "inspect"}}}};
      const rfH = cleanupCtlHtml();
      ST = prev;
      return {runH, qH, rfH};
    }""")
    check('data-cleanup-cancel="running"' in cancel_html["runH"]
          and 'data-cleanup-cancel="queued"' in cancel_html["qH"]
          and 'data-cleanup-cancel="refactor"' in cancel_html["rfH"],
          f"File Explorer top bar shows a Cancel button for running, queued, and refactor cleanups ({cancel_html})")
    pg.screenshot(path=str(out / "file-explorer-top.png"))
    # storage: one checkbox per kind of Sloop file, priced for the keep counts, deleted together after one more question
    # (a rotated log, so one kind always has something to delete, whatever the earlier checks left behind)
    (toy / ".herdr-loop" / "logs").mkdir(parents=True, exist_ok=True)
    (toy / ".herdr-loop" / "logs" / "loop.log.1").write_text("an old log\n")
    app.get("/api/storage?refresh=1&repo=" + urllib.request.quote(str(toy)))
    pg.click("#cd-top [data-open-storage]")
    pg.wait_for_selector("#storage-dlg[open] #st-clean-go", timeout=20000)
    st_txt = pg.locator("#storage-body").inner_text()
    check("Project total" in st_txt and "Free up space" in st_txt and "Soft disk budget" in st_txt
          and pg.locator("#storage-body [data-st-opt]").count() >= 5,
          f"Clean up storage opens Project Storage with a checkbox for each kind of Sloop file ({st_txt[:160]!r})")
    priced = pg.evaluate("[stFrees({items: [{bytes: 10}, {bytes: 20}, {bytes: 30, compress: 15}]}, 1), "
                         "stFrees({items: [{bytes: 10}, {bytes: 20}], keep_min: 2}, 0)]")
    check(priced == [45, 0], f"a keep count prices what deleting the older ones frees ({priced})")
    pg.screenshot(path=str(out / "storage-cleanup.png"))
    while pg.locator("#storage-body [data-st-opt]:checked").count():
        pg.locator("#storage-body [data-st-opt]:checked").first.uncheck()
    check(pg.locator("#st-clean-go").is_disabled() and "Nothing selected" in pg.locator("#st-clean-sum").inner_text(),
          "with nothing ticked, Delete selected is greyed out")
    pg.locator("#storage-body [data-st-opt]:not([disabled])").first.check()
    pg.click("#st-clean-go")
    pg.wait_for_selector("#dlg[open]", timeout=5000)
    check("Delete these for good?" in pg.locator("#dlg").inner_text() and pg.locator("#dlg li").count() == 1,
          "Delete selected asks once more, listing what goes")
    pg.click("#dlg-cancel")
    pg.click("#storage-close")
    r = app.post("/api/storage", {"repo": str(toy), "op": "clean_many", "picks": [{"action": "old_logs"},
                                                                                  {"action": "old_slide_versions", "keep": 9}]})
    check(r.get("ok") and "storage" in r and "log" in r.get("msg", ""), f"several storage cleanups run together ({r.get('msg')})")
    # the code cleanup's dialog sends the options chosen (the loop's side is tested in dev/test_record.py)
    pg.evaluate("window._rc = runCmd; runCmd = async (c, a) => { window._sent = [c, a || []]; return {ok: true, msg: ''}; }")
    pg.click("#cd-clean-btn")
    pg.wait_for_selector("#cleanup-dlg[open]", timeout=5000)
    dl = pg.locator("#cleanup-dlg").inner_text()
    check("How thorough" in dl and "Pause them (recommended)" in dl and "hours" in dl,
          "Clean up the code opens its options, with a warning about the time it takes")
    pg.screenshot(path=str(out / "cleanup-dialog.png"))
    pg.check("#cleanup-form input[name='cl-size'][value='thorough']")
    pg.check("#cleanup-form input[name='cl-others'][value='keep']")
    pg.fill("#cl-note", "focus on src")
    pg.click("#cleanup-form button[type=submit]")
    pg.wait_for_selector("#cleanup-dlg", state="hidden", timeout=5000)
    sent = pg.evaluate("window._sent")
    check(sent[0] == "cleanup" and json.loads(sent[1][0]) == {"size": "thorough", "others": "keep", "note": "focus on src"},
          f"starting it sends the options to the loop ({sent})")
    check(pg.locator("#cl-after-f").is_hidden(), "on a running run, the dialog doesn't ask what happens after the cleanup")
    # a paused run: the dialog says the run resumes for the cleanup, and asks whether it pauses again after
    pg.evaluate("() => { ST = Object.assign({}, ST, {state: Object.assign({}, ST.state, {paused: true})}); openCleanupDlg(); }")
    pg.wait_for_selector("#cleanup-dlg[open]", timeout=5000)
    dl = pg.locator("#cleanup-dlg").inner_text()
    check("When the cleanup is done" in dl and "The run is paused, so it resumes for the cleanup" in dl
          and pg.locator("#cl-go").inner_text() == "Resume and clean up",
          f"on a paused run, the dialog says the run resumes for the cleanup and asks what happens after ({dl[-260:]!r})")
    pg.locator("#cleanup-dlg").screenshot(path=str(out / "cleanup-dialog-paused.png"))
    pg.click("#cleanup-form button[type=submit]")
    pg.wait_for_selector("#cleanup-dlg", state="hidden", timeout=5000)
    sent = pg.evaluate("window._sent")
    check(sent[0] == "cleanup" and json.loads(sent[1][0]).get("after") == "pause",
          f"by default the run pauses again after the cleanup ({sent})")
    # a stopped run: the button stays usable, and the dialog starts the run with the cleanup asked for
    stopped = pg.evaluate("""async () => {
      const realPost = post; let started = null;
      post = async (url, body) => url === '/api/start' ? (started = body, {ok: true}) : realPost(url, body);
      ST = Object.assign({}, ST, {running: false, setup: Object.assign({}, ST.setup, {run: {phase: 'running'}, starting: false, old_loop: false})});
      renderCodeTop();
      const btn = document.querySelector('#cd-clean-btn');
      openCleanupDlg();
      const txt = document.querySelector('#cleanup-dlg').innerText, go = document.querySelector('#cl-go').textContent;
      document.querySelector("#cleanup-form input[name='cl-after'][value='run']").checked = true;
      document.querySelector('#cleanup-form').requestSubmit();
      await new Promise(r => setTimeout(r, 300));
      post = realPost;
      return {btn: !!btn && !btn.disabled, txt, go, started};
    }""")
    check(stopped["btn"] and "The run is stopped, so Sloop starts it for the cleanup" in stopped["txt"]
          and stopped["go"] == "Resume and clean up"
          and stopped["started"] == {"repo": str(toy), "mode": "resume",
                                     "cleanup": {"size": "light", "others": "pause", "note": "", "after": "run"}},
          f"on a stopped run, the button works and starts the run with the cleanup asked for ({stopped})")
    pg.wait_for_selector("#cleanup-dlg", state="hidden", timeout=5000)
    # a suggested cleanup in Requests: its reason, and the same dialog, or Not now
    pg.evaluate("""() => renderRequests(Object.assign({}, ST.state, {cleanup: {suggest: {why: "milestone", milestones: ["M1"],
        lines: 30000, base_lines: 12000, base_why: "run", at: 1}}}))""")
    card = pg.locator("#reqs [data-key='cl:1']")
    ctext = card.inner_text()
    check("Milestone M1 is done" in ctext and "12,000 to 30,000 lines since this run started" in ctext,
          f"a suggested cleanup says why, in Requests ({ctext[:120]!r})")
    pg.evaluate("document.querySelector(\"#reqs [data-key='cl:1'] [data-cleanup-open]\").click()")
    pg.wait_for_selector("#cleanup-dlg[open]", timeout=5000)
    pg.click("#cl-cancel")
    pg.evaluate("document.querySelector(\"#reqs [data-key='cl:1'] [data-cleanup-later]\").click()")
    pg.wait_for_function("window._sent && window._sent[0] === 'cleanup_dismiss'", timeout=5000)
    check(True, "its Choose options… opens the cleanup's dialog, and Not now puts it off")
    pg.evaluate("runCmd = window._rc; renderRequests(ST.state)")


def record_checks(pg, app: App, toy: Path, fresh: Path, out: Path) -> None:
    def titles():
        return pg.locator("#re-caps [data-cf=name]").evaluate_all("els => els.map(e => e.value)")

    # a new project: start directly from Command Center's Step 1 (no tab-hopping), save, and return straight to Start a run
    pg.click(f'button.proj[data-proj="{fresh}"]')
    pg.click("#tab-overview")
    pg.wait_for_selector("#start .choice", timeout=10000)
    (fresh / "docs").mkdir(exist_ok=True)
    (fresh / "docs" / "PLAN.md").write_text("# Plan\n\n## Measure the baseline\n\n## Try the new loss\n")
    pg.fill("#start .imp-other", "docs/PLAN.md")
    pg.click('#start [data-resetup="import"]')
    pg.wait_for_function("() => document.querySelectorAll('#re-caps .cpe').length === 2", timeout=30000)
    check(titles() == ["Measure the baseline", "Try the new loss"]
          and pg.input_value('#re-caps .cpe[data-ci="0"] [data-cf="source"]') == "docs/PLAN.md#measure-the-baseline",
          "import drafts capabilities with the original source links")
    pg.click("#re-cancel")
    pg.wait_for_selector("#v-overview:not([hidden]) #start .choice", timeout=5000)
    pg.click('#start [data-resetup="setup"]')
    pg.wait_for_function("() => document.querySelectorAll('#re-caps .cpe').length === 2", timeout=30000)
    check(titles() == ["A trustworthy baseline", "The new loss"] and "new loss beats" in pg.input_value("#re-goals"),
          "the model drafts an objective and capabilities")
    pg.fill("#re-text", "Include ablations")
    pg.click("#re-send")
    pg.wait_for_function("() => document.querySelectorAll('#re-caps .cpe').length === 3", timeout=30000)
    check("I can see your editor" in pg.locator("#re-msgs .cm").last.inner_text(), "the model sees the current draft")
    pg.click("#re-cap-add")
    pg.wait_for_selector("#re-status.err")
    check(pg.locator("#re-save").is_disabled(), "an unnamed capability cannot be saved")
    pg.fill('#re-caps .cpe[data-ci="3"] [data-cf="name"]', "Robustness")
    pg.click('#re-caps .cpe[data-ci="3"] [data-cap-mv="-1"]')
    check(titles()[2:] == ["Robustness","Ablations"], "capabilities can be reordered")
    pg.click("#re-cap-mode")
    raw = pg.input_value("#re-cap-raw")
    check("## C4: Robustness" in raw, "Reordering retains the original capability IDs")
    pg.fill("#re-cap-raw", raw.split("## C2:")[0].strip())
    pg.click("#re-cap-mode")
    pg.wait_for_selector('#re-caps .cpe[data-ci="0"]')
    pg.fill('#re-caps .cpe[data-ci="0"] [data-cf="name"]', "Loss Evaluator")
    pg.fill('#re-caps .cpe[data-ci="0"] [data-cf="idea"]', "Compare candidate losses fairly on a locked held-out split.")
    pg.fill('#re-caps .cpe[data-ci="0"] [data-cf="approach"]', "Open — start with multi-seed cross-entropy and refine in M4.")
    pg.fill('#re-caps .cpe[data-ci="0"] [data-cf="success_bar"]', "Three seeds agree within half a point on held-out accuracy.")
    pg.wait_for_selector("#re-status:not(.err):has-text('1 capability (C1)')", timeout=5000)
    # saving with no loop running from Command Center setup: written, committed, and returns straight to Start a run
    pg.click("#re-save")
    pg.wait_for_selector("#v-overview:not([hidden]) #start .start-rec", timeout=10000)
    pg.wait_for_timeout(400)
    pg.screenshot(path=str(out / "start-ready.png"))
    check(pg.locator("#start .start-rec").is_visible() and pg.inner_text("#run-toggle") == "Start"
          and pg.is_enabled("#run-toggle") and not (fresh / ".herdr-loop/state.json").exists()
          and "1 capability" in pg.locator("#start .start-rec").inner_text()
          and pg.locator("#kick").count() == 1 and pg.locator("#goals input.goal:checked").count() == 0,
          "saving Step 1 returns straight to Command Center's clean Start card with objective/capability summary and zero duplicate checked docs")
    # Also test per-project soft disk budget -> clickable health-bar alert pill -> Storage Inspector
    (fresh / "runs").mkdir(exist_ok=True)
    (fresh / "runs" / "big.bin").write_bytes(b"0" * (12 * 1024 * 1024))
    app.post("/api/storage", {"repo": str(fresh), "op": "set_budget", "budget_gb": 0.01})
    pg.evaluate("refreshProject()")
    pg.wait_for_selector("#health-bar:not([hidden]) [data-open-storage]", timeout=10000)
    check("Over budget" in pg.locator("#health-bar").inner_text(),
          "exceeding per-project disk budget surfaces a clickable Over budget pill in Command Center's Health bar")
    pg.click("#health-bar [data-open-storage]")
    pg.wait_for_selector("#storage-dlg[open] .st-alert", timeout=10000)
    check("runs/big.bin" in pg.locator("#storage-body").inner_text() or "runs" in pg.locator("#storage-body").inner_text(),
          "clicking the Health bar disk alert opens Storage Inspector highlighting the largest folder/file")
    pg.click("#storage-close")
    (fresh / "runs" / "big.bin").unlink()
    app.post("/api/storage", {"repo": str(fresh), "op": "set_budget", "budget_gb": 0})
    pg.evaluate("refreshProject()")
    pg.wait_for_selector("#health-bar", state="hidden", timeout=10000)
    # Switch to Evidence -> Records to verify Capabilities and pending changes
    open_story_page(pg, "records")
    pg.wait_for_function("!xpLoading && xpSel !== 'experiments'")
    check(not pg.locator("#xp-ms-group").count(), "no legacy milestone list on new projects")
    pg.click("#explorer .xi[data-xsel='capabilities']")
    pg.wait_for_selector("#explorer .cap-card[data-cap='C1']", timeout=5000)
    cap_txt = pg.locator("#explorer .cap-card[data-cap='C1']").inner_text()
    check("Loss Evaluator" in cap_txt and "Compare candidate losses fairly" in cap_txt,
          "The capabilities specification retains the project's method")
    log = subprocess.run(["git", "log", "-1", "--name-only", "--format=%s"], cwd=fresh, capture_output=True, text=True).stdout
    check("research/MILESTONES.md" not in log and "research/OBJECTIVE.md" in log
          and "research/CAPABILITIES.md" in log
          and "## C1: Loss Evaluator" in (fresh / "research" / "CAPABILITIES.md").read_text()
          and not (fresh / "research" / "MILESTONES.md").exists(),
          "saving with no loop running writes the record (including CAPABILITIES.md) and commits it")
    # changes waiting for the next checkpoint: grouped by the claim they change, shown by its statement
    sha = subprocess.run(["git", "rev-parse", "HEAD"], cwd=fresh, capture_output=True, text=True).stdout.strip()
    claims_f, pend_f = fresh / "research" / "claims.jsonl", fresh / ".herdr-loop" / "record-pending.json"
    claims_before = claims_f.read_text() if claims_f.exists() else None
    claims_f.write_text(json.dumps({"id": "loss-beats-baseline", "milestone": "", "status": "proposed", "evidence": [],
                                    "history": [], "statement": "The new loss beats the baseline by 3 points."}) + "\n")
    pend_f.parent.mkdir(exist_ok=True)
    pend_f.write_text(json.dumps({"events": [
        {"do": "claim_status", "claim": "loss-beats-baseline", "status": "supported", "why": "Three seeds agree.",
         "by": "t1-science", "t": 1, "eid": "a"},
        {"do": "claim_evidence", "claim": "loss-beats-baseline", "ref": sha, "kind": "commit", "by": "t1-coder", "t": 2, "eid": "b",
         "shows": "The new loss, as run"},
        {"do": "claim_evidence", "claim": "loss-beats-baseline", "ref": "results/acc.csv", "kind": "file", "by": "t1-bugs",
         "t": 3, "eid": "c"},
        {"do": "claim_new", "claim": "seeds-agree", "milestone": "", "text": "Three seeds agree within half a point.",
         "by": "t1-coder", "t": 4, "eid": "d"},
        {"do": "claim_evidence", "claim": "seeds-agree", "ref": "results/seeds.csv", "kind": "file", "by": "t1-coder", "t": 5,
         "eid": "e"}]}))
    pg.click("#tab-overview")
    open_story_page(pg, "records")
    pg.click("#explorer .xi[data-xsel='records']")
    pg.wait_for_function("() => (document.querySelector('#explorer .xdetail') || {}).textContent?.includes("
                         "'Three seeds agree within half a point.')", timeout=10000)
    check("1 new claim awaiting checkpoint" in pg.inner_text("#explorer .xdetail")
          and pg.locator('[data-open="pending:all"]').get_attribute("open") is None,
          "A new proposal is visible above the claim history")
    for key in ("pending:all",):
        if pg.locator(f'[data-open="{key}"]').count() and pg.locator(f'[data-open="{key}"]').get_attribute("open") is None:
            pg.click(f'[data-open="{key}"] > summary')
    txt = pg.locator("#explorer .xdetail").inner_text()
    check(pg.locator("#explorer .pendingbar").count() == 0 and "waiting: Supported" in txt
          and "joins the record at the next checkpoint" in txt,
          "Opening proposals and claims reveals pending decisions and proposed text")
    pend_f.unlink()
    if claims_before is None:
        claims_f.unlink()
    else:
        claims_f.write_text(claims_before)
    pg.click("#explorer [data-reedit]")
    pg.wait_for_selector("#re-caps .cpe", timeout=10000)
    check(titles() == ["Loss Evaluator"], "editing starts from the saved record")
    pg.click("#re-cancel")
    pg.wait_for_selector("#explorer:not([hidden])", timeout=5000)
    # Standalone Overview Slides generation when NO loop is running (fresh has a saved record and no run)
    open_story(pg, "slides")
    pg.wait_for_selector("#slides .slgen [data-slregen]", timeout=10000)
    if not pg.is_visible("#slides select[data-model-key='REPORTER_MODEL']"):
        pg.click("#slides .slgen .writing-options > summary")
    pg.select_option("#slides select[data-model-key='REPORTER_MODEL']", "codex:gpt-6.3-astra")
    pg.wait_for_selector("#slides select[data-effort-key='REPORTER_MODEL']", timeout=5000)
    pg.select_option("#slides select[data-effort-key='REPORTER_MODEL']", "high")
    pg.wait_for_function("() => !document.querySelector('#slides select[data-effort-key=\"REPORTER_MODEL\"]')?.disabled && document.querySelector('#slides select[data-effort-key=\"REPORTER_MODEL\"]')?.value === 'high'", timeout=5000)
    pg.click("#slides [data-slregen]")
    pg.wait_for_selector("#slides .sl .dpage:has-text('Regenerated overview (codex)')", timeout=30000)
    scalls = [json.loads(x) for x in (app.tmp / "f" / "slides-calls.jsonl").read_text().splitlines()]
    srevs = [json.loads(x) for x in (app.tmp / "f" / "slides-review-calls.jsonl").read_text().splitlines()]
    check(len(scalls) == 1 and scalls[0]["kind"] == "codex" and scalls[0]["model"] == "gpt-6.3-astra"
          and scalls[0]["effort"] == "high" and scalls[0]["rebuild"] is True
          and bool(scalls[0].get("session"))
          and bool(srevs) and srevs[-1]["kind"] == "claude" and srevs[-1]["pass"] is True
          and pg.locator("#slides [data-slregen]").inner_text() == "Regenerate",
          f"Overview Slides regenerates standalone resuming story_step session and auto-reviews with another provider ({scalls}, {srevs[-1:]})")
    check_slide_update(pg, fresh, "standalone")
    # Verify Overview Slides progress bar renders cleanly while busy and hides when finished
    sl_busy_f = Path(fresh) / ".herdr-loop" / "slides" / "busy.json"
    sl_busy_f.write_text(json.dumps({
        "pid": os.getpid(), "t": time.time(), "started_at": time.time() - 95,
        "model": "Claude Opus", "reviewer": "Codex", "trigger": "regenerate",
        "stage": "writing", "round": 0, "pct": 46, "two_stage": True, "has_reviewer": True, "cold_on": True,
        "steps": [
            {"key": "storyline", "label": "Plan", "state": "done"},
            {"key": "critiquing", "label": "Critique", "state": "done"},
            {"key": "writing", "label": "Write", "state": "active"},
            {"key": "cold_reading", "label": "Cold read", "state": "pending"},
            {"key": "reviewing", "label": "Review", "state": "pending"},
        ],
    }))
    try:
        pg.wait_for_selector('#slides .slgen.slgen-busy .prog-track[role="progressbar"]', timeout=10000)
        sl_bar = pg.locator('#slides .slgen.slgen-busy .prog-track')
        check(sl_bar.get_attribute("aria-valuenow") == "46"
              and pg.locator("#slides .slgen.slgen-busy .prog-pct").inner_text().strip() == "46%"
              and pg.locator("#slides .slgen.slgen-busy .prog-step.done").count() == 2
              and pg.locator("#slides .slgen.slgen-busy .prog-step.active").inner_text().strip().endswith("Write"),
              f"Overview Slides shows an accurate stage progress bar while generating ({pg.locator('#slides .slgen.slgen-busy').inner_text()!r})")
        pg.screenshot(path=str(out / "slides-progress.png"))
    finally:
        if sl_busy_f.exists():
            sl_busy_f.unlink()
    pg.wait_for_selector("#slides .slgen:not(.slgen-busy) [data-slregen]", timeout=10000)
    app.post("/api/config", {"values": {"REPORTER_MODEL": ""}})
    # a running loop: the edit waits for the next checkpoint
    pg.click(f'button.proj[data-proj="{toy}"]')
    open_story_page(pg, "records")
    pg.click("#explorer [data-reedit]")
    pg.wait_for_selector("#re-goals")
    pg.fill("#re-goals", pg.input_value("#re-goals") + "\n## Success criteria\n- Replication by hand")
    pg.wait_for_selector("#re-status:not(.err)")
    pg.click("#re-save")
    pg.wait_for_selector("#dlg[open]")
    check("Replication by hand" in pg.inner_text("#dlg"), "reviewing the changed standard shows the exact new text")
    pg.click("#dlg-ok")
    pg.fill("#dlg-input", "We need to check the numbers by hand.")
    pg.click("#dlg-ok")
    check(held_events(toy, lambda e: e.get("do") == "goals_replace")
          and "Replication by hand" not in (toy / "research" / "OBJECTIVE.md").read_text(),
          "with the loop running, the edit waits for the next checkpoint")


def refactor_wait_checks(pg):
    result = pg.evaluate("""() => {
      const before = ST, box = document.createElement("div");
      const t = {id: "t1", step: 265, wait: {since: Date.now()/1000 - 60},
        test_progress: {suite: "full", percent: 11, age_sec: 40, path: "job/full/pytest.log", failures: ["links (exit 1)", "lint (exit 2)"],
          link_report: {path: "job/links.log", broken: 12}}};
      const c = {mode: "refactor", stage: "drain", upgrading: true};
      const s = {pending: [], teams: [t], checkpoint: {id: 68}, cleanup: {now: c}};
      const render = () => {
        box.innerHTML = refactorBanner(s);
        const bar = box.querySelector('[role="progressbar"]');
        return {title: headerState()[0], text: box.textContent, value: Number(bar.getAttribute("aria-valuenow")),
          active: !!box.querySelector(".refactor-bar .current.active"),
          pulse: !!box.querySelector(".dot.rf-pulse"),
          acceptBtn: !!box.querySelector("[data-refactor-accept-baseline]"),
          cancelBtn: !!box.querySelector('[data-cleanup-cancel="refactor"]'),
          viewLog: [...box.querySelectorAll("[data-cp-report]")].some(b => b.textContent === "View log"),
          bad: !!box.querySelector(".note.bad"), report: box.querySelector(".note [data-cp-report]")?.dataset.cpReport};
      };
      ST = {running: true, state: s};
      try {
        const start = render(), idle = agentActivity("idle", "t1"), busy = agentActivity("reviewing", "t1");
        t.test_progress.log_useful = true; t.test_progress.failed_so_far = 5;
        const useful = render();
        delete t.test_progress.log_useful; delete t.test_progress.failed_so_far;
        t.test_progress.percent = 100;
        const testsDone = render();
        s.pending = [{id: "q1"}];
        const question = render();
        s.pending = []; s.review_errors = [{id: "r1"}];
        const review = render();
        s.review_errors = []; s.paused = true;
        const pause = render();
        s.health = {disk_alerts: [{code: "low_disk_critical"}]};
        const disk = render();
        delete s.health;
        c.stage = "inspect"; c.error = "baseline tests are unverified"; c.baseline_report = "inspect-t1-result.md";
        const blocked = render();
        delete c.error; delete c.baseline_report;
        s.paused = false; t.wait = null;
        c.stage = "inspect";
        s.teams = [
          {id: "t1", agents: {coder: ["inspect-t1", 16], bugs: ["idle", 17], science: ["idle", 17]}},
          {id: "t2", agents: {coder: ["idle", 9], bugs: ["idle", 17], science: ["idle", 17]}},
          {id: "t3", agents: {coder: ["idle", 9], bugs: ["idle", 17], science: ["idle", 17]}},
        ];
        const inspect = render();
        s.teams = [t];
        c.stage = "plan"; c.baseline_accepted = true; c.baseline_report = "inspect-t1.md";
        const knownWarn = render();
        delete c.baseline_accepted; delete c.baseline_report;
        c.waves = [{}, {}];
        s.checkpoint = {id: 68, stage: "planner"};
        s.planner = ["checkpoint c68", 4];
        const stages = ["plan", "prepare", "implement", "integrate", "validate", "publish", "complete"]
          .map((stage, i) => { c.stage = stage; c.wave = i < 3 ? 0 : i === 3 ? 1 : 2; return render(); });
        const wrapCodeCtl = cleanupCtlHtml();
        s.cleanup.now = null;
        const doneCodeCtl = cleanupCtlHtml();
        return {start, useful, testsDone, idle, busy, pause, question, review, disk, blocked, inspect, knownWarn, stages, wrapCodeCtl, doneCodeCtl, after: headerState()[0]};
      } finally { ST = before; }
    }""")
    start = result["start"]
    check(start["title"] == result["inspect"]["title"] == "Pre-refactor baselines running"
          and "Refactor progress" in start["text"] and "Baseline suite · 11%" in start["text"]
          and not start["viewLog"] and result["useful"]["viewLog"] and "5 failed so far" in result["useful"]["text"]
          and "failed so far" not in start["text"]
          and start["value"] == result["testsDone"]["value"] == 0
          and "12 broken documentation links before edits" in start["text"] and start["report"] == "job/links.log"
          and "lint (exit 2)" in start["text"] and "links (exit 1)" not in start["text"]
          and result["idle"] == "held for baselines" and result["busy"] == "reviewing"
          and "No action needed now" in start["text"] and not start["bad"],
          "baseline findings stay visible without implying the run stopped, and the log shows only once it has news")
    blocked = result["blocked"]
    check(blocked["bad"] and blocked["title"] == "Refactor paused" and "Resume" in blocked["text"]
          and blocked["report"] == "inspect-t1-result.md" and "retry this stage" in blocked["text"]
          and blocked["acceptBtn"] and not result["pause"]["acceptBtn"]
          and result["pause"]["title"] == "Paused" and "Resume" in result["pause"]["text"]
          and "Free up space" in result["disk"]["text"] and "Requests" not in result["question"]["text"]
          and "retry the review" not in result["review"]["text"]
          and all(not result[k]["active"] for k in ("blocked", "pause", "question", "review"))
          and result["inspect"]["active"] and result["inspect"]["pulse"] and result["inspect"]["cancelBtn"]
          and not result["stages"][5]["cancelBtn"] and not result["stages"][6]["cancelBtn"]
          and "2 of 3 teams done" in result["inspect"]["text"] and "Team 1 working (16m)" in result["inspect"]["text"]
          and result["knownWarn"]["active"] and not result["knownWarn"]["bad"]
          and "Baseline recorded with pre-existing failures" in result["knownWarn"]["text"]
          and result["knownWarn"]["report"] == "inspect-t1.md"
          and all("No action needed" not in result[k]["text"] for k in ("blocked", "pause", "disk", "question", "review")),
          "refactor pauses give an action, requests stay in one place, active stages show live progress, and baseline failures warn without pausing")
    cl_ban = pg.evaluate("""() => {
      const box = document.createElement("div");
      const s = {pending: [], teams: [{id: "t1", phase: "coder", step: 278, steps_since_cp: 0, agents: {coder: ["step 278", 5]}}],
        cleanup: {now: {status: "running", size: "light", others: "pause", team: "t1", steps: 2}}};
      box.innerHTML = cleanupBanner(s);
      return {text: box.textContent, active: !!box.querySelector(".refactor-bar .current.active"),
        cancel: !!box.querySelector('[data-cleanup-cancel="running"]')};
    }""")
    check("Light cleanup" in cl_ban["text"] and "Step 1 of 2" in cl_ban["text"] and "step 278" in cl_ban["text"]
          and cl_ban["active"] and cl_ban["cancel"],
          f"non-refactor code cleanup shows its own live progress banner with Cancel in Command Center ({cl_ban})")
    stages = result["stages"]
    wrap = stages[6]
    check([item["value"] for item in stages] == [1, 2, 2, 2.5, 3, 4, 5]
          and stages[2]["title"] == "Code refactoring" and "Wave 2 of 2" in stages[3]["text"]
          and not any(x in stages[2]["text"] for x in ("Baseline suite", "Full suite")) and result["after"] == "Checkpoint c68"
          and wrap["title"] == "Wrapping up refactor" and "Stage 6 of 6" in wrap["text"] and "Complete" not in wrap["text"]
          and wrap["active"] and wrap["pulse"]
          and "Planner restoring research assignments" in wrap["text"] and "Planner working (4m)" in wrap["text"]
          and "Refactoring · Wrap up" in result["wrapCodeCtl"] and "Clean up the code" in result["doneCodeCtl"],
          "refactor progress follows merged waves through verification, publication, and active wrap-up without claiming complete early")


def overview_checks(pg, app: App, toy: Path, out: Path) -> None:
    refactor_wait_checks(pg)
    pg.click(f'button.proj[data-proj="{toy}"]')
    pg.click("#tab-overview")
    card = pg.locator("#reqs .rq").first
    card.wait_for(timeout=20000)
    # Explorer already challenged a claim in this project. Keep the checkpoint brief on disk for audit,
    # but do not show it as current. Refresh with the stand-in writer before checking the reading layout.
    pg.wait_for_selector("#briefing-slot .briefing", timeout=10000)
    cached = json.loads((toy / ".herdr-loop" / "briefing.json").read_text())
    check("Recent progress" in cached.get("text", "") and cached.get("checkpoint"),
          "A checkpoint generated the Project Brief before the challenge")
    pg.wait_for_function("() => brRepo === SEL && BR && !brLoading")
    check(not pg.evaluate("() => !!BR.brief?.text"), "A newly challenged claim retires the old briefing")
    pg.click("#briefing-slot [data-brief-refresh]")
    pg.wait_for_selector("#assessment .br-cols .br-col:nth-child(2)", timeout=30000)
    req_box = pg.locator("#requests").bounding_box()
    status = pg.get_by_role("region", name="Currently running")
    status_box = status.bounding_box()
    teams_box = pg.locator("#teams-sec").bounding_box()
    brief_box = pg.locator("#briefing-slot > .briefing").bounding_box()
    check(req_box and status_box and brief_box and teams_box and pg.is_hidden("#instr")
          and req_box["y"] < brief_box["y"]
          and pg.locator("#status-slot").count() == 0
          and pg.locator("#health-bar + #briefing-slot").count() == 1
          and brief_box["y"] <= status_box["y"] and status_box["y"] + status_box["height"] <= brief_box["y"] + brief_box["height"] + 2
          and brief_box["y"] + brief_box["height"] <= teams_box["y"] + 40,
          f"Currently running sits inside Project Brief below requests and run health ({status_box}, {brief_box})")
    pg.click("#planner-toggle")
    pane = pg.locator("#instr").bounding_box()
    brief = pg.locator("#briefing-slot > .briefing").bounding_box()
    check(pane and brief and pane["x"] >= brief["x"] + brief["width"] and pg.is_visible("#requests")
          and pg.is_hidden("#chat") and pg.is_visible("#composer"),
          "Planner opens beside Command Center and leaves the request and brief visible")
    planner_grip = pg.get_by_role("separator", name="Planner panel width")
    planner_grip.press("End")
    widest = pg.evaluate('$("#instr").offsetWidth')
    check(pg.evaluate('$("#v-overview").clientWidth >= 480 && $("#v-overview").scrollWidth <= $("#v-overview").clientWidth'),
          "A fully widened Planner leaves room for Command Center")
    pg.set_viewport_size({"width": 940, "height": 720})
    check(pg.evaluate("""() => {
        const pane = $("#instr").getBoundingClientRect(), view = $("#v-overview").getBoundingClientRect();
        return pane.right <= innerWidth && pane.left < view.right && $("#send").getBoundingClientRect().right <= innerWidth;
    }"""), "At narrow widths the drawer overlays the view and keeps Send in reach")
    pg.set_viewport_size({"width": 390, "height": 740})
    pg.wait_for_function('$("#instr").offsetWidth === 390')
    check(pg.evaluate('$("#send").getBoundingClientRect().right <= innerWidth && store.get("drawerWidth")') == widest,
          "A small screen temporarily limits the panel without overwriting the chosen width")
    pg.set_viewport_size({"width": 1440, "height": 900})
    pg.wait_for_function('$("#instr").offsetWidth === store.get("drawerWidth")')
    planner_grip.press("Enter")
    pg.click("#planner-close")
    links = pg.evaluate("""() => {
      const box = document.createElement("div");
      box.innerHTML = md("[Change](#hyp-H2:closed-test) [Run](#exp-exp-2) [Synthesis](#knowledge-baseline-topic)");
      return [box.querySelector("[data-xhyp]")?.dataset.revision,box.querySelector("[data-xexp]")?.dataset.xexp,
        box.querySelector("[data-xknowledge]")?.dataset.xknowledge,briefKind("Recent discoveries & changes"),
        briefKind("Next steps & decisions")];
    }""")
    check(links == ["closed-test","exp-2","baseline-topic","done","next"], "Project Brief links target exact revisions, experiments and Knowledge")
    check(pg.locator("#briefing-slot [data-visit-feed]").count() == 0
          and "since last visit" not in pg.inner_text("#briefing-slot .br-head"),
          "The Project Brief header omits the visit count and feed link")
    br_txt = pg.locator("#briefing-slot .briefing").text_content() or ""
    check("Project Brief" in br_txt and "Currently running" in br_txt and "Current Status" not in br_txt and "Recent progress" in br_txt
          and "Sticking points" in br_txt and "Coming next" not in br_txt and "Strategic assessment" not in br_txt
          and br_txt.count("What should we do next?") == 1 and "Claude Code" in br_txt and "```glossary" not in br_txt,
          f"Refreshed Project Brief has structured sections, clear model badge, and stripped glossary fence ({br_txt[:160]!r})")
    check(pg.locator("#assessment h4").all_text_contents() ==
          ["Planner’s recommendation", "Independent assessment", "What would change our mind"]
          and "Check the baseline" in pg.inner_text("#assessment strong") and br_txt.count("unfamiliar examples") == 1
          and "PLANNER:" not in br_txt and "smaller benchmark" not in br_txt,
          "One decision compares the two views and highlights a different course without exposing its draft")
    check(pg.evaluate("""() => {
        const saved = BR, box = document.createElement("div");
        try {
            BR = {review_note:{step:703,text:"The control failed.",previous:{
                text:saved.assessment.text, t:saved.assessment.t, model:"Codex", plan:"Try a larger run."}}};
            box.innerHTML = decisionHtml("");
            return box.querySelectorAll("h4").length === 3 && box.textContent.includes("Try a larger run.")
              && box.textContent.includes("Earlier assessment") && box.textContent.includes("The control failed.")
              && box.textContent.includes("unfamiliar examples") && !box.querySelector(".advice-acts");
        } finally { BR=saved; }
    }"""), "A new review keeps all three earlier sections together without live steering buttons")
    cases = pg.evaluate("""() => {
        const saved = BR, box = document.createElement("div");
        try {
            BR = {assessment:{text:"I agree. This check isolates the cause."}};
            box.innerHTML = decisionHtml("");
            const agreement = box.textContent.includes("I agree") && box.querySelectorAll("h4").length === 1;
            BR = {};
            box.innerHTML = decisionHtml(briefSections("### Next steps & decisions\\nRepeat on held-out data.").next);
            return [agreement, box.textContent.includes("Repeat on held-out data.") && !box.querySelector("[data-advice-discuss]"),
                    !decisionHtml("")];
        } finally { BR = saved; }
    }""")
    check(all(cases), "Routine, Planner-only and empty decisions avoid invented or empty sections")
    choice = pg.evaluate("""() => {
      const saved = BR.assessment, box = document.createElement("div");
      try {
        box.innerHTML = '<div data-advice-choice="checkin"></div><div data-advice-choice="request:q1"></div>'
          + '<div data-advice-choice="request:q2"></div>' + adviceLink("request:q1");
        BR.assessment = {...saved, coverage:{checkin:true,requests:["q1","q2"],addressed:["q1"]}};
        syncAdviceLinks(box);
        const shown = [...box.children].map(el => !el.hidden && el.textContent.includes("Check the baseline"));
        BR.assessment = {};
        syncAdviceLinks(box);
        return [shown, [...box.children].every(el => el.hidden && !el.textContent.includes("Check the baseline"))];
      } finally { BR.assessment = saved; }
    }""")
    check(choice == [[True, True, False, False], True],
          "Only the relevant decision and check-in show the advice, and both clear when it expires")
    check("memorization" in pg.inner_text("#assessment") and not pg.locator("#assessment summary").count(),
          "A short assessment includes the main alternative without an extra click")
    pg.evaluate(r"""() => {
      window.shortAdvice = BR.assessment;
      BR.assessment = {...BR.assessment, text: "An earlier assessment.\n\n" + "Additional detail. ".repeat(90)};
      renderBriefing();
    }""")
    check("Additional detail" not in pg.inner_text("#assessment"), "Longer legacy reasoning starts folded")
    pg.click("#assessment summary")
    check("Additional detail" in pg.inner_text("#assessment"), "Longer legacy reasoning expands in place")
    pg.evaluate("() => { BR.assessment = window.shortAdvice; delete window.shortAdvice; renderBriefing(); }")
    pg.click("[data-advice-edit]")
    pg.wait_for_function("() => document.querySelector('#msg').value.includes('smaller benchmark')")
    pg.fill("#msg", "Keep my draft")
    pg.click("#planner-close")
    pg.click("[data-advice-edit]")
    pg.wait_for_selector("#composer")
    check(pg.input_value("#msg") == "Keep my draft", "Editing advice preserves an unsent Planner message")
    pg.evaluate("() => adviceDrafts.get(SEL).token = 'superseded'")
    pg.click("#send")
    pg.wait_for_selector("#draft-notice button")
    check("replaced" in pg.inner_text("#draft-notice") and pg.input_value("#msg") == "Keep my draft",
          "Controller refuses a superseded recommendation and preserves edits")
    pg.click("#draft-notice button")
    check(pg.is_hidden("#draft-notice") and pg.input_value("#msg") == "Keep my draft",
          "Keeping the edited advice as a personal draft does not send it")
    pg.fill("#msg", "")
    pg.click("#planner-close")
    check(not pg.locator("[data-advice-discuss]").count(), "Advice uses the main Advisor button")
    pg.click("#chat-toggle")
    pg.fill("#chat-text", "Preserve this question")
    pg.click("#chat-close")
    pg.click("#chat-toggle")
    pg.wait_for_selector("#chat-text")
    check(pg.input_value("#chat-text") == "Preserve this question" and not pg.is_visible("#chat-about"),
          "Advisor keeps an unsent Advisor question and its context")
    pg.fill("#chat-text", "")
    pg.click("#chat-close")
    check("Team 2 started ablations" in br_txt and "Team 1 is waiting" in br_txt,
          "Previously generated briefs use readable team names throughout")
    labels = pg.evaluate(r"""() => {
      const cp = {id:32, t:1, kind:"checkpoint", reason:"team t1: scheduled", headline:"Team t2 merged",
        digest:"**Team t2** is ready.", merge_notes:["team t2's work was merged."], teams:{}};
      const el = document.createElement("div");
      el.innerHTML = entryHtml(cp) + externalJobNotes([{team:"t12",directive:"D003",wait:{target:"t12/out"}}]);
      const checkpoint = el.querySelector(".cp-item").textContent;
      const prose = document.createElement("div");
      prose.innerHTML = md("**Team t12** and [Team t1](#M1). `Team t1`. Team t1-coder and team t2.csv.");
      return [checkpoint, el.textContent].every(t => t.includes("Team 1: scheduled") &&
        t.includes("Team 2's work") && t.includes("Team 2 is ready.") && !/team t\d/i.test(t)) &&
        el.textContent.includes("External job from Team 12") && el.textContent.includes("t12/out") &&
        prose.textContent.includes("Team 12 and Team 1") && prose.querySelector("code").textContent === "Team t1" &&
        prose.querySelector("a").dataset.xms === "M1" && prose.textContent.includes("Team t1-coder and team t2.csv") &&
        md("Team t1",{verbatim:true}).includes("Team t1") && teamName("Team t2") === "Team 2";
    }""")
    check(labels, "Legacy checkpoints, feed and jobs show team numbers while code, paths, links and originals stay intact")
    # Hover glossary: terms auto-harvested from Project Brief + core terms work immediately without reload race
    pg.wait_for_selector("#briefing-slot .term", timeout=10000)
    term_el = pg.locator("#briefing-slot .term").first
    term_el.scroll_into_view_if_needed()
    pg.evaluate("new Promise(resolve => requestAnimationFrame(() => requestAnimationFrame(resolve)))")
    term_el.hover()
    pg.wait_for_selector("#term-pop:not([hidden])", timeout=5000)
    pop_txt = pg.locator("#term-pop").inner_text()
    check(bool(pop_txt.strip()) and "Ask Advisor" not in pop_txt,
          f"hovering a technical term in Project Brief shows instant glossary popover ({pop_txt[:90]!r})")
    pg.mouse.move(0, 0)
    pg.keyboard.press("Escape")
    # On-demand Explain: selecting an un-underlined phrase shows floating Explain pill, explains, and caches to glossary
    sel_ok = pg.evaluate("""() => {
      const root = document.querySelector('#briefing-slot .br-done .br-md') || document.querySelector('#briefing-slot .br-lead');
      if (!root) return false;
      const walk = document.createTreeWalker(root, NodeFilter.SHOW_TEXT);
      for (let n = walk.nextNode(); n; n = walk.nextNode()) {
        if (n.parentElement && n.parentElement.closest('.term')) continue;
        const i = n.nodeValue.indexOf('accuracy');
        if (i >= 0) {
          const r = document.createRange(); r.setStart(n, i); r.setEnd(n, i + 'accuracy'.length);
          const s = window.getSelection(); s.removeAllRanges(); s.addRange(r);
          root.dispatchEvent(new MouseEvent('mouseup', {bubbles: true}));
          return true;
        }
      }
      return false;
    }""")
    check(sel_ok, "selected an un-underlined phrase in Project Brief")
    pg.wait_for_selector("#explain-pill:not([hidden])", timeout=5000)
    pg.click("#explain-pill")
    pg.wait_for_function("() => { const p = document.querySelector('#term-pop'); return p && !p.hidden && p.innerText.includes('plain words'); }", timeout=20000)
    check("accuracy" in pg.locator("#term-pop").inner_text().lower(),
          "clicking floating Explain explains the selected phrase in project context and caches it")
    pg.keyboard.press("Escape")
    br_raw = pg.text_content("#briefing-slot") or ""
    check(not pg.locator("#briefing-slot .br-big").count()
          and pg.locator("#briefing-slot .br-done.br-half").count() == 1
          and pg.locator("#briefing-slot .br-stuck.br-half").count() == 1
          and not pg.locator("#br-body .br-next").count()
          and pg.locator("#briefing-slot .br-done").is_visible()
          and pg.locator("#briefing-slot .br-stuck").is_visible()
          and pg.locator("#assessment").is_visible()
          and "Recent progress" in br_raw
          and "Sticking points" in br_raw
          and br_raw.count("replication pass") == 1,
          "The Planner’s next step appears only once below progress and sticking points")
    check("Check the baseline" in pg.inner_text("#assessment") and "Independent" in pg.inner_text("#assessment"),
          "Independent strategic assessment sits cleanly alongside the brief")
    pg.locator("#briefing-slot").screenshot(path=str(out / "project-brief.png"))
    brief_file = toy / ".herdr-loop" / "briefing.json"
    before = brief_file.read_bytes()
    calls_file = app.tmp / "f" / "briefing-calls.jsonl"
    full_calls = calls_file.read_bytes()
    pg.evaluate("() => {window.originalBig = document.querySelector('#br-body .br-sec')}")
    pg.click("#br-toggle")
    check(pg.locator("#br-body").is_hidden()
          and status.locator(".br-lead").is_visible() and "replication pass" in pg.inner_text("#assessment")
          and "unfamiliar examples" in pg.inner_text("#assessment"),
          "Collapsing Project Brief leaves Currently running and the whole decision visible")
    status_calls = app.tmp / "f" / "status-calls.jsonl"
    sc_before = status_calls.read_bytes() if status_calls.exists() else b""
    status.locator("[data-status-refresh]").click()
    pg.wait_for_function("() => document.querySelector('#briefing-slot .br-now .br-lead')?.textContent.includes('Replication is under way')",
                         timeout=15000)
    pg.wait_for_function("() => !BR?.status_busy", timeout=15000)
    check(status.locator(".br-lead strong").evaluate("el => getComputedStyle(el).fontWeight") == "400"
          and status.locator(".br-lead").evaluate("el => getComputedStyle(el).fontWeight") == "400"
          and status.locator(".br-h").evaluate("el => Number(getComputedStyle(el).fontWeight) >= 600")
          and status.locator(".br-h").evaluate("el => getComputedStyle(el).fontSize") == pg.locator("#br-body .br-h").first.evaluate("el => getComputedStyle(el).fontSize"),
          "Currently running matches Project Brief's section heading and body font conventions")
    check(brief_file.read_bytes() == before and full_calls == calls_file.read_bytes()
          and (status_calls.read_bytes() if status_calls.exists() else b"") != sc_before
          and pg.evaluate("() => window.originalBig === document.querySelector('#br-body .br-sec')")
          and pg.locator("#br-body").is_hidden() and "Replication is under way" in status.inner_text()
          and "Replication is under way" not in pg.locator("#br-body").text_content(),
          "Refreshing Currently running leaves the full brief collapsed and unchanged")
    pg.click("#br-toggle")
    check(not pg.locator("#briefing-slot [data-ask]").count(), "Project Brief has no secondary Ask button")
    check("So the baseline result can be trusted" in pg.inner_text("#teams")
          and not pg.locator("#teams details [data-term]").count()
          and pg.locator("#teams .team > .agents [data-term]:visible").count() == 6
          and pg.locator("#teams .agents .act").evaluate_all(
              "items => items.every(item => item.scrollWidth <= item.clientWidth + 1)")
          and not pg.is_visible("#telemetry-strip"),
          "Both teams show their purpose and all three agents without expanding routine timings")
    pg.locator("#teams-sec").evaluate("el => el.scrollIntoView({block:'start'})")
    pg.screenshot(path=str(out / "teams-and-feed.png"))
    pg.click('#state button[title="Go to Requests"]')
    check(pg.locator("#requests").bounding_box()["y"] < 160,
          "The run status links to the actionable request instead of repeating it")
    pg.evaluate("() => refreshProject()")
    check(pg.locator('#teams [data-term="t1-coder"]').is_visible()
          and not pg.locator("#teams .team-job").count(), "Agents stay visible without empty job menus on refresh")
    check(pg.evaluate("""() => {
      const s = {...ST.state, health:{checkpoint_waiters:[
          {team:"t1",kind:"question",min:3},{team:"t2",kind:"turn",phase:"review",min:5}],
          long_turns:[{agent:"t1-coder",min:90},{agent:"t3-coder",min:61,activity:"coding"}]}};
      try {
        renderRequests(s); renderHealth(s);
        const h = $("#health-bar").textContent;
        return $("#reqs .cp-hold") && !h.includes("Team 1") && h.includes("Team 2") && h.includes("61m") && !h.includes("90m");
      } finally { renderRequests(ST.state); renderHealth(ST.state); }
    }"""), "A request explains the checkpoint delay once while unrelated alerts remain visible")
    hb_txt = pg.locator("#health-bar").inner_text() if pg.locator("#health-bar").is_visible() else ""
    check("Dual-reviewed" not in hb_txt and "First-pass OK" not in hb_txt,
          f"Run Health stays quiet about routine stats ({hb_txt!r})")
    trend = pg.evaluate("""() => {
        renderHealth({health:{preparing:{t1:2}, exploration:{measurement:4, launch:1, preparation:2,
            blocked:1, unclassified:0, total:8, reviews:90}}});
        return [document.querySelector('#exploration-progress').textContent,
                document.querySelector('#health-bar').textContent];
    }""")
    check("4 of the last 8 steps" in trend[0] and "1.5 min" in trend[0]
          and "2 preparation steps" in trend[1], "Command Center separates exploration progress and stall warnings")
    hb_clean = pg.evaluate("() => { renderHealth({health: {steps_total: 10, dual_reviewed: 10, single_reviewed: 0, checkpoint_waiters: [], long_turns: []}}); return document.querySelector('#health-bar').hidden; }")
    hb_warn = pg.evaluate("() => { renderHealth({health: {steps_total: 10, dual_reviewed: 9, single_reviewed: 1, checkpoint_waiters: [], long_turns: []}}); const b = document.querySelector('#health-bar'); return !b.hidden && b.innerText.includes('1 single-reviewed'); }")
    pg.evaluate("() => { if (ST && ST.state) renderHealth(ST.state); }")
    check(hb_clean and hb_warn, "Run Health strip hides when healthy and surfaces warnings only when there is a problem")
    # Global Search (Cmd-K / Search button) & Settings dialog (including independent BRIEFING_MODEL selector)
    pg.click("#search-btn")
    pg.wait_for_selector("#search-dlg[open]", timeout=5000)
    pg.click("#memory-open")
    pg.wait_for_selector("#v-memory[data-ready='1']:not([hidden])", timeout=10000)
    check(pg.is_checked("#memory-learn") and pg.input_value("#memory-mode") == "auto" and pg.is_hidden("#mem-history"),
          "Agent Skills defaults to learning on and sharing with all teams without auto-running history review")
    pg.uncheck("#memory-learn")
    pg.select_option("#memory-mode", "none")
    pg.click("#memory-save")
    pg.wait_for_function("() => document.querySelector('#memory-note').textContent.includes('Saved')")
    pg.click("#settings-btn")
    pg.click("#settings-memory > details > summary")
    pg.wait_for_selector("#settings-memory:has-text('Skill learning is off')")
    pg.click("#settings-cancel")
    pg.check("#memory-learn")
    pg.select_option("#memory-mode", "inspect")
    pg.click("#memory-save")
    pg.wait_for_function("() => document.querySelector('#memory-note').textContent.includes('Saved')")
    pg.click("#tab-overview")
    open_workspace(pg, "memory")
    pg.wait_for_selector("#v-memory[data-ready='1']:not([hidden])", timeout=10000)
    check(pg.is_checked("#memory-learn") and pg.input_value("#memory-mode") == "inspect",
          "Decoupled learning and planner-only sharing persist cleanly")
    check(not pg.is_visible("#mem-history"), "Normal learning needs no history controls in Memory")
    pg.click("#settings-btn")
    pg.click("#settings-memory > details > summary")
    pg.wait_for_selector("#history-start")
    check("reviewed step" in pg.inner_text("#settings-memory")
          and pg.input_value("#settings-memory .history-preview [data-model-key]") == "claude:opus"
          and pg.input_value("#settings-memory .history-preview [data-effort-key]") == "high",
          "Settings shows the reviewed work and starts on Claude Opus at high effort")
    pg.select_option("#settings-memory .history-preview [data-model-key]", "Codex")
    slow = app.tmp / "f" / "slow-history"
    slow.touch()
    pg.click("#history-start")
    pg.wait_for_selector("#settings-memory:has-text('Review started')")
    pg.click("#settings-cancel")
    pg.wait_for_function("() => document.querySelector('#learn-status').textContent.includes('Batch 1 of')")
    check("Reviewing" in pg.inner_text("#learn-status") and "0 of" in pg.inner_text("#learn-status"),
          "The active batch is visible even before the first step count changes")
    early, late, stopping = pg.evaluate("""() => [899, 900, 901].map(seconds => historyProgress({
        phase: "reading", model: "Fake", batch: 2, batches: 3, batch_size: 4, timeout: 7200,
        call_started: Date.now() / 1000 - seconds, retry_part: 2, retry_parts: 2, stopping: seconds > 900
    }))""")
    check("Taking longer" not in early and "Taking longer than usual" in late and "2h per call" in late
          and "Retry part 2 of 2" in late and "Taking longer" not in stopping,
          "Slow history calls show a quiet notice at 15 minutes and identify the retry part")
    pg.click("#learn-run")
    pg.wait_for_function("() => document.querySelector('#learn-run').textContent === 'Resume review'", timeout=10000)
    slow.unlink()
    stopped_spec = json.loads((toy / ".herdr-loop/skills/learning.json").read_text())["spec"]
    check(stopped_spec.split("@")[0] == "Codex" and "reuse matching batches" in pg.inner_text("#learn-status"),
          "Memory offers to resume with the same model after cancellation")
    check(not (toy / ".herdr-loop" / "skills" / "learned.json").exists(),
          "Cancelling history review leaves no partial drafts")
    pg.click("#learn-run")
    pg.wait_for_function("() => document.querySelector('#learn-run').textContent === 'Cancel review'")
    pg.click("#tab-overview")
    open_workspace(pg, "memory")
    pg.wait_for_function("""async () => (await get('/api/skills/learn?repo=' + encodeURIComponent(SEL))).phase === 'complete'""")
    pg.wait_for_selector("#mem-history", state="hidden", timeout=15000)
    check(pg.input_value("#memory-mode") == "inspect" and not pg.is_visible("#learn-run")
          and json.loads((toy / ".herdr-loop/skills/learned.json").read_text())["spec"] == stopped_spec,
          "Resuming preserves the model and sharing choice, then hides history controls")
    pg.screenshot(path=str(out / "project-memory.png"))
    pg.select_option("#memory-mode", "pilot")
    check(pg.is_visible("#memory-target"), "One team mode offers a target selector")
    pg.select_option("#memory-mode", "auto")
    pg.evaluate("() => loadMemory(true)")
    check(pg.input_value("#memory-mode") == "auto", "Background refresh preserves an unsaved sharing choice")
    pg.click("#memory-save")
    pg.wait_for_function("() => document.querySelector('#memory-note').textContent.includes('Saved')")
    check(pg.is_hidden("#memory-target") and pg.is_checked("#memory-learn") and pg.input_value("#memory-mode") == "auto"
          and "each team" in pg.inner_text("#memory-note"),
          "All teams sharing applies cleanly")
    pg.uncheck("#memory-learn")
    pg.click("#memory-save")
    pg.wait_for_function("() => document.querySelector('#memory-note').textContent.includes('Saved')")
    check(not pg.is_checked("#memory-learn") and pg.input_value("#memory-mode") == "auto"
          and "frozen bank" in pg.inner_text("#memory-note"),
          "Turning off learning keeps sharing independent as a frozen bank")
    pg.select_option("#memory-mode", "none")
    pg.click("#memory-save")
    pg.wait_for_function("() => document.querySelector('#memory-note').textContent.includes('Saved')")
    pg.click("#tab-overview")
    pg.click("#search-btn")
    pg.wait_for_selector("#search-dlg[open]", timeout=5000)
    pg.fill("#search-q", "baseline")
    pg.wait_for_selector("#search-res .s-hit", timeout=10000)
    check(pg.locator("#search-res .s-hit").count() >= 2, "Global Search finds hits across milestones, claims, and slides")
    pg.locator("#search-res .s-hit").first.click()
    pg.wait_for_function("() => !document.querySelector('#search-dlg').open", timeout=5000)
    pg.click("#tab-overview")
    pg.wait_for_selector("#briefing-slot select[data-model-key='BRIEFING_MODEL']", timeout=10000)
    pg.select_option("#briefing-slot select[data-model-key='BRIEFING_MODEL']", "Codex")
    pg.wait_for_timeout(300)
    pg.click("#briefing-slot [data-brief-refresh]")
    pg.wait_for_function("() => (document.querySelector('#briefing-slot .br-meta')?.innerText || '').includes('Codex')", timeout=30000)
    check("Replication is under way" in pg.locator("#briefing-slot .br-now .br-lead").inner_text(),
          "Refreshing the full brief leaves Currently running independent")
    check("Codex" in pg.locator("#briefing-slot .br-meta").inner_text(),
          "switching Project Brief model inline updates manual Refresh to use Codex and shows it clearly")
    app.post("/api/config", {"values": {"BRIEFING_MODEL": ""}})
    ctx = card.locator(".ctx").inner_text()
    check("Team 1" in ctx and "Get the baseline right" in ctx and "So the baseline result can be trusted" in ctx
          and "M1" not in ctx and "Do baseline well" not in ctx,
          f"a request's context gives the team's work in the planner's plain words, and its milestone ({ctx!r})")
    check(not card.locator(".dir-box").is_hidden() and card.locator(".dir-box").get_attribute("open") is None
          and "Do baseline well" in card.locator(".dir").text_content(),
          "the directive as written for the team is folded away under the request")
    check(card.locator(".last-box summary").inner_text().startswith("What the team did last"),
          "a request offers what the team did last")
    # a follow-up gets a reply, without resetting the agent's context and without ending the wait
    clears = sum(1 for c in fake_calls(app) if c.get("event") == "clear" and c.get("who") == "t1-coder")
    card.locator("textarea").fill("Which benchmarks are you choosing between?")
    card.locator("[data-fu]").click()
    pg.wait_for_function("() => (document.querySelector('#reqs .rq .thread') || {}).innerText?.includes('Got it')",
                         timeout=60000)
    calls = fake_calls(app)
    msg = [c for c in calls if c.get("event") == "message" and c.get("who") == "t1-coder"]
    check(msg and not msg[-1]["fresh"] and "Which benchmarks" in msg[-1]["msg"]
          and sum(1 for c in calls if c.get("event") == "clear" and c.get("who") == "t1-coder") == clears,
          "a follow-up reaches the asking agent with its context kept, and its reply shows in the request")
    check(pg.locator("#reqs .rq").count() == 1, "the question stays open after a follow-up")
    pg.screenshot(path=str(out / "requests.png"))

    # Structured Request rendering check: single complete copy (no duplication, zero "..." truncation, collapsed raw wording)
    req_chk = pg.evaluate("""() => {
      const longTitle = "Keep the existing eighty-five percent stability gate completely unchanged across both held-out behaviors before revisiting anything at the milestone checkpoint";
      const longCrux = "We need to choose whether to hold the pre-registered stability gate fixed while the second behavior runs on fresh unseen prompts, so both comparisons share one clean standard without moving goalposts mid-milestone.";
      const fakeState = Object.assign({}, ST.state, {
        requests: [{
          id: "q99", agent: "planner", since: Date.now() / 1000 - 120,
          reason: "Choose whether to keep or adjust the stability gate",
          question: "### The Crux\\nSee `scripts/run_eval.py` and `eid 1f33a29ea201` in P026.\\n### Options\\n1. **Keep gate** — Run `scripts/run_eval.py`.\\n2. **Lower gate** — Edit `research/MILESTONES.md`.",
          plain_question: "### The Crux\\n" + longCrux + "\\n### Options\\n1. **" + longTitle + "** — Preserves comparability.\\n2. **Lower the stability gate to 75% now** — Clears M1 immediately.\\n### Where the team stands\\nPlanner favors waiting; science reviewer prefers deciding now.\\n### Recommendation\\nOption 1 keeps both runs directly comparable.",
          parsed: {
            preamble: "",
            crux: longCrux,
            options_intro: "",
            options: [
              {label: "Option 1", key: "1", title: longTitle, detail: "- **Upside:** Preserves comparability across both behaviors.\\n- **Risk:** Borderline layers could still flip 20% of low-confidence prompts.", recommended: true},
              {label: "Option 2", key: "2", title: "Lower the stability gate to 75% now", detail: "- **Upside:** Clears M1 immediately.\\n- **Risk:** Weakens the structural test.", recommended: false},
            ],
            team_stance: "Planner favors waiting; science reviewer prefers deciding now.",
            recommendation: "Option 1 keeps both runs directly comparable. Choose Option 2 if you consider 75% strong enough.",
            extra: "",
          },
          thread: [],
        }],
      });
      renderRequests(fakeState);
      // Keep this fixture outside the live request list while Playwright captures it.
      const rq = document.querySelector("#reqs .rq");
      rq.id = "example-request";
      $("#requests").append(rq);
      renderRequests(ST.state);
      const visibleText = rq.innerText;
      const optBox = rq.querySelector('.opt-cards');
      const qtext = rq.querySelector('.qtext');
      const rawBox = rq.querySelector('.raw-req-box');
      const reasonHidden = !rq.querySelector('.ctx').innerText.includes("Choose whether to keep or adjust");
      const cruxCount = visibleText.split("clean standard without moving goalposts").length - 1;
      const titleCount = visibleText.split("revisiting anything at the milestone checkpoint").length - 1;
      return {
        optVisible: !optBox.hidden, reasonHidden,
        qtextHidden: qtext.hidden,
        rawPresent: !rawBox.hidden && !rawBox.open,
        cruxCount,
        titleCount,
        hasEllipsis: optBox.innerText.includes("…"),
        hasStance: optBox.innerText.toLowerCase().includes("where the team stands") && optBox.innerText.includes("science reviewer"),
        hasRec: optBox.innerText.toLowerCase().includes("recommendation") && optBox.innerText.includes("Choose Option 2"),
      };
    }""")
    check(pg.evaluate("""() => {
      const el = document.createElement("div"), q = {id: "q1", agent: "planner", since: Date.now()/1000};
      el.dataset.key = "demo:run-1:q1";
      buildQuestion(el, q);
      el.querySelector("textarea").value = "I need a comparison";
      el.querySelector("textarea").oninput();
      updateQuestion(el, {...q, plain_question: "Which baseline?"});
      if (el.querySelector("textarea").value !== "I need a comparison") return false;
      buildQuestion(el, q);
      if (el.querySelector("textarea").value !== "I need a comparison") return false;
      el.dataset.key = "demo:run-2:q1";
      buildQuestion(el, q);
      return el.querySelector("textarea").value === "";
    }"""), "a draft survives a late rewrite and reconnection, and stays private to its run")
    pg.locator("#example-request").screenshot(path=str(out / "request-clean.png"))
    pg.evaluate('$("#example-request").remove()')
    check(req_chk["optVisible"] and req_chk["qtextHidden"] and req_chk["rawPresent"]
          and req_chk["cruxCount"] == 1 and req_chk["titleCount"] == 1 and not req_chk["hasEllipsis"]
          and req_chk["hasStance"] and req_chk["hasRec"],
          f"structured Request shows ONE complete untruncated copy with hidden .qtext and collapsed raw wording ({req_chk})")
    check(pg.evaluate("""() => {
        const state = (teams, more = {}, disconnected = false) =>
          headerState({running: true, state: {teams, ...more}}, disconnected)[0];
        const wait = {phase: "wait", wait: {}}, active = {phase: "review"}, error = {error: "failed"};
        return state([wait]) === "Waiting for jobs to finish" && state([active, wait]) === "Running" &&
          state([error]) === "Blocked" && state([active, error]).includes("1 blocked") &&
          state([wait], {requests: [{}]}) === "Waiting for you" &&
          state([wait], {stopping: true}) === "Stopping" && state([active], {}, true).startsWith("Reconnecting");
    }"""), "the header distinguishes active teams, external jobs, requests, errors, stopping and a lost connection")
    check(req_chk["reasonHidden"], "a request rewritten in plain words doesn't repeat the agent's own one-line reason")
    check(pg.evaluate("""() => {
      const el = document.createElement("div");
      const q = {id: "q99", agent: "planner", question: "Three original choices", since: Date.now() / 1000,
        parsed: {options: ["1", "2", "3"].map(key => ({key, label: "Option " + key, title: "Route " + key}))}};
      buildQuestion(el, q);
      updateQuestion(el, q);
      el.querySelectorAll(".opt-card")[2].click();
      if (el.querySelector("textarea").value !== "Option 3: Route 3") return false;
      q.parsed.options[2].key = "1";
      q.parsed.options[2].label = "Option 1";
      updateQuestion(el, q);
      return !el.querySelector("[data-optsend]") && !el.querySelector(".qtext").hidden
          && el.querySelector(".qtext").textContent.includes(q.question);
    }"""), "a third card selects Option 3 and duplicate labels from older coordinators disable card sending")

    # scheduled triggers & watchpoints: custom watchpoint modal, Explorer milestone trigger, Schedule menu preset
    pg.click("#schedmenu > summary")
    task_pause = pg.locator("#schedmenu #pause-each-task")
    check(task_pause.is_visible() and not task_pause.is_checked()
          and "When to pause" not in pg.inner_text("#instr") and "Continue across" not in pg.inner_text("#instr"),
          "Schedule owns recurring task pauses and Direct the Planner only shows steering controls")
    task_pause.check()
    pg.wait_for_function("() => ST.state.checkin === true && !$('#pause-each-task').disabled")
    pg.click("#schedmenu > summary")
    pg.click("#schedmenu > summary")
    check(task_pause.is_checked(), "Pause after each task stays on when Schedule reopens")
    task_pause.uncheck()
    pg.wait_for_function("() => ST.state.checkin === false && !$('#pause-each-task').disabled")
    check(not task_pause.is_checked(), "Schedule can switch a running project back to automatic follow-ups")
    pg.click("#watch-add")
    pg.wait_for_selector("#watch-dlg[open]", timeout=5000)
    pg.fill("#wf-when", "the ablation shows a clear drop")
    pg.select_option("#wf-then", "pause")
    pg.click("#watch-form button[type='submit']")
    pg.wait_for_selector("#triggers-bar:not([hidden]) .trig-pill:has-text('the ablation shows a clear drop')", timeout=10000)
    first_oid = pg.locator("#triggers-bar .trig-pill").first.get_attribute("data-oid")
    pg.click(f'#triggers-bar [data-cancel="{first_oid}"]')
    pg.wait_for_selector("#triggers-bar[hidden]", state="attached", timeout=10000)
    check(True, "custom watchpoints appear as dismissible pills in the header bar and cancel cleanly")

    # Verify milestone "When done" trigger button was removed from Records
    open_story_page(pg, "records")
    pg.wait_for_function("!xpLoading && inRecords() && XP?._slices?.records")
    if not pg.locator("#xp-ms-group[open]").count():
        pg.click("#xp-ms-group > summary")
    pg.click('[data-xsel="M2"]')
    pg.wait_for_selector(".xh .mid:text('M2')", timeout=5000)
    check(pg.locator(".ms-trig, [data-mstrig]").count() == 0,
          "milestone 'When done' dropdown is removed from Explorer headers")
    pg.click("#tab-overview")

    # header Schedule menu: Notify after next step (will fire when we answer the coder's question below)
    pg.click("#schedmenu > summary")
    pg.click('[data-sched="step_done:notify"]')
    pg.wait_for_selector("#triggers-bar:not([hidden]) .trig-pill:has-text('Notify after next step')", timeout=10000)
    check(True, "Schedule menu sets a one-click trigger pill")

    # Standing Rules panel retired: steering & persistent human constraints go through Direct the Planner -> NOTEBOOK.md
    check(pg.locator("#rules-sec").count() == 0 and pg.locator("#note-form").count() == 0,
          "Standing Rules panel is removed from Command Center")

    # Direct the Planner uses the same space as Advisor and keeps the composer below the transcript.
    pg.click("#planner-toggle")
    check(pg.locator("#to").count() == 0, "Direct the Planner targets the planner directly without an agent dropdown")
    msg_box = pg.locator("#msg").bounding_box()
    send_box = pg.locator("#send").bounding_box()
    check(send_box["x"] >= msg_box["x"] + msg_box["width"]
          and msg_box["y"] <= send_box["y"] < msg_box["y"] + msg_box["height"]
          and pg.locator("#composer").bounding_box()["height"] <= msg_box["height"] + 1,
          "Send sits beside the planner message without reserving an empty row below it")
    draft = "Please remind the planner to keep the ablation small."
    pg.fill("#msg", draft)
    pg.click("#planner-toggle")
    pg.evaluate("renderInstructions(ST.state)")
    check(pg.get_attribute("#planner-toggle", "aria-pressed") == "false"
          and pg.is_hidden("#composer") and pg.is_hidden("#proj-inst-slot") and pg.is_hidden("#planner-info")
          and pg.evaluate('store.get("drawer:" + SEL) === ""'),
          "Direct the Planner stays collapsed on refresh and remembers the choice for this project")
    pg.press("#planner-toggle", "Enter")
    check(pg.is_visible("#composer") and pg.input_value("#msg") == draft,
          "Reopening Direct the Planner by keyboard preserves the draft")
    pg.press("#msg", "Shift+Enter")
    check(pg.input_value("#msg").endswith("\n"), "Shift+Enter adds a line without sending")
    pg.press("#msg", "Enter")
    pg.wait_for_selector("#convo .exch-q", timeout=3000)
    pg.wait_for_selector("#convo .receipt li:has-text('queued a message')", timeout=60000)
    pg.wait_for_function("() => !document.querySelector('#send').disabled && transcript.rows.length")
    check(pg.locator("#convo .exch-q").all_inner_texts().count(draft) == 1,
          "Planner reconciles optimistic send with live state and durable history once")
    pg.press("#msg", "ArrowUp")
    check(pg.input_value("#msg") == draft, "ArrowUp recalls a previous message")
    pg.press("#msg", "ArrowDown")
    check(not pg.input_value("#msg"), "ArrowDown returns to the empty draft")
    pg.click("#planner-toggle")
    check(pg.is_hidden("#convo") and not pg.text_content("#planner-note"),
          "Closing Planner after reading a reply leaves the button clear")
    pg.click("#planner-toggle")
    convo_box = pg.locator("#convo").bounding_box()
    comp_box = pg.locator("#composer").bounding_box()
    check(convo_box and comp_box and convo_box["y"] + convo_box["height"] <= comp_box["y"] + 2,
          f"Direct the Planner conversation renders above the blank reply box ({convo_box}, {comp_box})")
    pg.wait_for_function("() => ST.state.queued.some(q => q.agent === 'planner')", timeout=10000)
    check(pg.locator("#v-overview [data-untell], #planner-queued, #hyp-sec").count() == 0
          and "Checkpoints & beliefs" not in pg.inner_text("#dash")
          and not pg.locator("#cps-sec").count()
          and not pg.locator("#v-overview #feedsec").count() and pg.is_visible("#tab-story") and not pg.locator("#tab-evidence").count(),
          "Command Center keeps Teams and uses Story for reading and audit history")
    check(not pg.locator("#cc-objective").count(), "Overview omits the redundant objective strip")
    shared = "Check the same control for both reviewers. <img src=x onerror=alert(1)>"
    for recipient in ("t1-bugs", "t1-science"):
        assert app.post("/api/cmd", dict(repo=str(toy), cmd="tell", args=[recipient, shared]))["ok"]
    stale = app.post("/api/cmd", dict(repo=str(toy), cmd="untell", args=["t1-bugs", "1", "old instruction"]))
    check(not stale["ok"], "An outdated queue position cannot withdraw a different instruction")
    open_workspace(pg, "agents")
    pg.wait_for_selector("#agent-queue:not([hidden])", timeout=10000)
    check(not pg.locator("#agent-queue").evaluate("el => el.open"), "Pending instructions start collapsed in Agents")
    pg.click("#agent-queue > summary")
    pg.wait_for_selector('#agent-queue [data-untell="t1-science"]', timeout=10000)
    queue = pg.locator("#agent-queue")
    check(queue.inner_text().count(shared) == 1 and queue.locator("img").count() == 0
          and "Team 1 · Bug reviewer" in queue.inner_text() and "Team 1 · Science reviewer" in queue.inner_text()
          and "Keep the ablation small" in queue.inner_text(),
          "Shared instructions appear once with named recipients beside the queued planner message")
    for recipient in ("t1-bugs", "t1-science", "planner"):
        button = queue.locator(f'[data-untell="{recipient}"]')
        button.click()
        button.wait_for(state="detached", timeout=10000)
        if recipient == "t1-bugs":
            check(queue.is_visible() and shared in queue.inner_text() and "Team 1 · Science reviewer" in queue.inner_text(),
                  "Withdrawing the bug reviewer's copy leaves the science reviewer's copy pending")
    check(queue.is_hidden(), "The empty queue disappears in Agents")
    pg.click("#tab-overview")
    st_file = toy / ".herdr-loop" / "steering.jsonl"
    check(st_file.is_file() and "keep the ablation small" in st_file.read_text().lower()
          and "keep the ablation small" not in (toy / ".herdr-loop" / "feed.jsonl").read_text().lower(),
          "Direct the Planner saves full history to private steering.jsonl without polluting feed.jsonl")
    history = pg.evaluate("""() => {
      const original = transcript;
      transcript = {...transcript,rows:Array.from({length:12},(_,i) => ({prompt:"Steer "+i,reply:"reply ".repeat(95),
        to:"planner",msg_id:"m"+i,run_id:"r",sent_at:i+1})),checkpoints:[{id:32,t:3.5}],earlier:1,follow:true};
      renderTranscript();
      const box = $("#convo"), bottom = box.scrollHeight - box.scrollTop - box.clientHeight < 2;
      box.scrollTop = 45; box.dispatchEvent(new Event("scroll"));
      transcript.rows.push({prompt:"New",reply:"new",sent_at:40,msg_id:"m12",run_id:"r"});
      renderTranscript();
      const result = [bottom,box.scrollTop === 45,!$("#convo-latest").hidden,!!box.querySelector("[data-earlier]"),
        box.innerText.includes("Checkpoint c32"),box.querySelector(".exch-prose").innerText.length > 500];
      transcript = original; renderTranscript(); return result;
    }""")
    check(all(history), f"Planner history starts at latest, preserves scrollback and shows full replies ({history})")
    # Project instructions drawer inside Direct the Planner: collapsed by default, scope badges, in-place Add / Revise / Retire prefill
    nb_path = toy / ".herdr-loop" / "NOTEBOOK.md"
    old_nb = nb_path.read_text() if nb_path.exists() else None
    nb_path.write_text(
        "# Notebook\n\n## Human constraints\n"
        "- [always] **Budget cap:** Keep total API spend under $20.\n"
        "- [confirmation-only] **Holdout split:** Never evaluate on split Z until final confirmation.\n"
    )
    pg.evaluate("() => refreshProject()")
    pg.wait_for_selector("#instr #proj-inst-box > summary:has-text('2 active')", timeout=10000)
    check(not pg.locator("#instr #proj-inst-box").evaluate("el => el.open")
          and "1 confirmation-only" in pg.inner_text("#instr #proj-inst-box > summary"),
          "Direct the Planner shows Project instructions collapsed with active & confirmation-only counts")
    pg.click("#instr #proj-inst-box > summary")
    pg.wait_for_selector("#instr #proj-inst-box .inst-item")
    inst_live = pg.inner_text("#instr #proj-inst-box")
    check("Settings → Protected paths" in inst_live and "Always" in inst_live and "Confirmation only" in inst_live
          and "Budget cap" in inst_live and "Holdout split" in inst_live,
          "Project instructions inside Direct the Planner explains compliance and labels Always vs Confirmation only")
    pg.click("#instr [data-inst-add]")
    check(pg.input_value("#msg") == "Please remember this project instruction: ",
          f"Add instruction pre-fills Direct the Planner in place ({pg.input_value('#msg')!r})")
    pg.click("#instr [data-inst-revise='Budget cap']")
    check("Please revise the project instruction “Budget cap”:" in pg.input_value("#msg"),
          f"Revise swaps an unmodified prefill to target the selected instruction ({pg.input_value('#msg')!r})")
    pg.click("#instr [data-inst-retire='Holdout split']")
    check("Please retire the project instruction “Holdout split”" in pg.input_value("#msg"),
          f"Retire pre-fills a safety-checked planner retirement request ({pg.input_value('#msg')!r})")
    pg.fill("#msg", "My custom note")
    pg.click("#instr [data-inst-add]")
    check(pg.input_value("#msg") == "My custom note",
          "Instruction buttons never clobber custom text the user typed in Direct the Planner")
    pg.fill("#msg", "")
    pg.screenshot(path=str(out / "instructions.png"))
    if old_nb is None:
        nb_path.unlink(missing_ok=True)
    else:
        nb_path.write_text(old_nb)
    pg.click("#instr #proj-inst-box > summary")
    pg.evaluate("() => refreshProject()")

    # Story Progress & Evidence Activity: steps, checkpoints, open question, filters, what's new
    open_story(pg, "progress")
    pg.wait_for_selector(".tl-reader h2")
    # Capture the reviewed chapter, even when a newer launch is still unwritten.
    if pg.is_visible("#planner-close"):
        pg.click("#planner-close")
    reviewed = pg.locator(".tl-nav [data-chapter]").filter(has_text="Testing the baseline").first
    if reviewed.count():
        reviewed.evaluate("b => { if (b.closest('details')) b.closest('details').open = true; }")
        reviewed.click()
        pg.wait_for_selector(".tl-reader .tl-evidence")
    pg.screenshot(path=str(out / "timeline.png"))
    open_story_page(pg, "activity")
    pg.wait_for_selector("#feedsec:not([hidden]) .fe.step", timeout=10000)
    check(pg.locator(".fe.step").count() >= 4 and pg.locator(".fe.cp").count() >= 2
          and not pg.locator(".fe.step .mschip").count(), "Timeline shows current steps without historical milestone labels")
    check("Waiting for your answer" in pg.locator(".fe.ask").first.inner_text(), "the open question is in the feed")
    check("Get the baseline right" in pg.locator(".fe.step .ws").all_inner_texts()
          and "Get the baseline right" in pg.locator(".team .ws").all_inner_texts(),
          "steps in the feed and the team cards name the work in plain words")
    check(pg.locator(".fe:has-text('You requested a record change')").count() == 1, "your challenge of a claim is in the feed")
    check(not pg.is_visible("#f-team") and not pg.is_visible("#f-kind"), "The Feed starts without a row of filters")
    pg.locator(".fe.step").first.evaluate("el => el.scrollIntoView({block:'start'})")
    pg.screenshot(path=str(out / "feed-steps.png"))
    row = pg.locator("#feed [data-from-activity]").first
    target = row.get_attribute("data-story-step")
    row.press("Enter")
    pg.wait_for_selector(".tl-event.target .feed-detail:visible")
    check(pg.locator(".tl-event.target").get_attribute("data-tl-event") == target,
          "All activity opens the exact step in Story")
    pg.click("[data-return-activity]")
    pg.wait_for_selector("#feedsec:visible")
    pg.click("#feed-filter")
    pg.select_option("#f-team", "t2")
    pg.wait_for_function("() => [...document.querySelectorAll('.fe.step .fteam')].every(x => x.textContent === 'Team 2')",
                         timeout=10000)
    teams = set(pg.locator(".fe.step .fteam").all_inner_texts())
    check(teams == {"Team 2"}, f"filtering by team shows only Team 2's steps ({teams})")
    pg.select_option("#f-team", "")
    pg.select_option("#f-kind", "questions")
    pg.wait_for_function("() => !document.querySelector('.fe.step')", timeout=10000)
    check(pg.locator(".fe.step").count() == 0 and pg.locator(".fe.ask").count() >= 1, "filtering by kind")
    pg.select_option("#f-kind", "")
    pg.evaluate("localStorage.setItem('feedSeen:' + SEL, '0'); fdSeen = 0; loadFeed(true)")
    pg.wait_for_selector("#feed .fe.new", timeout=10000)
    check(pg.inner_text("#feed-new") == f"{pg.evaluate('FD.new_count')} new" and pg.is_visible("#feed-read"),
          "The new-entry count sits beside Activity")
    pg.focus("#feed-new")
    pg.wait_for_selector('#term-pop:has-text("last marked the activity")')
    check("filters" in pg.inner_text("#term-pop"), "The badge explains which feed entries count on focus")
    pg.focus("#feed-read")
    pg.locator("#feedsec").scroll_into_view_if_needed()
    pg.screenshot(path=str(out / "feed.png"))
    pg.click("#feed-read")
    pg.wait_for_selector("#feed-read", state="hidden", timeout=10000)
    check(pg.locator(".fe.new").count() == 0 and pg.is_hidden("#feed-new"),
          "Marking the feed as read clears both the dots and the count")

    # Answers stay with the original question even when it has moved off the preview.
    pg.wait_for_selector("#feed .fe.ask", timeout=10000)
    pg.click("#tab-overview")
    # answering an open question via a Research Advisor draft clears the blockage directly (no copy-paste)
    select_for_advisor(pg, card.locator(".rhead"))
    pg.wait_for_selector("#chat:not([hidden]) #chat-about:has-text('question')", timeout=10000)
    pg.click("#chat-new")
    pg.wait_for_function("() => document.querySelectorAll('#chat-msgs .cm:not(.empty)').length === 0", timeout=10000)
    check(not card.locator("[data-ask]").count(), "Questions use the main Advisor")
    pg.wait_for_selector("#chat-about:not([hidden])", timeout=5000)
    pg.fill("#chat-text", "Please draft planner response for this.")
    pg.press("#chat-text", "Enter")
    pg.wait_for_selector("#chat-msgs .draft [data-chans]", timeout=30000)
    check("still waiting for an answer" in pg.locator("#chat-msgs .draft").last.inner_text()
          and "Send as answer to q1" in pg.locator("#chat-msgs .draft [data-chans]").last.inner_text(),
          "if Advisor drafts PLANNER: during an open-question thread, Sloop warns and offers Send as answer to q1")
    pg.fill("#chat-text", "Please draft answer to clear it.")
    pg.press("#chat-text", "Enter")
    pg.wait_for_function("() => document.querySelectorAll('#chat-msgs .draft [data-chans]').length >= 2", timeout=30000)
    ans_draft = pg.locator("#chat-msgs .draft").last
    check("Draft answer to" in ans_draft.locator(".dhead").inner_text()
          and "Send answer to q1" in ans_draft.locator("[data-chans]").inner_text(),
          "Advisor ANSWER q1: draft renders a one-click Send answer to q1 action")
    ans_draft.locator("[data-chans]").click()
    open_story_page(pg, "activity")
    pg.wait_for_selector(".fe.ask .fanswer:has-text('held-out benchmark')", timeout=60000)
    pg.wait_for_selector("#reqs .rq", state="detached", timeout=15000)
    # The answer and the draft receipt arrive in independent requests.
    ans_draft.locator(".hint").filter(has_text="Answered q1 at").wait_for(timeout=15000)
    check("Answered q1 at" in ans_draft.inner_text(),
          "sending an Advisor answer draft clears the open question blockage and records the answer in Activity")
    pg.click("#chat-close")
    pg.click("#tab-overview")
    pg.wait_for_selector("#reqs [data-key^='o:'] [data-ack]", timeout=90000)
    check(True, "a fired order becomes a request")
    pg.screenshot(path=str(out / "fired.png"))
    pg.click("#reqs [data-key^='o:'] [data-ack]")
    pg.wait_for_selector("#reqs [data-key^='o:']", state="detached", timeout=10000)
    open_story_page(pg, "activity")
    pg.wait_for_selector(".fe:has-text('Watchpoint')", timeout=10000)
    check(pg.locator(".fe:has-text('Watchpoint')").count() >= 1, "a fired watchpoint is acknowledged, and is in Activity")
    pg.click("#tab-overview")
    pg.evaluate("() => loadBriefing(true)")
    pg.wait_for_selector("#assessment", timeout=10000)
    bg_check = pg.evaluate("""() => {
      const rgb = el => {
        const s = getComputedStyle(el).backgroundColor;
        const n = s.match(/[\\d.]+/g).map(Number);
        return s.startsWith("color(") ? n.map(x => Math.round(x * 255)) : n;
      };
      const now = rgb(document.querySelector("#briefing-slot .br-now"));
      const next = rgb(document.querySelector("#assessment"));
      const sheet = rgb(document.querySelector("#briefing-slot .briefing"));
      const dist = (a, b) => Math.hypot(a[0]-b[0], a[1]-b[1], a[2]-b[2]);
      return {now, next, sheet, lighterBlue: next[2] > next[0] && dist(next, sheet) > 0 && dist(next, sheet) < dist(now, sheet)};
    }""")
    check(pg.locator("#cc-decisions").count() == 0 and bg_check["lighterBlue"],
          f"Overview omits Recent human decisions and tints What should we do next lighter blue than Current Status ({bg_check})")
    # An agent stuck at a menu in its terminal: the request says what it asks, and the menu's options are buttons
    name = next(c["args"][0] for c in fake_calls(app)
                if c.get("cmd") == "agent start" and c["args"][0].endswith("-t1-science"))
    opts = ["Yes, proceed (y)", "Yes, and don't ask again for `git push` (p)", "No, and tell it what to do differently (esc)"]
    (app.tmp / "f" / f"menu-{name}.json").write_text(json.dumps(
        {"question": "  Would you like to run the following command?\n\n  $ git push origin main", "options": opts, "cursor": 0}))
    bcard = pg.locator('#reqs [data-key="b:t1-science"]')
    bcard.wait_for(timeout=60000)
    btxt, bopts = bcard.inner_text(), bcard.locator(".term-opts button").all_inner_texts()
    check("wants your OK before it goes on" in btxt and "$ git push origin main" in btxt
          and bopts == ["Yes, proceed", "Yes, and don't ask again for `git push`", "No, and tell it what to do differently"],
          f"an agent stuck at a menu in its terminal: its request says what it asks, with the options as buttons ({bopts})")
    pg.screenshot(path=str(out / "terminal-menu.png"))
    bcard.locator(".term-opts button", has_text="don't ask again").click()
    bcard.wait_for(state="detached", timeout=30000)
    chose = [json.loads(x) for x in (app.tmp / "f" / "menu.jsonl").read_text().splitlines()]
    check(chose == [{"agent": name, "chose": opts[1]}],
          f"clicking an option chooses it in the agent's terminal, and the request goes ({chose})")


def explorer_checks(pg, app: App, toy: Path, fresh: Path, out: Path) -> None:
    pg.click(f'button.proj[data-proj="{toy}"]')
    open_story(pg, "how")
    pg.wait_for_selector(".xdetail .research", timeout=20000)
    check(pg.locator(".xlist-nav .xprimary .xt").all_inner_texts() == ["Overview"]
          and pg.locator('[data-story-extra="records"]').is_visible(),
          "Story → Capabilities keeps a clean narrative sidebar and links to Records")
    open_story_page(pg, "records")
    pg.click('[data-xsel="unlinked"]')
    pg.wait_for_selector('[data-open="claims:project"] > summary')
    check(pg.locator('[data-open="claims:project"]:not([open])').count() == 1 and
          pg.locator('.claims-list .claim[data-claim="base-acc"]').count() == 1,
          "Project evidence has the supported claim once, in a collapsed drawer")
    check(pg.evaluate("""() => {
        const m = {id:"project", claims:["base-acc","split-clean"], findings:[], new_claims:[], new_findings:[]}, [a, b] = m.claims.map(id => XP.claims[id]);
        const old = a.status;
        try {
          a.status = 'contested';
          a.history.push({status: 'contested', t: 1, why: 'Earlier concern'});
          b.pending.push({do: 'claim_status', status: 'contested', t: 2, why: 'Latest concern'});
          const node = document.createElement('div');
          node.innerHTML = evidenceHtml(m);
          const alert = node.querySelector('.claim-alert');
          return alert.querySelector('[data-xclaim]').dataset.xclaim === b.id
            && alert.querySelector('div').textContent.includes('Latest concern')
            && alert.querySelector('details').textContent.includes('Earlier concern')
            && !node.querySelector('.claims-list').closest('details').open;
        } finally { a.status = old; a.history.pop(); b.pending.pop(); }
    }"""), "The newest objection stays visible above the collapsed claims with older concerns one click away")
    pg.click('[data-open="claims:project"] > summary')
    pg.select_option("#claim-status", "proposed")
    pg.fill("#claim-q", "split-clean")
    check(pg.locator(".claims-list .claim:visible").count() == 1, "Claim filters combine")
    pg.evaluate("openClaim('base-acc')")
    pg.wait_for_selector('.claim[data-claim="base-acc"] details[open]')
    check(not pg.input_value("#claim-q") and pg.input_value("#claim-status") == "all", "A citation clears filters")
    claim = pg.locator('.claim[data-claim="base-acc"]')
    check("the held-out split is clean" in claim.locator(".cwhy").inner_text()
          and "Why it's supported" not in claim.locator(".cwhy").inner_text(),
          "a claim gives its basis without repeating 'Supported' in the label")
    pg.wait_for_timeout(300)
    check("Get the baseline right" in claim.locator(".corigin").inner_text() and "Team 1" in claim.locator(".corigin").inner_text(),
          f"an expanded claim says which work it came from ({claim.locator('.corigin').inner_text()!r})")
    check(claim.locator(".badge").count() == 3 and claim.locator(".katex").count() == 1,
          "a claim shows its badges (pre-registered, independently reviewed, replicated), and math in its statement")
    # Hovering a provenance badge shows an instant popover definition (no broken native title)
    rep_badge = claim.locator(".badge", has_text="replicated").first
    rep_badge.hover()
    pg.wait_for_selector("#term-pop:not([hidden])", timeout=5000)
    bpop = pg.locator("#term-pop").inner_text()
    check("concordant repeat" in bpop and "Ask Advisor" not in bpop,
          f"hovering a provenance badge opens an instant popover explanation ({bpop!r})")
    pg.mouse.move(0, 0)
    pg.keyboard.press("Escape")
    items = claim.locator(".evid li").all_inner_texts()
    check(len(items) == 2 and items[0].startswith("Three seeds reach 90% on held-out data")
          and claim.locator(".evid li").first.locator(".src").count() == 2,
          f"evidence says what each source shows; two experiments that show the same thing share a line ({items})")
    # file source jumps directly to the Code tab (one home for reading files & diffs)
    claim.locator(".src", has_text="document").first.click()
    claim.locator(".x-inline [data-preview-file]").first.click()
    pg.wait_for_selector("#v-code:not([hidden]) .code-tbl", timeout=10000)
    check("t1-coder-1.txt" in pg.locator(".cd-crumb").inner_text()
          and pg.locator(".code-tbl .lc").first.inner_text().strip() == "x",
          "file source opens directly in the Code tab")
    open_story_page(pg, "records")
    pg.wait_for_selector(".xp .claims-list", timeout=10000)
    claim = pg.locator('.claim[data-claim="base-acc"]')
    # universal glossary popover on a term from OBJECTIVE.md ## Terms (must beat CORE_GLOSSARY's 'held-out')
    term_el = pg.locator(".xdetail .term", has_text="held-out data").first
    term_el.wait_for(timeout=5000)
    term_el.click()
    pg.wait_for_selector("#term-pop:not([hidden])", timeout=5000)
    check("examples kept aside during training" in pg.locator("#term-pop").inner_text(),
          "universal glossary popover shows the term definition from OBJECTIVE.md")
    pg.locator(".xdetail h2.xh").click()
    check(pg.locator(".argmap").count() == 0, "ugly Mermaid visual map is removed from milestone pages")
    claim.locator(".src", has_text="experiment").first.click()
    check("Hypothesis" in claim.locator(".x-inline").first.inner_text() and not pg.is_visible("#dlg"),
          "The experiment and its hypothesis open beneath their evidence")
    claim.locator(".src", has_text="experiment").first.click()
    select_for_advisor(pg, claim.locator(".chead").first)
    check(pg.is_visible("#chat-about") and not claim.locator(".askit").count(),
          "Selecting a claim and opening the main Advisor attaches the selection")
    pg.click("#planner-toggle")
    pg.click("#chat-toggle")
    check(pg.is_visible("#chat-about"),
          "Switching drawers preserves the selected claim for Advisor")
    # Closing the Advisor without chatting must clear the attached item bubble before reopening via top Advisor button
    pg.click("#chat-close")
    pg.wait_for_selector("#chat[hidden]", state="attached", timeout=5000)
    pg.click("#chat-toggle")
    pg.wait_for_selector("#chat:not([hidden])", timeout=5000)
    check(pg.locator("#chat-about").is_hidden(),
          "closing the Advisor without chatting clears the attached reference bubble when reopening via Advisor")
    pg.screenshot(path=str(out / "explorer.png"))
    pg.evaluate("renderExplorer()")
    check(claim.locator("details").get_attribute("open") is not None, "an opened claim stays open as the view refreshes")
    claim.locator("[data-challenge]").click()
    pg.fill("#dlg-input", "Only one seed so far.")
    pg.click("#dlg-ok")
    pg.wait_for_selector(".claim .pend", timeout=10000)
    check("Contested" in claim.locator(".pend").inner_text(), "challenging a claim holds 'contested' for the checkpoint")
    if not pg.locator("#xp-ms-group[open]").count():
        pg.click("#xp-ms-group > summary")
    pg.click('[data-xsel="M1"]')
    pg.wait_for_selector(".xh .mid:text('M1')")
    check("split is checked for leakage" in pg.inner_text("ul.crit"), "historical success criteria remain readable")
    select_for_advisor(pg, pg.locator(".xdetail > .prose").first)
    check(not pg.locator(".selask").count(), "Selecting text adds no floating Ask button")
    check("Measure the baseline" in pg.locator("#chat-about").inner_text(), "selected text can be asked about")
    pg.click("#chat-close")
    short = pg.add_style_tag(content="#explorer .xlist-nav{max-height:150px}")
    nav_top = "() => document.querySelector('#explorer .xlist-nav').scrollTop"
    pg.evaluate("() => { const n = document.querySelector('#explorer .xlist-nav'); n.scrollTop = n.scrollHeight; }")
    pg.locator('[data-xsel="M2"]').scroll_into_view_if_needed()
    before = pg.evaluate(nav_top)
    pg.click('[data-xsel="M2"]')
    pg.wait_for_selector(".xh .mid:text('M2')", timeout=5000)
    after = pg.evaluate(nav_top)
    check(before > 0 and after == before,
          f"clicking a milestone keeps the list where it was scrolled (from {before} to {after})")
    short.evaluate("e => e.remove()")
    check(not pg.locator(".stands ul.now li").count(), "no team is assigned to a historical milestone")
    pg.screenshot(path=str(out / "explorer-m2.png"))
    q = pg.locator('.xi[data-xsel="goals"] .xq')
    check("beat the baseline on held-out data?" in q.inner_text() and q.locator(".katex").count() == 1,
          "the list shows the project's question under the scientific objective, with its math, so it reads as an item to open")
    pg.click('[data-xsel="goals"]')
    check(pg.locator(".xdetail > .prose .katex").count() == 1 and "Scientific objective" in pg.locator(".xdetail h2.xh").inner_text(),
          "the scientific objective renders, with math")
    check(pg.locator("#explorer .xlist h3").count() == 0 and pg.locator("#xp-ms-group[open]").count() == 1,
          "Research Record sidebar removes the 'Also' heading and renders Milestones as a collapsible group")
    pg.click("#xp-ms-group > summary")
    check(pg.locator("#xp-ms-group[open]").count() == 0 and pg.locator('[data-xsel="M2"]').is_hidden(),
          "clicking Milestones collapses the milestone list")
    pg.evaluate("renderExplorer()")
    check(pg.locator("#xp-ms-group[open]").count() == 0,
          "collapsed Milestones state persists across re-renders")
    pg.click("#xp-ms-group > summary")
    check(pg.locator("#xp-ms-group[open]").count() == 1 and pg.locator('[data-xsel="M2"]').is_visible(),
          "clicking Milestones again expands the milestone list")
    pg.click('[data-xsel="decisions"]')
    check(pg.locator(".decisions li").count() >= 2, "your decisions are listed")
    open_story_page(pg, "experiments")
    pg.wait_for_selector(".exp-card", timeout=5000)
    if pg.locator('[data-plain-ms="comparisons:recent"]').count():
        if not pg.is_visible('[data-plain-ms="comparisons:recent"]'):
            pg.click('[data-exp-toggle="exp-summaries"]')
        pg.click('[data-plain-ms="comparisons:recent"]')
    pg.wait_for_function("() => XP.plain?.comparisons?.ready > 0 && !XP.plain.busy", timeout=30000)
    first = pg.locator(".exp-card").first
    check("How often did the baseline" in first.inner_text() and "What this means" in first.inner_text()
          and "training" in first.inner_text(), "Experiments lead with a reviewed question, answer and interpretation")
    check(pg.locator(".exp-card").count() >= 2 and not first.locator(".exp-poe").is_visible()
          and "exp-1" not in first.inner_text() and "exp-2" not in first.inner_text(),
          "Raw predictions, metric names and experiment IDs stay behind the details control")
    pg.screenshot(path=str(out / "experiment-writeups.png"))
    pg.wait_for_function("() => !xpLoading")
    refresh = pg.evaluate("""async () => {
      const original = get, first = XP;
      let calls = 0, release;
      const delayed = new Promise(r => { release = r; });
      get = async url => {
        if (!url.startsWith("/api/record")) return original(url);
        const seq = ++calls;
        if (seq === 1) await delayed;
        return {...first, refreshSequence:seq};
      };
      try {
        const started = loadExplorer();
        loadExplorer(); loadExplorer();
        const input = $("#exp-q");
        input.focus(); input.value = xpExpQuery = "exp";
        input.setSelectionRange(1,2);
        release(); await started;
        const updated = $("#exp-q");
        return [calls, XP.refreshSequence, updated.value, updated === document.activeElement,
                updated.selectionStart, updated.selectionEnd];
      } finally {
        get = original; XP = first; xpExpQuery = ""; renderExplorer();
      }
    }""")
    check(refresh == [2, 2, "exp", True, 1, 2],
          f"Updates arriving during a slow read fetch the latest record once and retain the selection ({refresh})")
    pg.evaluate("""() => {
      window.beforeFilter = XP;
      XP = {...XP, experiments:XP.experiments.slice(0,2).map((e,i) => ({...e,group_key:"cg:example",
        arm:i?"control":"branch-a", metrics:{accuracy:i?0.5:0.8}}))}; renderExplorer()
    }""")
    pg.fill("#exp-q", "branch-a")
    check("1 of 2 methods matched your search" in pg.inner_text(".exp-group"),
          "Searching an arm in a comparison keeps the full comparison group and notes how many arms matched")
    pg.click('.exp-group [data-exp-group="cg:example"]')
    check(pg.locator(".exp-group [data-exp]").count() == 2 and pg.locator(".exp-group [data-exp] .exp-match").count() == 1,
          "Expanding the matched comparison shows both the matching arm and its baseline/control, highlighting the match")
    pg.evaluate("() => { XP=window.beforeFilter; delete window.beforeFilter; xpExpQuery=''; renderExplorer() }")
    first.locator(".exp-details > summary").click()
    exp_txt = first.inner_text().lower()
    check("predicted" in exp_txt and "observed" in exp_txt,
          "Opening a run preserves the original prediction and observed metrics")
    if not pg.is_visible('[data-expf="prereg"]'):
        pg.click('[data-exp-toggle="exp-filters"]')
    pg.click('[data-expf="prereg"]')
    check(pg.locator(".exp-card").count() >= 2, "Pre-registered filter shows pre-registered experiments")
    if pg.locator(".exp-card [data-preview-commit]").count():
        pg.locator(".exp-card [data-preview-commit]").first.click()
        pg.wait_for_selector("#v-code:not([hidden]) .diff-view", timeout=10000)
        check(True, "clicking an experiment's commit opens its diff directly in the Code tab")
        open_story_page(pg, "experiments")
        pg.wait_for_selector('[data-expf="all"]', timeout=5000)
    pg.click('[data-expf="all"]')
    # Priority 3: Experiment comparison table, sorting, 2-run diff drawer, and no blind Best badge
    pg.click('[data-expv="table"]')
    pg.wait_for_selector(".exp-table tbody tr", timeout=5000)
    check(pg.locator(".exp-table tbody tr").count() >= 2 and pg.locator(".exp-badge-best").count() == 0,
          "Experiments Table view lists rows and never assigns a blind Best badge without a comparison group")
    metric_sorts = pg.locator('.exp-table [data-expsort^="m:"]')
    if metric_sorts.count():
        metric_sorts.first.click()
        check("▼" in metric_sorts.first.inner_text() or "▲" in metric_sorts.first.inner_text(),
              "clicking a numeric metric column header sorts the comparison table")
    cmps = pg.locator(".exp-table [data-exp-cmp]")
    cmps.nth(0).check()
    cmps.nth(1).check()
    pg.wait_for_selector(".exp-cmp-drawer", timeout=5000)
    cmp_txt = pg.locator(".exp-cmp-drawer").inner_text()
    check("Comparing" in cmp_txt and "Δ (B − A)" in cmp_txt,
          "checking 2 experiments opens the inline Compare 2 runs drawer with metric deltas")
    pg.click("[data-exp-cmp-clear]")
    check(pg.locator(".exp-cmp-drawer").count() == 0, "clearing comparison closes the 2-run diff drawer")
    pg.click('[data-expv="cards"]')
    pg.wait_for_selector(".exp-card", timeout=5000)
    grouped = pg.evaluate("""() => {
      const prev = XP.experiments, sample = prev[0];
      const batch = Array.from({length:32}, (_,i) => ({...sample, id:"ui-"+i, group_key:i<2?"step:pair":"exp:"+i,
        metrics:{cosine:0.025}, key_evidence:i===31, directive_kind:i===31?"test":"build"}));
      XP.experiments = batch;
      renderExplorer();
      const more = !!document.querySelector("[data-exp-more]");
      document.querySelector("[data-exp-group]").click();
      document.querySelector(".exp-group .exp-details > summary").click();
      const metric = document.querySelector(".exp-group .exp-value").innerText;
      document.querySelector('[data-expf="key"]').click();
      const found = !!document.querySelector('[data-exp="ui-31"]');
      document.querySelector('[data-expf="all"]').click();
      XP.experiments = [{...sample, id:"dev-blank", group_key:"exp:dev-blank", mode:"exploration",
        hypothesis:"", expected:"", declared_hypotheses:[], metrics:{cosine:0.025, ok_flag:true, a:1, b:2, c:3}, notes:"raw_note"}];
      renderExplorer();
      const blankCard = document.querySelector('[data-exp="dev-blank"]');
      const rawHidden = !blankCard.innerText.includes("raw_note") && !blankCard.innerText.includes("ok_flag")
        && !!blankCard.querySelector('[data-plain-ms="comparison:exp:dev-blank"]');
      blankCard.querySelector(".exp-details > summary").click();
      const noEmptyDev = rawHidden && blankCard.querySelector(".exp-poe")?.classList.contains("exp-poe-single")
        && !/\\b(development|at launch|predicted)\\b/i.test(blankCard.querySelector(".exp-poe").innerText);
      const cleanMetric = blankCard?.querySelector(".exp-value")?.innerText || "";
      XP.experiments = [
        {...sample, id:"sci-1", group_key:"exp:sci-1", claims:[], key_evidence:false, comparison_group:"",
         hypothesis_ids:[], declared_hypotheses:[], questions:[], metrics:{accuracy:0.9}},
        {...sample, id:"d1-cleanup", group_key:"exp:d1-cleanup", claims:[], key_evidence:false, comparison_group:"",
         hypothesis_ids:[], declared_hypotheses:[], questions:[], review_status:"reviewed", evidence_status:"current",
         metrics:{usd:0, exit:0}},
        {...sample, id:"d1-custody", group_key:"exp:d1-custody", claims:[], key_evidence:false, comparison_group:"",
         hypothesis_ids:[], declared_hypotheses:[], questions:[], review_status:"disputed", evidence_status:"disputed",
         metrics:{usd:0, exit:0}},
        {...sample, id:"d1-checks", group_key:"exp:d1-checks", claims:[], key_evidence:false, comparison_group:"",
         hypothesis_ids:[], declared_hypotheses:[], questions:[], review_status:"reviewed", evidence_status:"current",
         metrics:{links_exit:1}},
      ];
      xpExpOps = false;
      renderExplorer();
      const opsCleanHidden = !document.querySelector('[data-exp="d1-cleanup"]');
      const opsDisputedKept = !!document.querySelector('[data-exp="d1-custody"]');
      const opsFailedKept = !!document.querySelector('[data-exp="d1-checks"]');
      XP.experiments = prev;
      renderExplorer();
      return [more,metric,found,noEmptyDev,cleanMetric,opsCleanHidden,opsDisputedKept,opsFailedKept];
    }""")
    check(grouped[0] and "0.025" in grouped[1] and "%" not in grouped[1] and grouped[2],
          "Grouped runs expand on demand, show raw decimals and filter across older pages")
    check(grouped[3] and "Cosine:" in grouped[4] and "0.025" in grouped[4],
          "Exploration experiment without pre-run hypothesis omits empty Development column and renders labeled metric badges")
    check(grouped[5] and grouped[6] and grouped[7],
          "Operational check filter hides only uneventful housekeeping and keeps disputed or failed checks visible")
    # Priority 4: Durable Hypotheses panel & Ruled out/closed drawer
    (toy / "research" / "hypotheses.jsonl").write_text(
        json.dumps({
            "id": "H1", "scope": "M1", "status": "favored", "aliases": ["H-CA1"],
            "statement": "New loss lowers variance across held-out folds.",
            "next_test": "Run third independent seed.",
            "transitions": [
                {"t": 100.0, "checkpoint": 0, "status": "active", "prediction": "", "observation": "", "interpretation": "Opened hypothesis", "evidence_ids": []},
                {"t": 200.0, "checkpoint": 1, "status": "favored", "prediction": "Acc > 0.85", "observation": "Acc reached 0.90", "interpretation": "Consistent gain on exp-1", "evidence_ids": ["exp-1"]},
            ],
        }) + "\n"
        + json.dumps({
            "id": "H2", "scope": "M1", "status": "falsified",
            "statement": "Gain is purely from learning-rate warmup.",
            "next_test": "",
            "transitions": [
                {"t": 210.0, "checkpoint": 1, "eid": "closed-test", "status": "falsified", "prediction": "Warmup alone matches", "observation": "Warmup only scored 0.72", "interpretation": "Contradicted by controlled ablation", "evidence_ids": ["exp-2"]},
            ],
        }) + "\n"
    )
    with (toy / "research" / "hypotheses.jsonl").open("a") as ledger:
        ledger.write(json.dumps({
            "id": "H-R1", "scope": "M1", "status": "favored", "statement": "An earlier finding",
            "transitions": [{"t": 400, "eid": "hist-test", "status": "favored", "retrospective": True,
                             "interpretation": "Reconstructed", "evidence_ids": ["exp-1"]}],
        }) + "\n")
    pg.evaluate("() => loadExplorer(true)")
    open_story_page(pg, "records")
    pg.wait_for_selector('[data-xsel="hypotheses"]', timeout=5000)
    pg.click('[data-xsel="hypotheses"]')
    pg.wait_for_selector(".hyp-card[data-hyp='H1']", timeout=5000)
    h1_txt = pg.locator(".hyp-card[data-hyp='H1']").inner_text()
    closed_sum = pg.locator(".hyp-closed > summary").inner_text()
    check("Favored" in h1_txt and "exp-1" in h1_txt and "1 falsified" in closed_sum,
          f"Hypotheses panel renders active hypotheses, evidence chips, and Ruled out drawer ({h1_txt[:120]!r} / {closed_sum!r})")
    check("H-CA1" in h1_txt and "1 historical" in pg.inner_text('[data-xsel="hypotheses"]')
          and "Historical interpretation" in pg.inner_text(".hyp-card[data-hyp='H-R1']"),
          "Notebook aliases resolve to the live record and historical favorites remain separate")
    pg.evaluate("() => openHypothesis('H-R1', 'hist-test')")
    pg.wait_for_selector('[data-update="hist-test"]:focus', timeout=5000)
    pg.evaluate("() => openHypothesis('H2', 'closed-test')")
    pg.wait_for_selector('[data-update="closed-test"]:focus', timeout=5000)
    check(pg.is_visible('[data-update="closed-test"]'), "Revision links open both closed drawers and focus evidence")
    (toy / "research" / "hypotheses.jsonl").unlink()
    pg.evaluate("() => loadExplorer(true)")

    # Topics & cross-study findings (Stages A1, A2 & B): finding provenance chips, cross-milestone browser,
    # pinned staleness (Needs review), contrasts, View evidence cross-milestone links, Question this, Suspend/Restore
    _kb_claims = {c["id"]: c for c in [json.loads(l) for l in (toy / "research" / "claims.jsonl").read_text().splitlines() if l.strip()]}
    (toy / "research" / "findings.jsonl").write_text(json.dumps(dict(
        id="base-works", milestone="M1", text="Baseline is reliable.", claims=["base-acc"],
        status="established", dropped=False, history=[])) + "\n")
    _kb_findings = {f["id"]: f for f in [json.loads(l) for l in (toy / "research" / "findings.jsonl").read_text().splitlines() if l.strip()]}
    _ba = _kb_claims["base-acc"]
    _ba_ev = sorted({f"{e.get('kind')}:{e.get('ref')}" for e in (_ba.get("evidence") or []) if e.get("ref")})
    _ba_sha = hashlib.sha1(" ".join(str(_ba.get("statement") or "").split()).encode("utf-8")).hexdigest()[:12]
    _cur_entry = {
        "id": "baseline-topic", "topic": "Baseline accuracy · M1",
        "takeaway": "Baseline accuracy meets threshold across repeated checks.",
        "explanation": "Confirmed by independent review across two logged experiments.",
        "limits": "Toy synthetic split only; leaves out out-of-distribution tests.",
        "findings": ["base-works"], "claims": ["base-acc"],
        "contrasts_with": [{"id": "split-clean", "note": "Tests data hygiene rather than baseline accuracy."}],
        "revision": 1, "checkpoint": 1, "reason": "Synthesize M1 baseline checks.", "retired": False, "history": [],
        "pins": {
            "findings": {"base-works": {"status": "established", "dropped": False, "claims": sorted(_kb_findings["base-works"]["claims"])}},
            "claims": {"base-acc": {"status": _ba["status"], "evidence": _ba_ev, "statement_sha": _ba_sha}},
            "results": {},
        },
    }
    _stale_entry = {
        "id": "stale-topic", "topic": "Stale synthesis check",
        "takeaway": "Old summary whose source changed.",
        "explanation": "Should show Needs review with preserved wording.",
        "limits": "Needs recheck.",
        "findings": ["base-works"], "claims": ["base-acc"],
        "contrasts_with": [], "revision": 1, "checkpoint": 1, "reason": "Stale test.", "retired": False, "history": [],
        "pins": {"findings": {"base-works": {"status": "emerging", "dropped": False, "claims": ["base-acc"]}},
                 "claims": {"base-acc": {"status": "proposed", "evidence": [], "statement_sha": ""}}, "results": {}},
    }
    (toy / "research" / "knowledge.jsonl").write_text(json.dumps(_cur_entry) + "\n" + json.dumps(_stale_entry) + "\n")
    pg.evaluate("() => loadExplorer(true)")
    check(not pg.locator('[data-xsel="topics"]').count(), "Research holds cross-study summaries without a second menu")
    pg.wait_for_function("!xpLoading && XP.knowledge.some(t => t.id === 'stale-topic')")
    pg.evaluate("() => openTopic('stale-topic')")
    pg.wait_for_selector(".kb-card[data-topic='stale-topic']", timeout=5000)
    stale_txt = pg.locator(".kb-card[data-topic='stale-topic']").inner_text()
    check("Needs review (withheld from planner)" in stale_txt and "Old summary whose source changed." in stale_txt,
          f"Stale topic renders under Needs review with reason and preserved wording ({stale_txt[:140]!r})")
    pg.evaluate("() => openTopic('baseline-topic')")
    pg.wait_for_selector(".kb-card[data-topic='baseline-topic']", timeout=5000)
    pg.click(".kb-card[data-topic='baseline-topic'] details[data-open^='kb-src:'] summary")
    cur_txt = pg.locator(".kb-card[data-topic='baseline-topic']").inner_text()
    check("Baseline accuracy meets threshold" in cur_txt and "Limits" in cur_txt
          and "Contrasts with" in cur_txt and "split-clean" in cur_txt,
          f"Current topic renders takeaway, limits, contrasts, and evidence links ({cur_txt[:160]!r})")
    pg.screenshot(path=str(out / "topics.png"))
    # Suspend -> moves to Suspended drawer -> Restore returns it to active
    pg.click(".kb-card[data-topic='baseline-topic'] [data-topic-op='suspend']")
    pg.wait_for_selector("details[data-open='topics-suspended']", timeout=5000)
    pg.click("details[data-open='topics-suspended'] > summary")
    pg.click("details[data-open='topics-suspended'] [data-topic-op='restore']")
    pg.wait_for_function("() => !document.querySelector('details[data-open=\"topics-suspended\"]')", timeout=5000)
    pg.evaluate("() => openTopic('baseline-topic')")
    pg.wait_for_selector(".kb-card[data-topic='baseline-topic']", timeout=5000)
    check(pg.locator(".kb-card[data-topic='baseline-topic']").count() == 1,
          "Researcher can suspend and restore a topic synthesis without modifying research/")
    # Question this opens the collapsed composer before focusing it.
    pg.evaluate("setDrawer('')")
    pg.click(".kb-card[data-topic='baseline-topic'] [data-topic-ask]")
    pg.wait_for_selector("#st-records:not([hidden])", timeout=5000)
    check(pg.is_visible("#msg") and pg.evaluate('document.activeElement === document.querySelector("#msg")')
          and "Baseline accuracy · M1" in pg.input_value("#msg") and "baseline-topic" in pg.input_value("#msg"),
          f"Question this jumps to Direct the Planner pre-filled ({pg.input_value('#msg')!r})")
    pg.fill("#msg", "")
    pg.click("#planner-close")
    check(not pg.locator(".kb-f-row, #top-q").count(), "Knowledge has no duplicate Findings browser")
    pg.click('.kb-card[data-topic="baseline-topic"] [data-xfinding="base-works"]')
    pg.wait_for_selector(".finding[data-finding='base-works'] .fprov .prov-chip", timeout=5000)
    check(pg.locator(".finding[data-finding='base-works'] .fprov .prov-chip").count() >= 1,
          "Finding cards render mechanical provenance chips and jump cleanly from Historical knowledge")
    open_story(pg, "how")
    pg.click('[data-xsel="research"]')
    pg.click('[data-open="all-questions"] > summary')
    pg.wait_for_selector('[data-open="all-questions"] .q-row[data-xquestion="baseline-topic"]')
    check("A challenge is awaiting review" in pg.inner_text(".research") and "meets threshold" not in pg.inner_text(".research")
          and pg.locator("[data-organize]").count() == 0,
          "Story → Capabilities surfaces a pending challenge and retires Question Tree organizer buttons")
    with (toy / "research" / "knowledge.jsonl").open("a") as fh:
        fh.write(QUESTION_FIXTURE)
    pg.evaluate("() => loadExplorer(true)")
    pg.wait_for_selector('[data-open="all-questions"] .q-row[data-xquestion="generalize"]', state="attached")
    pg.click('.research > [data-plain-ms="chapters"]')
    pg.wait_for_function("() => !XP.plain.busy && !!plainOf('research')", timeout=20000)
    check("nine in ten" in pg.locator("#explorer .xdetail").inner_text(), "The reviewed overview appears on Capabilities")
    notice = pg.evaluate("""() => {
      const saved = XP;
      try {
        XP = {...XP, claims: {check: {id:"check", statement:"The change helped.", status:"supported",
            corrections:{old:"latest", intermediate:"latest"}}},
          plain:{...XP.plain, outdated:["research","q:generalize"]},
          questions:XP.questions.map(q => ({...q, claims:["check"], alerts:[],
            issues:["Evidence has changed."]}))};
        const el = document.createElement("div");
        el.innerHTML = researchHtml(null);
        XP.experiments = [{id:"original", lineage_head:"latest"}, {id:"latest", evidence_status:"current"}];
        const source = sourceHtml({ref:"original", kind:"result", evidence_status:"corrected", result:{}});
        return [source.includes("Open corrected result") && !source.includes("note bad"),
          el.querySelectorAll(".q-warning").length, el.querySelectorAll("[data-open='corrections:research']").length,
          el.querySelectorAll("[data-xexp='latest']").length, el.querySelectorAll("[data-xclaim='check']").length,
          el.textContent.includes("Overview pending review")];
      } finally { XP = saved; }
    }""")
    check(notice == [True, 0, 1, 1, 1, True], "One quiet correction notice links the current result and claim across questions")
    pg.screenshot(path=str(out / "research.png"))
    if not pg.locator('[data-open="all-questions"][open]').count():
        pg.click('[data-open="all-questions"] > summary')
    pg.click('[data-open="all-questions"] .q-row[data-xquestion="generalize"]')
    pg.click('.q-row[data-xquestion="accuracy"]')
    pg.click('.q-path [data-xquestion="generalize"]')
    check(not pg.locator(".q-back").count(), "Moving up never offers a return down into the child")
    pg.click('.q-row[data-xquestion="accuracy"]')
    check("Challenges and contrary evidence" in pg.inner_text(".research") and "both checks" not in pg.inner_text(".research")
          and "Challenge awaiting review" in pg.inner_text(".research"),
          "A detailed answer keeps pending challenges visible")
    pg.click('[data-open="results:accuracy"] > summary')
    pg.screenshot(path=str(out / "research-question.png"))
    pg.click('.q-comparison [data-xexp="exp-1"]')
    pg.wait_for_selector('.q-back')
    pg.click('.q-back')
    check("baseline" in pg.inner_text(".research h2").lower() and pg.locator(".q-path button").count() == 2,
          "Question opens its experiment with a return path to the exact subquestion")
    pg.wait_for_function("!xpLoading")
    pg.evaluate("""() => {
      window.originalRecord = XP;
      XP = {...XP, capabilities:[{id:"C1",name:"Compare models",status:"partial",idea:"Check both methods.",
        questions:["accuracy"], results:["exp-1"]}], questions:XP.questions.map(q=>({...q,capabilities:q.id==="accuracy"?["C1"]:[]}))};
      xpSel = xpStorySel = "research"; renderExplorer();
    }""")
    pg.click('.q-row[data-xpart="C1"]')
    pg.click('[data-open="runs:C1"] > summary')
    pg.click('[data-open="runs:C1"] [data-xexp="exp-1"]')
    pg.click('[data-xback]')
    check("Compare models" in pg.inner_text(".research h2"),
          "Back from a linked experiment restores the system part in Story → Capabilities")
    evicted = pg.evaluate("""() => {
      const seed = mergeRecordSlice({on:true, _slices:{story:true, experiments:true},
        plain:{items:{"part:C1":{plain:{short_answer:"Old cached"}, review:{pass:true}},
                      "expgrp:g1":{plain:{question:"Keep exp"}, review:{pass:true}}}}},
        {on:true, slice:"story", plain:{items:{}}}, "story");
      const keepExp = !!seed.plain?.items?.["expgrp:g1"];
      const droppedPart = !seed.plain?.items?.["part:C1"];
      const expFresh = mergeRecordSlice(seed, {on:true, slice:"experiments", experiments:[], plain_items:{}}, "experiments");
      const droppedExp = !expFresh.plain?.items?.["expgrp:g1"];
      return [keepExp, droppedPart, droppedExp];
    }""")
    check(evicted == [True, True, True],
          f"mergeRecordSlice evicts withdrawn plain summaries per slice without clobbering sibling slices ({evicted})")
    pg.evaluate("() => {XP = window.originalRecord; delete window.originalRecord; xpSel=xpStorySel='research'; renderExplorer()}")
    open_story_page(pg, "records")
    (toy / "research" / "knowledge.jsonl").unlink(missing_ok=True)
    (toy / ".herdr-loop" / "knowledge-state.json").unlink(missing_ok=True)
    pg.evaluate("() => loadExplorer(true)")

    # Explorer summary toolbar: inline Writer/Reviewer model pickers + "Write summaries" before any exist, NO Original mode toggle
    if not pg.locator("#xp-ms-group[open]").count():
        pg.click("#xp-ms-group > summary")
    pg.click('[data-xsel="M1"]')
    pg.wait_for_selector(".plbar [data-plain='refresh']", timeout=5000)
    check(pg.locator(".pl-gist").count() == 0 and pg.locator(".plbar [data-plain='refresh']").inner_text().strip() == "Write summaries"
          and pg.locator(".plbar select[data-model-key='PLAIN_MODEL']").count() == 1
          and pg.locator(".plbar select[data-model-key='PLAIN_REVIEW_MODEL']").count() == 1,
          f"Explorer shows the toolbar with inline Writer/Reviewer pickers and a Write summaries button ({pg.locator('.plbar').inner_text()!r})")
    pg.click(".plbar [data-plain='refresh']")
    pg.wait_for_selector(".pl-lead .pl-gist", timeout=60000)
    pg.wait_for_selector(".plbar [data-plain='rewrite']", timeout=30000)
    calls = [json.loads(x) for x in (app.tmp / "f" / "plain-calls.jsonl").read_text().splitlines()]
    rev_writes = [c for c in calls if c["role"] == "write" and c["keys"] == ["cl:base-acc"]]
    rev_reviews = [c for c in calls if c["role"] == "review" and c["keys"] == ["cl:base-acc"]]
    check(calls and all(c["kind"] == ("claude" if c["role"] == "write" else "codex") and c["cwd"] == str(toy) for c in calls)
          and len(rev_writes) == 1 and bool(rev_writes[0].get("session"))
          and len(rev_reviews) == 1 and bool(rev_reviews[0].get("session"))
          and sum(len(c["keys"]) for c in calls if c["role"] == "review") == sum(len(c["keys"]) for c in calls if c["role"] == "write"),
          f"writer and reviewer ran in the project and resumed their sessions on the revision round ({calls})")
    cold_f = app.tmp / "f" / "plain-cold-read-calls.jsonl"
    cold_calls = [json.loads(x) for x in cold_f.read_text().splitlines()] if cold_f.exists() else []
    check(cold_calls and all(c["kind"] == "codex" and c["cwd"] != str(toy) and c["cwd_entries"] == [] and not c["saw_record"]
                             for c in cold_calls),
          f"Milestones blind cold read ran from an empty scratch folder with zero record text ({cold_calls})")
    sizes = pg.evaluate("""() => {
      const g = document.querySelector('.pl-lead .pl-gist'), w = document.querySelector('.pl-lead .pl-why');
      return g && w ? [getComputedStyle(g).fontSize, getComputedStyle(w).fontSize] : null;
    }""")
    check(sizes and sizes[0] == sizes[1], f"milestone lead gist and why share a consistent font size ({sizes})")
    check(pg.locator(".pl-gist").inner_text().startswith("In plain words: A trustworthy baseline")
          and "Plain check 1" in pg.locator("ul.crit").first.inner_text(),
          "Historical milestones and checks are still readable")
    pg.evaluate("openClaim('base-acc')")
    claim = pg.locator('.claim[data-claim="base-acc"]')
    check("(clearer)" in claim.locator(".cstate").inner_text() and "simply" in claim.locator(".cwhy").inner_text(),
          "The project claim was revised after independent review")
    check(pg.locator(".tw, .pl-toggle, [data-xplain]").count() == 0
          and "in the team's words" not in pg.locator("#explorer .xdetail").inner_text().lower(),
          "Original mode toggle and per-item 'In the team's words' dropdowns are completely removed")
    if claim.locator("details").get_attribute("open") is None:
        claim.locator("summary").click()
    check(claim.locator(".evid li").first.inner_text().startswith("Plain evidence"),
          "a claim's evidence reads in plain words")
    pg.click('[data-xsel="M1"]')
    # with every summary current there is nothing to update: the bar says so, and offers only the from-scratch rewrites
    prev_calls = len(calls)
    rw_ms_btn = pg.locator('.plbar [data-plain="rewrite"][data-plain-ms="M1"]')
    rw_all_btn = pg.locator('.plbar [data-plain="rewrite"]:not([data-plain-ms])')
    check(pg.locator('.plbar [data-plain="refresh"]').count() == 0 and "Up to date" in pg.locator(".plbar").inner_text()
          and rw_ms_btn.is_visible() and rw_ms_btn.inner_text().strip() == "Rewrite M1 from scratch"
          and rw_all_btn.is_visible() and rw_all_btn.inner_text().strip() == "Rewrite all from scratch",
          f"an up-to-date Milestones toolbar says so and offers 'Rewrite M1 from scratch' and 'Rewrite all from scratch' ({pg.locator('.plbar').inner_text()!r})")
    check(pg.evaluate("""() => [...document.querySelectorAll('.plbar button')].every(b => b.classList.contains('tool'))"""),
          "every action in the Milestones toolbar is a toolbar button, not text")
    rw_ms_btn.click()
    deadline = time.time() + 60
    after_calls = calls
    while time.time() < deadline:
        after_calls = [json.loads(x) for x in (app.tmp / "f" / "plain-calls.jsonl").read_text().splitlines()]
        if len(after_calls) > prev_calls:
            break
        time.sleep(0.2)
    pg.wait_for_selector('.plbar [data-plain="rewrite"][data-plain-ms="M1"]', timeout=30000)
    new_write_keys = [k for c in after_calls[prev_calls:] if c["role"] == "write" for k in c["keys"]]
    check(len(after_calls) > prev_calls and "ms:M1" in new_write_keys and "ms:M2" not in new_write_keys,
          f"'Rewrite M1' scopes regeneration strictly to M1 without touching M2 ({new_write_keys})")
    pg.screenshot(path=str(out / "explorer-plain.png"))
    # Verify Milestones plain-language progress bar renders cleanly while busy and hides when finished
    pl_busy_f = Path(toy) / ".herdr-loop" / "plain.busy"
    pl_busy_f.write_text(json.dumps({
        "pid": os.getpid(), "t": time.time(), "started_at": time.time() - 75,
        "model": "Claude Opus", "reviewer": "Codex", "trigger": "rewrite", "scope": "M1",
        "done": 8, "total": 24, "stage": "reviewing", "pct": 54,
        "active_chunks": 3, "chunks_done": 1, "chunks_total": 3,
    }))
    try:
        pg.wait_for_selector('.plbar.plbar-busy .prog-track[role="progressbar"]', timeout=10000)
        pl_txt = pg.locator(".plbar.plbar-busy").inner_text()
        check(pg.locator('.plbar.plbar-busy .prog-track').get_attribute("aria-valuenow") == "54"
              and pg.locator(".plbar.plbar-busy .prog-pct").inner_text().strip() == "54%"
              and "8 of 24 summaries" in pl_txt and "Reviewing" in pl_txt and "3 chunks in parallel" in pl_txt,
              f"Milestones shows a smooth progress bar with counts, stage, and parallelism while rewriting ({pl_txt!r})")
        pg.screenshot(path=str(out / "explorer-progress.png"))
    finally:
        if pl_busy_f.exists():
            pl_busy_f.unlink()
    pg.wait_for_selector('.plbar:not(.plbar-busy) [data-plain="rewrite"]', timeout=10000)
    pg.click(f'button.proj[data-proj="{fresh}"]')
    check(pg.locator("#tab-overview").get_attribute("aria-selected") == "true",
          "switching from Milestones on one project keeps the other project on its own active tab")
    open_story_page(pg, "records")
    pg.wait_for_selector("#explorer h2:text('Set up your project record')", timeout=10000)
    check(pg.locator("#explorer .choice").count() == 3, "a project without a record offers three ways to set one up")
    pg.click("#tab-overview")
    # ── Swarm UI checks: zero clutter when idle, Settings swarm controls, Feed Swarm Comparison card & filter ──
    pg.click(f'button.proj[data-proj="{toy}"]')
    pg.click("#tab-overview")
    pg.wait_for_selector("#teams .team", timeout=10000)
    check(pg.locator("#teams .swarm-box").count() == 0,
          "non-swarm teams show zero swarm clutter on Command Center")
    pg.click("#settings-btn")
    pg.wait_for_selector('#settings-body [data-setk="SWARM_EXPLORER_MODELS"]', timeout=10000)
    pg.locator('#settings-body [data-setk="SWARM_ALLOW_SUGGESTIONS"]').scroll_into_view_if_needed()
    pg.screenshot(path=str(out / "swarm-settings.png"))
    check("swarm exploration" in pg.locator("#settings-body").inner_text().lower()
          and pg.locator('#settings-body [data-setk="SWARM_EXPLORER_MODELS"]').input_value() == "diverse_frontier"
          and pg.locator('#settings-body [data-setk="SWARM_MAX_EXPLORERS"]').input_value() == "3"
          and pg.locator('#settings-body [data-setk="SWARM_MAX_LOCAL_HEAVY"]').count() == 0,
          "Settings dialog shows Swarm exploration controls with diverse_frontier default and delegates local heavy concurrency to the planner")
    pg.select_option('#settings-body [data-setk="SWARM_EXPLORER_MODELS"]', "same")
    pg.fill('#settings-body [data-setk="SWARM_MAX_EXPLORERS"]', "4")
    pg.click("#settings-save")
    pg.wait_for_function("() => !document.querySelector('#settings-dlg').open", timeout=10000)
    cfg_txt = (app.code / "herdr_loop_config.py").read_text()
    check("SWARM_EXPLORER_MODELS = 'same'" in cfg_txt and "SWARM_MAX_EXPLORERS = 4" in cfg_txt,
          "saving Swarm exploration settings writes them cleanly to herdr_loop_config.py")
    app.post("/api/config", {"values": {"SWARM_EXPLORER_MODELS": "diverse_frontier", "SWARM_MAX_EXPLORERS": 3}})
    # Append a synthesized swarm comparison entry to toy's feed.jsonl and verify card + Swarm rounds filter
    feed_p = Path(toy) / ".herdr-loop" / "feed.jsonl"
    head_sha = subprocess.check_output(["git", "rev-parse", "HEAD"], cwd=toy, text=True).strip()
    sw_entry = {
        "t": time.time(), "kind": "swarm", "swarm_id": "sw001", "team": "t1", "workstream": "baseline",
        "milestone": "M1", "goal": "Direction finding formulation", "round": 1, "max_rounds": 2,
        "model_strategy": "diverse_frontier", "decision": "PROMOTE", "winner": "s2",
        "synthesized_from": [], "promoted_commit": head_sha[:12],
        "summary": "Promoted Explorer 2 (Sparse L1) after clearing 0.94 dev accuracy with clean Bug & Science review.",
        "candidates": [
            {"slot": "s1", "approach": "Spectral SVD", "model": "Antigravity", "status": "ready", "commits": 1,
             "metrics": "dev_acc=0.88", "bug_note": "VALID", "science_note": "#2", "chosen": False},
            {"slot": "s2", "approach": "Sparse L1", "model": "Claude Opus", "status": "ready", "commits": 2,
             "metrics": "dev_acc=0.94", "bug_note": "VALID", "science_note": "#1 — best dev score", "chosen": True},
        ],
    }
    with feed_p.open("a", encoding="utf-8") as f:
        f.write(json.dumps(sw_entry) + "\n")
    open_story_page(pg, "activity")
    if not pg.is_visible("#f-kind"):
        pg.click("#feed-filter")
    pg.select_option("#f-kind", "swarms")
    pg.wait_for_function("!fdLoading && FD?.entries.filter(e => e.kind === 'swarm').length === 1 && !document.querySelector('article.fe.step')", timeout=10000)
    pg.wait_for_selector("article.fe.swarm", timeout=10000)
    sw_txt = pg.locator("article.fe.swarm").first.inner_text()
    check("Swarm Round 1/2" in sw_txt and "Promoted Explorer 2" in sw_txt and "Sparse L1" in sw_txt
          and pg.locator("article.fe.swarm tr.chosen").count() == 1
          and pg.locator("article.fe.swarm [data-preview-commit]").count() == 1,
          f"Timeline renders a single synthesized Swarm Comparison card with chosen row & commit link ({sw_txt[:140]!r})")
    pg.locator("article.fe.swarm").first.scroll_into_view_if_needed()
    pg.screenshot(path=str(out / "swarm-feed.png"))
    pg.select_option("#f-kind", "")

    # Timeline keeps checkpoint actions with the original planner and reviewer reports.
    pg.click("#feed-checkpoints")
    pg.wait_for_selector('#feed-checkpoints[aria-pressed="true"]')
    pg.wait_for_selector('#feed [data-rollback]', state="attached", timeout=10000)
    check(pg.input_value("#f-kind") == "checkpoints" and not pg.locator("#feed .fe:not(.cp)").count(),
          "Checkpoints shortcut opens only checkpoints and rollbacks")
    check(pg.locator('#feed [data-cp-report$="plan-critique.md"]').count() >= 1,
          "Checkpoint detail links to the independent plan review")
    reviewed_cp = pg.locator('#feed details.cp-item:has([data-cp-report$="plan-critique.md"])').first
    reviewed_cp.locator("summary.cp-sum").click()
    reviewed_cp.locator('[data-cp-report$="plan-critique.md"]').click()
    reviewed_cp.locator(".cp-report").get_by_text("The comparison directly tests the goal", exact=False).first.wait_for(timeout=5000)
    check(not pg.is_visible("#dlg"), "Checkpoint critiques stay beside the adopted plan")
    reviewed_cp.locator("summary.cp-sum").click()
    critique = pg.evaluate("""critiqueHtml({outcome:"revised_partial", cross_provider:false,
        objections:[{concern:"<wrong>",decision:"overrule",reason:"Replicated twice"}]})""")
    check("Some objections overruled" in critique and "same provider" in critique
          and "Replicated twice" in critique and "&lt;wrong&gt;" in critique,
          "Plan review labels mixed decisions and same-provider reviews and escapes objections")
    first_cp = pg.locator("#feed details.cp-item").first
    first_cp_id = first_cp.get_attribute("data-cp")
    first_sum_txt = first_cp.locator("summary.cp-sum").inner_text()
    check(first_cp_id in first_sum_txt and pg.locator("#feed details.cp-item").count() >= 2,
          f"Checkpoint events have scannable headlines ({first_sum_txt[:100]!r})")
    first_cp.locator("summary.cp-sum").click()
    pg.wait_for_selector(f'#feed details.cp-item[data-cp="{first_cp_id}"][open] .cp-body', timeout=5000)
    body_txt = first_cp.locator(".cp-body").inner_text()
    check(("Plan set at " + first_cp_id in body_txt or "Record updates" in body_txt or len(body_txt.strip()) > 40)
          and first_cp.locator("[data-cp-feed]").count() == 0
          and first_cp.locator('[data-ask="checkpoint"]').count() == 0
          and first_cp.locator("[data-rollback]").count() == 1,
          f"expanding checkpoint {first_cp_id} reveals rich context with rollback actions ({body_txt[:140]!r})")
    stale = app.post("/api/cmd", dict(repo=str(toy), cmd="rollback-preview", args=[first_cp_id, "another-run"]))
    check(not stale["ok"] and "run has changed" in stale["responses"][-1]["msg"],
          f"A stale rollback preview cannot target a different run ({stale})")
    # Refreshing state keeps the expanded checkpoint dropdown open
    pg.evaluate("() => refreshProject()")
    pg.wait_for_timeout(400)
    check(first_cp.get_attribute("open") is not None,
          f"expanded checkpoint {first_cp_id} stays open across state refreshes")
    pg.screenshot(path=str(out / "checkpoints-dropdown.png"))
    # Planner report preview modal (if live planner.md exists)
    if first_cp.locator('[data-cp-report$="planner.md"]').count() > 0:
        first_cp.locator('[data-cp-report$="planner.md"]').click()
        first_cp.locator(".cp-report").get_by_text("planner.md", exact=True).first.wait_for(timeout=5000)
        check(not pg.is_visible("#dlg"), "Planner report opens inline at its checkpoint")
    check("Activity" in pg.evaluate("chatLooking()"), "Advisor knows the reader is in Activity")
    check(pg.evaluate("""() => {
      const e = FD.entries.find(e => e.kind === "checkpoint" && liveCheckpoint(e)?.tag);
      return !!e && !entryHtml({...e,run:"past"}).includes("data-rollback") &&
        !entryHtml({...e,n:-1}).includes("data-rollback") &&
        !entryHtml({...e,run:"past"}).includes("data-cp-report");
    }"""), "Old or superseded checkpoints with reused IDs cannot access current rollback or report controls")
    check(pg.evaluate("""() => {
      const cp = FD.entries.find(e => e.kind === "checkpoint" && liveCheckpoint(e)?.tag);
      return [cp, {kind:"step", team:"t1", step:2, results:["r"]}, {kind:"swarm", team:"t1"}].every(e => {
        const html = entryHtml({...e, rolled_back:true});
        return html.includes("Rolled back") && !/data-rollback|data-advice-link|data-cp-report|View step code/.test(html);
      });
    }"""), "Displaced history is labeled and cannot borrow current actions or evidence")
    pg.click("#feed-checkpoints")
    pg.wait_for_selector('#feed-checkpoints[aria-pressed="false"]')
    check(pg.input_value("#f-kind") == "" and pg.locator("#feed .fe").count() > 3,
          "Leaving Checkpoints returns to all activity")


PNG = (b"\x89PNG\r\n\x1a\n\x00\x00\x00\rIHDR\x00\x00\x00\x01\x00\x00\x00\x01\x08\x02\x00\x00\x00\x90wS\xde\x00\x00"
       b"\x00\x0cIDATx\x9cc\xf8\xcf\xc0\x00\x00\x03\x01\x01\x00\xc9\xfe\x92\xef\x00\x00\x00\x00IEND\xaeB`\x82")


def main() -> int:
    ap = argparse.ArgumentParser()
    ap.add_argument("--python", default=sys.executable)
    ap.add_argument("--ref")
    ap.add_argument("--out")
    ap.add_argument("--keep", action="store_true")
    args = ap.parse_args()
    tmp = Path(tempfile.mkdtemp(prefix="ru-"))
    out = Path(args.out) if args.out else tmp / "shots"
    out.mkdir(parents=True, exist_ok=True)
    app = None
    try:
        code = tmp / "code"
        copy_code(code, args.ref)
        toy, fresh = tmp / "p" / "toy", tmp / "p" / "fresh"
        make_repo(toy, {"README.md": "# Toy project\nA baseline, then an ablation.\n",
                        "src/baseline.py": "def eval_baseline(seed=1):\n    score = 0.90\n    return score\n",
                        "research/OBJECTIVE.md": GOALS, "research/MILESTONES.md": MILESTONES})
        sys.path.insert(0, str(code))
        from sloop.conversion import preview, convert
        (toy / "research" / "decisions.jsonl").write_text(json.dumps(dict(
            kind="answer", t=1, question="What baseline?", answer="Start with accuracy.")) + "\n")
        inventory = preview(toy)
        inventory["review"]["approved"] = True
        convert(toy, inventory)
        subprocess.run(["git", "add", "research"], cwd=toy, check=True)
        subprocess.run(["git", "commit", "-qm", "Convert prior commitments"], cwd=toy, check=True)
        (toy / "figs").mkdir()
        (toy / "figs" / "plot.png").write_bytes(PNG)
        (toy / "figs" / "evil.svg").write_text('<svg xmlns="http://www.w3.org/2000/svg"><script>alert(1)</script></svg>')
        (toy / "results" / "figs").mkdir(parents=True)
        (toy / "results" / "figs" / "plot.png").write_bytes(PNG)
        (tmp / "outside.png").write_bytes(PNG)
        make_repo(fresh, {"README.md": "# Fresh\n", "MILESTONES.md": "# Milestones\n"})
        rules = RULES
        app = App(tmp, code, args.python, rules)
        print(f"app at port {PORT}; code from {args.ref or 'the working tree'}", flush=True)
        added = [app.post("/api/projects/add", {"path": str(p)}) for p in (toy, fresh)]
        check(all(a.get("ok") for a in added), "both projects are added")
        toy, fresh = (Path(a["path"]) for a in added)  # as the app stores them (resolved: /var is /private/var)
        r = app.post("/api/start", {"repo": str(toy), "mode": "new", "prompt": "Build a baseline, then an ablation.",
                                    "checkpoint_every": 3})
        check(r.get("ok"), "a run starts from the app" + ("" if r.get("ok") else f": {r}"))
        check(app.wait_state(toy, lambda s: s.get("running") and s["state"]["pending"], timeout=240) is not None,
              "the stand-in coder asks its question (after checkpoint c02)")
        record_api_checks(app, toy, fresh)
        if (code / "web").exists():
            api_checks(app, toy)
        ui(app, toy, fresh, out)
    finally:
        if app:
            app.close()
        if args.keep or args.out:
            print(f"screenshots in {out}")
        if not args.keep:
            shutil.rmtree(tmp, ignore_errors=True)
    print(f"\n{'FAILED: ' + str(len(FAILS)) if FAILS else 'all passed'}")
    return 1 if FAILS else 0


if __name__ == "__main__":
    sys.exit(main())
