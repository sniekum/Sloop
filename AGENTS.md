# Notes for working on Sloop

Read `README.md` for what Sloop does and `DESIGN_PRINCIPLES.md` before changing the UI or copy. Keep this file limited to durable invariants and non-obvious traps; read the code directly for implementation details.

## Invariants
- **Python 3.9+ stdlib only** for `herdr_loop.py`, `sloop/*.py`, and `herdr_app.py` (`pywebview` is optional). Keep `herdr_loop.py` re-exporting public helpers used by callers and tests.
- **No build step in `web/`.** Plain HTML/CSS/JS scripts share globals and load in the order listed in `web/index.html` (`shell.js` last). Third-party libraries are vendored under `vendor/` (see `vendor/VERSIONS.md`).
- **Keep mechanics in code, judgment in `rules/*.md`.** `PROTOCOL.md` is assembled from `rules/` plus code-defined markers/formats. Follow `rules/writing.md` and `DESIGN_PRINCIPLES.md` for user-facing text.
- **When a request is ambiguous, ask** rather than guess.

## Non-obvious traps
- **WKWebView compatibility:** Never use browser `alert()`, `confirm()`, or `prompt()` in `web/` — use `ask()`. Never re-render forms or inputs while the user may be typing in them.
- **Offline snapshot parity:** Whenever you add a `/api/...` read endpoint, tab, or action button, either serve it in `snapGet()` (`web/snapshot.js`) / `snapshot_data()` (`sloop/app_snapshot.py`) or hide the control under `body.snap`.
- **Read-only sandboxing on macOS:** Do not weaken the `sandbox-exec` read-only wrapper for Advisor, Project Brief, Plan Critic, or summary turns (`guarded()` / `sandbox_readonly_cmd()`). Codex and Antigravity have written files despite their own read-only CLI flags.
- **Codex git/lock sandbox:** `--sandbox workspace-write` keeps `.git` and worktree git dirs read-only; `cfg.codex_sandbox_args()` grants the needed git/lock write paths.
- **All herdr commands go through `sloop/herdr.py`.** Keep `dev/fake-herdr/herdr` in sync if you change a herdr invocation.
- **Renderer sanitization:** Untrusted agent Markdown/HTML/SVG/Mermaid/KaTeX must stay sanitized (`web/render.js`, `web/deck.js`, CSP) and never load external network assets.

## Testing
- **Isolate test state:** Always point tests at scratch `XDG_STATE_HOME`, `XDG_CONFIG_HOME`, `HERDR_SOCKET_PATH` (`$XDG_CONFIG_HOME/herdr/herdr.sock`), `SLOOP_AGY_SETTINGS`, and a test `APP_PORT`. Without `HERDR_SOCKET_PATH`, the app can attach to a live `~/.config/herdr/herdr.sock`. Keep Unix socket paths short (macOS limit ~104 chars).
- **Suites:**
  ```sh
  python3.9 -m py_compile herdr_loop.py herdr_app.py sloop/*.py
  python3 -m unittest discover -s dev -p 'test_*.py'
  python3 dev/test_record.py --python python3.9
  python3 dev/test_phone.py
  uv run --with playwright python dev/test_ui.py --python python3.9
  ```
- Real herdr integration check (uses a private herdr server; `--record` updates `herdr-tested.json`): `python3 dev/test_herdr.py`.
