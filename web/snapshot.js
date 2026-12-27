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
    const simple = !!(await snapData()).record.open_ended;
    setRecordLayout(simple);
    return {running: false, setup: {agents: [], open_ended: simple}};
  }
  const D = await snapData();
  switch (u.pathname) {
    case "/api/record": return snapCopy(D.record);
    case "/api/feed": return snapFeed(D, q);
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
  const keep = (e) => {
    if (e.kind === "checkpoint" || e.kind === "rollback") return !want.length || want.includes(e.kind) || ["steps", "swarms", "questions"].includes(q.kind);
    if (want.length && !want.includes(e.kind)) return false;
    if (q.team && e.team !== q.team && String(e.agent || "").split("-")[0] !== q.team) return false;
    return !q.milestone || e.milestone === q.milestone;
  };
  const rows = F.entries.filter(keep), limit = Math.max(1, Math.min(+q.limit || 60, 500));
  return snapCopy({entries: rows.slice(0, limit), more: rows.length > limit, teams: F.teams, milestones: F.milestones, total: F.total});
}
function snapSlides(D, v) {   // a version, with the one before it to compare
  const S = D.slides, cur = S[v] || S[D.slidesLatest], prev = cur.v > 1 ? S[cur.v - 1] : null;
  return {...snapCopy(cur), open_ended: !!D.record.open_ended, prev_deck: prev ? prev.deck : "", prev_format: prev ? prev.format : "md"};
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
