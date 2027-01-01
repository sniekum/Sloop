// An exported snapshot (the snapshot section of herdr_app.py): a project's read-only copy in one file. Only that file
// loads this script. It answers the page's requests from the data built into the file, so nothing is fetched and
// nothing can change; core.js's get() and post() come here when SNAP is set. SNAPSHOT holds what the page needs at
// once; the rest of the data and the big libraries are gzip'd, as base64, in <script type="text/plain"> elements.
const snapParts = {};
function snapUnpack(id) {   // one packed part, as text, unpacked once
  return snapParts[id] || (snapParts[id] = (async () => {
    const bytes = Uint8Array.from(atob(document.getElementById(id).textContent.trim()), c => c.charCodeAt(0));
    return new Response(new Blob([bytes]).stream().pipeThrough(new DecompressionStream("gzip"))).text();
  })());
}
let snapDataP = null;
const snapData = () => snapDataP || (snapDataP = snapUnpack("snap-data").then(JSON.parse));
const snapCopy = (x) => x === undefined ? x : JSON.parse(JSON.stringify(x));   // the page changes what it's given
async function snapGet(path) {
  const u = new URL(path, "http://snapshot.invalid"), q = Object.fromEntries(u.searchParams), S = SNAPSHOT;
  if (u.pathname === "/api/overview") return {projects: [{path: S.repo, name: S.name, exists: true, running: false, teams: [], run: "snapshot"}],
                                              herdr: {found: true, state: "running", warn: ""}};
  if (u.pathname === "/api/state") {
    setRecordLayout(!(await snapData()).record.milestones?.length);
    return {running: false, setup: {agents: []}};
  }
  const D = await snapData();
  switch (u.pathname) {
    case "/api/record": return snapCopy(D.record);
    case "/api/timeline": return snapCopy(D.timeline);
    case "/api/feed": {
      const feed = snapFeed(D, q);
      const target = q.around && feed.entries.find(e => e.in_story && e.event_ref === q.around);
      if (target?.results?.length) {
        const groups = new Map();
        for (const r of D.record.experiments || []) {
          if (!r.group_key.startsWith("cg:") || !target.results.includes(r.id) ||
              r.run !== target.run || r.team !== target.team || ![target.step,target.launch_step].includes(r.step)) continue;
          if (!groups.has(r.group_key)) groups.set(r.group_key, []);
          groups.get(r.group_key).push(r);
        }
        target.tests = [...groups.values()].filter(rows => rows.length > 1).map(rows => {
          const ids = D.record.comparison_previews?.[rows[0].group_key];
          const selected = ids?.map(id => rows.find(r => r.id === id)).filter(Boolean);
          return {rows:selected?.length > 1 ? selected : rows,total:rows.length};
        });
      }
      return feed;
    }
    case "/api/briefing": return snapCopy(D.briefing);
    case "/api/glossary": return snapCopy(D.glossary);
    case "/api/slides": return snapSlides(D, +q.v || D.slidesLatest);
    case "/api/viz": return snapCopy(D.viz);
    case "/api/viz/item": {
      const it = D.vizItems[q.id];
      return it ? snapCopy(it.v[+q.v || it.latest] || it.v[it.latest]) : {ok: false, msg: "That chart isn't in this snapshot."};
    }
    case "/api/preview": return snapCopy(D.previews[`${q.kind || "file"}:${q.ref}`]) || {ok: false, msg: "That isn't part of this snapshot."};
  }
  return {ok: false, msg: "That isn't part of this snapshot."};
}
function snapFeed(D, q) {   // feed_view's filters (sloop/slides_feed.py), over the whole feed
  const F = D.feed, want = D.feedKinds[q.kind] || [];
  const terms = (q.query || "").toLowerCase().split(/\s+/).filter(Boolean).slice(0,12);
  const keep = (e) => {
    if (q.kind === "issues" && !(e.rolled_back || e.result_conflicts?.length || e.single_reviewed ||
        e.kind === "rollback" || e.status === "NEEDS_HUMAN" || Object.values(e.verdicts || {}).some(v => v && v !== "OK"))) return false;
    if (terms.length) {
      const text = JSON.stringify(e).toLowerCase();
      if (!terms.every(t => text.includes(t))) return false;
    }
    if (e.kind === "checkpoint" || e.kind === "rollback") return !want.length || want.includes(e.kind) || ["steps", "swarms", "questions"].includes(q.kind);
    if (want.length && !want.includes(e.kind) && !(q.kind === "decisions" && e.answered_t != null)) return false;
    if (q.team && e.team !== q.team && String(e.agent || "").split("-")[0] !== q.team) return false;
    return !q.milestone || e.milestone === q.milestone;
  };
  const rows = F.entries.filter(keep), limit = Math.max(1, Math.min(+q.limit || 60, 500));
  const ref = q.before || q.after || q.around;
  const at = ref ? rows.findIndex(e => e.event_ref === ref || "event:" + e.n === ref) : 0;
  const offset = q.before ? at+1 : q.after ? Math.max(0, at-limit) : Math.max(0, at-Math.floor(limit/2));
  const end = q.after ? at : offset+limit;
  return snapCopy({entries: at < 0 ? [] : rows.slice(offset, end), more: at >= 0 && end < rows.length,
    cursor_missing: at < 0, newer: offset > 0, offset, matching: rows.length, truncated: F.truncated, timeline_warning:F.timeline_warning,
    teams: F.teams, milestones: F.milestones, total: F.total});
}
function snapSlides(D, v) {   // a version, with the one before it to compare
  const S = D.slides, cur = S[v] || S[D.slidesLatest], prev = cur.v > 1 ? S[cur.v - 1] : null;
  return {...snapCopy(cur), prev_deck: prev ? prev.deck : "", prev_format: prev ? prev.format : "md"};
}
const snapFile = (path) => SNAPSHOT.files[joinPath("", path) || ""] || "";   // an image, as a data: URL
const snapLib = (name) => snapUnpack("snap-lib-" + name);   // a library's code
async function snapFrame(id, v, theme) {   // a chart's page, with the chart library it would load from the app put inline
  const D = await snapData(), html = D.frames[`${id}|${v}|${theme}`] || D.frames[`${id}|${v}|light`];
  const tag = '<script src="/vendor/plotly-cartesian.min.js"></script>';
  if (!html || !html.includes(tag)) return html;
  const code = (await snapLib("plotly")).replace(/<\/(script)/gi, "<\\/$1").replace(/<!--/g, "<\\x21--");   // as _snap_script does
  return html.replace(tag, () => "<script>" + code + "</script>");
}
