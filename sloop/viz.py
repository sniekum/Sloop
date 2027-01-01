"""Interactive Visualization engine: verified data extraction scripts + Plotly charts + sandboxed HTML explainers.

Everything stays strictly read-only against the project repo:
- Saved visualizations live under ~/.local/state/herdr-loop/viz/<loop_key>/ (never touching the repo).
- Model CLI calls run under macOS sandbox-exec denying file writes inside the repo.
- Python extraction scripts (extract.py) run with both network denied and repo writes denied.
- Rendered visualizations display inside an opaque-origin sandboxed iframe with zero network access.
"""
from __future__ import annotations

import csv
import html as _html
import json
import os
import re
import signal
import subprocess
import sys
import tempfile
import threading
import time
from pathlib import Path

from . import config as cfg
from .prompts import load_rules
from .evidence import EvidenceSnapshot
from .record import experiments_view, parse_milestones
from .util import Paths, clip_words, communicate_generation, heading_body, jsonl_dicts, load_json, loop_key, objective_file, read_text, save_json, section, state_dir

SANDBOX_EXEC = "/usr/bin/sandbox-exec"
EXTRACT_TIMEOUT_SEC = 30
EXTRACT_MAX_BYTES = 8 * 1024 * 1024
PEEK_MAX_BYTES = 2 * 1024 * 1024
SENSITIVE_RE = re.compile(r"(^|/)\.env($|\.)|\.(pem|key|p12|pfx)$|(^|/)id_(rsa|ed25519|ecdsa)$", re.I)

VIZ_LOCK = threading.RLock()

VIZ_PROMPT = """# Sloop Visualization (read-only visual analysis & explanation)

You are building a clear, plain-language interactive visualization or visual explanation for the researcher overseeing this project in Sloop.
**You can read this folder, but NEVER create, modify, or delete any file.**

Decide automatically whether the researcher's request is best served by:
1. **A data-backed chart** (`"kind": "data"`): plotting real measurements, comparisons, distributions, trajectories, or
   error bars from verified files in this project.
2. **A data-backed interactive explainer** (`"kind": "data"` + both `viz-extract` and `viz-html`): extracting real
   numbers from project files via Python and presenting them in a bespoke interactive HTML/SVG/Canvas explainer
   (e.g., prompt inspector, layer/head breakdown, step-through comparison).
3. **A conceptual / pedagogical explainer** (`"kind": "explainer"`): an interactive HTML/SVG/Canvas diagram, intuition
   builder, slider demo, or schematic explaining a mechanism, method, or concept without claiming plotted points are
   measured experimental data.

## Plain-Language & Visual Simplicity Rules (shared with Milestones & Overview Slides)
- **Everyday words, zero internal clutter on the chart:** Write `title`, `caption`, `how_to_read`, `caveats`, axis
  titles, legend names, and hover tooltips in plain words an adjacent-field researcher understands immediately.
  **NEVER** put `snake_case` code identifiers (like `mlp_delta_tol`), raw file paths (`results/foo.json`), commit
  hashes, team/directive/plan/checkpoint/question IDs (`t1`, `D036`, `c35`, `P026`, `q14`), or raw experiment slugs
  (`exp-sva-v3-fresh`) in visible titles, captions, axes, or legends. Put exact experiment IDs and file paths ONLY in
  the structured `sources` and `series` metadata fields.
- **Match the project's shared vocabulary:** Follow the `Terms` decisions (*teach*, *replace*, *cut*) and running
  examples provided under Project Vocabulary below when present.
- **Keep charts calm and scannable:** Label axes clearly with units, add labeled dashed threshold/target lines when a
  criterion defines a pass bar, keep legends short and human-readable, and avoid crowded walls of bars or subplots.
- **Always explain what the reader is seeing:** Every visualization MUST include:
  - `caption`: 1–2 plain sentences stating the **main takeaway** (honestly matching claim status firmness — never
    overstate preliminary, diagnostic, or contested results).
  - `how_to_read`: 1–2 short plain sentences explaining **what is plotted and how to read it** (what the axes, colors/groups,
    and any dashed reference lines mean).
  - `caveats`: key limits such as sample size, diagnostic vs. fresh data, or omitted items (`""` if none).

## Strict Scientific Integrity & Data Comparability Rules
- **NEVER fabricate, estimate, or hardcode experimental numbers.** For `"kind": "data"`, every plotted value MUST be
  read directly from project files by your `viz-extract` Python script. Sloop audits every file your script opens at
  runtime.
- **NEVER silently backfill missing data from older, superseded, retracted, or incompatible runs.**
  - Under **`Current & comparable only` (`strict`, the default)**: ONLY combine data from comparable runs under the
    same protocol/milestone/era (never pull from retracted claims or superseded runs). If current comparable data exists
    for only part of the request (for example, one task declined or hasn't finished yet), **plot ONLY the valid
    comparable data** and honestly list every excluded item in `omitted` (and mention it in `caveats`) rather than
    filling gaps with older incompatible runs!
  - Under **`Allow historical comparison` (`historical`)**: cross-era or cross-milestone comparisons are allowed, but
    you MUST label every series' era/milestone clearly on the chart AND declare each series' exact provenance in `series`.
  - Under **`Only selected sources` (`selected`)**: read **ONLY** the user-approved files listed in Data Scope — Sloop's
    runtime sandbox will block reading any other project data file.
- **Declare exact per-series provenance:** For every `"kind": "data"` visual, populate `series` (mapping each plotted
  series or group to its exact `experiments`, `files`, `milestone`, `date`, sample count `n`, `comparable_group`, and
  short `note`), `omitted` (any requested item left out because comparable data doesn't exist), and `comparability`
  (`{"all_comparable": true|false, "caveat": "..."}`).
- **Work fast:** prefer direct file-reading tools (`read_file`, `grep_search`, `find_by_name`) over running shell
  commands; Sloop executes your `viz-extract` script and automatically gives you one repair pass if anything fails.

## Required Output Format
Respond ONLY with the fenced blocks below (no conversational filler outside them):

1. Metadata block (REQUIRED):
```viz-meta
{
  "title": "Concise plain-language takeaway or subject (<= 75 chars)",
  "caption": "1-2 plain sentences stating the main takeaway of what this figure shows.",
  "how_to_read": "1-2 short plain sentences explaining the axes, groups/colors, and any threshold line.",
  "caveats": "Short plain caveat on sample size, diagnostic vs. fresh scope, or missing data (or empty string).",
  "kind": "data",
  "sources": ["relative/path/to/file1.csv", ".herdr-loop/results.jsonl"],
  "milestone": "M1",
  "series": [
    {
      "name": "Plain legend/group name shown on the chart",
      "experiments": ["exp-id-1"],
      "files": ["relative/path/to/file1.csv"],
      "milestone": "M1",
      "date": "2026-12-17",
      "n": 64,
      "comparable_group": "short-protocol-tag",
      "note": "Short plain description of this dataset"
    }
  ],
  "omitted": [
    {
      "item": "Requested series or condition left out",
      "reason": "Why it was omitted (e.g., declined before final test; no comparable current data)"
    }
  ],
  "comparability": {
    "all_comparable": true,
    "caveat": ""
  }
}
```
(`milestone` may be `""` if none applies; for `"kind": "explainer"`, `sources`, `series`, and `omitted` may be `[]`.)

2. For **data-backed charts or hybrid explainers** (`"kind": "data"`), emit a self-contained Python 3 script that reads
   files relative to the current working directory (the project root) and prints ONE JSON object to stdout:
```viz-extract
import json
# ... read project files (never write anything) ...
print(json.dumps({
    "mode": "plotly",
    "data": [ ... ],     # standard Plotly trace dicts with plain-language trace names & hover templates
    "layout": { ... },   # Plotly layout with plain axis titles + units, labeled target lines, clean margins
    "table": [ ... ]     # optional: up to 25 compact summary row dicts shown in Verification & raw data
}))
```
(For a data-backed interactive HTML explainer, set `"mode": "html"`, put the extracted JSON under `"data": {...}`,
and ALSO include a `viz-html` block whose JS reads `window.VIZ_DATA`. You may also emit dynamic `"series"`,
`"omitted"`, or `"comparability"` keys in the JSON stdout to merge with `viz-meta`.)

3. For **interactive HTML/SVG/Canvas explainers** (`"kind": "explainer"`, or `"mode": "html"` above), emit a clean
   self-contained HTML snippet (markup + `<style>` + `<script>`):
```viz-html
<style>...</style>
<div class="wrap">...</div>
<script>
// Use window.VIZ_DATA (if data-backed) and window.VIZ_THEME ("light" or "dark").
// ZERO external URLs, ZERO fetch/network calls.
// Use the provided CSS variables: --bg, --panel, --ink, --soft, --rule, --accent, --good, --warn, --bad, --ui, --mono.
</script>
```
(For a pure conceptual/mathematical Plotly chart with no repo data, you may emit a `viz-plotly` JSON block with
`{"data": [...], "layout": {...}}` and `"kind": "explainer"` instead of `viz-extract`.)
"""


# ─────────────────────────────── storage helpers ───────────────────────────────
def viz_dir(repo: Path) -> Path:
    return state_dir() / "viz" / loop_key(repo)


def viz_index_file(repo: Path) -> Path:
    return viz_dir(repo) / "index.json"


def _load_index(repo: Path) -> dict:
    d = load_json(viz_index_file(repo), None)
    if not isinstance(d, dict) or not isinstance(d.get("items"), list):
        return {"items": []}
    return d


def _save_index(repo: Path, data: dict) -> None:
    d = viz_dir(repo)
    d.mkdir(parents=True, exist_ok=True, mode=0o700)
    save_json(viz_index_file(repo), data)


def _find_item(data: dict, vid: str):
    return next((it for it in data["items"] if it.get("id") == vid), None)


def _ver_dir(repo: Path, vid: str, v: int) -> Path:
    return viz_dir(repo) / vid / f"v{int(v)}"


# ─────────────────────────────── safe repo file inspection ───────────────────────────────
def _safe_repo_path(repo: Path, rel: str):
    """Resolve a repo-relative path safely, blocking traversal, .git, and secrets."""
    s = str(rel or "").strip().replace("\\", "/")
    if not s or s.startswith("/") or ".." in Path(s).parts:
        return None
    if Path(s).parts and Path(s).parts[0] == ".git":
        return None
    if SENSITIVE_RE.search(s):
        return None
    root = repo.resolve()
    try:
        full = (root / s).resolve()
        full.relative_to(root)
    except (OSError, ValueError):
        return None
    return full


def _project_python(repo: Path) -> str:
    """Prefer the project's local virtualenv Python so numpy/pandas/torch work for data extraction."""
    for rel in (".venv/bin/python", ".venv/bin/python3", "venv/bin/python", "venv/bin/python3"):
        cand = repo / rel
        if cand.is_file() and os.access(str(cand), os.X_OK):
            return str(cand)
    return sys.executable


from .jobs import (
    extract_json_block as _viz_json_block,
    resolve_cross_provider_reviewer,
    sandbox_readonly_cmd,
)


def _guarded_cli(cmd: list, repo: Path) -> list:
    return sandbox_readonly_cmd(cmd, repo, deny_network=False)


def _guarded_extract(cmd: list, repo: Path) -> list:
    """Run extract.py with BOTH network denied and project repo writes denied."""
    return sandbox_readonly_cmd(cmd, repo, deny_network=True)


def _norm_rel(raw: str) -> str:
    s = str(raw or "").strip().replace("\\", "/")
    while s.startswith("./"):
        s = s[2:]
    return s


def _snapshot_sources(repo: Path, paths: list) -> list:
    seen, out = set(), []
    for raw in paths or []:
        rel = _norm_rel(raw)
        if not rel or rel in seen:
            continue
        full = _safe_repo_path(repo, rel)
        if not full:
            continue
        seen.add(rel)
        try:
            st = full.stat()
            if full.is_file():
                out.append({"path": rel, "mtime": st.st_mtime, "size": st.st_size, "exists": True})
        except OSError:
            out.append({"path": rel, "mtime": 0, "size": 0, "exists": False})
    return out


def sources_stale(repo: Path, sources: list) -> bool:
    """Return True if any recorded source file has changed (mtime/size) or disappeared since generation."""
    for s in sources or []:
        rel = s.get("path")
        if not rel or not s.get("exists", True):
            continue
        full = _safe_repo_path(repo, rel)
        if not full or not full.is_file():
            return True
        try:
            st = full.stat()
        except OSError:
            return True
        if abs(st.st_mtime - float(s.get("mtime") or 0)) > 0.01 or st.st_size != int(s.get("size") or 0):
            return True
    return False


def peek_file_schema(repo: Path, rel: str) -> str:
    """Fast deterministic schema/header summary for common scientific data files."""
    full = _safe_repo_path(repo, rel)
    if not full or not full.is_file():
        return f"- `{rel}` (not found)"
    ext = full.suffix.lower()
    try:
        size = full.stat().st_size
    except OSError:
        return f"- `{rel}` (unreadable)"
    size_s = f"{size / 1024:.1f} KB" if size < 1024 * 1024 else f"{size / (1024 * 1024):.1f} MB"
    try:
        if ext in (".csv", ".tsv"):
            delim = "\t" if ext == ".tsv" else ","
            with open(full, "r", encoding="utf-8", errors="replace", newline="") as f:
                reader = csv.reader(f, delimiter=delim)
                header = next(reader, None) or []
                sample = []
                n_rows = 0
                for row in reader:
                    n_rows += 1
                    if len(sample) < 4:
                        sample.append(row[:16])
                    if n_rows >= 50000:
                        break
            tail = "+" if n_rows >= 50000 else ""
            lines = [f"- `{rel}` ({size_s}, {n_rows}{tail} rows, columns: {', '.join(header[:24])})"]
            if sample:
                lines.append("  Sample rows: " + json.dumps(sample[:3])[:700])
            return "\n".join(lines)
        if ext == ".jsonl":
            keys, samples, count = [], [], 0
            with open(full, "r", encoding="utf-8", errors="replace") as f:
                for line in f:
                    s = line.strip()
                    if not s:
                        continue
                    count += 1
                    if count <= 5:
                        try:
                            obj = json.loads(s)
                            if isinstance(obj, dict):
                                for k in obj.keys():
                                    if k not in keys:
                                        keys.append(str(k))
                                if len(samples) < 2:
                                    samples.append(obj)
                        except ValueError:
                            pass
                    if count >= 50000:
                        break
            tail = "+" if count >= 50000 else ""
            lines = [f"- `{rel}` ({size_s}, {count}{tail} JSONL records, keys: {', '.join(keys[:24])})"]
            if samples:
                lines.append("  Sample: " + json.dumps(samples)[:800])
            return "\n".join(lines)
        if ext == ".json" and size <= PEEK_MAX_BYTES:
            obj = json.loads(full.read_text(encoding="utf-8", errors="replace"))
            if isinstance(obj, dict):
                summary = f"object with keys: {', '.join(list(obj.keys())[:24])}"
            elif isinstance(obj, list):
                k0 = list(obj[0].keys())[:16] if obj and isinstance(obj[0], dict) else []
                summary = f"list of {len(obj)} items" + (f" (item keys: {', '.join(k0)})" if k0 else "")
            else:
                summary = type(obj).__name__
            return f"- `{rel}` ({size_s}, JSON {summary})\n  Sample: {json.dumps(obj)[:800]}"
        if ext in (".npz", ".npy"):
            code = (
                "import json, sys\n"
                "try:\n"
                "  import numpy as np\n"
                "  p = sys.argv[1]\n"
                "  if p.endswith('.npy'):\n"
                "    a = np.load(p, mmap_mode='r')\n"
                "    print(json.dumps({'shape': list(a.shape), 'dtype': str(a.dtype)}))\n"
                "  else:\n"
                "    z = np.load(p, allow_pickle=False)\n"
                "    print(json.dumps({k: {'shape': list(z[k].shape), 'dtype': str(z[k].dtype)} for k in list(z.files)[:30]}))\n"
                "except Exception as e:\n"
                "  print(json.dumps({'error': str(e)}))\n"
            )
            cmd = _guarded_extract([_project_python(repo), "-c", code, str(full)], repo)
            proc = subprocess.run(cmd, cwd=str(repo), stdin=subprocess.DEVNULL, capture_output=True, text=True, timeout=6)
            out = (proc.stdout or "").strip()[:800]
            return f"- `{rel}` ({size_s}, NumPy archive): {out or 'binary array'}"
        if ext in (".md", ".txt", ".log", ".py"):
            txt = full.read_text(encoding="utf-8", errors="replace")
            head = "\n".join(txt.splitlines()[:25])[:1200]
            return f"- `{rel}` ({size_s})\n  Excerpt:\n  {head}"
        return f"- `{rel}` ({size_s})"
    except Exception as e:
        return f"- `{rel}` ({size_s}, couldn't peek: {e})"


