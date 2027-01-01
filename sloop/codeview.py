"""Read-only Code browser & scientific-record traceability (claims/experiments/steps -> code & diffs)."""
from __future__ import annotations

import os
import re
import shlex
from pathlib import Path

from .gitops import commit_diff, git, git_ok, is_git
from .record import experiments_view, parse_milestones
from .util import Paths, clip_words, jsonl_dicts, read_text, rel, team_name

SKIP_DIRS = {
    ".git", "__pycache__", "node_modules", ".venv", "venv", ".mypy_cache", ".pytest_cache",
    ".ruff_cache", ".tox", ".eggs", ".herdr-loop", "dist", "build", ".ipynb_checkpoints",
}
SENSITIVE_RE = re.compile(r"(^|/)\.env($|\.)|\.(pem|key|p12|pfx)$|(^|/)id_(rsa|ed25519|ecdsa)$", re.I)
IMAGE_EXTS = {".png", ".jpg", ".jpeg", ".gif", ".webp", ".svg"}
CODE_EXTS = {
    ".py", ".pyi", ".js", ".mjs", ".cjs", ".ts", ".tsx", ".jsx", ".rs", ".go", ".c", ".cc", ".cpp", ".cxx",
    ".h", ".hpp", ".java", ".kt", ".swift", ".jl", ".r", ".sh", ".bash", ".zsh", ".sql", ".html", ".css",
    ".yaml", ".yml", ".toml", ".json", ".jsonl", ".md", ".tex", ".cfg", ".ini", ".Makefile",
}
LANG_BY_EXT = {
    ".py": "python", ".pyi": "python", ".js": "js", ".mjs": "js", ".cjs": "js", ".jsx": "js",
    ".ts": "js", ".tsx": "js", ".json": "json", ".jsonl": "json", ".sh": "sh", ".bash": "sh", ".zsh": "sh",
    ".yaml": "yaml", ".yml": "yaml", ".toml": "toml", ".css": "css", ".html": "html", ".xml": "html",
    ".svg": "html", ".md": "md", ".markdown": "md", ".c": "c", ".h": "c", ".cc": "c", ".cpp": "c",
    ".hpp": "c", ".rs": "c", ".go": "c", ".java": "c", ".swift": "c", ".sql": "sql", ".r": "python",
    ".jl": "python",
}
SHA_RE = re.compile(r"^[0-9a-fA-F]{6,40}$")
HUNK_RE = re.compile(r"^@@ -\d+(?:,\d+)? \+(\d+)(?:,(\d+))? @@")


def _norm_rel(raw: str) -> str:
    s = str(raw or "").strip().replace("\\", "/")
    while s.startswith("./"):
        s = s[2:]
    return s.lstrip("/")


def _safe_path(repo: Path, rel_path: str):
    """Resolve a repo-relative path safely, rejecting traversal, .git, and secrets."""
    s = _norm_rel(rel_path)
    if not s or ".." in Path(s).parts:
        return None
    parts = Path(s).parts
    if not parts or ".git" in parts:
        return None
    if SENSITIVE_RE.search(s):
        raise PermissionError("sensitive file hidden from Code tab")
    root = repo.resolve()
    try:
        full = (root / s).resolve()
        full.relative_to(root)
    except (OSError, ValueError):
        return None
    return full


def _is_code_priority(path: str) -> int:
    """Lower number = higher priority when picking the default file to open for a claim/experiment."""
    p = path.lower()
    ext = Path(p).suffix
    if ext in (".py", ".ts", ".tsx", ".js", ".rs", ".go", ".c", ".cc", ".cpp", ".jl", ".r", ".sh"):
        return 1 if ("test" in Path(p).name) else 0
    if ext in (".yaml", ".yml", ".toml", ".cfg", ".ini", ".sql", ".html", ".css"):
        return 2
    if ext in (".md", ".tex"):
        return 3
    if ext in (".json", ".jsonl", ".csv", ".tsv"):
        return 4
    if ext in IMAGE_EXTS:
        return 6
    return 5


