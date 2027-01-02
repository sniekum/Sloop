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
    case "/api/record/summary": return snapRecordSummary(D.record);
    case "/api/record/story": return snapRecordStory(D.record);
    case "/api/record/experiments": return snapRecordExperiments(D.record, q);
    case "/api/record/experiment": return snapRecordExperiment(D.record, q.id || "");
    case "/api/record/records": return snapRecordRecords(D.record);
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
function snapRecordSummary(R) {
  if (!R || !R.on) return snapCopy(R || {on: false, counts: {}});
  const plainItems = Object.fromEntries(Object.entries(R.plain?.items || {}).filter(([k]) => k === "research" || k.startsWith("part:") || k.startsWith("ms:")));
  return snapCopy({
    on: true, summary_only: true, goals: R.goals || "", terms: R.terms || [],
    objective_drift: R.objective_drift || [], capabilities: R.capabilities || [],
    milestones: (R.milestones || []).map(m => ({id: m.id, title: m.title, status: m.status, objective: m.objective, done_when: m.done_when})),
    decisions_recent: (R.decisions || []).slice(-30), proposals: R.proposals || [],
    reading_links: R.reading_links || [], slide_nav: R.slide_nav || {},
    plain: {items: plainItems, busy: null, last_error: ""},
    counts: {
      experiments: (R.experiments || []).length,
      claims: Object.values(R.claims || {}).filter(c => c.status !== "retracted").length,
      hypotheses: (R.hypotheses || []).length,
      decisions: (R.decisions || []).length,
      capabilities: (R.capabilities || []).filter(c => c.status !== "dropped").length,
      milestones: (R.milestones || []).length,
      knowledge: (R.knowledge || []).filter(k => !k.retired && !k.question).length,
    },
    focus: R.focus || {}, run: R.run || null,
  });
}
function snapRecordStory(R) {
  if (!R || !R.on) return snapCopy(R || {on: false, candidates: R?.candidates || []});
  const byId = new Map((R.experiments || []).map(e => [e.id, e]));
  const wanted = [], seen = new Set();
  const add = id => { if (id && byId.has(id) && !seen.has(id)) { seen.add(id); wanted.push(byId.get(id)); } };
  for (const c of R.capabilities || []) {
    if (c.status === "dropped") continue;
    for (const id of c.comparison || []) add(id);
    for (const id of (c.results || []).slice(0, 20)) add(id);
    const seenGk = new Set(); let n = 0;
    for (const id of c.shared_results || []) {
      const r = byId.get(id); if (!r) continue;
      const gk = r.group_key || ("id:" + id);
      if (seenGk.has(gk)) continue;
      seenGk.add(gk); add(id); if (++n >= 16) break;
    }
  }
  for (const q of R.questions || []) if (!q.suspended) for (const id of (q.experiments || []).slice(0, 12)) add(id);
  const pFull = R.plain || {}, pItems = Object.fromEntries(Object.entries(pFull.items || {}).filter(([k]) => k === "research" || k.startsWith("part:") || k.startsWith("q:")));
  const cMap = R.claims || {}, cIds = new Set();
  for (const it of Object.values(pItems)) {
    for (const id of Object.keys(it?.invalidated || {})) if (cMap[id]) cIds.add(id);
    for (const x of it?.contrary_since || []) if (x?.kind === "claim" && cMap[x.id]) cIds.add(x.id);
  }
  for (const q of R.questions || []) for (const id of q.claims || []) if (cMap[id]) cIds.add(id);
  for (const lk of R.reading_links || []) if (lk?.claim && cMap[lk.claim]) cIds.add(lk.claim);
  const hIds = new Set((R.questions || []).flatMap(q => q.hypotheses || []));
  return snapCopy({
    on: true, slice: "story", goals: R.goals || "", terms: R.terms || [], objective_drift: R.objective_drift || [],
    objective_verified: !!R.objective_verified, capabilities: R.capabilities || [], assessments: R.assessments || {},
    subgoals: Object.fromEntries(Object.entries(R.subgoals || {}).filter(([, v]) => v?.status === "active")),
    questions: R.questions || [], knowledge: R.knowledge || [],
    milestones: (R.milestones || []).map(m => ({id: m.id, title: m.title, status: m.status})),
    reading_links: R.reading_links || [], slide_nav: R.slide_nav || {}, proposals: R.proposals || [],
    has_outline: !!R.has_outline, integration_results: (R.integration_results || []).slice(0, 40), run: R.run || null,
    plain: {...pFull, items: pItems}, experiments: wanted,
    claims: Object.fromEntries([...cIds].map(id => [id, cMap[id]])),
    hypotheses: (R.hypotheses || []).filter(h => hIds.has(h.id)),
  });
}
function snapRecordExperiments(R, q) {
  if (!R || !R.on) return snapCopy({ok: true, on: false, candidates: R?.candidates || [], experiments: [], total: 0});
  const rows = R.experiments || [], reports = R.experiment_reports || {}, pFull = R.plain || {}, pItems = pFull.items || {};
  const scope = q.scope || "";
  const all = scope ? rows.filter(r => r.story ? [r.story.section,r.story.chapter].includes(scope) : scope === "unassigned") : rows;
  const gkey = e => e.group_key || ("exp:" + e.id);
  const complete = new Map();
  for (const e of rows) complete.set(gkey(e), (complete.get(gkey(e)) || 0) + 1);
  const flt = q.filter || "all", mode = q.mode || "all", ms = q.milestone || "all", team = q.team || "all";
  const kind = q.kind || "all", hyp = q.hyp || "all", step = q.step || "", focusId = q.focus || "";
  const idsSet = q.ids ? new Set(String(q.ids).split(",").map(s => s.trim()).filter(Boolean)) : null;
  const query = (q.q || "").trim().toLowerCase();
  const incOps = ["1", "true", "yes"].includes(String(q.include_ops || "").toLowerCase());
  const offset = Math.max(0, parseInt(q.offset || "0", 10) || 0);
  const limit = Math.max(1, Math.min(parseInt(q.limit || "30", 10) || 30, 200));
  const regCounts = {};
  for (const e of all) if (e.registration_state) regCounts[e.registration_state] = (regCounts[e.registration_state] || 0) + 1;
  const facets = {
    total_all: all.length,
    ops_count: typeof isOperationalRun === "function" ? all.filter(isOperationalRun).length : 0,
    key_count: all.filter(e => e.key_evidence).length,
    prereg_count: all.filter(e => e.preregistered).length,
    unlinked_count: all.filter(e => !e.claims?.length).length,
    reg_counts: regCounts,
    modes: [...new Set(all.map(e => e.mode).filter(Boolean))].sort(),
    milestones: [...new Set(all.map(e => e.milestone).filter(Boolean))].sort(),
    teams: [...new Set(all.map(e => e.team).filter(Boolean))].sort(),
    hypotheses: [...new Set(all.flatMap(e => e.hypothesis_ids || []))].sort(),
    kinds: ["scout","test","build"].filter(k => all.some(e => e.directive_kind === k)),
  };
  const scoped = all.filter(e => {
    if (idsSet && !idsSet.has(e.id)) return false;
    if (step && String(e.step ?? "") !== step) return false;
    if (flt === "key" && !e.key_evidence) return false;
    if (flt === "prereg" && !e.preregistered) return false;
    if (flt.startsWith("reg-") && e.registration_state !== flt.slice(4)) return false;
    if (flt === "scouting" && e.questions?.length && e.directive_kind !== "scout") return false;
    if (flt === "unlinked" && e.claims?.length) return false;
    if (mode !== "all" && (e.mode || "") !== mode) return false;
    if (ms !== "all" && (e.milestone || "") !== ms) return false;
    if (team !== "all" && (e.team || "") !== team) return false;
    if (kind !== "all" && (e.directive_kind || "") !== kind) return false;
    if (hyp !== "all" && !(e.hypothesis_ids || []).includes(hyp)) return false;
    return true;
  });
  const matchedIds = [];
  let base = scoped;
  if (query) {
    const directIds = new Set(), matchedCg = new Set();
    for (const e of scoped) {
      const gk = gkey(e);
      const hay = JSON.stringify([e.id, e.original_id, e.arm, e.method, e.comparison_group, e.target, e.hypothesis, e.notes, e.metrics_text, reports[gk]?.headline, pItems["expgrp:" + gk]?.plain]).toLowerCase();
      if (hay.includes(query)) {
        directIds.add(e.id);
        matchedIds.push(e.id);
        if (gk.startsWith("cg:")) matchedCg.add(gk);
      }
    }
    base = all.filter(e => directIds.has(e.id) || (matchedCg.size && matchedCg.has(gkey(e))));
  }
  let hiddenOps = 0, filtered = base;
  if (!incOps && !step && !idsSet && typeof isOperationalRun === "function") {
    const sci = base.filter(e => !isOperationalRun(e));
    hiddenOps = base.length - sci.length;
    filtered = (sci.length || !hiddenOps) ? sci : base;
  }
  const gmap = new Map();
  for (const e of filtered) {
    const k = gkey(e);
    if (!gmap.has(k)) gmap.set(k, []);
    gmap.get(k).push(e);
  }
  const ordered = [...gmap.keys()], sliceKeys = ordered.slice(offset, offset + limit);
  const nextOffset = offset + sliceKeys.length, pageKeys = [...sliceKeys];
  if (focusId) {
    const fRow = all.find(e => e.id === focusId);
    if (fRow) {
      const fgk = gkey(fRow);
      if (!pageKeys.includes(fgk)) {
        if (!gmap.has(fgk)) gmap.set(fgk, all.filter(e => gkey(e) === fgk));
        pageKeys.unshift(fgk);
      }
    }
  }
  const groups = [], experiments = [], pageReports = {}, pagePlain = {}, stepBuckets = new Map();
  for (const gk of pageKeys) {
    const rows = gmap.get(gk), first = rows[0];
    experiments.push(...rows);
    if (reports[gk]) pageReports[gk] = reports[gk];
    if (pItems["expgrp:" + gk]) pagePlain["expgrp:" + gk] = pItems["expgrp:" + gk];
    for (const r of rows) if (pItems["exp:" + r.id]) pagePlain["exp:" + r.id] = pItems["exp:" + r.id];
    const sb = gk.startsWith("cg:") && first.step != null ? `${first.run || ""}:${first.team || ""}:${first.step}` : "";
    groups.push({key: gk, comparison: gk.startsWith("cg:"), total: complete.get(gk), matched: rows.length,
      step: first.step, team: first.team, run: first.run, step_bucket: sb, ids: rows.map(r => r.id)});
    if (sb) { if (!stepBuckets.has(sb)) stepBuckets.set(sb, []); stepBuckets.get(sb).push(gk); }
  }
  const step_groups = [...stepBuckets.entries()].filter(([, gks]) => gks.length >= 2).map(([bucket, gks]) => ({bucket, groups: gks, count: gks.length}));
  const plain_meta = {...pFull}; delete plain_meta.items;
  const pageExpSet = new Set(experiments.map(e => e.id));
  return snapCopy({ok: true, on: true, slice: "experiments", total: all.length, matching: filtered.length, total_groups: ordered.length,
    hidden_ops: hiddenOps, offset, next_offset: nextOffset, limit, has_more: nextOffset < ordered.length,
    query, focused_id: focusId, matched_ids: matchedIds.filter(id => pageExpSet.has(id)), facets,
    scope, sections: offset ? [] : R.experiment_sections || [], unassigned: rows.some(e => !e.story),
    groups, step_groups, experiments, reports: pageReports, plain_items: pagePlain, plain_meta,
    run: R.run || null, milestones: (R.milestones || []).map(m => ({id: m.id, title: m.title, status: m.status}))});
}
function snapRecordExperiment(R, id) {
  const all = R?.experiments || [], target = all.find(e => e.id === id);
  if (!target) return {ok: false, msg: "Experiment not found."};
  const gk = target.group_key || ("exp:" + id);
  const rows = all.filter(e => (e.group_key || ("exp:" + e.id)) === gk);
  const pItems = R?.plain?.items || {}, plain = {};
  if (pItems["expgrp:" + gk]) plain["expgrp:" + gk] = pItems["expgrp:" + gk];
  for (const r of rows) if (pItems["exp:" + r.id]) plain["exp:" + r.id] = pItems["exp:" + r.id];
  return snapCopy({ok: true, experiment: target, group_key: gk, group_rows: rows, report: R?.experiment_reports?.[gk] || null, plain});
}
function snapRecordRecords(R) {
  if (!R || !R.on) return snapCopy({on: false, candidates: R?.candidates || []});
  const out = {slice: "records"};
  for (const k of ["on","goals","terms","objective_drift","capabilities_text","capabilities","objective_verified","assessments","milestones_text","milestones","claims","findings","hypotheses","knowledge","pending","decisions","steering","proposals","project","unlinked","subgoals","timeline","run","reading_links","slide_nav","questions","has_outline"])
    if (R && k in R) out[k] = R[k];
  const pFull = R.plain || {};
  out.plain = {...pFull, items: Object.fromEntries(Object.entries(pFull.items || {}).filter(([k]) => !k.startsWith("expgrp:") && !k.startsWith("exp:") && !k.startsWith("story:")))};
  return snapCopy(out);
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