def inspect_reference(repo: Path, ref: dict) -> tuple:
    """Enrich a reference from Explorer/UI and return (clean_ref, schema_context_text)."""
    if not isinstance(ref, dict) or not ref:
        return {}, ""
    kind = str(ref.get("kind") or "other")[:40]
    rid = str(ref.get("id") or "")[:200]
    label = str(ref.get("label") or rid or kind)[:200]
    milestone = str(ref.get("milestone") or "")[:40]
    detail = str(ref.get("detail") or "")[:6000]
    files = [str(f).strip() for f in (ref.get("files") or []) if str(f).strip()]
    p = Paths(repo)
    extra_lines = []

    if kind == "experiment" and rid:
        for e in experiments_view(repo):
            if e.get("id") == rid:
                milestone = milestone or str(e.get("milestone") or "")
                extra_lines.append(f"Experiment `{rid}` (milestone {milestone or 'none'}): "
                                   f"hypothesis={e.get('hypothesis') or '—'}; expected={e.get('expected') or '—'}; "
                                   f"metrics={e.get('metrics_text') or '—'}; notes={e.get('notes') or '—'}")
                files.append(".herdr-loop/results.jsonl")
                for a in e.get("artifacts") or []:
                    if a.get("path") and not a.get("image"):
                        files.append(a["path"])
                break
    elif kind == "claim" and rid and p.claims.exists():
        for c in jsonl_dicts(p.claims):
            if c.get("id") == rid:
                milestone = milestone or str(c.get("milestone") or "")
                extra_lines.append(f"Claim `{rid}` [{c.get('status')}] ({milestone}): {c.get('statement')}")
                for ev in c.get("evidence") or []:
                    if ev.get("kind") == "result":
                        files.append(".herdr-loop/results.jsonl")
                    elif ev.get("kind") == "file" and ev.get("ref"):
                        files.append(str(ev["ref"]))
                break
    elif kind == "milestone" and rid:
        milestone = rid
        for e in experiments_view(repo):
            if e.get("milestone") == rid:
                files.append(".herdr-loop/results.jsonl")
                for a in e.get("artifacts") or []:
                    if a.get("path") and not a.get("image"):
                        files.append(a["path"])

    dedup = []
    for f in files:
        nf = _norm_rel(f)
        if nf and nf not in dedup and _safe_repo_path(repo, nf):
            dedup.append(nf)
    dedup = dedup[:8]

    schemas = [peek_file_schema(repo, f) for f in dedup[:6]]
    ctx_parts = []
    if detail:
        ctx_parts.append(detail)
    if extra_lines:
        ctx_parts.append("\n".join(extra_lines))
    if schemas:
        ctx_parts.append("### Referenced file schemas (auto-inspected)\n" + "\n".join(schemas))

    clean = {"kind": kind, "id": rid, "label": label, "milestone": milestone, "files": dedup}
    return clean, "\n\n".join(ctx_parts)


def starter_suggestions(repo: Path, catalog=None) -> list:
    """2-3 grounded one-click starter prompts for an empty or blank Visualization composer."""
    out = []
    exps = (catalog or viz_data_catalog(repo))["experiments"]
    exps = [e for e in exps if not _experiment_problem(e)]
    p = Paths(repo)
    groups = {}
    for row in exps:
        if row.get("group_key") and row.get("review_status") == "reviewed":
            groups.setdefault(row["group_key"], []).append(row)
    comparison = next((g for g in groups.values() if len(g) > 1), [])
    if comparison:
        names = ", ".join(e["id"] for e in comparison[:3])
        out.append({
            "label": "Compare experiment metrics",
            "prompt": f"Show the test that includes {names}. Include its matched controls, limits and contrary "
                      "evidence. Plot required measures together. Withhold a ranking if eligibility is unclear.",
        })
    elif exps:
        out.append({"label": "Explain a recent result",
                    "prompt": f"Explain the measurement in {exps[0]['id']} and the limits on its interpretation."})
    if p.objective.exists():
        out.append({"label": "Explain the research objective",
                    "prompt": "Illustrate the objective, the evidence so far and what remains unresolved."})
    # Look for a likely data file if no experiments yet
    if not exps:
        data_hits = []
        for pat in ("*.csv", "*.tsv", "*.jsonl", "*.json"):
            for f in sorted(repo.glob(pat))[:2]:
                if f.is_file() and f.name not in ("package.json", "package-lock.json", "tsconfig.json"):
                    data_hits.append(f.name)
        if data_hits:
            out.append({
                "label": f"Explore {data_hits[0]}",
                "prompt": f"Inspect `{data_hits[0]}` and build the most informative interactive plot summarizing its key distributions or relationships.",
            })
    out.append({
        "label": "Explain a mechanism",
        "prompt": "Build an interactive conceptual visual explainer of the core scientific mechanism or method in this project using our concrete running example.",
    })
    return out[:3]


# ─────────────────────────────── CLI invocation & output parsing ───────────────────────────────
def _cli_command(kind: str, args: list, prompt: str, session: str, repo: Path, images=()) -> list:
    from .briefing import _cli_command as readonly_command

    return readonly_command(kind, args, prompt, repo, session=session, images=images)


def _parse_cli_output(kind: str, out: str) -> tuple:
    """Return (reply_text, session_id, error)."""
    if kind == "codex":
        sid, texts, err = "", [], ""
        for line in out.splitlines():
            try:
                e = json.loads(line)
            except ValueError:
                continue
            item = e.get("item") or {}
            if e.get("type") == "thread.started":
                sid = str(e.get("thread_id") or "")
            elif e.get("type") == "item.completed" and item.get("type") == "agent_message":
                texts.append((item.get("phase") == "final_answer", str(item.get("text") or "")))
            elif e.get("type") in ("error", "turn.failed"):
                err = str(e.get("message") or (e.get("error") or {}).get("message") or "turn failed")
        final = [t for f, t in texts if f] or [t for _, t in texts]
        return (final[-1] if final else ""), sid, err
    d: dict = {}
    for cand in (out, *reversed(out.strip().splitlines())):
        try:
            d = json.loads(cand)
            break
        except ValueError:
            continue
    if not isinstance(d, dict):
        d = {}
    if kind == "claude":
        res = str(d.get("result") or "")
        return ("", "", res or "failed") if d.get("is_error") else (res, str(d.get("session_id") or ""), "")
    ok = d.get("status") in (None, "SUCCESS")
    return (str(d.get("response") or "") if ok else ""), str(d.get("conversation_id") or ""), \
        ("" if ok else str(d.get("error") or d.get("status")))


def _kill_group(p, sig) -> None:
    try:
        os.killpg(p.pid, sig)
    except OSError:
        pass


def _run_model(repo: Path, chosen: dict, prompt: str, session: str, env: dict, on_proc, is_stopped, images=()) -> tuple:
    if is_stopped and is_stopped():
        return "", "", "Stopped."
    cmd = _guarded_cli(_cli_command(chosen["kind"], chosen.get("args") or [], prompt, session, repo, images), repo)
    proc = subprocess.Popen(
        cmd, cwd=str(repo), stdin=subprocess.DEVNULL, stdout=subprocess.PIPE, stderr=subprocess.PIPE,
        env=env if env is not None else os.environ.copy(), start_new_session=True,
    )
    if on_proc:
        on_proc(proc)
    try:
        out, err_out = communicate_generation(proc, cfg.CHAT_TIMEOUT_SEC, is_stopped)
    except subprocess.TimeoutExpired:
        _kill_group(proc, signal.SIGKILL)
        proc.communicate()
        return "", "", f"Timed out after {cfg.CHAT_TIMEOUT_SEC // 60} minutes."
    if is_stopped and is_stopped():
        return "", "", "Stopped."
    text, sid, err = _parse_cli_output(chosen["kind"], out.decode(errors="replace"))
    if not text and not err:
        lines = err_out.decode(errors="replace").strip().splitlines()
        err = lines[-1][:300] if lines else f"Exited without a reply (code {proc.returncode})."
    return text, sid, err


FENCE_RE = re.compile(r"^```[ \t]*([\w-]+)[^\n]*\n(.*?)^```[ \t]*$", re.M | re.S)


def parse_viz_response(text: str) -> dict:
    """Extract viz-meta, viz-extract, viz-html, and optional viz-plotly blocks from model text."""
    blocks: dict = {}
    for lang, body in FENCE_RE.findall(text or ""):
        k = lang.strip().lower()
        if k not in blocks:
            blocks[k] = body.strip()
    meta: dict = {}
    raw_meta = blocks.get("viz-meta") or blocks.get("json") or ""
    if raw_meta:
        try:
            m = json.loads(raw_meta)
            if isinstance(m, dict):
                meta = m
        except ValueError:
            pass
    extract_py = blocks.get("viz-extract") or blocks.get("python") or blocks.get("py") or ""
    viz_html = blocks.get("viz-html") or blocks.get("html") or ""
    plotly_spec = None
    raw_plotly = blocks.get("viz-plotly") or ""
    if raw_plotly:
        try:
            ps = json.loads(raw_plotly)
            if isinstance(ps, dict) and isinstance(ps.get("data"), list):
                plotly_spec = ps
        except ValueError:
            pass
    return {"meta": meta, "extract_py": extract_py, "html": viz_html, "plotly": plotly_spec}


# ─────────────────────────────── data catalog, scope & plain context ───────────────────────────────
VIZ_SCOPE_MODES = ("strict", "historical", "selected")
_SCOPE_LABELS = {
    "strict": "Current & comparable only",
    "historical": "Allow historical comparison",
    "selected": "Only selected sources",
}
VIZ_DATA_EXTS = {".csv", ".tsv", ".json", ".jsonl", ".npz", ".npy"}
VIZ_SKIP_DIRS = {".git", ".venv", "venv", "node_modules", "__pycache__", "dist", "build", ".mypy_cache", ".pytest_cache"}
_HIST_PROMPT_RE = re.compile(
    r"\b(?:histor(?:y|ical)|over\s+time|across\s+(?:milestones?|runs?|versions?|eras?|pivots?)|"
    r"evolution|trajectory|earlier\s+runs?|old(?:er)?\s+runs?|all\s+runs?|compare\s+all|before\s+and\s+after)\b",
    re.I,
)
_REGISTRY_FILES = {".herdr-loop/results.jsonl", "research/claims.jsonl", "research/findings.jsonl", "research/MILESTONES.md"}


def _fmt_date(ts) -> str:
    try:
        v = float(ts or 0)
        return time.strftime("%Y-%m-%d", time.localtime(v)) if v > 0 else ""
    except (TypeError, ValueError, OSError):
        return ""


def normalize_viz_scope(scope=None, ref: dict = None) -> dict:
    """Normalize a Visualization data-scope object: {mode: 'strict'|'historical'|'selected', experiments: [...], files: [...]}."""
    s = scope if isinstance(scope, dict) else {}
    mode = str(s.get("mode") or "strict").strip().lower()
    if mode not in VIZ_SCOPE_MODES:
        mode = "strict"
    exps = []
    for x in (s.get("experiments") or []):
        xs = str(x or "").strip()
        if xs and xs not in exps:
            exps.append(xs[:120])
    files = []
    for f in (s.get("files") or []):
        nf = _norm_rel(f)
        if nf and nf not in files:
            files.append(nf)
    if mode == "selected" and not exps and not files and isinstance(ref, dict):
        if ref.get("kind") == "experiment" and ref.get("id"):
            exps.append(str(ref["id"])[:120])
        for f in (ref.get("files") or []):
            nf = _norm_rel(f)
            if nf and nf not in files:
                files.append(nf)
    return {"mode": mode, "experiments": exps[:40], "files": files[:60]}


