"""Standalone single-file HTML snapshot builder and exporter for the Sloop app."""
from __future__ import annotations

import base64
import gzip
import json
import re
import subprocess
import sys
import threading
import time
from html import escape as html_escape
from pathlib import Path

from . import config as cfg
from .briefing import briefing_view
from .feed import feed_view
from . import narrative
from .gitops import commit_summaries
from .glossary import glossary_view
from .render_assets import IMAGE_TYPES, inline_katex_css, project_image
from .slides import slides_view, split_slides
from .util import loop_key
from .viz import render_viz_frame_html, viz_data_catalog, viz_item_view, viz_list_view
from .evidence import EvidenceSnapshot

HERE = Path(__file__).resolve().parent.parent
LOCK = threading.RLock()

# Bound by herdr_app.py at import time:
project_text_preview = None
record_payload = None
reveal = None


# ─────────────────────────────── a snapshot to send ───────────────────────────────
# A read-only copy of a project in one HTML file that opens in any browser, with nothing to install: the app's page with
# its scripts and styles inlined and the answers to its requests built in (web/snapshot.js gives them to the page). It
# has the Command Center's brief and feed, the Explorer, the slides and the charts, plus text previews of the files the
# record points to and the images it shows. It leaves out the agents, the Advisor, the Code tab and source code (commits
# keep their message and list of files, not their changes), search, the app's token and this computer's paths. The
# export dialog describes one build and Save writes that same build.
SNAP_DROP = ("/vendor/xterm.css", "/vendor/xterm.js", "/vendor/addon-fit.js")  # no terminals in a snapshot
SNAP_IMAGES_MAX = 20_000_000  # all of a snapshot's images together
SNAP_CODE = (".py", ".ipynb", ".js", ".jsx", ".ts", ".tsx", ".rs", ".go", ".c", ".cc", ".cpp", ".h", ".hpp", ".cu",
             ".java", ".kt", ".scala", ".swift", ".jl", ".r", ".m", ".rb", ".pl", ".lua", ".sh")
SNAP_IMG = re.compile(r"!\[[^\]]*\]\(\s*<?([^)\s>]+)|<img\b[^>]*?\bsrc\s*=\s*[\"']?([^\"'\s>]+)", re.I)
SNAP_CSP = ("default-src 'none'; script-src 'unsafe-inline' 'unsafe-eval'; style-src 'unsafe-inline'; "
            "img-src data: blob:; font-src data:; frame-src about: data: blob:; connect-src 'none'; "
            "form-action 'none'; base-uri 'none'")  # nothing it shows can reach the network
SNAP_HEAD = ("name", "repo", "taken", "tabs", "files")  # what the page needs at once (the rest is packed)
SNAP_BUILT: dict = {}  # the last build: its project's key, time, file name and document
SNAP_SAVED: dict = {}  # project key -> the file its last snapshot was saved to


def _snap_join(base: str, rel: str):
    """joinPath in web/render.js: a path inside the project, or None if it would leave it."""
    out = []
    for part in (("" if rel.startswith("/") else base or "") + "/" + rel).split("/"):
        if not part or part == ".":
            continue
        if part == "..":
            if not out:
                return None
            out.pop()
        else:
            out.append(part)
    return "/".join(out)


def _snap_scrub(obj, subs: list):
    """obj with this computer's paths replaced (the project's folder by nothing, the home folder by ~)."""
    if isinstance(obj, str):
        for a, b in subs:
            obj = obj.replace(a, b)
        return obj
    if isinstance(obj, dict):
        return {_snap_scrub(k, subs): _snap_scrub(v, subs) for k, v in obj.items()}
    if isinstance(obj, (list, tuple)):
        return [_snap_scrub(x, subs) for x in obj]
    return obj


def _snap_strings(obj):
    if isinstance(obj, str):
        yield obj
    elif isinstance(obj, dict):
        for v in obj.values():
            yield from _snap_strings(v)
    elif isinstance(obj, list):
        for v in obj:
            yield from _snap_strings(v)