def _scripts_from_command(repo: Path, command: str) -> list:
    """Extract existing repo-relative file paths mentioned in an experiment's shell command."""
    if not command:
        return []
    try:
        tokens = shlex.split(command)
    except ValueError:
        tokens = str(command).split()
    found, seen = [], set()
    for tok in tokens:
        cand = tok.split("=", 1)[-1].strip("'\"")
        if not cand or cand.startswith("-") or len(cand) > 220:
            continue
        # Handle python -m pkg.mod
        if "." in cand and "/" not in cand and not Path(cand).suffix:
            mod_rel = cand.replace(".", "/") + ".py"
            try:
                fp = _safe_path(repo, mod_rel)
            except PermissionError:
                fp = None
            if fp and fp.is_file() and mod_rel not in seen:
                seen.add(mod_rel)
                found.append(mod_rel)
                continue
        if "/" in cand or Path(cand).suffix.lower() in CODE_EXTS:
            norm = _norm_rel(cand)
            if not norm or norm in seen:
                continue
            try:
                fp = _safe_path(repo, norm)
            except PermissionError:
                fp = None
            if fp and fp.is_file():
                seen.add(norm)
                found.append(rel(fp, repo.resolve()))
    return found


def _commit_files_and_ranges(repo: Path, sha: str) -> list:
    """Parse files and added/changed line ranges from a git commit patch."""
    sha = str(sha or "").strip()
    if not SHA_RE.match(sha) or not is_git(repo) or not git_ok(repo, "cat-file", "-e", sha + "^{commit}"):
        return []
    try:
        patch = git(repo, "show", "--format=", "--patch", "--unified=0", "--no-color", sha)
    except Exception:
        return []
    files = []
    cur = None
    for line in patch.splitlines():
        if line.startswith("diff --git "):
            cur = None
        elif line.startswith("+++ b/"):
            path = line[6:].strip()
            if path and not SENSITIVE_RE.search(path) and ".git" not in Path(path).parts:
                cur = {"path": path, "added": 0, "removed": 0, "ranges": []}
                files.append(cur)
        elif cur is not None:
            m = HUNK_RE.match(line)
            if m:
                start = int(m.group(1))
                count = int(m.group(2)) if m.group(2) is not None else 1
                if count > 0 and start > 0:
                    cur["ranges"].append([start, start + count - 1])
            elif line.startswith("+") and not line.startswith("+++"):
                cur["added"] += 1
            elif line.startswith("-") and not line.startswith("---"):
                cur["removed"] += 1
    for f in files:
        f["first_line"] = f["ranges"][0][0] if f["ranges"] else 1
    return files


def _commit_meta(repo: Path, sha: str) -> dict:
    sha = str(sha or "").strip()
    if not SHA_RE.match(sha) or not is_git(repo) or not git_ok(repo, "cat-file", "-e", sha + "^{commit}"):
        return {}
    try:
        lines = git(repo, "show", "-s", "--format=%H%n%h%n%ad%n%an%n%s", "--date=short", sha).splitlines()
    except Exception:
        return {}
    if len(lines) < 5:
        return {}
    return {"sha": lines[0], "short": lines[1], "date": lines[2], "author": lines[3], "subject": lines[4]}