def viz_data_catalog(repo: Path, *, snapshot=None) -> dict:
    """Curated catalog of milestones, experiments (with claim status & superseding), and repo data files."""
    root = Path(repo)
    p = Paths(root)
    ms_list = parse_milestones(read_text(p.milestones)) if p.milestones.exists() else []
    snapshot = snapshot or EvidenceSnapshot(p)
    claims_map = {c["id"]: c for c in snapshot.claims if c.get("id")}
    exps_raw = experiments_view(root, claims_map, snapshot=snapshot)

    # Build file -> linked experiments/milestones/claim statuses map
    file_links: dict = {}

    def _link_file(rel: str, eid: str = "", ms: str = "", c_statuses=()):
        nf = _norm_rel(rel)
        if not nf or not _safe_repo_path(root, nf):
            return
        ent = file_links.setdefault(nf, {"experiments": [], "milestones": [], "claim_statuses": []})
        if eid and eid not in ent["experiments"]:
            ent["experiments"].append(eid)
        if ms and ms not in ent["milestones"]:
            ent["milestones"].append(ms)
        for st in c_statuses or ():
            if st and st not in ent["claim_statuses"]:
                ent["claim_statuses"].append(st)

    for cid, c in claims_map.items():
        cst = str(c.get("status") or "proposed")
        cms = str(c.get("milestone") or "")
        for ev in c.get("evidence") or []:
            if ev.get("kind") == "file" and ev.get("ref"):
                _link_file(str(ev["ref"]), ms=cms, c_statuses=[cst])

    exps_out = []
    for e in exps_raw:
        eid = str(e.get("id") or "")
        ms = str(e.get("milestone") or "")
        c_stats = [str(c.get("status") or "proposed") for c in (e.get("claims") or []) if isinstance(c, dict)]
        retracted = bool(c_stats) and all(st == "retracted" for st in c_stats)
        refuted = bool(c_stats) and any(st == "refuted" for st in c_stats) and "supported" not in c_stats
        art_files = []
        for a in (e.get("artifacts") or []):
            ap = _norm_rel(a.get("path") or "")
            if ap and not a.get("image") and _safe_repo_path(root, ap):
                if ap not in art_files:
                    art_files.append(ap)
                _link_file(ap, eid=eid, ms=ms, c_statuses=c_stats)
        if p.results.exists():
            _link_file(".herdr-loop/results.jsonl", eid=eid, ms=ms, c_statuses=c_stats)
        status = (
            "retracted" if retracted else
            "superseded" if e.get("superseded_by") else
            e["evidence_status"] if e["evidence_status"] != "current" else
            "supported" if "supported" in c_stats else
            "contested" if "contested" in c_stats else
            "refuted" if refuted else
            "proposed" if "proposed" in c_stats else
            "unlinked"
        )
        summary = clip_words(str(e.get("hypothesis") or e.get("notes") or e.get("metrics_text") or ""), 140)
        exps_out.append({
            "id": eid,
            "milestone": ms,
            "capabilities": (snapshot.owners.get(eid) or {}).get("capabilities", []),
            "assignment": (snapshot.owners.get(eid) or {}).get("workstream", ""),
            "t": float(e.get("t") or 0),
            "date": _fmt_date(e.get("t")),
            "commit": str(e.get("commit") or "")[:10],
            "status": status,
            "claim_statuses": c_stats,
            "retracted": retracted,
            "is_correction": bool(e.get("is_correction")),
            "superseded_by": e["superseded_by"],
            "evidence_status": e["evidence_status"], "review_status": e["review_status"],
            "signature": snapshot.signature(eid), "best_feasible": e["best_feasible"],
            "group_key": e["group_key"] if e["group_key"].startswith("cg:") else "",
            "registered": e["preregistered"], "mode": e["mode"],
            "summary": summary,
            "artifact_files": art_files,
            "files": ([".herdr-loop/results.jsonl"] if p.results.exists() else []) + art_files,
        })

    # Discover repo data files (linked files first, then repo scan up to depth 4)
    seen_files: set = set()
    cand_paths: list = []
    if p.results.exists():
        cand_paths.append(".herdr-loop/results.jsonl")
        seen_files.add(".herdr-loop/results.jsonl")
    for rel in sorted(file_links.keys()):
        if rel not in seen_files:
            cand_paths.append(rel)
            seen_files.add(rel)

    for cur_dir, dirs, fnames in os.walk(str(root)):
        rel_dir = os.path.relpath(cur_dir, str(root)).replace("\\", "/")
        parts = [] if rel_dir == "." else rel_dir.split("/")
        if len(parts) >= 4:
            dirs[:] = []
        else:
            dirs[:] = sorted(
                d for d in dirs
                if d not in VIZ_SKIP_DIRS and not d.startswith(".venv")
                and not (parts == [".herdr-loop"] and d in ("slides", "directives", "runs", "worktrees"))
            )
        if parts and parts[0] == ".herdr-loop" and len(parts) >= 2:
            continue
        for fn in sorted(fnames):
            if len(cand_paths) >= 160:
                break
            ext = Path(fn).suffix.lower()
            if ext not in VIZ_DATA_EXTS:
                continue
            if fn in ("package.json", "package-lock.json", "tsconfig.json", "state.json", "feed.jsonl",
                      "plain.json", "briefing.json", "glossary.json", "storage.json", "record-pending.json",
                      "decisions.jsonl", "progress.json", "claims.jsonl", "findings.jsonl"):
                continue
            rel = fn if rel_dir == "." else f"{rel_dir}/{fn}"
            if rel in seen_files or not _safe_repo_path(root, rel):
                continue
            seen_files.add(rel)
            cand_paths.append(rel)
        if len(cand_paths) >= 160:
            break

    files_out = []
    for rel in cand_paths:
        full = _safe_repo_path(root, rel)
        if not full or not full.is_file():
            continue
        try:
            st = full.stat()
        except OSError:
            continue
        lk = file_links.get(rel) or {}
        c_st = list(lk.get("claim_statuses") or [])
        retracted = bool(c_st) and all(x == "retracted" for x in c_st)
        files_out.append({
            "path": rel,
            "mtime": st.st_mtime,
            "date": _fmt_date(st.st_mtime),
            "size": st.st_size,
            "experiments": list(lk.get("experiments") or []),
            "milestones": list(lk.get("milestones") or []),
            "claim_statuses": c_st,
            "retracted": retracted,
            "linked": bool(lk.get("experiments") or lk.get("claim_statuses") or rel in _REGISTRY_FILES),
        })
    files_out.sort(key=lambda x: (0 if x["linked"] else 1, -(x["mtime"] or 0), x["path"]))

    from .brief_evidence import comparison_context
    active_ms = [m["id"] for m in ms_list if m.get("status") == "active"]
    latest_ms = (active_ms[0] if active_ms else (exps_out[0]["milestone"] if exps_out else (ms_list[-1]["id"] if ms_list else "")))
    return {
        "milestones": [{"id": m["id"], "title": m.get("title") or "", "status": m.get("status") or "planned"} for m in ms_list],
        "experiments": exps_out,
        "comparison_context": comparison_context(root, {"experiments": exps_raw}),
        "files": files_out,
        "active_milestones": active_ms,
        "latest_milestone": latest_ms,
    }


def resolve_allowed_files(repo: Path, scope: dict, catalog: dict = None) -> list:
    """When scope.mode == 'selected', return the resolved allowlist of repo-relative paths. Otherwise return []."""
    sc = normalize_viz_scope(scope)
    if sc["mode"] != "selected":
        return []
    cat = catalog if isinstance(catalog, dict) else viz_data_catalog(repo)
    exp_map = {e["id"]: e for e in (cat.get("experiments") or [])}
    allowed = []
    for eid in sc["experiments"]:
        e = exp_map.get(eid)
        if e:
            for f in e.get("files") or []:
                nf = _norm_rel(f)
                if nf and nf not in allowed and _safe_repo_path(repo, nf):
                    allowed.append(nf)
        elif (Path(repo) / ".herdr-loop" / "results.jsonl").is_file() and ".herdr-loop/results.jsonl" not in allowed:
            allowed.append(".herdr-loop/results.jsonl")
    for f in sc["files"]:
        nf = _norm_rel(f)
        if nf and nf not in allowed and _safe_repo_path(repo, nf):
            allowed.append(nf)
    return allowed


def _viz_plain_context(repo: Path) -> str:
    """Compact shared plain-language vocabulary & running examples from story.md, OBJECTIVE.md, and glossary."""
    from .glossary import glossary_view
    from .slides_story import read_story

    root = Path(repo)
    lines = []
    obj = read_text(objective_file(root / cfg.RECORD_DIR))
    q = section(obj, "Question") or section(obj, "The question")
    if q:
        lines.append("Project question: " + clip_words(" ".join(q.split()), 260))
    st = read_story(root)
    if st.strip():
        ex = heading_body(st, "Running examples").strip()
        if ex:
            lines.append("Running examples:\n" + clip_words(ex, 450))
        terms_st = heading_body(st, "Terms").strip()
        if terms_st:
            lines.append("Shared project term choices (follow these — teach/replace/cut):\n" + clip_words(terms_st, 900))
        oos = heading_body(st, "Keep out of the main story").strip()
        if oos:
            lines.append("Keep internal engineering details out of chart labels:\n" + clip_words(oos, 300))
    obj_terms = heading_body(obj, "Terms").strip()
    if obj_terms and not st.strip():
        lines.append("Project terms:\n" + clip_words(obj_terms, 700))
    if not lines:
        gl = glossary_view(root)
        proj_terms = [t for t in (gl.get("terms") or []) if t.get("source") != "core"][:12]
        if proj_terms:
            lines.append("Project terms: " + "; ".join(f"{t['term']}: {t['definition']}" for t in proj_terms))
    return "\n\n".join(lines)


def _viz_scope_prompt(repo: Path, scope: dict, catalog: dict) -> str:
    """Format the Data Scope policy and curated experiment/file catalog for the Visualization prompt."""
    sc = normalize_viz_scope(scope)
    mode = sc["mode"]
    L = ["## Data Scope & Allowed Sources"]
    if mode == "strict":
        L.append("**Active policy: `Current & comparable only` (STRICT — default).**")
        L.append(
            "- Plot ONLY current, comparable data from the same protocol/era. NEVER backfill missing bars/series from "
            "older milestones, superseded runs, or retracted claims.\n"
            "- If part of the request lacks current comparable data, plot ONLY what exists and list missing items in "
            "`omitted` and `caveats`."
        )
    elif mode == "historical":
        L.append("**Active policy: `Allow historical comparison`.**")
        L.append(
            "- Comparing across milestones, versions, or earlier runs is allowed when requested, PROVIDED every series "
            "clearly labels its milestone/era on the chart and in `series` provenance. Still avoid retracted claims "
            "unless explicitly asked to inspect a retraction."
        )
    else:
        allowed = resolve_allowed_files(repo, sc, catalog)
        L.append("**Active policy: `Only selected sources` (HARD ALLOWLIST — enforced at runtime).**")
        if sc["experiments"]:
            L.append("- Approved experiments: " + ", ".join(f"`{x}`" for x in sc["experiments"]))
        if allowed:
            L.append("- Approved files (reading ANY other project data file will raise `PermissionError`): "
                     + ", ".join(f"`{f}`" for f in allowed))
            schemas = [peek_file_schema(repo, f) for f in allowed[:6]]
            if schemas:
                L.append("### Approved file schemas\n" + "\n".join(schemas))
        else:
            L.append("- No specific files were selected; plot conceptually or explain that no files are selected.")
        return "\n".join(L)

    # Compact catalog of recent experiments & linked files so the model picks current valid data reliably
    exps = catalog.get("experiments") or []
    if exps:
        L.append(catalog.get("comparison_context", ""))
        L.append("\n### Recorded experiments. Check review, task, measurement and evaluation scope before combining.")
        for e in sorted(exps, key=lambda row: not row.get("best_feasible"))[:18]:
            flags = []
            if e["milestone"]:
                flags.append(e["milestone"])
            if e["date"]:
                flags.append(e["date"])
            if issue := _experiment_problem(e):
                flags.append("DO NOT USE AS CURRENT: " + issue)
            elif e["status"] != "unlinked":
                flags.append(e["status"])
            arts = f" · files: {', '.join(e['artifact_files'][:3])}" if e["artifact_files"] else ""
            L.append(f"- `{e['id']}` ({', '.join(flags) or 'unlinked'}){arts}: {e['summary']}")
    unlinked_files = [f for f in (catalog.get("files") or []) if not f["linked"]][:10]
    if unlinked_files:
        L.append("\n### Unlinked data files on disk (verify protocol/freshness before using; avoid mixing silently with recorded runs)")
        for f in unlinked_files:
            L.append(f"- `{f['path']}` ({f['date'] or 'unknown date'})")
    return "\n".join(L)


# ─────────────────────────────── sandboxed extract.py execution with runtime file audit ───────────────────────────────
_EXTRACT_HARNESS = r"""
import json, os, runpy, sys

script_path, audit_path, repo_real, allow_json = sys.argv[1], sys.argv[2], sys.argv[3], sys.argv[4]
repo_prefix = repo_real.rstrip(os.sep) + os.sep
allowed_raw = json.loads(allow_json)
allowed_set = set(allowed_raw) if allowed_raw is not None else None
skip_exts = (".py", ".pyc", ".pyo", ".so", ".dylib", ".pth", ".egg-info", ".dist-info")
opened, blocked = [], []
active, guard = [True], [False]

def _hook(ev, args):
    if not active[0] or guard[0] or ev != "open" or not args:
        return
    p = args[0]
    if not isinstance(p, (str, bytes, os.PathLike)):
        return
    guard[0] = True
    try:
        sp = os.fsdecode(p)
        if not sp or sp == audit_path or sp == script_path:
            return
        full = os.path.realpath(sp)
        if not (full == repo_real or full.startswith(repo_prefix)):
            return
        if os.path.isdir(full):
            return
        rel = os.path.relpath(full, repo_real).replace("\\", "/")
        parts = rel.split("/")
        if parts[0] in (".git", ".venv", "venv", "node_modules") or "__pycache__" in parts:
            return
        low = rel.lower()
        if any(low.endswith(ext) for ext in skip_exts):
            return
        if rel not in opened:
            opened.append(rel)
        if allowed_set is not None and rel not in allowed_set:
            if rel not in blocked:
                blocked.append(rel)
            allow_preview = ", ".join(sorted(allowed_set)[:12]) or "(none)"
            raise PermissionError(
                f"Visualization source scope blocked reading '{rel}'. Allowed files: {allow_preview}"
            )
    finally:
        guard[0] = False

sys.addaudithook(_hook)
sys.argv = [script_path]
try:
    runpy.run_path(script_path, run_name="__main__")
finally:
    active[0] = False
    try:
        with open(audit_path, "w", encoding="utf-8") as af:
            json.dump({"opened": opened, "blocked": blocked}, af)
    except OSError:
        pass
"""