SNAP_CAP_KEYS = (
    "id", "name", "status", "idea", "approach", "success_bar", "milestones",
    "verified", "verification_issue", "questions", "results", "shared_results",
    "comparison", "comparison_shared", "last_progress_t",
)
SNAP_PLAIN_ITEM_KEYS = (
    "plain", "state", "as_of", "design_ok", "cited_evidence",
    "invalidated", "contrary_since", "legacy",
)
SNAP_EXP_KEYS = (
    "id", "original_id", "team", "step", "milestone", "milestone_title", "commit",
    "command", "seed", "config", "hypothesis", "declared_hypotheses",
    "planner_citations", "hypothesis_ids", "expected", "mode", "capabilities",
    "capabilities_uses", "result_kind", "directive_kind", "run", "registration",
    "registration_state", "review_status", "review_step", "progress_t", "swarm", "swarm_round",
    "swarm_slot", "agent", "model", "arm", "method", "variant", "baseline_id",
    "unit", "denominator", "outcome", "label", "units", "t",
    "registration_verified", "_comparison", "comparison_group", "primary_metric",
    "comparison_role", "paired_metrics", "metric_direction", "is_baseline",
    "feasible", "constraints", "retracted", "preregistered", "metrics",
    "metrics_text", "raw_metrics", "notes", "artifacts", "claims",
    "declared_claims", "corrects_id", "superseded_by", "lineage_head",
    "evidence_status", "dataset", "split", "target", "budget", "is_correction",
    "group_key", "key_evidence", "questions", "eligible", "best_feasible",
    "highest_observed", "comparison_limits", "limit_conflict", "ranking_unknown",
    "primary_capability",
)
SNAP_HYP_EXP_KEYS = (
    "id", "in_registry", "evidence_status", "mode", "metrics_text",
    "step", "team", "t", "run", "milestone", "arm", "method",
    "comparison_group", "verdicts",
)
SNAP_QUESTION_KEYS = (
    "id", "question", "parent", "order", "earlier", "legacy", "topics",
    "claims", "hypotheses", "experiments", "milestones", "suspended", "work",
    "direct", "capabilities", "key_results", "issues", "alerts", "dev_only",
)


def _sanitize_record_for_snapshot(rec: dict) -> dict:
    """Explicitly allowlist exported fields so private review comments and drafts cannot leak."""
    if not isinstance(rec, dict):
        return rec
    if rec.get("capabilities"):
        rec["capabilities"] = [
            {k: cap[k] for k in SNAP_CAP_KEYS if k in cap}
            for cap in rec["capabilities"] if isinstance(cap, dict)
        ]
    if isinstance(rec.get("plain"), dict):
        raw_items = (rec["plain"].get("items") or {})
        clean_items = {}
        for k, item in raw_items.items():
            if not isinstance(item, dict):
                continue
            out = {pk: item[pk] for pk in SNAP_PLAIN_ITEM_KEYS if pk in item}
            if isinstance(item.get("review"), dict):
                out["review"] = {"pass": item["review"].get("pass")}
            clean_items[k] = out
        rec["plain"] = dict(rec["plain"], items=clean_items, busy=None, last_error="")
    if rec.get("experiments"):
        rec["experiments"] = [
            {k: e[k] for k in SNAP_EXP_KEYS if k in e}
            for e in rec["experiments"] if isinstance(e, dict)
        ]
    if rec.get("hypotheses"):
        for h in rec["hypotheses"]:
            if isinstance(h, dict) and isinstance(h.get("experiments"), list):
                h["experiments"] = [
                    {k: e[k] for k in SNAP_HYP_EXP_KEYS if k in e}
                    for e in h["experiments"] if isinstance(e, dict)
                ]
    if rec.get("questions"):
        rec["questions"] = [
            {**{k: q[k] for k in SNAP_QUESTION_KEYS if k in q}, "objections": {}}
            for q in rec["questions"] if isinstance(q, dict)
        ]
    return rec


def _published_feed(repo, *, snapshot=None):
    """Keep the snapshot independent of the live cache. Never export a draft or a dropped edit."""
    feed = feed_view(repo, limit=500, snapshot=snapshot)
    included = []
    for source in feed["entries"]:
        e = dict(source)
        kind = e.get("kind")
        if kind == "rollback":
            e.pop("retained", None)  # internal exposure identifiers and challenged IDs
        if kind == "proposal":
            continue  # the applied decision and checkpoint already carry its public outcome
        if kind in ("proposal_decided", "human_change") and not any(
                r.get("outcome") == "applied" for r in e.get("receipts", [])):
            continue
        if kind == "step":
            for key in ("record", "record_ids", "receipts", "objections", "science_note"):
                e.pop(key, None)
        if kind == "checkpoint" and e.get("outcomes"):
            e["outcomes"] = [r for r in e["outcomes"] if r.get("outcome") == "applied"]
            e["record"] = [r["line"] for r in e["outcomes"] if r.get("line")]
        included.append(e)
    return dict(feed, entries=included, truncated=feed["more"], more=False, history_size=feed["total"],
                matching=len(included), total=len(included))