def _record_file_index(repo: Path) -> dict:
    """Lightweight map: repo-relative path -> list of {kind, id, label, milestone} referencing it."""
    p = Paths(repo)
    refs: dict = {}

    def add(path: str, ref: dict) -> None:
        norm = _norm_rel(path)
        if not norm:
            return
        lst = refs.setdefault(norm, [])
        if not any(x["kind"] == ref["kind"] and x["id"] == ref["id"] for x in lst):
            lst.append(ref)

    if p.claims.exists():
        for c in jsonl_dicts(p.claims):
            if c.get("status") == "retracted":
                continue
            ref = {"kind": "claim", "id": c.get("id", ""), "label": c.get("id", ""),
                   "milestone": c.get("milestone") or "", "status": c.get("status") or ""}
            for ev in c.get("evidence") or []:
                if ev.get("kind") == "file" and ev.get("ref"):
                    add(str(ev["ref"]), ref)

    for e in experiments_view(repo):
        ref = {"kind": "experiment", "id": e.get("id", ""), "label": e.get("id", ""),
               "milestone": e.get("milestone") or ""}
        for sc in _scripts_from_command(repo, e.get("command") or ""):
            add(sc, ref)
        for a in e.get("artifacts") or []:
            if a.get("path"):
                add(a["path"], ref)
    return refs


def code_tree(repo: Path, max_files: int = 2500, *, include_refs: bool = True) -> dict:
    """List browsable project files (respecting .gitignore when in git) plus claim/experiment backlinks."""
    root = repo.resolve()
    git_repo = is_git(repo)
    raw_paths = []
    if git_repo:
        try:
            out = git(repo, "ls-files", "--cached", "--others", "--exclude-standard")
            raw_paths = [x.strip() for x in out.splitlines() if x.strip()]
        except Exception:
            raw_paths = []
    if not raw_paths:
        for dirpath, dirnames, filenames in os.walk(root):
            dirnames[:] = sorted(d for d in dirnames if d not in SKIP_DIRS and not d.startswith(".git"))
            for fn in sorted(filenames):
                if fn == ".DS_Store":
                    continue
                fp = Path(dirpath) / fn
                raw_paths.append(rel(fp, root))
                if len(raw_paths) >= max_files + 200:
                    break
            if len(raw_paths) >= max_files + 200:
                break

    files = []
    seen = set()
    truncated = False
    for rp in sorted(set(raw_paths)):
        norm = _norm_rel(rp)
        if not norm or norm in seen:
            continue
        parts = Path(norm).parts
        if any(pt in SKIP_DIRS for pt in parts) or parts[-1] == ".DS_Store":
            continue
        if SENSITIVE_RE.search(norm):
            continue
        full = root / norm
        try:
            if not full.is_file() or not str(full.resolve()).startswith(str(root) + os.sep):
                continue
            st = full.stat()
        except OSError:
            continue
        seen.add(norm)
        files.append({"path": norm, "size": st.st_size, "ext": full.suffix.lower()})
        if len(files) >= max_files:
            truncated = True
            break

    refs = _record_file_index(repo) if include_refs else {}
    return {
        "files": files,
        "truncated": truncated,
        "is_git": git_repo,
        "refs": refs,
    }


def code_file(repo: Path, rel_path: str, max_bytes: int = 200_000) -> dict:
    """Read one project file for the Code tab, including claim/experiment backlinks and recent commits."""
    full = _safe_path(repo, rel_path)
    if not full or not full.is_file():
        raise FileNotFoundError(rel_path)
    root = repo.resolve()
    norm = rel(full, root)
    size = full.stat().st_size
    ext = full.suffix.lower()

    refs = _record_file_index(repo).get(norm, [])
    commits = []
    if is_git(repo):
        try:
            log = git(repo, "log", "-n", "8", "--format=%H%x1f%h%x1f%ad%x1f%an%x1f%s", "--date=short", "--", norm)
            for line in log.splitlines():
                parts = line.split("\x1f")
                if len(parts) == 5:
                    commits.append({"sha": parts[0], "short": parts[1], "date": parts[2],
                                    "author": parts[3], "subject": parts[4]})
        except Exception:
            pass

    if ext in IMAGE_EXTS:
        return {"kind": "image", "path": norm, "ext": ext, "size": size, "refs": refs, "commits": commits}

    with open(full, "rb") as fp:
        raw = fp.read(max_bytes + 1)
    truncated = len(raw) > max_bytes
    raw = raw[:max_bytes]
    if b"\x00" in raw[:4096]:
        return {"kind": "binary", "path": norm, "ext": ext, "size": size, "refs": refs, "commits": commits}

    text = raw.decode("utf-8", "replace")
    return {
        "kind": "file",
        "path": norm,
        "ext": ext,
        "lang": LANG_BY_EXT.get(ext, "text"),
        "size": size,
        "lines": text.count("\n") + (1 if text else 0),
        "truncated": truncated,
        "markdown": ext in (".md", ".markdown"),
        "content": text,
        "refs": refs,
        "commits": commits,
    }