def run_extract_script_audited(repo: Path, script: str, allowed_files: list = None, *, is_stopped=None) -> tuple:
    """Run an extraction script read-only (repo writes denied, network denied) with a Python `sys.addaudithook`
    recording every repo data file actually opened and optionally hard-enforcing an allowlist.
    Returns `(parsed_payload_or_None, opened_files, blocked_files, error_message)`."""
    if not (script or "").strip():
        return None, [], [], "No extraction script was provided."
    repo_real = os.path.realpath(str(repo))
    allow_norm = None
    if allowed_files is not None:
        allow_norm = sorted({_norm_rel(f) for f in allowed_files if _norm_rel(f)})
    with tempfile.TemporaryDirectory(prefix="sloop-viz-") as td:
        sf = Path(td) / "extract.py"
        hf = Path(td) / "_sloop_harness.py"
        af = Path(td) / "audit.json"
        sf.write_text(script, encoding="utf-8")
        hf.write_text(_EXTRACT_HARNESS, encoding="utf-8")
        py = _project_python(repo)
        env = dict(os.environ)
        env.pop("PYTHONHOME", None)
        env["PYTHONUNBUFFERED"] = "1"
        env["MPLBACKEND"] = "Agg"
        cmd = _guarded_extract([py, str(hf), str(sf), str(af), repo_real, json.dumps(allow_norm)], repo)
        try:
            proc = subprocess.Popen(
                cmd, cwd=str(repo), stdin=subprocess.DEVNULL, stdout=subprocess.PIPE, stderr=subprocess.PIPE,
                env=env, start_new_session=True,
            )
            try:
                out_b, err_b = communicate_generation(proc, EXTRACT_TIMEOUT_SEC, is_stopped)
                if is_stopped and is_stopped():
                    return None, [], [], "Stopped."
            except subprocess.TimeoutExpired:
                _kill_group(proc, signal.SIGKILL)
                proc.communicate()
                return None, [], [], f"Data extraction timed out after {EXTRACT_TIMEOUT_SEC}s."
        except OSError as e:
            return None, [], [], f"Couldn't run Python extractor: {e}"
        audit_data = load_json(af, {}) or {}
        opened = [_norm_rel(x) for x in (audit_data.get("opened") or []) if _norm_rel(x)]
        blocked = [_norm_rel(x) for x in (audit_data.get("blocked") or []) if _norm_rel(x)]
        if proc.returncode != 0:
            err = err_b.decode(errors="replace").strip()
            tail = "\n".join(err.splitlines()[-12:])[:1200]
            return None, opened, blocked, tail or f"Extraction script exited with code {proc.returncode}."
        if len(out_b) > EXTRACT_MAX_BYTES:
            return None, opened, blocked, f"Extraction output exceeded {EXTRACT_MAX_BYTES // (1024 * 1024)} MB limit."
        raw = out_b.decode(errors="replace").strip()
        if not raw:
            return None, opened, blocked, "Extraction script produced no stdout JSON."
        parsed = None
        for cand in (raw, *reversed(raw.splitlines())):
            try:
                obj = json.loads(cand)
                if isinstance(obj, dict):
                    parsed = obj
                    break
            except ValueError:
                continue
        if not isinstance(parsed, dict):
            return None, opened, blocked, "Extraction script stdout was not valid JSON object."
        mode = str(parsed.get("mode") or "").lower()
        if not mode:
            mode = "plotly" if isinstance(parsed.get("data"), list) else "html"
        if mode == "plotly" and not isinstance(parsed.get("data"), list):
            return None, opened, blocked, "Plotly extraction output must include a 'data' list of traces."
        parsed["mode"] = mode
        return parsed, opened, blocked, ""


def run_extract_script(repo: Path, script: str, allowed_files: list = None) -> tuple:
    """Backward-compatible wrapper returning `(parsed_payload_dict_or_None, error_message)` with `_audit` attached."""
    parsed, opened, blocked, err = run_extract_script_audited(repo, script, allowed_files=allowed_files)
    if isinstance(parsed, dict):
        parsed["_audit"] = {"opened": opened, "blocked": blocked}
    return parsed, err


# ─────────────────────────────── provenance comparability audit & plain-language lint ───────────────────────────────
def _clean_series_list(raw_series) -> list:
    out = []
    for s in (raw_series or [])[:20]:
        if not isinstance(s, dict):
            continue
        name = clip_words(str(s.get("name") or s.get("label") or "").strip(), 80)
        if not name:
            continue
        exps = list(dict.fromkeys(str(x).strip() for x in (s.get("experiments") or []) if str(x or "").strip()))
        files = [_norm_rel(x) for x in (s.get("files") or []) if _norm_rel(x)][:8]
        n_val = s.get("n")
        try:
            n_clean = int(n_val) if n_val is not None and str(n_val).strip() != "" else None
        except (TypeError, ValueError):
            n_clean = None
        out.append({
            "name": name,
            "experiments": exps,
            "files": files,
            "milestone": str(s.get("milestone") or "").strip()[:24],
            "date": str(s.get("date") or "").strip()[:32],
            "n": n_clean,
            "status": str(s.get("status") or "").strip()[:32],
            "comparable_group": str(s.get("comparable_group") or "").strip()[:64],
            "note": clip_words(str(s.get("note") or "").strip(), 180),
        })
    return out


def _clean_omitted_list(raw_omitted) -> list:
    out = []
    seen = set()
    for o in (raw_omitted or [])[:12]:
        if isinstance(o, str) and o.strip():
            item, reason = o.strip()[:100], "No comparable current data available."
        elif isinstance(o, dict):
            item = clip_words(str(o.get("item") or o.get("name") or "").strip(), 100)
            reason = clip_words(str(o.get("reason") or "").strip(), 220)
        else:
            continue
        if item and item.lower() not in seen:
            seen.add(item.lower())
            out.append({"item": item, "reason": reason or "No comparable current data available."})
    return out


def audit_viz_provenance(
    repo: Path,
    meta: dict,
    payload: dict,
    actual_files: list,
    scope: dict,
    ref: dict = None,
    prompt: str = "",
    catalog: dict = None,
) -> dict:
    """Deterministic provenance and comparability audit against the runtime-opened files and project record."""
    cat = catalog if isinstance(catalog, dict) else viz_data_catalog(repo)
    sc = normalize_viz_scope(scope, ref)
    mode = sc["mode"]
    exp_map = {e["id"]: e for e in (cat.get("experiments") or [])}
    file_map = {f["path"]: f for f in (cat.get("files") or [])}
    ref_files = {_norm_rel(f) for f in ((ref or {}).get("files") or []) if _norm_rel(f)}
    scope_files = set(resolve_allowed_files(repo, sc, cat))

    m = meta if isinstance(meta, dict) else {}
    pl = payload if isinstance(payload, dict) else {}
    kind = str(m.get("kind") or ("data" if actual_files else "explainer")).lower()

    series = _clean_series_list(pl.get("series") or m.get("series"))
    omitted = _clean_omitted_list([*(m.get("omitted") or []), *(pl.get("omitted") or [])])
    comp_raw = pl.get("comparability") if isinstance(pl.get("comparability"), dict) else (m.get("comparability") if isinstance(m.get("comparability"), dict) else {})
    all_comp = comp_raw.get("all_comparable", True) is not False
    comp_caveat = clip_words(str(comp_raw.get("caveat") or "").strip(), 260)

    declared_set = {_norm_rel(f) for f in (m.get("sources") or []) if _norm_rel(f)}
    for s in series:
        declared_set.update(s["files"])
    actual_norm = []
    for f in (actual_files or []):
        nf = _norm_rel(f)
        if nf and nf not in actual_norm:
            actual_norm.append(nf)
    undeclared = [f for f in actual_norm if f not in declared_set]

    # Build enriched source list: runtime-opened files first, then declared/ref files
    all_paths = list(actual_norm)
    for f in sorted(declared_set):
        if f not in all_paths:
            all_paths.append(f)
    if not actual_norm:
        for f in sorted(ref_files):
            if f not in all_paths:
                all_paths.append(f)
    snaps = _snapshot_sources(repo, all_paths)
    enriched_sources = []
    for sn in snaps:
        rel = sn["path"]
        fm = file_map.get(rel) or {}
        enriched_sources.append({
            **sn,
            "date": fm.get("date") or _fmt_date(sn.get("mtime")),
            "experiments": list(fm.get("experiments") or []),
            "milestones": list(fm.get("milestones") or []),
            "claim_statuses": list(fm.get("claim_statuses") or []),
            "retracted": bool(fm.get("retracted")),
            "linked": bool(fm.get("linked")),
            "opened_at_runtime": rel in actual_norm,
            "auto_detected": rel in undeclared,
        })

    # Enrich series dates/milestones from catalog when omitted by the model
    for s in series:
        for eid in s["experiments"]:
            em = exp_map.get(eid)
            if em:
                if not s["milestone"] and em["milestone"]:
                    s["milestone"] = em["milestone"]
                if not s["date"] and em["date"]:
                    s["date"] = em["date"]
                if not s["status"] and em["status"] != "unlinked":
                    s["status"] = em["status"]
        for rel in s["files"]:
            fm = file_map.get(rel)
            if fm:
                if not s["milestone"] and len(fm["milestones"]) == 1:
                    s["milestone"] = fm["milestones"][0]
                if not s["date"] and fm["date"]:
                    s["date"] = fm["date"]

    # Synthesize fallback series rows from runtime-opened files when a data chart has none
    if kind == "data" and not series and enriched_sources:
        for es in enriched_sources:
            if not es.get("opened_at_runtime") and actual_norm:
                continue
            series.append({
                "name": Path(es["path"]).name,
                "experiments": es["experiments"][:4],
                "files": [es["path"]],
                "milestone": es["milestones"][0] if len(es["milestones"]) == 1 else "",
                "date": es["date"],
                "n": None,
                "status": "retracted" if es["retracted"] else ("linked" if es["linked"] else "unlinked"),
                "comparable_group": "",
                "note": "Detected automatically from files read by the extraction script.",
            })

    warnings, strict_fails = [], []

    def _warn(msg: str, strict_block: bool = False):
        if msg not in warnings:
            warnings.append(msg)
        if strict_block and msg not in strict_fails:
            strict_fails.append(msg)

    # Track undeclared files in provenance metadata (and auto-include them in sources),
    # without emitting a noisy user-facing comparability warning.

    # Check retracted / superseded experiments or files
    used_exps = []
    for s in series:
        for eid in s["experiments"]:
            if eid not in used_exps:
                used_exps.append(eid)
    pins, groups = {}, set()
    for eid in used_exps:
        em = exp_map.get(eid)
        issue = _experiment_problem(em)
        if issue:
            _warn(f"Check evidence for '{eid}': {issue}.", strict_block=(mode == "strict"))
        if em:
            pins[eid] = em.get("signature")
            if em.get("group_key"):
                groups.add(em["group_key"])
    if len(groups) > 1:
        _warn("These experiments use different comparison conditions.", strict_block=(mode == "strict"))
    for es in enriched_sources:
        if es["retracted"] and es["opened_at_runtime"] and es["path"] not in scope_files and es["path"] not in _REGISTRY_FILES:
            _warn(
                f"Reads '{es['path']}', which is linked only to retracted claim(s).",
                strict_block=(mode == "strict"),
            )

    # Comparability checks (in strict mode, catch silent cross-milestone / multi-era / unlinked mixing)
    hist_asked = bool(_HIST_PROMPT_RE.search(prompt or ""))
    if not all_comp:
        msg = "Plotted series are not fully comparable" + (f": {comp_caveat}" if comp_caveat else ".")
        _warn(msg, strict_block=(mode == "strict"))

    if kind == "data" and mode == "strict":
        series_ms = sorted({s["milestone"] for s in series if s["milestone"]})
        art_ms = sorted({
            ms for es in enriched_sources
            if es["opened_at_runtime"] and es["path"] not in _REGISTRY_FILES
            for ms in (es["milestones"] or [])
        })
        distinct_ms = series_ms if len(series_ms) > 1 else art_ms
        if len(distinct_ms) > 1 and not hist_asked:
            _warn(
                f"Combines data from multiple milestones ({', '.join(distinct_ms)}) — confirm they share the same evaluation setup.",
                strict_block=True,
            )
        comp_groups = sorted({s["comparable_group"].lower() for s in series if s["comparable_group"]})
        if len(comp_groups) > 1 and not hist_asked:
            _warn(
                f"Combines series from different evaluation groups ({', '.join(comp_groups)}) on one chart.",
                strict_block=True,
            )
        # Flag unlinked files only when mixed with linked files from a different time period (> 7 days apart).
        if cat.get("experiments"):
            unlinked_opened = [
                es for es in enriched_sources
                if es["opened_at_runtime"] and not es["linked"]
                and es["path"] not in ref_files and es["path"] not in scope_files
            ]
            linked_opened = [es for es in enriched_sources if es["opened_at_runtime"] and es["linked"]]
            if unlinked_opened and linked_opened:
                l_times = [es["mtime"] for es in linked_opened if es.get("mtime")]
                u_times = [es["mtime"] for es in unlinked_opened if es.get("mtime")]
                if l_times and u_times and abs(max(l_times) - min(u_times)) > 7 * 86400:
                    u_names = ", ".join(es["path"] for es in unlinked_opened[:3])
                    _warn(
                        f"Combines recorded experiment data with unlinked file(s) from a different time period ({u_names}).",
                        strict_block=True,
                    )

    integrity = "warning" if warnings else ("omitted" if omitted else "verified")
    return {
        "sources": enriched_sources,
        "series": series,
        "omitted": omitted,
        "comparability": {"all_comparable": all_comp and not warnings, "caveat": comp_caveat},
        "warnings": warnings,
        "evidence_pins": pins,
        "strict_failures": strict_fails,
        "integrity": integrity,
        "opened_files": actual_norm,
        "undeclared_files": undeclared,
    }


def _plotly_text_slots(spec_obj: dict) -> list:
    """Extract (slot_name, text) pairs for all visible titles, axis labels, legend names, and annotations."""
    if not isinstance(spec_obj, dict):
        return []
    slots = []
    layout = spec_obj.get("layout") if isinstance(spec_obj.get("layout"), dict) else {}

    def _title_of(obj) -> str:
        if isinstance(obj, str):
            return obj.strip()
        if isinstance(obj, dict):
            return str(obj.get("text") or "").strip()
        return ""

    lt = _title_of(layout.get("title"))
    if lt:
        slots.append(("chart title", lt))
    for ax in ("xaxis", "yaxis", "xaxis2", "yaxis2"):
        if isinstance(layout.get(ax), dict):
            at = _title_of(layout[ax].get("title"))
            if at:
                slots.append((f"{ax} label", at))
    for i, tr in enumerate(spec_obj.get("data") or []):
        if isinstance(tr, dict):
            nm = str(tr.get("name") or "").strip()
            if nm:
                slots.append((f"legend '{nm[:30]}'", nm))
    for i, ann in enumerate((layout.get("annotations") or [])[:10]):
        if isinstance(ann, dict):
            at = str(ann.get("text") or "").strip()
            if at:
                slots.append((f"annotation {i + 1}", at))
    return slots


def lint_viz_text(repo: Path, meta: dict, spec_obj: dict = None) -> dict:
    """Check Visualization titles, captions, explanations, and Plotly labels against Sloop's plain-language rules."""
    from .plain import _repo_term_context, lint_plain_text
    from .slides_lint import find_ids

    m = meta if isinstance(meta, dict) else {}
    lrules, known_ac, known_hy = _repo_term_context(repo)
    failures, warnings = [], []

    title = str(m.get("title") or "").strip()
    caption = str(m.get("caption") or "").strip()
    how_to_read = str(m.get("how_to_read") or "").strip()
    caveats = str(m.get("caveats") or "").strip()

    if not caption:
        failures.append("Missing `caption`: include 1–2 plain sentences stating the figure's main takeaway.")
    if not how_to_read:
        failures.append("Missing `how_to_read`: add 1–2 short plain sentences explaining the axes, groups, and any threshold line.")

    for slot, txt, wt, wc in (
        ("title", title, 16, 28),
        ("caption", caption, 55, 95),
        ("how_to_read", how_to_read, 55, 95),
        ("caveats", caveats, 55, 95),
    ):
        if not txt:
            continue
        f, w = lint_plain_text(
            txt, known_ac, known_hy, lrules,
            word_target=wt, word_cap=wc, numbers_max=6, check_terms=False,
        )
        for msg in f:
            failures.append(f"{slot}: {msg}")
        for msg in w:
            warnings.append(f"{slot}: {msg}")

    # Check Plotly visible axis/legend/title strings for raw code names, paths, or internal IDs
    for slot, txt in _plotly_text_slots(spec_obj or {}):
        clean_txt = re.sub(r"<[^>]+>", " ", txt)
        ids = find_ids(clean_txt)
        if ids:
            ex = ", ".join(f"{x} ({k})" for k, x in ids[:3])
            failures.append(f"{slot}: replace internal or code names with plain words ({ex}).")

    return {"failures": failures[:12], "warnings": warnings[:12]}