def snapshot_data(repo: Path) -> tuple:
    """What a snapshot's page reads (see web/snapshot.js), without this computer's paths, and what it holds."""
    subs = []
    for p in sorted({str(repo), str(repo.resolve())}, key=len, reverse=True):
        subs += [(p + "/", ""), (p, repo.name)]
    home = str(Path.home())
    subs += [(home + "/", "~/"), (home, "~")]
    snapshot = EvidenceSnapshot(repo)
    feed = _published_feed(repo, snapshot=snapshot)
    s0 = slides_view(repo, 0)
    slides = {str(s0["v"]): s0}
    for x in s0.get("versions") or []:
        if str(x["v"]) not in slides:
            slides[str(x["v"])] = slides_view(repo, x["v"])
    for s in slides.values():  # an earlier version is in the snapshot by itself (web/snapshot.js pairs them)
        s.pop("prev_deck", None)
        s.pop("prev_format", None)
        s["busy"] = None
        s["last_error"] = ""
    catalog = viz_data_catalog(repo, snapshot=snapshot)
    index = {e["id"]: e for e in catalog["experiments"]}
    viz, items, frames = viz_list_view(repo, set(), catalog=catalog), {}, {}
    viz.pop("catalog", None)
    for it in viz.get("items") or []:
        try:
            d0 = viz_item_view(repo, it["id"], 0, set(), index=index)
            views = {str(d0["v"]): d0}
            for x in d0.get("versions") or []:
                if str(x["v"]) not in views:
                    views[str(x["v"])] = viz_item_view(repo, it["id"], x["v"], set(), index=index)
            for d in views.values():
                d.update(busy=False)
                for theme in ("light", "dark") if d.get("has_spec") or d.get("has_html") else ():
                    doc = render_viz_frame_html(repo, it["id"], d["v"], theme)[1]  # its policy names the app's Plotly
                    frames[f"{it['id']}|{d['v']}|{theme}"] = doc.replace(" /vendor/plotly-cartesian.min.js;", ";")
        except FileNotFoundError:
            continue
        it.update(busy=False)
        items[it["id"]] = {"latest": d0["v"], "v": views}
    viz["items"] = [it for it in viz.get("items") or [] if it["id"] in items]
    rec = _sanitize_record_for_snapshot(record_payload(repo, applied_only=True, snapshot=snapshot))
    brief = dict(briefing_view(repo, 0.0, snapshot=snapshot), busy=False, status_busy=False, reassessing=False)
    brief.pop("review_note", None)
    if brief.get("assessment"):
        brief["assessment"].pop("draft", None)
        brief["assessment"].pop("token", None)
        (brief["assessment"].get("coverage") or {}).pop("inputs", None)
    brief["horizon"] = [h for h in brief.get("horizon", []) if h.get("src") != "NOTEBOOK"]
    timeline = narrative.view(repo, snapshot=snapshot, included={e["event_ref"] for e in feed["entries"]},
                              published_events=feed["entries"])
    timeline["truncated"] = feed["truncated"]
    if rec.get("experiments"):
        # Use only chapters present in the export, even for a shortened history.
        rec["experiment_sections"], locations = narrative.experiment_index(timeline)
        for row in rec["experiments"]:
            if row["id"] in locations:
                row["story"] = locations[row["id"]]
    data = _snap_scrub({"timeline": timeline, "record": rec, "feed": feed, "briefing": brief,
                        "glossary": glossary_view(repo),
                        "slides": slides, "slidesLatest": s0["v"], "viz": viz, "vizItems": items, "frames": frames}, subs)

    rec, refs, shas, imgs = data["record"], set(), set(), set()

    def evidence(e):
        if e.get("kind") == "commit":
            shas.add(str(e.get("ref") or ""))
        elif e.get("kind") == "result":
            shas.add(str((e.get("result") or {}).get("commit") or ""))
        elif e.get("ref"):
            refs.add(str(e["ref"]))
    for c in (rec.get("claims") or {}).values():
        for e in c.get("evidence") or []:
            evidence(e)
    for x in rec.get("experiments") or []:
        refs.update(str(a["path"]) for a in x.get("artifacts") or [] if a.get("path"))
        shas.add(str(x.get("commit") or ""))
    for e in data["feed"]["entries"]:
        shas.update(str(c)[:7] for c in e.get("commits") or [])  # the feed opens a commit by its short hash
    for it in items.values():
        for d in it["v"].values():
            refs.update(str(s["path"]) for s in d.get("sources") or [] if s.get("path"))
            if (d.get("ref") or {}).get("kind") == "file":
                refs.add(str(d["ref"].get("id") or ""))
    refs.discard("")
    shas.discard("")
    previews, n_text, n_code, n_commits = {}, 0, 0, 0
    for ref in sorted(refs):
        if Path(ref).suffix.lower() in SNAP_CODE:
            previews["file:" + ref] = {"ok": False, "msg": "Source code isn't part of this snapshot."}
            n_code += 1
            continue
        try:
            r = project_text_preview(repo, ref)
        except (OSError, ValueError):  # missing, outside the project, or hidden (PermissionError is an OSError)
            continue
        if r["kind"] == "image":
            imgs.add(r["path"])
        else:
            n_text += 1
        previews["file:" + ref] = _snap_scrub(r, subs)
    for sha, r in commit_summaries(repo, shas).items():
        r["patch"] = "The code changes aren't part of this snapshot."
        previews["commit:" + sha] = _snap_scrub(r, subs)
        n_commits += 1

    def text_images(s: str, bases: tuple) -> None:  # images in agent text, as web/render.js finds them
        for m in SNAP_IMG.finditer(s):
            src = re.split(r"[?#]", m.group(1) or m.group(2))[0]
            if src and not re.match(r"[a-z][a-z0-9+.-]*:", src, re.I) and not src.startswith("//"):
                imgs.update(p for p in (_snap_join(b, src) for b in bases) if p)
    for s in _snap_strings({k: data[k] for k in ("record", "feed", "briefing", "slides")}):
        if "](" in s or "<img" in s.lower():
            text_images(s, ("", "research/"))
    for r in previews.values():
        if r.get("markdown"):
            text_images(r.get("content") or "", (r["path"].rpartition("/")[0],))
    for c in (rec.get("claims") or {}).values():
        imgs.update(str(e["ref"]) for e in c.get("evidence") or [] if e.get("image") and e.get("ref"))
    for x in rec.get("experiments") or []:
        imgs.update(str(a["path"]) for a in x.get("artifacts") or [] if a.get("image") and a.get("path"))
    files, total, n_left = {}, 0, 0
    for rel in sorted({_snap_join("", p) for p in imgs} - {None, ""}):
        try:
            f = project_image(repo, rel)
            b = f.read_bytes()
        except (OSError, ValueError):
            continue
        if total + len(b) > SNAP_IMAGES_MAX:
            n_left += 1
            continue
        total += len(b)
        files[rel] = f"data:{IMAGE_TYPES[f.suffix.lower()]};base64,{base64.b64encode(b).decode()}"

    tabs = ["overview", "timeline"] + ["explorer"] * bool(rec.get("on")) + ["slides"] * bool(s0["deck"].strip()) + ["viz"] * bool(items)
    data.update(name=repo.name, repo=repo.name, taken=time.time(), tabs=tabs, previews=previews, files=files,
                feedKinds={k: list(v) for k, v in cfg.FEED_KINDS.items()})
    summary = {"name": repo.name, "brief": bool((data["briefing"].get("brief") or {}).get("text")),
               "feed": len(feed["entries"]), "feed_truncated": feed["truncated"],
               "capabilities": len(rec.get("capabilities") or []),
               "milestones": len(rec.get("milestones") or []),
               "findings": len(rec.get("findings") or {}), "claims": len(rec.get("claims") or {}),
               "experiments": len(rec.get("experiments") or []),
               "slides": len(split_slides(s0["deck"])) if s0["deck"].strip() else 0,
               "versions": len(s0.get("versions") or []), "charts": len(items), "files": n_text, "code": n_code,
               "commits": n_commits, "images": len(files), "images_left": n_left}
    return data, summary


