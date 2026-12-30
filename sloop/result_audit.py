"""Read-only inventory of result references. Reports can locate a source, never replace a measurement."""
from __future__ import annotations

import json
import re
from collections import defaultdict

from . import config as cfg
from .evidence import matches
from .history import result_ids
from .util import Paths


def _records(path, issues):
    if path.is_symlink():
        raise ValueError(f"Registry is a symbolic link: {path}")
    try:
        f = path.open("rb")
    except FileNotFoundError:
        return
    with f:
        for n, line in enumerate(f, 1):
            if not line.strip():
                continue
            try:
                row = json.loads(line)
                if isinstance(row, dict):
                    yield n, row
                    continue
            except (UnicodeError, ValueError):
                pass
            issues.append(f"{path.name} line {n}")


def _possible_sources(p, origin):
    """Give the operator exact report locations to check, without extracting or executing anything."""
    if origin.get("kind") == "swarm":
        name, number = origin.get("swarm_id"), origin.get("round", 1)
        if not re.fullmatch(r"[\w-]+", str(name or "")) or type(number) is not int or number < 1:
            return []
        folder = p.root / "swarms" / str(name) / f"r{number}"
        if any(x.is_symlink() for x in (folder, folder.parent, folder.parent.parent)):
            return []
        return [str(f.relative_to(p.repo)) for f in (folder / "compare.md", folder / "decide.md")
                if not f.is_symlink() and f.is_file()]
    team, step = origin.get("team"), origin.get("step")
    if not re.fullmatch(r"t\d+", str(team)) or type(step) is not int or step < 0:
        return []
    roots = [p.root / "teams" / team / cfg.LOOP]
    if team == cfg.LEAD:
        roots.append(p.root)
    paths = []
    for root in roots:
        paths.extend([root / "steps" / f"{step:04d}" / "coder.md", root / "steps" / f"{step:04d}" / "results.jsonl"])
        if root != p.root:
            paths.append(root / "results.jsonl")
        if not (root / "archive").is_symlink():
            for f in (root / "archive").glob("steps-*.tar.gz"):
                m = re.fullmatch(r"steps-(\d+)-(\d+)(?:-\d+)?\.tar\.gz", f.name)
                if m and int(m[1]) <= step <= int(m[2]):
                    paths.append(f)
    if not p.archive.is_symlink():
        for f in p.archive.glob(f"team-{team}-*"):
            if "--" not in f.name or f.name.split("--", 1)[1].removesuffix(".tar.gz") == origin.get("run"):
                paths.append(f)
    return sorted(str(f.relative_to(p.repo)) for f in paths if f.exists() and not f.is_symlink())


def audit(repo):
    p = Paths(repo)
    if p.root.is_symlink() or p.record.is_symlink() or not p.root.is_dir():
        raise ValueError("Use a Sloop project with a local working directory")
    issues, registry, feed, claims = [], defaultdict(list), defaultdict(list), defaultdict(set)
    for n, row in _records(p.results, issues):
        if row.get("id"):
            registry[str(row["id"])].append(dict(line=n, **{k: row[k] for k in
                ("team", "run", "step", "swarm", "swarm_round", "swarm_slot", "collection_conflict") if k in row}))
        else:
            issues.append(f"{p.results.name} line {n} has no ID")
    # Audit the complete log, including abandoned history. Do not resurrect rolled-back evidence.
    for n, event in _records(p.feed, issues):
        if event.get("kind") not in ("step", "swarm"):
            continue
        origin = {k: event[k] for k in ("kind", "run", "team", "step", "launch_step", "swarm_id", "round")
                  if k in event}
        for rid in result_ids(event):
            feed[rid].append(dict(line=n, **origin))
    for _, c in _records(p.claims, issues):
        for e in c.get("evidence") or []:
            if e.get("kind") == "result" and e.get("ref"):
                claims[str(e["ref"])].add(str(c.get("id")))
    gaps = []
    for rid in sorted(set(feed) | set(registry) | set(claims)):
        copies = registry.get(rid, [])
        origins = feed.get(rid, [])
        if not copies:
            problem = "missing"
        elif len(copies) > 1 or copies[0].get("collection_conflict"):
            problem = "conflicting ID or owner"
        elif any(not matches(copies[0], o) for o in origins):
            problem = ("different swarm, round, run or team" if any(o["kind"] == "swarm" for o in origins)
                       else "different source step, run or team")
        else:
            continue
        gaps.append(dict(id=rid, problem=problem, registry=copies, feed=origins, claims=sorted(claims.get(rid, ())),
                         possible_sources=sorted({x for o in origins for x in _possible_sources(p, o)})))
    return dict(registry_rows=sum(map(len, registry.values())), feed_ids=len(feed), claim_ids=len(claims),
                unreadable=issues, discrepancies=gaps)