VIZ_REVIEW_PASS = 4
VIZ_REVIEW_REWRITES = 1

VIZ_REVIEW_PROMPT = """# Visualization review (read-only)

You are an independent scientific and visualization reviewer checking a Visualization figure before it is shown to the researcher.
**Read-only**: inspect project files (`research/`, `.herdr-loop/results.jsonl`, data files) to verify accuracy and comparability, but NEVER create, modify, or delete any file.

Check four things rigorously:
1. **Data accuracy:** For data-backed charts, verify `extract.py` reads the right columns/metrics/units and doesn't swap labels, mis-aggregate, or fabricate numbers. For conceptual explainers, verify the diagram faithfully matches the project's actual method/mechanism.
2. **Data comparability & provenance honesty:** Check the active Data Scope (`strict`, `historical`, or `selected`). Under `strict`, confirm it NEVER backfills missing data from older, superseded, retracted, or incompatible runs (missing items should be omitted and explained). Confirm every series' `experiments`, `files`, `milestone`, and `caveats` match the actual data.
3. **Plain language & clarity:** Title must state the main takeaway (no filenames, `snake_case`, or raw internal IDs). `caption` (1–2 plain sentences), `how_to_read` (axes, groups/colors, threshold lines), and `caveats` must be clear to a reader who does not know the codebase. Axis labels, legends, and annotations must be clean, readable, and free of jargon or code names.
4. **Prompt alignment:** Confirm the figure actually answers what the researcher asked (or clearly explains what comparable data does not yet exist).

Score `accuracy`, `clarity`, and `comparability` from 1–5 (5 = publication-grade; 4 = clear, accurate, honest; <=3 = real error, misleading comparison, silent backfilling, or jargon/unreadability that must be fixed).
Set `pass: true` ONLY when all three scores are >= 4 and no substantive fix is needed.

Reply with ONLY one fenced ```json block:
```json
{
  "pass": true,
  "accuracy": 5,
  "clarity": 5,
  "comparability": 5,
  "summary": "One short plain sentence summarizing the review.",
  "issues": [
    {"area": "data | comparability | caption | layout", "problem": "Concrete issue found.", "fix": "Specific actionable fix."}
  ]
}
```
When `pass` is `true`, `issues` should be `[]`."""


def viz_reviewer_model(writer_kind: str = "") -> tuple:
    """Resolve DATAVIZ_REVIEW_MODEL. Empty setting (or unpinned built-in default matching `writer_kind`) prefers an
    installed CLI of a DIFFERENT kind than `writer_kind`, falling back to `writer_kind` / first installed when
    only one CLI is available. Returns (reviewer_or_None, configured_spec, effective_label)."""
    return resolve_cross_provider_reviewer("DATAVIZ_REVIEW_MODEL", writer_kind)


def viz_models() -> tuple:
    """(builder, reviewer): resolved model dicts or None for Visualization creation & review."""
    cfg.reload_if_changed()
    builder, _, _, _ = cfg.resolve_model_setting("DATAVIZ_MODEL")
    b_ok = builder if builder and builder.get("ok") else None
    reviewer, _, _ = viz_reviewer_model(b_ok["kind"] if b_ok else "")
    return b_ok, reviewer


def _viz_review_passes(r: dict) -> bool:
    try:
        if r.get("pass") is not True:
            return False
        for k in ("accuracy", "clarity", "comparability"):
            if r.get(k) is not None and int(r.get(k) or 0) < VIZ_REVIEW_PASS:
                return False
        return True
    except (TypeError, ValueError):
        return False


def format_viz_review_feedback(review: dict) -> str:
    """Format a failed Visualization review into concise, actionable revision instructions for the builder."""
    if not isinstance(review, dict):
        return ""
    lines = ["## Reviewer feedback to address"]
    if review.get("summary"):
        lines.append(f"Overall: {review['summary']}")
    for it in (review.get("issues") or [])[:10]:
        if not isinstance(it, dict):
            continue
        area = str(it.get("area") or "Visual").strip()
        prob = str(it.get("problem") or "").strip()
        fix = str(it.get("fix") or "").strip()
        if prob or fix:
            lines.append(f"- **{area}:** {prob}" + (f" -> *Fix:* {fix}" if fix else ""))
    if len(lines) == 1:
        lines.append("- Improve data accuracy, comparability honesty, and plain-language clarity.")
    lines.append(
        "\nFix every issue above while keeping everything that already worked well. "
        "Return the complete updated fenced blocks (`viz-meta` and `viz-extract` / `viz-html`)."
    )
    return "\n".join(lines)


def review_viz(
    repo: Path,
    meta: dict,
    *,
    prompt: str = "",
    scope: dict = None,
    prov: dict = None,
    text_lint: dict = None,
    spec_obj: dict = None,
    data_obj=None,
    table_rows: list = None,
    extract_py: str = "",
    html_str: str = "",
    reviewer: dict = None,
    env: dict = None,
    on_proc=None,
    is_stopped=None,
    session_box: dict = None,
) -> tuple:
    """Review a generated Visualization figure with an independent read-only model.
    Returns (review_dict_or_None, error_str)."""
    if not reviewer or not reviewer.get("ok"):
        return None, ""
    m = meta if isinstance(meta, dict) else {}
    sc = scope if isinstance(scope, dict) else {"mode": "strict"}
    pr = prov if isinstance(prov, dict) else {}
    tl = text_lint if isinstance(text_lint, dict) else {}
    rev_sid = (session_box or {}).get("sid") or ""
    first_round = not rev_sid

    parts = [VIZ_REVIEW_PROMPT] if first_round else [
        "# Visualization review (read-only) — revised figure check",
        "Check whether the revised figure below fixes all previously flagged issues without introducing new errors. "
        "Reply ONLY with the same fenced ```json block (`pass`, `accuracy`, `clarity`, `comparability`, `summary`, `issues`).",
    ]
    parts.append(
        f"## Researcher request & active Data Scope\n"
        f"- Prompt: {prompt}\n"
        f"- Data scope: `{sc.get('mode') or 'strict'}` ({_SCOPE_LABELS.get(sc.get('mode') or 'strict', 'Current & comparable only')})"
        + (f"\n- Selected experiments: {', '.join(sc.get('experiments') or [])}" if sc.get("experiments") else "")
        + (f"\n- Selected files: {', '.join(sc.get('files') or [])}" if sc.get("files") else "")
    )
    meta_view = {
        "title": m.get("title") or "",
        "caption": m.get("caption") or "",
        "how_to_read": m.get("how_to_read") or "",
        "caveats": m.get("caveats") or "",
        "kind": m.get("kind") or "",
        "milestone": m.get("milestone") or "",
        "series": pr.get("series") or m.get("series") or [],
        "omitted": pr.get("omitted") or m.get("omitted") or [],
        "comparability": pr.get("comparability") or m.get("comparability") or {},
        "opened_files": pr.get("opened_files") or [],
        "audit_warnings": pr.get("warnings") or [],
        "lint_warnings": tl.get("warnings") or [],
    }
    parts.append("## Figure metadata & runtime provenance\n```json\n" + json.dumps(meta_view, indent=2)[:12000] + "\n```")
    if extract_py:
        parts.append("## Extraction script (`extract.py`)\n```python\n" + extract_py[:10000] + "\n```")
    if spec_obj:
        spec_compact = {
            "layout": spec_obj.get("layout") or {},
            "traces": [
                {
                    "type": tr.get("type"),
                    "name": tr.get("name"),
                    "n_points": len(tr.get("y") or tr.get("x") or tr.get("values") or []) if isinstance(tr.get("y") or tr.get("x") or tr.get("values"), list) else None,
                    "sample_x": (tr.get("x") or [])[:12] if isinstance(tr.get("x"), list) else None,
                    "sample_y": (tr.get("y") or [])[:12] if isinstance(tr.get("y"), list) else None,
                }
                for tr in (spec_obj.get("data") or [])[:12] if isinstance(tr, dict)
            ],
        }
        parts.append("## Rendered Plotly layout & trace summary\n```json\n" + json.dumps(spec_compact, indent=2)[:8000] + "\n```")
    if table_rows:
        parts.append("## Extracted summary table (first 15 rows)\n```json\n" + json.dumps(table_rows[:15], indent=2)[:6000] + "\n```")
    if html_str:
        parts.append("## Visual explainer HTML\n```html\n" + html_str[:12000] + "\n```")

    from .visual_review import visual_review

    _, frame = _viz_frame_document(repo, "preview", 0, {}, m, spec_obj, data_obj, html_str, inline_plotly=True)
    with visual_review(repo, frame=frame, is_stopped=is_stopped) as visual:
        if is_stopped and is_stopped():
            return None, "Stopped."
        parts.append(visual.prompt(reviewer.get("kind")))
        text, sid, err = _run_model(repo, reviewer, "\n\n".join(parts), rev_sid, env, on_proc, is_stopped, visual.images)
        if rev_sid and (err or not text) and err != "Stopped.":
            parts[0] = VIZ_REVIEW_PROMPT
            text, sid, err = _run_model(repo, reviewer, "\n\n".join(parts), "", env, on_proc, is_stopped, visual.images)
    if isinstance(session_box, dict) and sid:
        session_box["sid"] = sid
    if err or not text:
        return None, err or "No review reply from model."
    parsed = _viz_json_block(text)
    if not parsed or "pass" not in parsed:
        return None, "Reviewer didn't return structured JSON."
    issues = []
    for x in (parsed.get("issues") or [])[:10]:
        if isinstance(x, dict):
            prob = " ".join(str(x.get("problem") or "").split())[:260]
            fix = " ".join(str(x.get("fix") or "").split())[:260]
            if prob or fix:
                issues.append({
                    "area": " ".join(str(x.get("area") or "Visual").split())[:40],
                    "problem": prob,
                    "fix": fix,
                })
    passed = _viz_review_passes(parsed)
    review = {
        "pass": passed,
        "accuracy": int(parsed["accuracy"]) if parsed.get("accuracy") is not None else None,
        "clarity": int(parsed["clarity"]) if parsed.get("clarity") is not None else None,
        "comparability": int(parsed["comparability"]) if parsed.get("comparability") is not None else None,
        "summary": " ".join(str(parsed.get("summary") or "").split())[:320],
        "issues": [] if passed else issues,
        "reviewer": reviewer["name"],
    }
    visual.apply(review, parsed)
    return review, ""


def viz_progress(stage_key: str, *, repair: bool = False, has_reviewer: bool = False,
                 revised: bool = False, prev_pct: int = 0) -> dict:
    """Monotonic progress snapshot for Visualization generation (compatible with web/core.js progressBarHtml)."""
    st = str(stage_key or "generate").strip().lower()
    base = [("generate", "Analyze & design"), ("extract", "Extract data"), ("audit", "Check provenance")]
    if repair or st in ("repair", "reextract"):
        base.append(("repair", "Refine"))
    if has_reviewer or st in ("review", "revise", "review2"):
        base.append(("review", "Review"))
    if revised or st in ("revise", "review2"):
        base.append(("revise", "Revise"))
    pct_map = {
        "inspect": 12,
        "generate": 28,
        "extract": 52,
        "audit": 66,
        "repair": 72,
        "reextract": 78,
        "review": 82,
        "revise": 90,
        "review2": 96,
    }
    raw_pct = pct_map.get(st, 28)
    pct = max(int(prev_pct or 0), min(98, raw_pct))
    active_key = (
        "generate" if st == "inspect"
        else "repair" if st == "reextract"
        else "revise" if st == "review2"
        else st
    )
    keys = [k for k, _ in base]
    pos = keys.index(active_key) if active_key in keys else 0
    steps = [
        {"key": k, "label": lbl, "state": "done" if i < pos else "active" if i == pos else "pending"}
        for i, (k, lbl) in enumerate(base)
    ]
    return {"pct": pct, "steps": steps}


# ─────────────────────────────── visualization lifecycle ───────────────────────────────
def _set_item_state(repo: Path, vid: str, **updates) -> None:
    with VIZ_LOCK:
        idx = _load_index(repo)
        it = _find_item(idx, vid)
        if it:
            it.update(updates)
            _save_index(repo, idx)


def create_viz_job(repo: Path, prompt: str, ref: dict = None, vid: str = "", mode: str = "create", scope: dict = None) -> tuple:
    """Create, refine, or regenerate a visualization job in index.json. Returns (item_dict, chosen_model_dict, error_str)."""
    cfg.reload_if_changed()
    prompt = str(prompt or "").strip()
    if mode != "regenerate" and not prompt:
        return None, None, "Write a prompt describing what to visualize."
    chosen, _, eff_name, _ = cfg.resolve_model_setting("DATAVIZ_MODEL")
    if not chosen or not chosen.get("ok"):
        return None, None, f"Visualization model '{eff_name}' isn't installed or available on PATH."
    reviewer, _, _ = viz_reviewer_model(chosen["kind"])
    now = time.time()
    prog0 = viz_progress("inspect", has_reviewer=bool(reviewer))
    with VIZ_LOCK:
        idx = _load_index(repo)
        if mode in ("refine", "regenerate") and vid:
            it = _find_item(idx, vid)
            if not it:
                return None, None, "That visualization no longer exists."
            if it.get("busy"):
                return None, None, "This visualization is already updating."
            next_scope = normalize_viz_scope(scope if scope is not None else it.get("scope"), it.get("ref"))
            if mode == "regenerate":
                orig_prompt = prompt or str(it.get("prompt") or "").strip()
                if not orig_prompt and int(it.get("versions") or 0) > 0:
                    v1 = load_json(_ver_dir(repo, vid, 1) / "version.json", {}) or {}
                    orig_prompt = str(v1.get("prompt") or "").strip()
                orig_prompt = orig_prompt or str(it.get("title") or "").strip()
                if not orig_prompt:
                    return None, None, "This visualization has no saved prompt to regenerate from."
                it.update(
                    prompt=orig_prompt,
                    model=chosen["name"],
                    busy=True, stage="Regenerating with " + chosen["name"] + "…",
                    pct=prog0["pct"], steps=prog0["steps"], scope=next_scope,
                    error="", updated_t=now,
                )
            else:
                it.update(
                    busy=True, stage="Refining with " + chosen["name"] + "…",
                    pct=prog0["pct"], steps=prog0["steps"], scope=next_scope,
                    error="", updated_t=now,
                )
            _save_index(repo, idx)
            return dict(it), chosen, ""
        clean_ref, _ = inspect_reference(repo, ref or {})
        clean_scope = normalize_viz_scope(scope, clean_ref)
        new_id = f"v{int(now * 1000)}"
        while _find_item(idx, new_id):
            new_id = f"v{int(now * 1000)}_{len(idx['items'])}"
        it = {
            "id": new_id,
            "title": clip_words(prompt, 64),
            "caption": "",
            "how_to_read": "",
            "caveats": "",
            "kind": "data",
            "model": chosen["name"],
            "created_t": now,
            "updated_t": now,
            "version": 0,
            "versions": 0,
            "prompt": prompt,
            "ref": clean_ref,
            "scope": clean_scope,
            "milestone": clean_ref.get("milestone") or "",
            "sources": [],
            "series": [],
            "omitted": [],
            "warnings": [],
            "integrity": "verified",
            "has_extract": False,
            "sessions": {},
            "busy": True,
            "stage": "Inspecting project data with " + chosen["name"] + "…",
            "pct": prog0["pct"],
            "steps": prog0["steps"],
            "error": "",
        }
        idx["items"].insert(0, it)
        idx["items"] = idx["items"][:80]
        _save_index(repo, idx)
        return dict(it), chosen, ""