def _snap_pack(b: bytes) -> str:
    """gzip, as base64: the snapshot's data and big libraries (web/snapshot.js unpacks them), a third of the size."""
    return base64.b64encode(gzip.compress(b, 9)).decode()


def _snap_script(text: str) -> str:
    """Script text that can't end its <script> element early (the same code, written differently)."""
    return re.sub(r"</(script)", r"<\\/\1", text, flags=re.I).replace("<!--", "<\\x21--")


def snapshot_html(repo: Path) -> tuple:
    """A project's snapshot: its file name, the document, and what it holds."""
    data, summary = snapshot_data(repo)
    page = (HERE / "web" / "index.html").read_text()
    page = page.replace("<title>Sloop</title>", f"<title>{html_escape(repo.name)} · Sloop snapshot</title>", 1)
    page = page.replace('<meta charset="utf-8">', f'<meta charset="utf-8"><meta http-equiv="Content-Security-Policy" '
                                                  f'content="{SNAP_CSP}">', 1)
    logo = base64.b64encode((HERE / "web" / "logo.png").read_bytes()).decode()
    page = page.replace('src="/web/logo.png"', f'src="data:image/png;base64,{logo}"')

    def inline(m):
        url = m.group(1) or m.group(2)
        if url in SNAP_DROP:
            return ""
        if url.endswith(".css"):
            css = inline_katex_css() if url.endswith("/katex.min.css") else (HERE / url.lstrip("/")).read_text()
            return "<style>\n" + css.replace("</style", "<\\/style") + "\n</style>"
        js = "<script>\n" + _snap_script((HERE / url.lstrip("/")).read_text()) + "\n</script>"
        if url == "/web/core.js":  # its get() and post() hand the page's requests to snapshot.js
            js += "\n<script>\n" + _snap_script((HERE / "web" / "snapshot.js").read_text()) + "\n</script>"
        return js
    page = re.sub(r'<link rel="stylesheet" href="(/(?:web|vendor)/[^"]+)">|<script src="(/(?:web|vendor)/[^"]+)"></script>',
                  inline, page)
    parts = {"snap-data": json.dumps({k: v for k, v in data.items() if k not in SNAP_HEAD}, separators=(",", ":")).encode(),
             "snap-lib-mermaid": (HERE / "vendor" / "mermaid.tiny.js").read_bytes()}  # when a page first draws a diagram
    if any("/vendor/plotly-cartesian.min.js" in x for x in data["frames"].values()):  # for the charts' frames
        parts["snap-lib-plotly"] = (HERE / "vendor" / "plotly-cartesian.min.js").read_bytes()
    packed = "".join(f'<script type="text/plain" id="{k}">{_snap_pack(v)}</script>\n' for k, v in parts.items())
    blob = json.dumps({k: data[k] for k in SNAP_HEAD}, separators=(",", ":"))
    blob = blob.replace("<", "\\u003c").replace(">", "\\u003e").replace("&", "\\u0026")
    token_line = '<script>const TOKEN = "__TOKEN__";</script>'
    if token_line not in page:
        raise RuntimeError("web/index.html has changed: the snapshot can't find where the token goes")
    # before the page's scripts, which ask for the data as they start
    page = page.replace(token_line, f'{packed}<script>const TOKEN = "";\nconst SNAPSHOT = {blob};</script>', 1)
    name = re.sub(r"[^A-Za-z0-9._-]", "_", repo.name) or "project"
    summary["size"] = len(page.encode("utf-8"))
    return f"{name}-snapshot-{time.strftime('%Y-%m-%d')}.html", page, summary