def code_commit(repo: Path, sha: str) -> dict:
    """Commit diff + parsed per-file changed line ranges so clicking any file highlights exact hunks."""
    d = commit_diff(repo, sha, max_chars=120_000)
    d["files"] = sorted(_commit_files_and_ranges(repo, d["sha"]),
                        key=lambda f: (_is_code_priority(f["path"]), f["path"]))
    return d


def code_context(repo: Path, kind: str, cid: str) -> dict:
    """Resolve all code files, commits, and changed line ranges associated with a claim, experiment, finding,
    milestone, or step so the Code tab highlights exactly where the relevant implementation lives."""
    kind = str(kind or "").strip().lower()
    cid = str(cid or "").strip()
    p = Paths(repo)
    label = f"{kind} {cid}".strip()
    summary = ""
    milestone = ""
    file_entries: dict = {}   # path -> {"path", "roles": [], "ranges": [], "commit": ""}
    commit_map: dict = {}     # sha -> meta dict

    def add_file(path: str, role: str, ranges: list = None, commit_sha: str = "") -> None:
        norm = _norm_rel(path)
        if not norm:
            return
        try:
            fp = _safe_path(repo, norm)
        except PermissionError:
            return
        if not fp or not fp.is_file():
            return
        norm = rel(fp, repo.resolve())
        ent = file_entries.setdefault(norm, {"path": norm, "roles": [], "ranges": [], "commit": ""})
        if role and role not in ent["roles"]:
            ent["roles"].append(role)
        if ranges:
            for rg in ranges:
                if rg not in ent["ranges"]:
                    ent["ranges"].append(rg)
        if commit_sha and not ent["commit"]:
            ent["commit"] = commit_sha

    def add_commit(sha: str, role_prefix: str = "changed in") -> None:
        s = str(sha or "").strip()
        if not SHA_RE.match(s):
            return
        meta = _commit_meta(repo, s)
        if not meta:
            return
        full_sha = meta["sha"]
        if full_sha in commit_map:
            return
        commit_map[full_sha] = meta
        for cf in _commit_files_and_ranges(repo, full_sha):
            add_file(cf["path"], f"{role_prefix} {meta['short']}", cf["ranges"], full_sha)

    exps = {e["id"]: e for e in experiments_view(repo)}
    claims = {c["id"]: c for c in jsonl_dicts(p.claims)} if p.claims.exists() else {}
    findings = {f["id"]: f for f in jsonl_dicts(p.findings)} if p.findings.exists() else {}

    def ingest_experiment(eid: str) -> None:
        e = exps.get(eid)
        if not e:
            return
        for sc in _scripts_from_command(repo, e.get("command") or ""):
            add_file(sc, f"script ({eid})")
        if e.get("commit"):
            add_commit(e["commit"], f"commit for {eid}")
        for a in e.get("artifacts") or []:
            if a.get("path") and not a.get("image"):
                add_file(a["path"], f"artifact ({eid})")

    def ingest_claim(claim_id: str) -> None:
        c = claims.get(claim_id)
        if not c:
            return
        for ev in c.get("evidence") or []:
            ek = ev.get("kind")
            ref_s = str(ev.get("ref") or "")
            if ek == "file":
                add_file(ref_s, "evidence")
            elif ek == "commit":
                add_commit(ref_s, "evidence commit")
            elif ek == "result":
                ingest_experiment(ref_s)
        # Also pull commits from feed steps linked to this claim's workstream/origin
        for entry in jsonl_dicts(p.feed, 300):
            if entry.get("kind") != "step":
                continue
            rec_lines = entry.get("record") or []
            if any(claim_id in str(x) for x in rec_lines):
                for cm in entry.get("commits") or []:
                    add_commit(str(cm).split()[0], f"step {entry.get('step')}")

    if kind == "claim":
        c = claims.get(cid)
        if c:
            label = f"claim {cid}"
            summary = clip_words(c.get("statement") or "", 180)
            milestone = c.get("milestone") or ""
            ingest_claim(cid)
    elif kind == "experiment":
        e = exps.get(cid)
        if e:
            label = f"experiment {cid}"
            summary = clip_words(e.get("hypothesis") or e.get("notes") or e.get("command") or "", 180)
            milestone = e.get("milestone") or ""
            ingest_experiment(cid)
    elif kind == "finding":
        f = findings.get(cid)
        if f:
            label = f"finding {cid}"
            summary = clip_words(f.get("statement") or "", 180)
            milestone = f.get("milestone") or ""
            for claim_id in f.get("claims") or []:
                ingest_claim(claim_id)
    elif kind == "milestone":
        ms = parse_milestones(read_text(p.milestones)) if p.milestones.exists() else []
        m = next((x for x in ms if x.get("id") == cid), None)
        label = f"{cid}: {m['title']}" if m else cid
        summary = clip_words((m or {}).get("objective") or "", 180)
        milestone = cid
        for claim_id, c in claims.items():
            if c.get("milestone") == cid and c.get("status") != "retracted":
                ingest_claim(claim_id)
        for eid, e in exps.items():
            if e.get("milestone") == cid:
                ingest_experiment(eid)
    elif kind == "step":
        team, _, step_s = cid.partition(":")
        label = f"{team_name(team)} step {step_s}" if step_s else f"step {cid}"
        for entry in reversed(jsonl_dicts(p.feed, 400)):
            if entry.get("kind") == "step" and str(entry.get("team")) == team and str(entry.get("step")) == step_s:
                milestone = entry.get("milestone") or ""
                summary = clip_words(entry.get("plain") or entry.get("workstream") or "", 180)
                for cm in entry.get("commits") or []:
                    add_commit(str(cm).split()[0], f"step {step_s}")
                for r in entry.get("results") or []:
                    ingest_experiment(r["id"] if isinstance(r, dict) else str(r))
                break

    ranked = sorted(
        file_entries.values(),
        key=lambda f: (_is_code_priority(f["path"]), 0 if f["ranges"] else 1, f["path"]),
    )
    for f in ranked:
        f["role"] = ", ".join(f["roles"][:2])
        f["first_line"] = f["ranges"][0][0] if f["ranges"] else 0
    commits = list(commit_map.values())
    return {
        "kind": kind,
        "id": cid,
        "label": label,
        "summary": summary,
        "milestone": milestone,
        "files": ranked[:40],
        "commits": commits[:20],
        "primary_file": ranked[0]["path"] if ranked else "",
        "primary_lines": ranked[0]["ranges"] if ranked else [],
        "primary_commit": commits[0]["sha"] if commits else "",
    }


def code_search_hits(repo: Path, score_fn) -> list:
    """Return Global Search hits matching project code/source filenames."""
    tr = code_tree(repo, max_files=1200, include_refs=False)
    out = []
    for f in tr["files"]:
        path = f["path"]
        name = path.split("/")[-1]
        sc = score_fn(path, name)
        if sc:
            out.append({
                "kind": "code",
                "id": path,
                "title": name,
                "snippet": path,
                "tab": "code",
                "target": f"file:{path}",
                "score": sc,
            })
    return out