def _build_prompt(repo: Path, prompt: str, ref: dict, is_refine: bool, prev_ver: dict,
                  prev_extract: str, prev_html: str, first_turn: bool,
                  scope: dict = None, catalog: dict = None) -> str:
    parts = []
    if first_turn:
        rules = load_rules()
        parts.append(VIZ_PROMPT)
        if rules.get("writing"):
            parts.append("## How to write captions & labels for the researcher\n\n" + rules["writing"])
        plain_ctx = _viz_plain_context(repo)
        if plain_ctx:
            parts.append("## Project vocabulary & running examples (match Milestones and Slides)\n\n" + plain_ctx)
    cat = catalog if isinstance(catalog, dict) else viz_data_catalog(repo)
    parts.append(_viz_scope_prompt(repo, scope or {}, cat))
    if not is_refine:
        _, schema_ctx = inspect_reference(repo, ref or {})
        if ref and ref.get("label"):
            parts.append(f"## Attached reference\nThe researcher invoked Visualization from {ref['label']}.\n\n{schema_ctx}")
        elif schema_ctx:
            parts.append(f"## Referenced context\n{schema_ctx}")
        parts.append("## Visualization request\n" + prompt)
    else:
        if first_turn and prev_ver:
            parts.append(
                f"## Existing visualization to refine\nTitle: {prev_ver.get('title')}\n"
                f"Caption: {prev_ver.get('caption')}\nHow to read: {prev_ver.get('how_to_read') or ''}\n"
                f"Caveats: {prev_ver.get('caveats') or ''}\nKind: {prev_ver.get('kind')}"
            )
            if prev_extract:
                parts.append("Current `viz-extract` script:\n```python\n" + prev_extract[:12000] + "\n```")
            if prev_html:
                parts.append("Current `viz-html`:\n```html\n" + prev_html[:12000] + "\n```")
        parts.append("## Refinement requested by the researcher\n" + prompt
                     + "\n\nReturn the complete updated fenced blocks (`viz-meta` with `caption`, `how_to_read`, `caveats`, "
                     "`series`, `omitted`, `comparability`, plus updated `viz-extract` / `viz-html`).")
    return "\n\n".join(parts)


def run_viz_job(repo: Path, vid: str, prompt: str, chosen: dict, is_refine: bool = False,
                env: dict = None, on_proc=None, is_stopped=None) -> dict:
    """Execute model generation + audited sandboxed extract.py + provenance/plain-language check
    (with 1 automatic same-session repair pass) and save a new version."""
    def canceled():
        if is_stopped and is_stopped():
            _set_item_state(repo, vid, busy=False, stage="", pct=0, steps=[], error="Generation canceled.")
            return True
        return False

    with VIZ_LOCK:
        idx = _load_index(repo)
        it = _find_item(idx, vid)
        if not it:
            return {"ok": False, "error": "Visualization deleted."}
        ref = dict(it.get("ref") or {})
        scope = normalize_viz_scope(it.get("scope"), ref)
        sessions = dict(it.get("sessions") or {})
        prev_v = int(it.get("version") or 0)

    prev_ver, prev_extract, prev_html = {}, "", ""
    if is_refine and prev_v > 0:
        pdir = _ver_dir(repo, vid, prev_v)
        prev_ver = load_json(pdir / "version.json", {}) or {}
        prev_extract = read_text(pdir / "extract.py")
        prev_html = read_text(pdir / "view.html")

    catalog = viz_data_catalog(repo)
    allowed_files = resolve_allowed_files(repo, scope, catalog) if scope["mode"] == "selected" else None
    reviewer, _, _ = viz_reviewer_model(chosen["kind"])
    has_rev = bool(reviewer and reviewer.get("ok"))
    cur_pct = 12
    did_repair = False
    did_revise = False

    def _stage(stage_key: str, label: str, *, repair: bool = False, revised: bool = False) -> None:
        nonlocal cur_pct, did_repair, did_revise
        if repair:
            did_repair = True
        if revised:
            did_revise = True
        pr = viz_progress(stage_key, repair=did_repair, has_reviewer=has_rev, revised=did_revise, prev_pct=cur_pct)
        cur_pct = pr["pct"]
        _set_item_state(repo, vid, stage=label, pct=pr["pct"], steps=pr["steps"])

    _stage("generate", ("Refining with " if is_refine else "Designing visualization with ") + chosen["name"] + "…")
    sess_key = str(chosen.get("spec") or chosen["name"])
    # Start fresh session if scope changed on refine so the model cleanly adopts new allowlist/policy
    prev_scope = normalize_viz_scope(prev_ver.get("scope"), ref) if prev_ver else None
    scope_changed = bool(is_refine and prev_scope and prev_scope != scope)
    session = "" if scope_changed else (sessions.get(sess_key, "") if is_refine else "")
    full_prompt = _build_prompt(
        repo, prompt, ref, is_refine, prev_ver, prev_extract, prev_html,
        first_turn=not session, scope=scope, catalog=catalog,
    )

    text, sid, err = _run_model(repo, chosen, full_prompt, session, env, on_proc, is_stopped)
    if session and not text and err != "Stopped.":
        full_prompt = _build_prompt(
            repo, prompt, ref, is_refine, prev_ver, prev_extract, prev_html,
            first_turn=True, scope=scope, catalog=catalog,
        )
        text, sid, err = _run_model(repo, chosen, full_prompt, "", env, on_proc, is_stopped)
    if canceled():
        return {"ok": False, "stopped": True}
    if err or not text:
        _set_item_state(repo, vid, busy=False, stage="", pct=0, steps=[], error=err or "No reply from model.")
        return {"ok": False, "error": err or "No reply from model."}

    parsed = parse_viz_response(text)
    spec_obj, data_obj, table_rows, extract_err = None, None, [], ""
    payload, opened_files, blocked_files = None, [], []
    prov, text_lint = None, {"failures": [], "warnings": []}

    # Extract + provenance audit + plain-language lint, with 1 automatic same-session repair pass
    for attempt in range(2):
        spec_obj, data_obj, table_rows, extract_err = None, None, [], ""
        payload, opened_files, blocked_files = None, [], []
        if parsed["extract_py"]:
            _stage("extract" if attempt == 0 else "reextract",
                   "Running verified data extraction…" if attempt == 0 else "Re-running verified extraction…",
                   repair=(attempt > 0))
            payload, opened_files, blocked_files, extract_err = run_extract_script_audited(
                repo, parsed["extract_py"], allowed_files=allowed_files, is_stopped=is_stopped,
            )
            if payload and not extract_err:
                table_rows = payload.get("table") if isinstance(payload.get("table"), list) else []
                if payload.get("mode") == "plotly":
                    spec_obj = {"data": payload["data"], "layout": payload.get("layout") or {},
                                "config": payload.get("config") or {}}
                else:
                    data_obj = payload.get("data")
        if not spec_obj and parsed["plotly"]:
            spec_obj = {"data": parsed["plotly"]["data"], "layout": parsed["plotly"].get("layout") or {},
                        "config": parsed["plotly"].get("config") or {}}

        _stage("audit", "Checking data provenance & plain language…", repair=(attempt > 0))
        meta_cur = parsed["meta"] or {}
        prov = audit_viz_provenance(
            repo, meta_cur, payload or {}, opened_files, scope, ref=ref, prompt=prompt, catalog=catalog,
        )
        text_lint = lint_viz_text(repo, meta_cur, spec_obj)

        repair_items = []
        if parsed["extract_py"] and extract_err:
            if blocked_files:
                repair_items.append(
                    "Data scope blocked reading unapproved file(s): " + ", ".join(blocked_files[:5])
                    + ". Read ONLY the approved files listed in Data Scope, and record any missing data in `omitted`."
                )
            else:
                repair_items.append(f"`viz-extract` failed when executed read-only:\n```\n{extract_err}\n```")
        elif not spec_obj and not parsed["html"]:
            repair_items.append("Return a valid visualization (`viz-extract`, `viz-html`, or `viz-plotly`).")
        else:
            for sf in prov["strict_failures"]:
                repair_items.append(f"[Data comparability] {sf}")
            for lf in text_lint["failures"]:
                repair_items.append(f"[Plain language & caption] {lf}")

        if not repair_items or attempt == 1 or (is_stopped and is_stopped()):
            break

        fix_prompt = (
            "Before showing this visualization to the researcher, fix these automatic check issues:\n\n"
            + "\n".join(f"- {x}" for x in repair_items[:10])
            + "\n\nRemember: under strict scope, NEVER backfill missing data from older or incompatible runs — "
            "omit missing items and explain why in `omitted` and `caveats`. Keep all visible titles, captions, "
            "`how_to_read`, axis labels, and legends in plain words (zero `snake_case`, file paths, or internal IDs). "
            "Return the complete corrected fenced blocks (`viz-meta` and `viz-extract` / `viz-html`)."
        )
        _stage("repair", "Refining provenance & plain language with " + chosen["name"] + "…", repair=True)
        text2, sid2, err2 = _run_model(repo, chosen, fix_prompt, sid, env, on_proc, is_stopped)
        if sid2:
            sid = sid2
        if text2 and not err2:
            p2 = parse_viz_response(text2)
            if p2["extract_py"] or p2["html"] or p2["plotly"] or p2["meta"]:
                if not p2["meta"]:
                    p2["meta"] = parsed["meta"]
                if not p2["extract_py"] and parsed["extract_py"] and not p2["plotly"]:
                    p2["extract_py"] = parsed["extract_py"]
                if not p2["html"] and parsed["html"]:
                    p2["html"] = parsed["html"]
                parsed = p2
                continue
        break

    has_html = bool(parsed["html"])
    has_spec = bool(spec_obj)
    if canceled():
        return {"ok": False, "stopped": True}
    if not has_spec and not has_html:
        msg = extract_err or "The model didn't return a valid visualization (`viz-extract`, `viz-html`, or `viz-plotly`)."
        _set_item_state(repo, vid, busy=False, stage="", pct=0, steps=[], error=msg)
        return {"ok": False, "error": msg}

    # Independent read-only second-model review (+ up to 1 warm-session revision round if flagged)
    review_res = None
    if has_rev and not (is_stopped and is_stopped()):
        rev_sbox: dict = {}
        for rev_rnd in range(VIZ_REVIEW_REWRITES + 1):
            if is_stopped and is_stopped():
                break
            _stage(
                "review" if rev_rnd == 0 else "review2",
                ("Reviewing with " if rev_rnd == 0 else "Re-checking revision with ") + reviewer["name"] + "…",
                revised=(rev_rnd > 0),
            )
            cur_meta = parsed["meta"] or {}
            rev_out, _ = review_viz(
                repo, cur_meta, prompt=prompt, scope=scope, prov=prov, text_lint=text_lint,
                spec_obj=spec_obj, data_obj=data_obj, table_rows=table_rows, extract_py=parsed["extract_py"],
                html_str=parsed["html"], reviewer=reviewer, env=env, on_proc=on_proc,
                is_stopped=is_stopped, session_box=rev_sbox,
            )
            if not rev_out:
                break
            rev_out["rounds"] = rev_rnd + 1
            review_res = rev_out
            if rev_out.get("pass") or rev_rnd >= VIZ_REVIEW_REWRITES or (is_stopped and is_stopped()):
                break
            fb_prompt = format_viz_review_feedback(rev_out)
            _stage("revise", "Revising from review feedback with " + chosen["name"] + "…", revised=True)
            text_rev, sid_rev, err_rev = _run_model(repo, chosen, fb_prompt, sid, env, on_proc, is_stopped)
            if sid_rev:
                sid = sid_rev
            if not text_rev or err_rev:
                break
            p_rev = parse_viz_response(text_rev)
            if not (p_rev["extract_py"] or p_rev["html"] or p_rev["plotly"] or p_rev["meta"]):
                break
            if not p_rev["meta"]:
                p_rev["meta"] = parsed["meta"]
            if not p_rev["extract_py"] and parsed["extract_py"] and not p_rev["plotly"]:
                p_rev["extract_py"] = parsed["extract_py"]
            if not p_rev["html"] and parsed["html"]:
                p_rev["html"] = parsed["html"]
            # Re-verify extraction, provenance, and plain language on the revised visual; keep previous if extraction broke
            new_spec, new_data, new_table, new_ext_err = None, None, [], ""
            new_payload, new_opened, new_blocked = None, [], []
            if p_rev["extract_py"]:
                new_payload, new_opened, new_blocked, new_ext_err = run_extract_script_audited(
                    repo, p_rev["extract_py"], allowed_files=allowed_files, is_stopped=is_stopped,
                )
                if new_payload and not new_ext_err:
                    new_table = new_payload.get("table") if isinstance(new_payload.get("table"), list) else []
                    if new_payload.get("mode") == "plotly":
                        new_spec = {"data": new_payload["data"], "layout": new_payload.get("layout") or {},
                                    "config": new_payload.get("config") or {}}
                    else:
                        new_data = new_payload.get("data")
            if not new_spec and p_rev["plotly"]:
                new_spec = {"data": p_rev["plotly"]["data"], "layout": p_rev["plotly"].get("layout") or {},
                            "config": p_rev["plotly"].get("config") or {}}
            if new_spec or p_rev["html"]:
                parsed = p_rev
                review_res = None  # never publish the previous draft’s verdict for this one
                spec_obj, data_obj, table_rows, extract_err = new_spec, new_data, new_table, new_ext_err
                payload, opened_files, blocked_files = new_payload, new_opened, new_blocked
                prov = audit_viz_provenance(
                    repo, parsed["meta"] or {}, payload or {}, opened_files, scope,
                    ref=ref, prompt=prompt, catalog=catalog,
                )
                text_lint = lint_viz_text(repo, parsed["meta"] or {}, spec_obj)
                has_html = bool(parsed["html"])
                has_spec = bool(spec_obj)
            else:
                break

    meta = parsed["meta"] or {}
    kind = str(meta.get("kind") or "").lower()
    if kind not in ("data", "explainer"):
        kind = "data" if parsed["extract_py"] else "explainer"
    if not parsed["extract_py"] and kind == "data":
        kind = "explainer"

    if prov is None:
        prov = audit_viz_provenance(repo, meta, payload or {}, opened_files, scope, ref=ref, prompt=prompt, catalog=catalog)
    sources = prov["sources"]
    milestone = str(meta.get("milestone") or ref.get("milestone") or prev_ver.get("milestone") or "")
    title = clip_words(str(meta.get("title") or prev_ver.get("title") or prompt), 84)
    caption = clip_words(str(meta.get("caption") or ""), 650)
    how_to_read = clip_words(str(meta.get("how_to_read") or ""), 650)
    caveats = clip_words(str(meta.get("caveats") or ""), 500)
    now = time.time()

    with VIZ_LOCK:
        if canceled():
            return {"ok": False, "stopped": True}
        idx = _load_index(repo)
        it = _find_item(idx, vid)
        if not it:
            return {"ok": False, "error": "Visualization was deleted while generating."}
        new_v = int(it.get("versions") or 0) + 1
        vdir = _ver_dir(repo, vid, new_v)
        vdir.mkdir(parents=True, exist_ok=True, mode=0o700)
        if parsed["extract_py"]:
            (vdir / "extract.py").write_text(parsed["extract_py"], encoding="utf-8")
        if spec_obj:
            save_json(vdir / "spec.json", spec_obj)
        if data_obj is not None:
            save_json(vdir / "data.json", data_obj)
        if has_html:
            (vdir / "view.html").write_text(parsed["html"], encoding="utf-8")
        ver_meta = {
            "v": new_v,
            "t": now,
            "prompt": prompt,
            "title": title,
            "caption": caption,
            "how_to_read": how_to_read,
            "caveats": caveats,
            "kind": kind,
            "model": chosen["name"],
            "milestone": milestone,
            "scope": scope,
            "sources": sources,
            "series": prov["series"], "evidence_pins": prov["evidence_pins"],
            "omitted": prov["omitted"],
            "comparability": prov["comparability"],
            "warnings": prov["warnings"],
            "integrity": prov["integrity"],
            "opened_files": prov["opened_files"],
            "undeclared_files": prov["undeclared_files"],
            "text_lint": text_lint,
            "review": review_res,
            "table": table_rows[:25],
            "has_extract": bool(parsed["extract_py"]),
            "has_spec": has_spec,
            "has_html": has_html,
            "extract_error": extract_err if not has_spec and not has_html else "",
        }
        save_json(vdir / "version.json", ver_meta)
        if sid:
            it.setdefault("sessions", {})[sess_key] = sid
        it.update(
            title=title,
            caption=caption,
            how_to_read=how_to_read,
            caveats=caveats,
            kind=kind,
            model=chosen["name"],
            milestone=milestone,
            scope=scope,
            sources=sources,
            series=prov["series"], evidence_pins=prov["evidence_pins"],
            omitted=prov["omitted"],
            warnings=prov["warnings"],
            integrity=prov["integrity"],
            review=review_res,
            has_extract=bool(parsed["extract_py"]),
            version=new_v,
            versions=new_v,
            updated_t=now,
            busy=False,
            stage="",
            pct=0,
            steps=[],
            error="",
        )
        _save_index(repo, idx)
    return {"ok": True, "id": vid, "v": new_v}