def snapshot_build(repo: Path) -> dict:
    """Build a project's snapshot for the export dialog to describe."""
    name, doc, summary = snapshot_html(repo)
    with LOCK:
        SNAP_BUILT.clear()
        SNAP_BUILT.update(key=loop_key(repo), t=time.time(), name=name, doc=doc)
    return dict(summary, ok=True, file=name)


def snapshot_save(repo: Path) -> dict:
    """Save the build the dialog described (or a new one, after half an hour) in Downloads, never over another file."""
    with LOCK:
        b = dict(SNAP_BUILT)
    if b.get("key") != loop_key(repo) or time.time() - b["t"] > 1800:
        snapshot_build(repo)
        with LOCK:
            b = dict(SNAP_BUILT)
    folder = Path.home() / "Downloads"
    if not folder.is_dir():
        folder = Path.home()
    f, n = folder / b["name"], 1
    while f.exists():
        n += 1
        f = folder / f"{b['name'][:-5]}-{n}.html"
    f.write_text(b["doc"], encoding="utf-8")
    SNAP_SAVED[loop_key(repo)] = f
    return {"ok": True, "name": f.name, "folder": "Downloads" if folder.name == "Downloads" else "home"}


def snapshot_reveal(repo: Path) -> dict:
    f = SNAP_SAVED.get(loop_key(repo))
    if not f or not f.exists():
        return {"ok": False, "msg": "The snapshot isn't where it was saved any more."}
    if sys.platform == "darwin":
        subprocess.Popen(["open", "-R", str(f)], stdin=subprocess.DEVNULL, stdout=subprocess.DEVNULL,
                         stderr=subprocess.DEVNULL, start_new_session=True)
    else:
        reveal(f.parent)
    return {"ok": True}