def rerun_viz_data(repo: Path, vid: str, v: int = 0) -> dict:
    """Instant zero-LLM refresh: re-execute saved extract.py against current project files (honoring saved data scope)."""
    with VIZ_LOCK:
        idx = _load_index(repo)
        it = _find_item(idx, vid)
        if not it:
            return {"ok": False, "msg": "Visualization not found."}
        if it.get("busy"):
            return {"ok": False, "msg": "Visualization is currently updating."}
        ver_num = int(v or it.get("version") or 0)
        vdir = _ver_dir(repo, vid, ver_num)
        script = read_text(vdir / "extract.py")
        ver_meta0 = load_json(vdir / "version.json", {}) or {}
        scope = normalize_viz_scope(ver_meta0.get("scope") or it.get("scope"), it.get("ref"))
        ref = dict(it.get("ref") or {})
        if not script:
            return {"ok": False, "msg": "This visualization doesn't have an extraction script to re-run."}

    catalog = viz_data_catalog(repo)
    allowed_files = resolve_allowed_files(repo, scope, catalog) if scope["mode"] == "selected" else None
    payload, opened_files, _, err = run_extract_script_audited(repo, script, allowed_files=allowed_files)
    if err or not payload:
        return {"ok": False, "msg": err or "Re-run failed."}

    now = time.time()
    with VIZ_LOCK:
        idx = _load_index(repo)
        it = _find_item(idx, vid)
        if not it:
            return {"ok": False, "msg": "Visualization not found."}
        vdir = _ver_dir(repo, vid, ver_num)
        ver_meta = load_json(vdir / "version.json", {}) or {}
        if payload.get("mode") == "plotly":
            save_json(vdir / "spec.json", {"data": payload["data"], "layout": payload.get("layout") or {},
                                           "config": payload.get("config") or {}})
        else:
            save_json(vdir / "data.json", payload.get("data"))
        if isinstance(payload.get("table"), list):
            ver_meta["table"] = payload["table"][:25]
        prov = audit_viz_provenance(
            repo, ver_meta, payload, opened_files, scope, ref=ref, prompt=ver_meta.get("prompt") or "", catalog=catalog,
        )
        ver_meta["sources"] = prov["sources"]
        ver_meta["series"] = prov["series"]
        ver_meta["evidence_pins"] = prov["evidence_pins"]
        ver_meta["omitted"] = prov["omitted"]
        ver_meta["comparability"] = prov["comparability"]
        ver_meta["warnings"] = prov["warnings"]
        ver_meta["integrity"] = prov["integrity"]
        ver_meta["opened_files"] = prov["opened_files"]
        ver_meta["undeclared_files"] = prov["undeclared_files"]
        ver_meta["refreshed_t"] = now
        # A data-only refresh makes no model calls. Keep the original verdict scoped to its draft.
        if (ver_meta.get("review") or {}).get("visual"):
            ver_meta["review"]["visual"]["status"] = "before_refresh"
            if ver_num == int(it.get("version") or 0):
                it["review"] = ver_meta["review"]
        save_json(vdir / "version.json", ver_meta)
        it["sources"] = prov["sources"]
        it["series"] = prov["series"]
        it["evidence_pins"] = prov["evidence_pins"]
        it["omitted"] = prov["omitted"]
        it["warnings"] = prov["warnings"]
        it["integrity"] = prov["integrity"]
        it["updated_t"] = now
        it["error"] = ""
        _save_index(repo, idx)
    return {"ok": True, "id": vid, "v": ver_num}


def delete_viz(repo: Path, vid: str) -> dict:
    with VIZ_LOCK:
        idx = _load_index(repo)
        before = len(idx["items"])
        idx["items"] = [it for it in idx["items"] if it.get("id") != vid]
        if len(idx["items"]) == before:
            return {"ok": False, "msg": "Visualization not found."}
        _save_index(repo, idx)
    target = viz_dir(repo) / vid
    if target.exists():
        import shutil
        shutil.rmtree(target, ignore_errors=True)
    return {"ok": True}


def _experiment_problem(row):
    if not row:
        return "result missing from the registry"
    if row.get("retracted"):
        return "linked claims retracted"
    if row.get("superseded_by"):
        return "superseded by " + row["superseded_by"]
    if row.get("evidence_status", "current") != "current":
        return row["evidence_status"].replace("_", " ")
    if row.get("status") in ("contested", "refuted", "retracted"):
        return "linked claim " + row["status"]
    if row.get("review_status") in ("awaiting", "explorer") and row.get("status") != "supported":
        return "awaiting both reviews"
    return ""


def _chart_alerts(repo, meta, index=None):
    """Recheck saved charts on read. A CSV can stay readable after a result was invalidated."""
    pins = meta.get("evidence_pins") or {}
    ids = {rid for s in meta.get("series") or [] for rid in s.get("experiments") or []}
    if not ids:
        return []
    if index is None:
        index = {e["id"]: e for e in viz_data_catalog(repo)["experiments"]}
    alerts = []
    for rid in sorted(ids):
        row = index.get(rid)
        issue = _experiment_problem(row)
        if issue:
            alerts.append(f"Check evidence for '{rid}': {issue}.")
        elif pins.get(rid) and row.get("signature") != pins[rid]:
            alerts.append(f"Evidence changed for '{rid}' since this visualization was saved.")
    return alerts


def viz_list_view(repo: Path, active_runs: set = None, *, catalog=None) -> dict:
    """List view for the Visualization tab: saved visuals, staleness flags, model info, and starter prompts."""
    cfg.reload_if_changed()
    active_runs = active_runs or set()
    chosen, configured, eff_name, models = cfg.resolve_model_setting("DATAVIZ_MODEL")
    rev_chosen, rev_configured, rev_eff_name = viz_reviewer_model(chosen["kind"] if chosen and chosen.get("ok") else "")
    catalog = catalog or viz_data_catalog(repo)
    index = {e["id"]: e for e in catalog["experiments"]}
    with VIZ_LOCK:
        idx = _load_index(repo)
        changed = False
        items = []
        for it in idx["items"]:
            vid = it.get("id", "")
            if it.get("busy") and vid not in active_runs:
                it["busy"] = False
                it["stage"] = ""
                if not it.get("versions"):
                    it["error"] = "The app restarted before this visualization finished."
                changed = True
            alerts = _chart_alerts(repo, it, index)
            stale = bool(alerts) or (bool(it.get("has_extract")) and not it.get("busy") and sources_stale(repo, it.get("sources")))
            items.append({
                "id": vid,
                "title": it.get("title") or "Untitled visual",
                "caption": it.get("caption") or "",
                "kind": it.get("kind") or "data",
                "model": it.get("model") or "",
                "milestone": it.get("milestone") or "",
                "created_t": it.get("created_t") or 0,
                "updated_t": it.get("updated_t") or 0,
                "version": int(it.get("version") or 0),
                "versions": int(it.get("versions") or 0),
                "has_extract": bool(it.get("has_extract")),
                "stale": stale,
                "integrity": "warning" if alerts else it.get("integrity") or ("warning" if it.get("warnings") else "verified"),
                "warn_count": len(set([*(it.get("warnings") or []), *alerts])),
                "review_flagged": bool(isinstance(it.get("review"), dict) and it["review"].get("pass") is False),
                "review_summary": str((it.get("review") or {}).get("summary") or "") if isinstance(it.get("review"), dict) else "",
                "busy": bool(it.get("busy")),
                "stage": it.get("stage") or "",
                "pct": int(it.get("pct") or 0),
                "error": it.get("error") or "",
                "ref": it.get("ref") or {},
            })
        if changed:
            _save_index(repo, idx)
    return {
        "items": items,
        "model_configured": configured,
        "model_effective": eff_name,
        "model_ok": bool(chosen and chosen.get("ok")),
        "review_configured": rev_configured,
        "review_effective": rev_eff_name,
        "review_ok": bool(rev_chosen and rev_chosen.get("ok")),
        "models": [{"name": m["name"], "kind": m["kind"], "ok": m["ok"]} for m in models],
        "starters": starter_suggestions(repo, catalog),
        "catalog": dict(catalog, experiments=catalog["experiments"][:80], files=catalog["files"][:120]),
    }


def viz_item_view(repo: Path, vid: str, v: int = 0, active_runs: set = None, *, index=None) -> dict:
    """Detailed view for one saved visualization (including provenance, extract.py, version list)."""
    active_runs = active_runs or set()
    with VIZ_LOCK:
        idx = _load_index(repo)
        it = _find_item(idx, vid)
        if not it:
            raise FileNotFoundError(f"unknown visualization: {vid}")
        item = dict(it)
    total_v = int(item.get("versions") or 0)
    ver_num = int(v or item.get("version") or 0)
    if ver_num < 1 or ver_num > total_v:
        ver_num = total_v
    ver_meta = {}
    extract_py = ""
    if ver_num > 0:
        vdir = _ver_dir(repo, vid, ver_num)
        ver_meta = load_json(vdir / "version.json", {}) or {}
        extract_py = read_text(vdir / "extract.py")
    ver_list = []
    for vn in range(total_v, 0, -1):
        vm = load_json(_ver_dir(repo, vid, vn) / "version.json", {}) or {}
        ver_list.append({"v": vn, "t": vm.get("t") or 0, "prompt": clip_words(vm.get("prompt") or "", 90),
                         "model": vm.get("model") or ""})
    sources = ver_meta.get("sources") or item.get("sources") or []
    stale = bool(ver_meta.get("has_extract")) and not item.get("busy") and sources_stale(repo, sources)
    scope = normalize_viz_scope(ver_meta.get("scope") or item.get("scope"), item.get("ref"))
    warnings = ver_meta.get("warnings") if "warnings" in ver_meta else (item.get("warnings") or [])
    omitted = ver_meta.get("omitted") if "omitted" in ver_meta else (item.get("omitted") or [])
    integrity = ver_meta.get("integrity") or item.get("integrity") or ("warning" if warnings else ("omitted" if omitted else "verified"))
    alerts = _chart_alerts(repo, ver_meta if "series" in ver_meta else item, index)
    if alerts:
        warnings = list(dict.fromkeys([*alerts, *warnings]))
        stale, integrity = True, "warning"
    return {
        "id": vid,
        "title": ver_meta.get("title") or item.get("title") or "Untitled visual",
        "caption": ver_meta.get("caption") or item.get("caption") or "",
        "how_to_read": ver_meta.get("how_to_read") or item.get("how_to_read") or "",
        "caveats": ver_meta.get("caveats") or item.get("caveats") or "",
        "kind": ver_meta.get("kind") or item.get("kind") or "data",
        "model": ver_meta.get("model") or item.get("model") or "",
        "milestone": ver_meta.get("milestone") or item.get("milestone") or "",
        "prompt": ver_meta.get("prompt") or item.get("prompt") or "",
        "ref": item.get("ref") or {},
        "scope": scope,
        "t": ver_meta.get("refreshed_t") or ver_meta.get("t") or item.get("updated_t") or 0,
        "started_t": item.get("updated_t") or 0,
        "v": ver_num,
        "versions": ver_list,
        "sources": sources,
        "series": ver_meta.get("series") if "series" in ver_meta else (item.get("series") or []),
        "omitted": omitted,
        "comparability": ver_meta.get("comparability") or {"all_comparable": not warnings, "caveat": ""},
        "warnings": warnings,
        "integrity": integrity,
        "review": ver_meta.get("review") if "review" in ver_meta else item.get("review"),
        "opened_files": ver_meta.get("opened_files") or [],
        "undeclared_files": ver_meta.get("undeclared_files") or [],
        "table": ver_meta.get("table") or [],
        "extract_py": extract_py,
        "has_extract": bool(ver_meta.get("has_extract")),
        "has_spec": bool(ver_meta.get("has_spec")),
        "has_html": bool(ver_meta.get("has_html")),
        "stale": stale,
        "busy": bool(item.get("busy")) and (vid in active_runs),
        "stage": item.get("stage") or "",
        "pct": int(item.get("pct") or 0),
        "steps": item.get("steps") or [],
        "error": item.get("error") or "",
    }


def viz_search_hits(repo: Path, score_fn) -> list:
    """Return Global Search hits for saved Visualization items."""
    idx = _load_index(repo)
    out = []
    for it in idx["items"]:
        if not it.get("versions"):
            continue
        title = it.get("title") or "Untitled visual"
        caption = it.get("caption") or ""
        blob = " ".join([title, caption, it.get("prompt") or "", it.get("milestone") or "",
                         " ".join(s.get("path", "") for s in (it.get("sources") or []))])
        sc = score_fn(blob, title)
        if sc:
            out.append({
                "kind": "viz",
                "id": it["id"],
                "title": title,
                "milestone": it.get("milestone") or None,
                "snippet": clip_words(caption or it.get("prompt") or "", 160),
                "tab": "viz",
                "target": f"viz:{it['id']}",
                "score": sc + 1,
            })
    return out


# ─────────────────────────────── sandboxed iframe & standalone export HTML ───────────────────────────────
def _safe_json_for_script(obj) -> str:
    return json.dumps(obj).replace("</", "<\\/")


def render_viz_frame_html(repo: Path, vid: str, v: int = 0, theme: str = "light",
                          host_base: str = "", standalone: bool = False) -> tuple:
    """Build the HTML document for a sandboxed iframe or standalone offline .html export.
    Returns (filename_stem, html_str).
    """
    with VIZ_LOCK:
        idx = _load_index(repo)
        it = _find_item(idx, vid)
        if not it:
            raise FileNotFoundError(f"unknown visualization: {vid}")
        ver_num = int(v or it.get("version") or 0)
    vdir = _ver_dir(repo, vid, ver_num)
    ver_meta = load_json(vdir / "version.json", {}) or {}
    spec = load_json(vdir / "spec.json", None)
    data_payload = load_json(vdir / "data.json", None)
    raw_html = read_text(vdir / "view.html")
    if standalone:
        alerts = _chart_alerts(repo, ver_meta if "series" in ver_meta else it)
        ver_meta["warnings"] = list(dict.fromkeys([*alerts, *(ver_meta.get("warnings") or [])]))
    return _viz_frame_document(repo, vid, ver_num, it, ver_meta, spec, data_payload, raw_html,
                               theme=theme, host_base=host_base, standalone=standalone)


def _viz_frame_document(repo, vid, ver_num, it, ver_meta, spec, data_payload, raw_html, *,
                        theme="light", host_base="", standalone=False, inline_plotly=False):
    """Use identical frame markup and payloads for an in-memory draft and a saved version."""
    dark = str(theme).lower() == "dark"

    vars_css = (
        ":root{--bg:#172238;--panel:#111A2C;--ink:#E3E9F2;--soft:#9AA7BC;--rule:#2B3A58;"
        "--accent:#86A9FF;--good:#5FCB90;--warn:#E3A345;--bad:#FF7B68;"
        "--ui:'Avenir Next','Avenir','Segoe UI',system-ui,sans-serif;"
        "--mono:'SF Mono','Menlo','Monaco',monospace}"
        if dark else
        ":root{--bg:#FFFFFF;--panel:#F3F6FA;--ink:#1B2A48;--soft:#5A6780;--rule:#D2DBE7;"
        "--accent:#2F63D6;--good:#2A8653;--warn:#A86200;--bad:#BA3627;"
        "--ui:'Avenir Next','Avenir','Segoe UI',system-ui,sans-serif;"
        "--mono:'SF Mono','Menlo','Monaco',monospace}"
    )

    plotly_tag = ""
    plotly_url = ""
    if spec:
        if standalone or inline_plotly:
            pf = cfg.BASE_DIR / "vendor" / "plotly-cartesian.min.js"
            if pf.exists():
                plotly_tag = "<script>" + pf.read_text(encoding="utf-8").replace("</script>", "<\\/script>") + "</script>"
        else:
            plotly_url = f"{host_base}/vendor/plotly-cartesian.min.js"
            plotly_tag = f'<script src="{_html.escape(plotly_url)}"></script>'

    script_src = ("'unsafe-inline' 'unsafe-eval'" + (f" {plotly_url}" if plotly_url else "")) if spec else "'unsafe-inline'"
    csp_meta = (
        f"<meta http-equiv=\"Content-Security-Policy\" content=\""
        f"default-src 'none'; script-src {_html.escape(script_src)}; style-src 'unsafe-inline'; "
        f"img-src data: blob:; connect-src 'none'; font-src data:; form-action 'none'; base-uri 'none'\">"
    )

    body_parts = []
    standalone_foot = []
    if standalone:
        title_esc = _html.escape(ver_meta.get("title") or it.get("title") or "Visualization")
        cap_esc = _html.escape(ver_meta.get("caption") or it.get("caption") or "")
        how_esc = _html.escape(ver_meta.get("how_to_read") or it.get("how_to_read") or "")
        cav_esc = _html.escape(ver_meta.get("caveats") or it.get("caveats") or "")
        kind_note = " · Conceptual explainer (illustrative)" if ver_meta.get("kind") == "explainer" else ""
        sc_mode = (ver_meta.get("scope") or {}).get("mode") or "strict"
        sc_lbl = {"strict": "Current & comparable only", "historical": "Historical comparison", "selected": "Selected sources"}.get(sc_mode, sc_mode)
        warns = [
            w for w in (ver_meta.get("warnings") or [])
            if not re.match(r"^(?:Extraction read file\(s\) not listed|Reads unlinked file\(s\) not tied)", str(w or ""), re.I)
        ]
        severe_warns = [w for w in warns if re.search(r"\b(?:retracted|superseded|check evidence|evidence changed)\b", str(w or ""), re.I)]
        note_warns = [w for w in warns if w not in severe_warns]
        omits = ver_meta.get("omitted") or []
        series_list = ver_meta.get("series") or []
        srcs = ", ".join(s.get("path", "") for s in (ver_meta.get("sources") or []) if s.get("path"))
        body_parts.append(
            f'<header class="ex-head"><h1>{title_esc}</h1>'
            + f'<div class="ex-meta">{_html.escape(repo.name)}{_html.escape(kind_note)}'
            + (f' · Scope: {_html.escape(sc_lbl)}' if ver_meta.get("kind") != "explainer" else "")
            + '</div></header>'
        )
        if severe_warns:
            body_parts.append(
                '<div class="ex-warn"><strong>Check the evidence.</strong> '
                + " ".join(_html.escape(w) for w in severe_warns) + '</div>'
            )
        if note_warns:
            body_parts.append(
                '<div class="ex-omit"><strong>Data note:</strong> '
                + " ".join(_html.escape(w) for w in note_warns) + '</div>'
            )
        if omits:
            body_parts.append(
                '<div class="ex-omit"><strong>Not shown (no comparable current data):</strong> '
                + "; ".join(f"{_html.escape(o.get('item', ''))} ({_html.escape(o.get('reason', ''))})" for o in omits)
                + '</div>'
            )
        if cap_esc or how_esc or cav_esc:
            standalone_foot.append(
                '<section class="ex-note">'
                + (f'<p class="ex-cap"><strong>Takeaway:</strong> {cap_esc}</p>' if cap_esc else "")
                + (f'<p class="ex-how"><strong>How to read this:</strong> {how_esc}</p>' if how_esc else "")
                + (f'<p class="ex-cav"><strong>Caveats:</strong> {cav_esc}</p>' if cav_esc else "")
                + '</section>'
            )
        if series_list:
            row_parts = []
            for s in series_list:
                n_str = f"n={s.get('n')}" if s.get("n") is not None else ""
                det_s = " · ".join(x for x in (s.get("date") or "", n_str, s.get("note") or "") if x) or "—"
                where_s = ", ".join(s.get("experiments") or []) or s.get("milestone") or "—"
                files_s = ", ".join(s.get("files") or []) or "—"
                row_parts.append(
                    f"<tr><td>{_html.escape(s.get('name', ''))}</td>"
                    f"<td>{_html.escape(where_s)}</td>"
                    f"<td>{_html.escape(files_s)}</td>"
                    f"<td>{_html.escape(det_s)}</td></tr>"
                )
            rows_h = "".join(row_parts)
            standalone_foot.append(
                '<section class="ex-prov"><h2>Data used</h2>'
                '<table><thead><tr><th>Series / group</th><th>Experiment / milestone</th><th>Source file(s)</th><th>Details</th></tr></thead>'
                f'<tbody>{rows_h}</tbody></table></section>'
            )
        elif srcs:
            standalone_foot.append(f'<p class="ex-meta" style="margin-top:12px">Sources: {_html.escape(srcs)}</p>')

    if spec and not raw_html:
        body_parts.append('<div id="viz-plot" style="width:100%;min-height:420px"></div>')
        body_parts.append(
            "<script>\n"
            f"const SPEC = {_safe_json_for_script(spec)};\n"
            f"const DARK = {'true' if dark else 'false'};\n"
            "const baseLayout = {\n"
            "  paper_bgcolor: DARK ? '#172238' : '#FFFFFF',\n"
            "  plot_bgcolor: DARK ? '#111A2C' : '#F8FAFD',\n"
            "  font: {family: 'Avenir Next, Segoe UI, system-ui, sans-serif', size: 13, color: DARK ? '#E3E9F2' : '#1B2A48'},\n"
            "  colorway: DARK ? ['#86A9FF','#5FCB90','#E3A345','#FF7B68','#C69CFF','#5FD3E3'] : ['#2F63D6','#2A8653','#C97A00','#BA3627','#7B4FD6','#0E8A9C'],\n"
            "  margin: {l: 60, r: 28, t: 44, b: 56},\n"
            "  hovermode: 'closest',\n"
            "  xaxis: {gridcolor: DARK ? '#2B3A58' : '#E3EAF4', zerolinecolor: DARK ? '#394D73' : '#C5D1E3'},\n"
            "  yaxis: {gridcolor: DARK ? '#2B3A58' : '#E3EAF4', zerolinecolor: DARK ? '#394D73' : '#C5D1E3'},\n"
            "};\n"
            "const userLayout = Object.assign({}, SPEC.layout || {});\n"
            "const layout = Object.assign({}, baseLayout, userLayout);\n"
            "layout.font = Object.assign({}, baseLayout.font, userLayout.font || {});\n"
            "layout.margin = Object.assign({}, baseLayout.margin, userLayout.margin || {});\n"
            "layout.xaxis = Object.assign({}, baseLayout.xaxis, userLayout.xaxis || {});\n"
            "layout.yaxis = Object.assign({}, baseLayout.yaxis, userLayout.yaxis || {});\n"
            "if (!layout.height) layout.height = 460;\n"
            "const config = Object.assign({responsive: true, displaylogo: false, modeBarButtonsToRemove: ['lasso2d', 'select2d']}, SPEC.config || {});\n"
            "if (window.Plotly) {\n"
            "  Plotly.newPlot('viz-plot', SPEC.data || [], layout, config);\n"
            "} else {\n"
            "  document.getElementById('viz-plot').innerHTML = '<p style=\"color:var(--bad)\">Chart library failed to load.</p>';\n"
            "}\n"
            "</script>"
        )
    else:
        body_parts.append(
            "<script>\n"
            f"window.VIZ_THEME = {json.dumps('dark' if dark else 'light')};\n"
            f"window.VIZ_DATA = {_safe_json_for_script(data_payload)};\n"
            "</script>"
        )
        body_parts.append(f'<div id="viz-root">{raw_html}</div>')

    resize_script = "" if standalone else (
        "<script>\n"
        f"const VID = {json.dumps(vid)};\n"
        "function sendH() {\n"
        "  const h = Math.max(document.documentElement.scrollHeight, document.body.scrollHeight, 360);\n"
        "  try { window.parent.postMessage({sloopVizHeight: Math.min(2200, Math.ceil(h) + 16), id: VID}, '*'); } catch (e) {}\n"
        "}\n"
        "window.addEventListener('load', () => { sendH(); setTimeout(sendH, 120); setTimeout(sendH, 450); });\n"
        "if (typeof ResizeObserver !== 'undefined') new ResizeObserver(sendH).observe(document.body);\n"
        "</script>"
    )

    title_tag = _html.escape(ver_meta.get("title") or it.get("title") or "Sloop Visualization")
    doc = (
        "<!doctype html><html><head><meta charset='utf-8'>"
        "<meta name='viewport' content='width=device-width,initial-scale=1'>"
        f"{csp_meta}"
        f"<title>{title_tag}</title>"
        f"<style>{vars_css}"
        "*{box-sizing:border-box}html,body{margin:0;padding:0;background:var(--bg);color:var(--ink);font:14px/1.5 var(--ui)}"
        "body{padding:" + ("24px 28px;max-width:1100px;margin:0 auto" if standalone else "10px 12px") + "}"
        ".ex-head{margin-bottom:14px;padding-bottom:10px;border-bottom:1px solid var(--rule)}"
        ".ex-head h1{margin:0 0 4px;font-size:20px}.ex-meta{color:var(--soft);font-size:12.5px}"
        ".ex-warn{margin:0 0 12px;padding:10px 12px;border-radius:7px;border:1px solid var(--warn);background:rgba(168,98,0,.09);color:var(--ink);font-size:13px}"
        ".ex-omit{margin:0 0 12px;padding:8px 12px;border-radius:7px;border:1px solid var(--rule);background:var(--panel);color:var(--soft);font-size:13px}"
        ".ex-note{margin-top:14px;padding:12px 14px;border-radius:8px;border:1px solid var(--rule);background:var(--panel)}"
        ".ex-note p{margin:0 0 6px;font-size:14px}.ex-note p:last-child{margin-bottom:0}.ex-cav{color:var(--soft)}"
        ".ex-prov{margin-top:14px}.ex-prov h2{margin:0 0 8px;font-size:14px;color:var(--soft);text-transform:uppercase;letter-spacing:.04em}"
        ".ex-prov table{border-collapse:collapse;width:100%;font-size:12.5px}.ex-prov th,.ex-prov td{text-align:left;padding:6px 10px;border-bottom:1px solid var(--rule)}"
        "svg{max-width:100%;height:auto}"
        "</style>"
        f"{plotly_tag}</head><body>{''.join(body_parts)}{''.join(standalone_foot)}{resize_script}</body></html>"
    )
    slug = re.sub(r"[^a-zA-Z0-9_-]+", "-", (ver_meta.get("title") or vid).lower()).strip("-")[:48] or vid
    return f"{slug}-v{ver_num}.html", doc
