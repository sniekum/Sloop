// The Explorer tab: where the project stands by its scientific objective, milestones, claims, and experiments.
// Data comes from /api/record (files only, so it works when no loop is running); decisions go through the loop.

let xpOutlineBusy = "", xpTrail = [], xpClaimMs = "all", xpClaimSort = "recent", xpDecisionLimit = 30, xpPlanOpen = true;
let xpStorySel = "research", xpRecordSel = "records";
const xpHostMode = () => inStoryExperiments() ? "experiments" : inRecords() ? "records" : "how";
const isStoryPage = (sel) => !!sel && (["research", "synthesis"].includes(sel) || sel.startsWith("part:") || sel.startsWith("q:"));
const isRecordPage = (sel) => !!sel && (["goals", "capabilities", "records", "hypotheses", "decisions", "knowledge", "unlinked"].includes(sel) || /^M\d+$/.test(sel));
const isPlanPage = (sel) => isRecordPage(sel);
function syncExplorerForHost(mode = xpHostMode()) {
  if (mode === "experiments") { xpSel = "experiments"; return; }
  if (mode === "records") {
    if (!isRecordPage(xpSel)) xpSel = xpRecordSel || "records";
    return;
  }
  if (!isStoryPage(xpSel)) xpSel = xpStorySel || "research";
}
const qTitle = q => answerFor(q).title || q.question;
const partLink = c => `<button class="link" data-xpart="${esc(c.id)}">${esc(c.id)} · ${esc(c.name)}</button>`;
// A page change starts at the top. A refresh, an explicit evidence target, and a return have
// their own positions. A slide jump can arrive before the asynchronous record fetch completes.
let xpStart = false, xpGroupFocus = false;
function startReading() {
  xpStart = true;
  if (inExplorerView()) return;
  if (inStoryProgress()) {
    if (!tlOrigin?.fromReader) xpTrail = [];
    xpTrail.push(storyPosition());
    xpTrail = xpTrail.slice(-24);
  } else if (inActivity()) {
    xpTrail = [{activity: true}];
  } else if (VIEW === "overview") {
    xpTrail = [{overview: true, scroll: $("#v-overview")?.scrollTop || 0}];
  } else xpTrail = inStorySlides() && SL ? [{slide:currentSlideRef()}] : [];
}
function readingReturn(question) {
  const page = xpTrail[xpTrail.length - 1];
  if (!page) return "";
  if (page.overview) return '<button class="link q-back" data-xback>← Return to Overview</button>';
  if (page.activity) return '<button class="link q-back" data-xback>← Return to Activity</button>';
  if (page.story !== undefined) return '<button class="link q-back" data-xback>← Return to Progress</button>';
  const from = page.sel;
  // Capabilities and the parent question already have a place in the breadcrumb.
  if ((from === "research" && inStoryHow() && (question || xpSel.startsWith("part:"))) ||
      (question?.parent && from === "q:" + question.parent)) return "";
  const previous = (XP.questions || []).find(q => "q:" + q.id === from);
  const label = page.slide ? "Slides" : from === xpSel && page.hostMode === xpHostMode() ? "previous position" : from.startsWith("part:") ?
    (XP.capabilities || []).find(c => "part:" + c.id === from)?.name || "system component" :
    previous ? qTitle(previous) : ({
      research:"Capabilities", synthesis:"Putting it together",
      experiments: page.filters?.[6] ? "filtered experiments" : "Experiments",
      records:"Claims", hypotheses:"Hypotheses", decisions:"Your decisions", knowledge:"Historical knowledge",
      goals:"Scientific objective", capabilities:"Technical capabilities", unlinked:"Project evidence"
    })[from] || (from.startsWith("q:") ? "research question" : from);
  return `<button class="link q-back" data-xback>← Return to ${esc(label)}</button>`;
}
function upReading(id) {
  const target = id ? "q:" + id : "research";
  const i = xpTrail.map(page => page.sel).lastIndexOf(target);
  if (i >= 0) { xpTrail.length = i + 1; return readingBack(); }
  xpTrail = xpTrail.filter(page => page.slide || page.story !== undefined);
  openQuestion(id);
}
function rememberReading(button) {
  const host = $("#explorer .xdetail");
  if (!host?.contains(button)) return;
  xpTrail.push({hostMode: xpHostMode(), sel:xpSel, scroll:host.scrollTop, index:[...host.querySelectorAll("button,a")].indexOf(button),
    filters:[xpExpFilter,xpExpKind,xpExpHyp,xpExpMode,xpExpMs,xpExpTeam,xpExpQuery,xpExpLimit,xpExpView],
    sort:{...xpExpSort}, compare:[...xpExpCompare], scope:xpExpScope, ops:xpExpOps,
    matches:new Set(JSON.parse(button.dataset.matches || "[]")),
    claims:[xpClaimQuery,xpClaimStatus,xpClaimMs,xpClaimSort], opened:new Set(xpOpen)});
  if (xpTrail.length > 24) xpTrail.shift();
}
function readingBack() {
  const page = xpTrail.pop();
  if (!page) return;
  if (page.overview) { setView("overview"); if ($("#v-overview")) $("#v-overview").scrollTop = page.scroll || 0; return; }
  if (page.activity) return showStory("activity");
  if (page.story !== undefined) return returnToStory(page);
  if (page.slide) return openResearchSlide(page.slide);
  xpStart = false;
  xpSel = xpClaimScope = page.sel;
  xpOpen = page.opened;
  xpExpSort = page.sort; xpExpCompare = page.compare; xpExpScope = page.scope; xpExpOps = page.ops;
  [xpExpFilter,xpExpKind,xpExpHyp,xpExpMode,xpExpMs,xpExpTeam,xpExpQuery,xpExpLimit,xpExpView] = page.filters;
  [xpClaimQuery,xpClaimStatus,xpClaimMs,xpClaimSort] = page.claims;
  if (page.hostMode === "experiments" || xpSel === "experiments") {
    if (!inStoryExperiments() || xpExpMeta?.scope !== xpExpScope) showStory("experiments");
  } else if (page.hostMode === "records" || isRecordPage(xpSel)) {
    xpRecordSel = xpSel; store.set("xpRecord:" + SEL, xpSel);
    if (!inRecords()) showStory("records");
  } else {
    xpStorySel = xpSel; store.set("xpStory:" + SEL, xpSel);
    if (!inStoryHow()) showStory("how");
  }
  renderExplorer();
  const host = $("#explorer .xdetail");
  if (host) {
    host.scrollTop = page.scroll;
    host.querySelectorAll("button,a")[page.index]?.focus({preventScroll:true});
  }
}
function readPart(id) {
  startReading();
  xpSel = xpStorySel = "part:" + id;
  store.set("xpStory:" + SEL, xpSel);
  if (!XP || !inStoryHow()) return showStory("how");
  renderExplorer();
  $("#explorer .xdetail").scrollTop = 0;
  $("#explorer .xh")?.focus({preventScroll:true});
}
function openRecords(sel = "records") {
  startReading();
  xpSel = xpRecordSel = sel;
  store.set("xpRecord:" + SEL, sel);
  if (!XP || !inRecords()) return showStory("records");
  renderExplorer();
  $("#explorer .xdetail").scrollTop = 0;
}
let XP = null, xpSig = "", xpRepo = null, xpSel = null, xpOpen = new Set(), xpLoading = false, xpPendingForce = false,
    xpExpLimit = 30, xpExpKind = "all", xpExpHyp = "all", xpExpFilter = "all", xpExpView = "cards", xpExpMode = "all", xpExpMs = "all", xpExpTeam = "all",
    xpExpOps = false, xpExpQuery = "", xpExpSort = {col: "", dir: "desc"}, xpExpCompare = [],
    xpClaimQuery = "", xpClaimStatus = "all", xpClaimScope = "";
const MS_STATUS = {planned: "Planned", active: "Active", done: "Done", blocked: "Blocked", dropped: "Dropped"};
const CAP_STATUS = {planned: "Planned", partial: "Partial", done: "Marked done", blocked: "Blocked", dropped: "Dropped"};
const CL_STATUS = {proposed: "Proposed", supported: "Supported", contested: "Contested", refuted: "Refuted", retracted: "Retracted"};
const HYP_STATUS = {favored: "Favored", active: "Active", weakened: "Weakened", falsified: "Falsified", inconclusive: "Inconclusive", abandoned: "Abandoned"};
const SUB_STATUS = {scheduled: "Scheduled", active: "In progress", done: "Done", replaced: "Replaced by newer work", ended: "Ended"};
const FS = {established: "Backing claims supported", emerging: "Support pending", in_question: "Backing claim disputed", unsupported: "No support yet", dropped: "Dropped", new: "New"};
const FS_HELP = {established: "Every claim it rests on is supported.", emerging: "Some of the claims it rests on are still only proposed.",
                 in_question: "A claim it rests on is contested or refuted.", unsupported: "No live claim under it yet."};
const BADGE_HELP = {
  "pre-registered": "An experiment behind it stated its hypothesis and expected result before running.",
  "independently reviewed": "A different agent than the one who proposed it marked it supported.",
  "replicated": "An independent science reviewer verified a concordant repeat on two distinct current experiments.",
};
const when = (t) => t ? new Date(t * 1000).toLocaleString([], {month: "short", day: "numeric", hour: "2-digit", minute: "2-digit"}) : "";
function whoName(by) {
  if (!by || by === "human") return "You";
  if (by === "import") return "Imported from the project's documents";
  if (by === "planner") return "The planner";
  const [team, role] = by.split("-");
  return `${nice[role] || role} (${teamName(team)})`;
}
const where = (h) => h.checkpoint !== undefined && h.checkpoint !== null ? ` at checkpoint c${String(h.checkpoint).padStart(2, "0")}`
  : h.step ? ` in step ${h.step}` : "";
const pill = (cls, text, help) => `<span class="pill ${cls}"${help ? ` tabindex="0" data-tip="${esc(help)}" data-tip-title="${esc(text)}"` : ""}>${esc(text)}</span>`;
const running = () => !!(ST && ST.running);
const STATUS_ECHO_RE = /^(?:(?:status\s*:\s*)?(?:supported|contested|refuted|proposed|retracted|established|emerging|in\s+question|met|partly\s+met|partially\s+met|not\s+yet|no\s+longer\s+needed|done|active|planned|blocked))(?:\s*[:—–\-]\s*|\.\s+|\s+because\s+)/i;
const BARE_STATUS_RE = /^(?:supported|contested|refuted|proposed|retracted|established|emerging|in\s+question|met|partly\s+met|not\s+yet|no\s+longer\s+needed)\.?$/i;
function stripStatusPrefix(text) {
  const s = String(text || "").replace(/\s+/g, " ").trim();
  if (!s || BARE_STATUS_RE.test(s)) return "";
  const out = s.replace(STATUS_ECHO_RE, "").trim();
  return out && out !== s ? out[0].toUpperCase() + out.slice(1) : out;
}

function normalizeRecordPayload(r) {
  if (!r || !r.on) return r;
  r.claims = r.claims || {};
  r.findings = r.findings || {};
  r.capabilities = r.capabilities || [];
  r.milestones = r.milestones || [];
  r.experiments = r.experiments || [];
  r.hypotheses = r.hypotheses || [];
  r.knowledge = r.knowledge || [];
  r.questions = r.questions || [];
  r.decisions = r.decisions || r.decisions_recent || [];
  r.proposals = r.proposals || [];
  r.subgoals = r.subgoals || {};
  r.assessments = r.assessments || {};
  for (const m of r.milestones) for (const k of ["findings", "new_findings", "now", "claims", "new_claims", "pending", "done_when", "checks", "notes"]) m[k] = m[k] || [];
  for (const c of Object.values(r.claims)) {
    c.origin = c.origin || [];
    c.evidence = c.evidence || [];
    c.history = c.history || [];
    c.pending = c.pending || [];
    c.badges = c.badges || [];
  }
  for (const e of r.experiments) {
    e.claims = e.claims || [];
    e.hypothesis_ids = e.hypothesis_ids || [];
    e.capabilities = e.capabilities || [];
  }
  return r;
}
let xpExpMeta = null, xpExpQueryTimer = null, xpExpPaging = false, xpExpPinned = "";
// Story previews omit fields and can represent just one arm of a comparison.
// Keep them out of the paged experiment rows, including when returning via Back.
const storyExperiments = () => XP.storyExperiments || XP.experiments || [];
function hasLoadedExperiment(id) {
  if (!id || !XP?._slices?.experiments || xpExpMeta?.scope !== xpExpScope) return false;
  const row = XP.experiments.find(e => e.id === id);
  if (!row) return false;
  const total = xpExpMeta?.group_totals?.get(row.group_key);
  return !total || total <= 1 || XP.experiments.filter(e => e.group_key === row.group_key).length >= total;
}
function expSliceUrl(repo, {offset = 0, limit = Math.min(xpExpLimit, 200)} = {}) {
  const qs = new URLSearchParams({
    repo, limit: String(Math.max(1, Math.min(limit, 200))), offset: String(Math.max(0, offset)),
    filter: xpExpFilter, mode: xpExpMode, milestone: xpExpMs,
    team: xpExpTeam, kind: xpExpKind, hyp: xpExpHyp,
    include_ops: xpExpOps ? "1" : "0",
  });
  if (xpExpQuery.trim()) qs.set("q", xpExpQuery.trim());
  const focusArg = xpExpFocus || xpExpPinned;
  if (offset === 0 && focusArg) qs.set("focus", focusArg);
  if (xpExpScope) qs.set("scope", xpExpScope);
  return "/api/record/experiments?" + qs.toString();
}
function mergeRecordSlice(cur, r, sliceKind, {append = false} = {}) {
  if (!r) return cur;
  if (r.on === false) { xpExpMeta = null; return r; }
  const base = normalizeRecordPayload(cur && cur.on ? {...cur} : {on: true});
  const slices = {...(base._slices || {}), [sliceKind]: true};
  if (r.slice === undefined && r.experiments && r.claims && r.milestones && r.capabilities) {
    // Full-record mock/compat payload
    const merged = normalizeRecordPayload({...base, ...r});
    delete merged.storyExperiments;
    delete merged.storySubgoals;
    merged._slices = {story: true, experiments: true, records: true};
    delete merged.summary_only;
    xpExpMeta = null;
    return merged;
  }
  const nextPlainMeta = r.plain ? {...r.plain} : (r.plain_meta ? {...r.plain_meta} : {});
  delete nextPlainMeta.items;
  const nextPlainItems = r.plain?.items || r.plain_items || {};
  // Replace keys owned by this slice so withdrawn or invalidated backend summaries never linger client-side.
  const ownedBySlice = (k) => sliceKind === "story"
    ? (k === "research" || k.startsWith("part:") || k.startsWith("q:"))
    : sliceKind === "experiments"
      ? (k.startsWith("expgrp:") || k.startsWith("exp:"))
      : (!k.startsWith("expgrp:") && !k.startsWith("exp:") && !k.startsWith("story:"));
  const keptPlainItems = {};
  for (const [k, v] of Object.entries(base.plain?.items || {})) {
    if ((sliceKind === "experiments" && append) || !ownedBySlice(k)) keptPlainItems[k] = v;
  }
  base.plain = {...(base.plain || {}), ...nextPlainMeta, items: {...keptPlainItems, ...nextPlainItems}};
  if (sliceKind === "experiments") {
    if (append) {
      const seen = new Set((base.experiments || []).map(e => e.id));
      const added = (r.experiments || []).filter(e => !seen.has(e.id));
      base.experiments = [...(base.experiments || []), ...added];
      base.experiment_reports = {...(base.experiment_reports || {}), ...(r.reports || {})};
    } else {
      base.experiments = r.experiments || [];
      base.experiment_reports = {...(r.reports || {})};
    }
    if (!slices.records && r.milestones) base.milestones = r.milestones;
    if (r.run !== undefined) base.run = r.run;
    const loadedExps = base.experiments;
    const nextOff = r.next_offset !== undefined ? r.next_offset : ((r.offset || 0) + (r.groups?.length || 0));
    const groupTotals = append && xpExpMeta?.group_totals ? new Map(xpExpMeta.group_totals) : new Map();
    for (const g of r.groups || []) if (g && g.key) groupTotals.set(g.key, g.total);
    const matchedSet = append && xpExpMeta?.matched_ids ? new Set(xpExpMeta.matched_ids) : new Set();
    for (const id of r.matched_ids || []) matchedSet.add(id);
    xpExpMeta = {
      sections: append ? xpExpMeta.sections : r.sections || [],
      unassigned: r.unassigned, scope: r.scope || "",
      facets: r.facets || xpExpMeta?.facets || null,
      total: r.total || 0, matching: r.matching || 0,
      total_groups: r.total_groups || 0, hidden_ops: r.hidden_ops || 0,
      has_more: !!r.has_more, offset: r.offset || 0, next_offset: nextOff,
      limit: r.limit || xpExpLimit,
      query: r.query !== undefined ? String(r.query || "") : (append ? (xpExpMeta?.query || "") : ""),
      focused_id: append ? (xpExpMeta?.focused_id || "") : String(r.focused_id || ""),
      group_totals: groupTotals,
      matched_ids: matchedSet,
      server_paged: !!(r.has_more || nextOff > 0 && (r.total_groups || 0) > nextOff || (r.total || 0) > loadedExps.length),
      loaded_ref: loadedExps,
    };
  } else if (sliceKind === "story") {
    // Capabilities receives only active assignments. Keep historical assignments
    // referenced by Records available when switching between these two panes.
    if (r.subgoals) {
      base.storySubgoals = r.subgoals;
      if (!slices.records) base.subgoals = r.subgoals;
    }
    for (const k of ["goals","terms","objective_drift","objective_verified","capabilities","assessments","questions","knowledge","reading_links","slide_nav","proposals","has_outline","integration_results","run"])
      if (k in r) base[k] = r[k];
    if (!slices.records && r.milestones) base.milestones = r.milestones;
    if (!slices.records && Array.isArray(r.hypotheses)) base.hypotheses = r.hypotheses;
    if (r.claims) base.claims = slices.records ? {...r.claims, ...(base.claims || {})} : {...(base.claims || {}), ...r.claims};
    base.storyExperiments = r.experiments || [];
    if (!slices.experiments) base.experiments = base.storyExperiments;
  } else if (sliceKind === "records") {
    for (const k of ["goals","terms","objective_drift","capabilities_text","capabilities","objective_verified","assessments","milestones_text","milestones","claims","findings","hypotheses","knowledge","pending","decisions","steering","proposals","project","unlinked","subgoals","timeline","run","reading_links","slide_nav","questions","has_outline"])
      if (k in r) base[k] = r[k];
  }
  if (r.refreshSequence !== undefined) base.refreshSequence = r.refreshSequence;
  delete base.summary_only;
  base._slices = slices;
  return normalizeRecordPayload(base);
}
function refreshExperimentsIfPaged() {
  xpExpPinned = "";
  if (inStoryExperiments() && xpExpMeta?.server_paged) {
    xpExpLimit = 30;
    loadExplorer(true);
  }
}
async function loadMoreExperiments() {
  if (!SEL || xpExpPaging || !xpExpMeta?.server_paged || !xpExpMeta.has_more) return;
  xpExpPaging = true;
  const want = SEL, offset = xpExpMeta.next_offset || 0;
  try {
    const r = await readSelected(expSliceUrl(want, {offset, limit: 30}));
    if (want !== SEL || !r || r.ok === false || (r.scope || "") !== xpExpScope) return;
    xpExpLimit = Math.max(xpExpLimit + 30, (r.next_offset ?? (offset + (r.groups?.length || 0))));
    XP = mergeRecordSlice(XP, r, "experiments", {append: true});
    xpSig = "experiments:paged:" + xpExpMeta.next_offset + ":" + (XP.experiments?.length || 0) + ":" + running();
    renderExplorer();
  } catch (e) { } finally {
    xpExpPaging = false;
  }
}
async function loadExplorer(force = false) {
  if (!SEL) return;
  // Coalesce background updates too. null means none, false means recheck the signature.
  if (xpLoading) { xpPendingForce = !!(xpPendingForce || force); return; }
  xpLoading = true;
  xpPendingForce = null;
  try {
    const want = SEL, seq0 = typeof modelSaveSeq !== "undefined" ? modelSaveSeq : 0;
    if (xpRepo !== SEL) {
      xpRepo = SEL;
      const savedStory = store.get("xpStory:" + SEL, null);
      const savedRec = store.get("xpRecord:" + SEL, null);
      xpStorySel = isStoryPage(savedStory) ? savedStory : "research";
      xpRecordSel = isRecordPage(savedRec) ? savedRec : "records";
      syncExplorerForHost();
      xpOpen = new Set();
      xpExpView = xpExpFocus ? "cards" : store.get("xpExpView:" + SEL, "cards");
      xpExpLimit = 30; xpExpKind = xpExpHyp = xpExpFilter = xpExpMode = "all"; xpExpMs = "all"; xpExpTeam = "all"; xpExpQuery = "";
      xpExpSort = {col: "", dir: "desc"}; xpExpCompare = [];
      xpClaimScope = ""; xpExpMeta = null;
      force = true;
    }
    const mode = xpHostMode();
    const sliceKind = mode === "experiments" ? "experiments" : mode === "records" ? "records" : "story";
    const cold = !XP;
    if (cold && $("#explorer") && !$("#explorer").innerHTML.trim()) {
      $("#explorer").innerHTML = '<p class="hint" style="padding:24px 28px">Loading research record…</p>';
    }
    const url = sliceKind === "experiments" ? expSliceUrl(want, {offset: 0, limit: Math.min(xpExpLimit, 200)})
      : sliceKind === "records" ? "/api/record/records?repo=" + encodeURIComponent(want)
      : "/api/record/story?repo=" + encodeURIComponent(want);
    const r = await readSelected(url);
    if (want !== SEL || !r || r.ok === false) return;
    if (sliceKind === "experiments" && (r.scope || "") !== xpExpScope) return;
    const pObj = r.plain || r.plain_meta;
    if (typeof modelSaveSeq !== "undefined" && modelSaveSeq !== seq0 && pObj && MODEL_CAT && MODEL_CAT.values) {
      if ("PLAIN_MODEL" in MODEL_CAT.values) pObj.model_configured = MODEL_CAT.values.PLAIN_MODEL;
      if ("PLAIN_REVIEW_MODEL" in MODEL_CAT.values) pObj.review_configured = MODEL_CAT.values.PLAIN_REVIEW_MODEL;
      xpPendingForce = true;
    }
    const sig = sliceKind + ":" + JSON.stringify(r) + running();
    if (!force && XP?._slices?.[sliceKind] && sig === xpSig) return;
    xpSig = sig;
    XP = mergeRecordSlice(XP, r, sliceKind);
    // Preserve pages already loaded past the 200-group server cap during refreshes.
    if (sliceKind === "experiments" && xpExpLimit > 200 && xpExpMeta?.has_more) {
      while (want === SEL && xpExpMeta?.has_more && (xpExpMeta.next_offset || 0) < xpExpLimit) {
        const more = await readSelected(expSliceUrl(want, {
          offset: xpExpMeta.next_offset,
          limit: Math.min(200, xpExpLimit - xpExpMeta.next_offset),
        }));
        if (want !== SEL || !more || more.ok === false || (more.scope || "") !== xpExpScope) break;
        XP = mergeRecordSlice(XP, more, "experiments", {append: true});
        if (!more.groups?.length) break;
      }
    }
    setRecordLayout(!XP.milestones?.length);
    if (XP.on && XP.goals) setGlossary(SEL, XP.goals);
    renderExplorer();
  } catch (e) { } finally {
    xpLoading = false;
    if (xpPendingForce !== null && SEL && inExplorerView()) return loadExplorer(xpPendingForce);
  }
}
function openMilestone(id) { startReading(); xpPlanOpen = true; xpSel = xpRecordSel = id; store.set("xpRecord:" + SEL, id); showStory("records"); }
let xpExpScope = "", xpFocus = null, xpExpFocus = null, xpHypFocus = null, xpTopicFocus = null, xpFindingFocus = null;
function openClaim(id) { startReading(); xpPlanOpen = true; xpFocus = id; xpSel = xpRecordSel = "records"; store.set("xpRecord:" + SEL, "records"); if (inRecords() && XP?._slices?.records) renderExplorer(); else showStory("records"); }
function openFinding(id) { startReading(); xpPlanOpen = true; xpFindingFocus = id; if (inRecords() && XP?._slices?.records) renderExplorer(); else showStory("records"); }
function openTopic(id) {
  startReading();
  xpTopicFocus = id || null;
  xpSel = xpRecordSel = "knowledge";
  store.set("xpRecord:" + SEL, "knowledge");
  if (inRecords() && XP?._slices?.records) renderExplorer(); else showStory("records");
}
function openExperiment(id, group = false) {
  startReading(); xpExpScope = ""; xpGroupFocus = group;
  xpExpFilter = xpExpMode = xpExpMs = xpExpTeam = xpExpKind = xpExpHyp = "all";
  xpExpQuery = ""; xpExpView = "cards"; xpSel = "experiments"; xpExpFocus = xpExpPinned = id;
  if (inStoryExperiments() && hasLoadedExperiment(id)) renderExplorer();
  else showStory("experiments");
}
function openHypothesis(id, eid) { startReading(); xpSel = xpRecordSel = "hypotheses"; xpHypFocus = id ? {id, eid} : null; store.set("xpRecord:" + SEL, xpSel); if (inRecords() && XP?._slices?.records) renderExplorer(); else showStory("records"); }
function resetExplorer() {
  xpSel = null; xpExpScope = ""; xpExpOps = false; xpExpMeta = null; xpExpPinned = ""; clearTimeout(xpExpQueryTimer);
  xpStart = xpGroupFocus = false; xpTrail = []; xpPlanOpen = true;
  xpStorySel = "research"; xpRecordSel = "records";
  xpFocus = xpExpFocus = xpHypFocus = xpTopicFocus = xpFindingFocus = null;
  XP = null; xpSig = ""; xpRepo = null; $("#explorer").innerHTML = ""; }

function renderExplorer() {
  const box = $("#explorer");
  if (!XP) { box.innerHTML = ""; return; }
  reSync();
  if (inStoryExperiments() && !XP.on) {
    box.innerHTML = '<p class="empty-state">Experiments will appear after the project has a research record.</p>';
    return;
  }
  if (!XP.on && XP.held) {
    box.innerHTML = `<div class="start"><section><h2>Your project record is on its way</h2><p class="prose">Your changes will appear here after the next checkpoint.</p></section></div>`;
    return;
  }
  if (!XP.on) {
    const cands = XP.candidates || [];
    box.innerHTML = `<div class="start"><section><h2>Set up your project record</h2><div class="prose">
      <p>Start with a scientific objective. Describe the work and the standards that matter. Add technical capabilities if the method has distinct parts.</p></div>
      ${setupChoicesHtml(cands)}
      <p class="hint">The objective and capabilities are saved in <code>research/</code>. A running loop applies changes at its next checkpoint.</p></section></div>`;
    return;
  }
  const host = xpHostMode();
  if (host === "experiments") xpSel = "experiments";
  else syncExplorerForHost(host);
  const ids = XP.milestones.map(m => m.id);
  const focus = xpFocus && XP.claims[xpFocus];
  if (focus && host === "records") {
    xpSel = xpRecordSel = "records"; store.set("xpRecord:" + SEL, xpSel);
    xpOpen.add("claim:" + xpFocus);
    if (focus.status === "retracted") xpOpen.add("gone:all");
  }
  const fFocus = xpFindingFocus && XP.findings[xpFindingFocus];
  if (fFocus && host === "records") {
    xpSel = xpRecordSel = ids.includes(fFocus.milestone) ? fFocus.milestone : "unlinked"; store.set("xpRecord:" + SEL, xpSel);
    xpOpen.add("finding:" + xpFindingFocus);
    xpOpen.add("earlier:" + (xpSel === "unlinked" ? "project" : xpSel));
  }
  if (xpSel && /^M\d+$/.test(xpSel) && !ids.includes(xpSel)) xpSel = xpRecordSel = "goals";
  const qs = XP.questions || [];
  if (xpSel === "plan") xpSel = xpRecordSel = "goals";
  const selectedQuestion = host === "how" && qs.find(q => !q.suspended && xpSel === "q:" + q.id);
  const part = host === "how" && XP.capabilities.find(c => c.status !== "dropped" && xpSel === "part:" + c.id);
  if (host === "how" && !part && !selectedQuestion && !["research", "synthesis"].includes(xpSel)) xpSel = xpStorySel = "research";
  if (host === "records" && !(["records", "goals", "capabilities", "hypotheses", "decisions", "knowledge", "unlinked"].includes(xpSel) || ids.includes(xpSel))) {
    xpSel = xpRecordSel = Object.keys(XP.claims).length ? "records" : "goals";
  }
  const research = host === "how";
  const plan = host === "records";
  if (focus || xpClaimScope !== xpSel) {
    xpClaimScope = xpSel; xpClaimMs = "all"; xpClaimStatus = "all"; xpClaimQuery = "";
  }
  const detail = box.querySelector(".xdetail");
  const staying = !xpStart && detail?.dataset.page === xpSel;
  const scroll = staying ? detail.scrollTop : 0, editing = document.activeElement;
  const focusKey = box.contains(editing) && ["xsel", "expScope", "expf", "expv", "expToggle", "expGroup"].find(k => editing.dataset[k]);
  const selectID = staying && editing?.matches(".exp-controls select") && editing.id;
  const search = staying && editing?.matches("#exp-q, #claim-q") ?
    {id: editing.id, start: editing.selectionStart, end: editing.selectionEnd} : null;
  xpStart = false;
  const nav = box.querySelector(".xlist-nav"), navScroll = nav ? nav.scrollTop : 0;
  const un = XP.unlinked || {}, project = XP.project || un;
  const nUn = (un.steps_total || 0) + (un.results_total || 0) + (un.subgoals?.length || 0)
    + (project.claims?.length || 0) + (project.findings?.length || 0)
    + (project.new_claims?.length || 0) + (project.new_findings?.length || 0);
  const hyps = XP.hypotheses || [];
  const nHist = hyps.filter(h => h.latest_transition?.retrospective).length;
  const nHypLive = hyps.filter(h => !h.latest_transition?.retrospective && ["favored", "active", "weakened"].includes(h.status)).length;
  const nInconclusive = hyps.filter(h => !h.latest_transition?.retrospective && h.status === "inconclusive").length;
  const nHypClosed = hyps.length - nHypLive - nHist - nInconclusive;
  const hypMeta = hyps.length ? [nInconclusive ? `${nInconclusive} inconclusive` : "", nHypLive ? `${nHypLive} active` : "", nHypClosed ? `${nHypClosed} closed` : "", nHist ? `${nHist} historical` : ""].filter(Boolean).join(" · ") : "none yet";
  const caps = XP.capabilities || [], liveCaps = caps.filter(c => c.status !== "dropped");
  const capsDone = liveCaps.filter(c => c.status === "done").length;
  const showCapsNav = !SNAP || caps.length > 0;
  const P = XP.plain, showUnlinked = ids.length && nUn > 0;
  if (ids.length && xpSel === "unlinked" && !showUnlinked) xpSel = "goals";
  const busyScope = String(P?.busy?.scope || "");
  const busyRelevant = !busyScope || (xpSel === "experiments" ? /^(comparisons?|runs):|^history:[^:]+:[^:]+:(?:both|experiments):/.test(busyScope)
    : !/^timeline|^history:/.test(busyScope));
  const showPlainBar = (!research && P && P.busy && busyRelevant) || ids.includes(xpSel) || xpSel === "unlinked" || xpSel === "records";
  const planScroll = box.querySelector(".xplan")?.scrollTop || 0;
  const prevMs = box.querySelector("#xp-ms-group");
  const msOpen = prevMs && prevMs.dataset.repo === SEL ? prevMs.open : store.get("xpMsOpen:" + SEL, false) || ids.includes(xpSel);
  if (prevMs && prevMs.dataset.repo === SEL) store.set("xpMsOpen:" + SEL, msOpen);
  const msDone = XP.milestones.filter(m => m.status === "done").length;
  const msMeta = msDone ? `${XP.milestones.length} · ${msDone} done` : String(XP.milestones.length);
  const driftCount = (XP.objective_drift || []).length;
  const liveKnowledge = (XP.knowledge || []).filter(k => !k.suspended).length;
  const showKnowledgeNav = (XP.knowledge || []).length > 0 || !SNAP;
  // Background refreshes should leave the reader's chapter list open.
  const previousIndex = staying && host === "experiments" ? box.querySelector("#experiment-index") : null;
  const browsing = previousIndex?.previousElementSibling?.getAttribute("aria-expanded") === "true";
  const expNav = host === "experiments" ? experimentNav(previousIndex) : "";
  const navLabel = host === "how" ? "Capabilities" : host === "records" ? "Formal records" : "Experiments";
  const storyNavHtml = `
      <button class="xi xprimary${xpSel === "research" ? " sel" : ""}" data-xsel="research"><span class="xt">Overview</span><span class="xs">Objective and system map</span></button>
      ${liveCaps.length ? `<div class="chapter-list">${liveCaps.map(c => `<button class="xi${xpSel === "part:" + c.id ? " sel" : ""}" data-xpart="${esc(c.id)}"><span class="xt">${esc(c.id)} · ${esc(c.name)}</span></button>`).join("")}</div>` : ""}
      ${liveCaps.length ? `<button class="xi${xpSel === "synthesis" ? " sel" : ""}" data-xsel="synthesis"><span class="xt">Putting it together</span></button>` : ""}`;
  const recordsNavHtml = `
      <div class="xlist-sec">Specifications</div>
      <button class="xi${xpSel === "goals" ? " sel" : ""}" data-xsel="goals"><span class="xt">Scientific objective</span><span class="xs xq">${driftCount ? `${driftCount} drift notice${driftCount === 1 ? "" : "s"}` : (objectiveGist() || "The question, why it matters, and how it's tested")}</span></button>
      ${showCapsNav ? `<button class="xi${xpSel === "capabilities" ? " sel" : ""}" data-xsel="capabilities"><span class="xt">Technical capabilities</span><span class="xs">${liveCaps.length ? `${liveCaps.length} ${liveCaps.length === 1 ? "piece" : "pieces"} · ${capsDone} marked done` : "Optional · not outlined yet"}</span></button>` : ""}
      <div class="xlist-sec">Audit trail</div>
      <button class="xi${xpSel === "records" ? " sel" : ""}" data-xsel="records"><span class="xt">Claims</span><span class="xs">${Object.keys(XP.claims).length} including withdrawals</span></button>
      <button class="xi${xpSel === "hypotheses" ? " sel" : ""}" data-xsel="hypotheses"><span class="xt">Hypotheses</span><span class="xs">${esc(hypMeta)}</span></button>
      <button class="xi${xpSel === "decisions" ? " sel" : ""}" data-xsel="decisions"><span class="xt">Your decisions</span><span class="xs">${XP.decisions.length || "none yet"}</span></button>
      ${showKnowledgeNav ? `<button class="xi${xpSel === "knowledge" ? " sel" : ""}" data-xsel="knowledge"><span class="xt">Historical knowledge</span><span class="xs">${liveKnowledge ? `${liveKnowledge} synthes${liveKnowledge === 1 ? "is" : "es"}` : "none yet"}</span></button>` : ""}
      ${ids.length ? `<details class="xlist-ms${ids.includes(xpSel) ? " has-sel" : ""}" id="xp-ms-group" data-repo="${esc(SEL)}"${msOpen ? " open" : ""}><summary><span class="xt">Earlier milestones</span><span class="xs">${esc(msMeta)}</span></summary><div class="xlist-ms-items">${XP.milestones.map(msItem).join("")}</div></details>` : ""}
      ${showUnlinked ? `<button class="xi${xpSel === "unlinked" ? " sel" : ""}" data-xsel="unlinked"><span class="xt">Project evidence</span><span class="xs">${nUn ? nUn + " item" + (nUn === 1 ? "" : "s") : "nothing"}</span></button>` : ""}`;
  const footBtns = host === "records" && !SNAP
    ? '<div class="xlist-foot"><button type="button" class="tool" data-reedit>Edit record</button></div>' : "";
  const detailContent = host === "experiments"
    ? experimentsHtml()
    : host === "how"
      ? (part ? partHtml(part) : xpSel === "synthesis" ? synthesisHtml() : researchHtml(selectedQuestion))
      : detailHtml();
  const navButton = expNav ? `<button class="tl-contents link" aria-expanded="${browsing}" aria-controls="experiment-index">${browsing ? "Hide" : "Browse"} chapters</button>` : "";
  box.innerHTML = `<div class="xp${host === "experiments" && !expNav ? " no-index" : ""}"><nav class="xlist${expNav ? " tl-nav" : ""}" aria-label="${esc(navLabel)}">
    ${navButton}<div class="xlist-nav"${expNav ? ' id="experiment-index"' : ""}>${host === "how" ? storyNavHtml : host === "records" ? recordsNavHtml : expNav}</div>${footBtns}</nav><div class="xdetail" data-page="${esc(xpSel)}">${readingReturn(selectedQuestion)}${showPlainBar ? plainBar() : ""}${plan ? proposalsHtml() : ""}${detailContent}</div></div>`;
  if (xpSel !== "goals") markTerms(box.querySelector(".xdetail"));
  box.querySelector(".xdetail").scrollTop = scroll;
  box.querySelector(".xlist-nav").scrollTop = navScroll;
  if (expNav) {
    const toggle = box.querySelector(".tl-contents");
    toggle.onclick = () => {
      const open = toggle.getAttribute("aria-expanded") !== "true";
      toggle.setAttribute("aria-expanded", String(open));
      toggle.textContent = open ? "Hide chapters" : "Browse chapters";
    };
  }
  const planNav = box.querySelector(".xplan");
  if (planNav) planNav.scrollTop = planScroll;
  const msDet = box.querySelector("#xp-ms-group");
  if (msDet) msDet.ontoggle = () => store.set("xpMsOpen:" + SEL, msDet.open);
  for (const d of box.querySelectorAll("details[data-open]")) {
    if (d.open) d.dataset.termsMarked = "1";
    d.ontoggle = () => {
      d.open ? xpOpen.add(d.dataset.open) : xpOpen.delete(d.dataset.open);
      if (d.open && !d.dataset.termsMarked && xpSel !== "goals") { d.dataset.termsMarked = "1"; markTerms(d); }
      if (d.open && d.querySelector(".mmd[data-pending]")) drawDiagrams();
      if (d.open) {
        const st = d.querySelector(".story-viz-stage[data-vz-id]");
        if (st && typeof mountEmbeddedViz === "function") mountEmbeddedViz(st, st.dataset.vzId, +st.dataset.vzVer || 0);
      }
    };
    if (d.open) {
      const st = d.querySelector(".story-viz-stage[data-vz-id]");
      if (st && typeof mountEmbeddedViz === "function") mountEmbeddedViz(st, st.dataset.vzId, +st.dataset.vzVer || 0);
    }
  }
  filterClaims();
  if (focusKey) {
    const next = [...box.querySelectorAll("button")].find(b => b.dataset[focusKey] === editing.dataset[focusKey]);
    next?.focus({preventScroll:true});
  } else if (selectID) box.querySelector("#" + selectID)?.focus({preventScroll:true});
  if (search) {
    const input = box.querySelector("#" + search.id);
    input?.focus({preventScroll: true});
    input?.setSelectionRange(search.start, search.end);
  }
  for (const b of box.querySelectorAll("[data-work],[data-src]")) {
    b.setAttribute("aria-expanded", "false");
    if (xpOpen.has(inlineKey(b))) showInline(b);
  }
  if (focus) { const el = box.querySelector(`[data-open="claim:${CSS.escape(xpFocus)}"]`); if (el) { el.querySelector("summary").focus({preventScroll: true}); el.closest(".claim").scrollIntoView({block: "start"}); } xpFocus = null; }
  if (fFocus) { const el = box.querySelector(`.finding[data-finding="${CSS.escape(xpFindingFocus)}"]`); if (el) { el.classList.add("flash"); el.scrollIntoView({block: "start"}); } xpFindingFocus = null; }
  if (xpTopicFocus && xpSel === "knowledge") {
    const el = box.querySelector(`[data-topic="${CSS.escape(xpTopicFocus)}"]`);
    if (el) {
      for (let d = el.parentElement; d && d !== box; d = d.parentElement) {
        if (d.tagName === "DETAILS") { d.open = true; xpOpen.add(d.dataset.open); }
      }
      el.classList.add("flash"); el.scrollIntoView({block: "start"});
    }
    xpTopicFocus = null;
  }
  syncAdviceLinks(box);
  if (xpExpFocus && xpSel === "experiments") {
    const group = xpGroupFocus && XP.experiments.find(e => e.id === xpExpFocus)?.group_key;
    const el = (group && box.querySelector(`[data-comparison-key="${CSS.escape(group)}"]`)) ||
      box.querySelector(`[data-exp="${CSS.escape(xpExpFocus)}"]`);
    if (el) {
      el.tabIndex = -1; el.focus({preventScroll:true});
      el.scrollIntoView({block:"start"}); el.classList.add("flash");
      xpExpFocus = null; xpGroupFocus = false;
    } else if (!xpLoading && (!xpExpMeta?.server_paged || xpExpMeta?.focused_id === xpExpFocus)) {
      xpExpFocus = null; xpGroupFocus = false;
    }
  }
  if (xpHypFocus && xpSel === "hypotheses") {
    const card = box.querySelector(`[data-hyp="${CSS.escape(xpHypFocus.id)}"]`);
    const el = (xpHypFocus.eid && card?.querySelector(`[data-update="${CSS.escape(xpHypFocus.eid)}"]`)) || card;
    if (el) {
      for (let node = el; node && node !== box; node = node.parentElement) {
        if (node.tagName === "DETAILS") { node.open = true; xpOpen.add(node.dataset.open); }
      }
      el.tabIndex = -1;
      el.focus({preventScroll: true});
      el.classList.add("flash"); el.scrollIntoView({block: "start"});
    }
    xpHypFocus = null;
  }
}

// ── plain words (sloop/plain.py): a model's newcomer-friendly version of each piece, reviewed by a second model ──
const plainItem = (key) => (XP && XP.plain && XP.plain.items[key]) || null;
const plainOf = (key) => { const it = plainItem(key); return it && it.state !== "invalidated" ? it.plain : null; };
const plainDoubt = (key) => { const it = XP && XP.plain && XP.plain.items[key]; return it && it.review && it.review.pass === false ? it.review.notes || "" : null; };
function doubtChip(key) {
  const note = plainDoubt(key);
  if (note === null) return "";
  return `<div class="pl-doubt-row"><span class="pl-doubt" tabindex="0" data-tip="${esc(note || "A second model flagged this summary as hard to follow.")}" data-tip-title="Reviewer note">Summary flagged</span></div>`;
}
function plainScopeLabel(scope) {
  const s = String(scope || "");
  if (!s) return "Rewriting summaries";
  if (/^(comparisons?|runs):/.test(s)) return "Summarizing experiments";
  if (/^history:|^timeline/.test(s)) return "Updating reading history";
  if (s === "research" || s === "chapters") return "Updating research chapters";
  return `Rewriting ${s}`;
}
function plainBar(answers = false) {
  const P = XP.plain;
  if (!P || SNAP) return "";
  if (P.busy) {
    const stLbl = P.busy.stage === "fixing_lint" ? "Checking plain language"
      : P.busy.stage === "cold_reading" ? "Cold-reading"
      : P.busy.stage === "reviewing" ? "Reviewing"
      : P.busy.stage === "rewriting" ? "Revising"
      : P.busy.stage === "writing" ? "Writing" : "";
    const who = plainScopeLabel(P.busy.scope);
    const countTxt = P.busy.total ? `${P.busy.done} of ${P.busy.total} summaries` : "";
    const par = (P.busy.active_chunks || 0) > 1 ? `${P.busy.active_chunks} chunks in parallel` : "";
    const activeModel = (P.busy.stage === "cold_reading" || P.busy.stage === "reviewing") && P.busy.reviewer ? P.busy.reviewer : P.busy.model;
    const detail = [stLbl, par, activeModel].filter(Boolean).join(" · ");
    const pct = P.busy.pct != null
      ? P.busy.pct
      : (P.busy.total ? Math.max(3, Math.min(99, Math.round((P.busy.done / P.busy.total) * 100))) : 5);
    return `<div class="plbar plbar-busy">
      <div class="prog-head">
        <span class="dot working"></span>
        <span class="prog-head-title">${esc(who)}</span>
        ${countTxt ? `<span class="prog-head-count">${esc(countTxt)}</span>` : ""}
        <button type="button" class="tool" data-plain="stop">Cancel generation</button>
      </div>
      ${progressBarHtml({pct, ariaLabel: "Research Record summary progress", detail, startedAt: P.busy.started_at || P.busy.t || 0})}
    </div>`;
  }
  const hasAny = Object.entries(P.items || {}).some(([k, it]) => /^(research$|part:|q:|ms:|fd:|cl:)/.test(k) && (!it?.state || it.state === "current"));
  const upTip = `The summaries match the current sources.${P.auto ? " New or changed ones are written after each checkpoint." : ""}`;
  const status = !hasAny ? `<span class="plbar-note">Not written yet</span>`
    : !P.stale ? `<span class="plbar-note" data-tip="${esc(upTip)}">Up to date</span>` : "";
  const writerSel = `<span class="msel-lbl"><span>Writer</span>${modelSelectHtml("PLAIN_MODEL", P.model_configured, {ariaLabel: "Writer model"})}</span>`;
  const revSel = `<span class="msel-lbl"><span>Reviewer</span>${modelSelectHtml("PLAIN_REVIEW_MODEL", P.review_configured, {ariaLabel: "Reviewer model", autoLabel: "Auto (other provider)"})}</span>`;
  const dis = P.model_ok ? "" : " disabled";
  if (answers) {
    const ready = P.model_ok && P.review_ok;
    const update = P.research_stale ? `<button type="button" class="tool" data-plain="refresh" data-plain-ms="research"${ready ? "" : " disabled"}>Update chapters</button>` : "";
    const rewrite = Object.keys(P.items || {}).some(k => k === "research" || k.startsWith("q:"))
      ? `<button type="button" class="tool" data-plain="rewrite" data-plain-ms="research"${ready ? "" : " disabled"}>Rewrite all answers</button>` : "";
    const hint = !ready ? "Choose an available writer and reviewer." : P.last_error && P.last_error !== "Stopped." && !P.comparison_error
      ? esc(clipText(P.last_error, 140)) : !update ? "Up to date" : "";
    return `<div class="plbar">${writerSel}${revSel}<span class="plbar-acts"><span class="hint">${hint}</span>${update}${rewrite}</span></div>`;
  }
  const curMs = (XP.milestones || []).some(m => m.id === xpSel) ? xpSel : "";
  const multiMs = (XP.milestones || []).length > 1;
  // Update writes only what's missing or out of date; Rewrite throws the summaries away and writes them again
  const nStale = `${P.stale} summary item${P.stale === 1 ? " is" : "s are"} new or changed`;
  const updBtn = !hasAny
    ? `<button type="button" class="tool" data-plain="refresh" data-tip="Write plain-language summaries of changed research and progress."${dis}>Write summaries</button>`
    : P.stale ? `<button type="button" class="tool" data-plain="refresh" data-tip="Write summaries only for the ${esc(nStale)} since the last summaries were written. The rest stay as they are."${dis}>Update ${P.stale} changed</button>`
    : "";
  const rwTip = (what) => `Throw away ${what} summaries and write them all again, for example after choosing a different writer.`;
  const rwBtns = !hasAny ? ""
    : curMs && multiMs
      ? `<button type="button" class="tool" data-plain="rewrite" data-plain-ms="${esc(curMs)}" data-tip="${esc(rwTip(curMs + "'s"))}"${dis}>Rewrite ${esc(curMs)} from scratch</button><button type="button" class="tool" data-plain="rewrite" data-tip="${esc(rwTip("all the"))}"${dis}>Rewrite all from scratch</button>`
      : `<button type="button" class="tool" data-plain="rewrite" data-tip="${esc(rwTip("all the"))}"${dis}>Rewrite all from scratch</button>`;
  const err = P.last_error && P.last_error !== "Stopped." ? `<div class="plbar-err">Last run issue: ${esc(clipText(P.last_error, 140))}</div>` : "";
  return `<div class="plbar">${writerSel}${revSel}<span class="plbar-acts">${status}${updBtn}${rwBtns}</span>${err}</div>`;
}

function counts(m) {
  const live = m.claims.filter(id => XP.claims[id].status !== "retracted").length, now = m.now.length;
  return [live ? `${live} claim${live === 1 ? "" : "s"}` : "",
          now ? `${now === 1 ? "a team" : now + " teams"} on it now` : ""].filter(Boolean).join(" · ");
}
function objectiveGist() {
  const t = String(XP.goals || "").replace(/^\s*#\s+[^\n]*\n/, "");
  const body = t.split(/^##[ \t]+(?:the[ \t]+)?question\b[^\n]*\n/im)[1] || t;
  const first = body.trim().replace(/^#{1,6}[^\n]*\n/gm, "\n").trim().split(/\n\s*\n/)[0];
  return first ? mdInline(noteText(first.replace(/\s+/g," ").trim())) : "";
}
function msItem(m) {
  return `<button class="xi${xpSel === m.id ? " sel" : ""}" data-xsel="${esc(m.id)}">
    <span class="xt"><span class="mid">${esc(m.id)}</span> ${esc(m.title)}</span>
    <span class="xs">${pill("ms-" + (m.status || "planned"), MS_STATUS[m.status] || "No status")}${m.pending.length ? `<span class="wait-dot" title="A change is waiting for the next checkpoint"></span>` : ""} ${esc(counts(m))}</span></button>`;
}

function proposalsHtml() {
  return XP.proposals.map(p => {
    const whyTxt = p.plain_why || p.why || "";
    const rawWhy = p.plain_why && p.why && p.plain_why.trim() !== p.why.trim()
      ? `<details class="more"><summary>Original agent wording</summary><div class="prose">${md(p.why)}</div></details>` : "";
    return `<section class="proposal"><h2>The planner proposes changing the milestones <span class="qid">${esc(p.id)}</span></h2>
    <div class="prose">${md(whyTxt)}</div>${rawWhy}
    <ul class="plain">${p.diff.map(d => `<li><strong>${esc(d.id)}</strong><span class="grow">${d.change === "added" ? "New: " : d.change === "removed" ? "Removed: " : "Changed: "}${esc(d.title)}${d.fields.length ? ` <span class="hint">(${esc(d.fields.map(f => f.replace("_", " ")).join(", "))})</span>` : ""}</span></li>`).join("") || `<li class="hint">No visible change.</li>`}</ul>
    <details><summary>The proposed milestones in full</summary><div class="prose">${md(p.text)}</div></details>
    <div class="row">${running() ? `<button class="primary" data-approve="${esc(p.id)}">Approve</button><button data-reject="${esc(p.id)}">Reject…</button>
      <span class="hint">Approved milestones take effect at the next checkpoint.</span>` : SNAP ? "" : `<span class="hint">Resume the run to approve or reject it.</span>`}</div></section>`;
  }).join("");
}
const CHECK = {met: "Met", partly: "Partly met", open: "Not yet", moot: "No longer needed"};
const CHECK_GLYPH = {met: "✓", partly: "◐", open: "○", moot: "—"};
const CHECK_TIP = {met: "Criterion met", partly: "Partly met — in progress", open: "Not yet met", moot: "No longer needed"};
const msLinks = (text) => esc(text).replace(/\bM\d+\b/g, id => XP.milestones.some(m => m.id === id) ? `<button class="link" data-xsel="${id}">${id}</button>` : id);

function expNum(v) {
  return (typeof v === "number" && Number.isFinite(v)) ? v : null;
}
function fmtExpNum(v) {
  if (v === null || v === undefined || typeof v !== "number" || !Number.isFinite(v)) return "—";
  if (Number.isInteger(v)) return String(v);
  const a = Math.abs(v);
  return a >= 100 ? v.toFixed(1) : a >= 1 ? v.toFixed(3).replace(/0+$/, "").replace(/\.$/, "") : v.toPrecision(3);
}
const regLabels = {unverified:"Registration timing unverified", missing:"Registration missing", changed:"Registration changed", none:"No registration recorded"};
function expBadgesHtml(e) {
  const out = [];
  const caution = {withdrawn:"Withdrawn", ambiguous:"Ambiguous ID", disputed:"Review objection",
    rolled_back:"Rolled back", challenged:"Challenged", previously_exposed:"Previously exposed",
    registration_changed:"Registration changed", registration_missing:"Registration missing",
    unverified_owner:"Source uncertain", uncertain_history:"History needs review"}[e.evidence_status];
  if (caution) out.push(`<span class="exp-badge exp-badge-warn">${caution}</span>`);
  if (e.preregistered) out.push('<span class="exp-badge exp-badge-base">Pre-registered</span>');
  if (!caution && e.highest_observed && e.review_status === "awaiting")
    out.push(`<span class="exp-badge exp-badge-warn">Top score awaiting review</span>`);
  else if (e.is_baseline) out.push(`<span class="exp-badge exp-badge-base">Baseline</span>`);
  else if (e.eligible === "control") out.push('<span class="exp-badge exp-badge-base">Control</span>');
  else if (e.evidence_status === "current" && e.eligible === false && e.comparison_group)
    out.push('<span class="exp-badge exp-badge-infeas">Excluded from ranking</span>');
  if (e.is_correction) out.push(`<span class="exp-badge exp-badge-corr"${e.corrects_id ? ` title="Corrects ${esc(e.corrects_id)}"` : ""}>Correction${e.corrects_id ? ` of ${esc(e.corrects_id)}` : ""}</span>`);
  if (e.superseded_by) out.push(`<button type="button" class="exp-badge exp-badge-sup" data-xexp="${esc(e.superseded_by)}">Superseded by ${esc(e.superseded_by)}</button>`);
  if (e.registration_verified === "missing" || e.registration_verified === "post_launch_modified") {
    out.push(`<span class="exp-badge exp-badge-warn" title="Registration integrity check: ${esc(e.registration_verified)}">Registration ${e.registration_verified === "missing" ? "missing" : "modified"}</span>`);
  }
  return out.join(" ");
}
function expCompareDrawerHtml(all) {
  if (xpExpCompare.length !== 2) return "";
  const a = all.find(x => x.id === xpExpCompare[0]), b = all.find(x => x.id === xpExpCompare[1]);
  if (!a || !b) return "";
  const mkeys = [...new Set([...Object.keys(a.metrics || {}), ...Object.keys(b.metrics || {})])];
  const sameBasis = a.group_key?.startsWith("cg:") && a.group_key === b.group_key;
  const rows = mkeys.map(k => {
    const va = (a.metrics || {})[k], vb = (b.metrics || {})[k];
    const na = expNum(va), nb = expNum(vb);
    let delta = "—", dcls = "";
    if (sameBasis && na !== null && nb !== null) {
      const d = nb - na;
      delta = d === 0 ? "0" : (d > 0 ? "+" : "") + fmtExpNum(d);
      dcls = d === 0 ? "" : "exp-delta-chg";
    } else if (sameBasis && JSON.stringify(va) !== JSON.stringify(vb)) {
      delta = "changed"; dcls = "exp-delta-chg";
    }
    return `<tr><th><code>${esc(k)}</code></th><td>${na !== null ? esc(fmtExpNum(na)) : esc(va === undefined ? "—" : JSON.stringify(va))}</td>
      <td>${nb !== null ? esc(fmtExpNum(nb)) : esc(vb === undefined ? "—" : JSON.stringify(vb))}</td>
      <td class="${dcls}"><code>${esc(delta)}</code></td></tr>`;
  }).join("");
  const metaRow = (label, va, vb, mono = false) => {
    const sa = va === null || va === undefined || va === "" ? "—" : (typeof va === "object" ? JSON.stringify(va) : String(va));
    const sb = vb === null || vb === undefined || vb === "" ? "—" : (typeof vb === "object" ? JSON.stringify(vb) : String(vb));
    const diff = sa !== sb;
    const fmt = (s) => mono ? `<code>${esc(s)}</code>` : esc(s);
    return `<tr class="${diff ? "exp-diff-row" : ""}"><th>${esc(label)}</th><td>${fmt(sa)}</td><td>${fmt(sb)}</td></tr>`;
  };
  return `<section class="exp-cmp-drawer" aria-label="Inspect two records">
    <div class="exp-cmp-h">
      <strong>Comparing <code>${esc(a.id)}</code> vs <code>${esc(b.id)}</code></strong>
      ${sameBasis ? `<span class="hint">Shared group: ${esc(a.comparison_group)}</span>` : `<span class="hint">These records lack a matching test, measure or evaluation setup. Differences are withheld.</span>`}
      <button type="button" class="quiet" data-exp-cmp-clear style="margin-left:auto">Clear comparison</button>
    </div>
    ${mkeys.length ? `<table class="exp-cmp-tbl"><thead><tr><th>Metric</th><th><code>${esc(a.id)}</code></th><th><code>${esc(b.id)}</code></th><th>Δ (B − A)</th></tr></thead><tbody>${rows}</tbody></table>` : `<p class="hint">Neither run has structured metric keys.</p>`}
    <table class="exp-cmp-tbl exp-cmp-meta"><thead><tr><th>Field</th><th><code>${esc(a.id)}</code></th><th><code>${esc(b.id)}</code></th></tr></thead><tbody>
      ${metaRow("Mode", a.mode, b.mode)}
      ${metaRow("Milestone", a.milestone, b.milestone)}
      ${metaRow("Seed", a.seed, b.seed, true)}
      ${metaRow("Commit", a.commit ? String(a.commit).slice(0, 10) : "", b.commit ? String(b.commit).slice(0, 10) : "", true)}
      ${metaRow("Command", a.command, b.command, true)}
      ${(a.config || b.config) ? metaRow("Config", a.config, b.config, true) : ""}
      ${(a.hypothesis || b.hypothesis) ? metaRow("Hypothesis", a.hypothesis, b.hypothesis) : ""}
    </tbody></table>
  </section>`;
}
function reviewConcernHtml(concerns) {
  const raw = Object.values(concerns || {}).flat().map(x => String(x || "").trim()).filter(Boolean);
  if (!raw.length) return '<p class="note bad">An outstanding review objection affects this measurement.</p>';
  const unique = [...new Set(raw)];
  const joined = unique.join("\n\n");
  if (joined.length <= 240) return `<div class="note bad prose">${md(joined)}</div>`;
  const lead = joined.split(/\n/)[0].replace(/[*_`#]/g, "").trim();
  const preview = lead.length > 150 ? lead.slice(0, 149) + "…" : lead;
  return `<details class="note bad exp-concern"><summary><strong>Review objection:</strong> ${esc(preview)}</summary><div class="prose">${md(joined)}</div></details>`;
}
function numericMetricCols(list) {
  const counts = new Map();
  for (const e of list) {
    if (!e.metrics || typeof e.metrics !== "object") continue;
    for (const [k, v] of Object.entries(e.metrics)) {
      if (expNum(v) !== null) counts.set(k, (counts.get(k) || 0) + 1);
    }
  }
  return [...counts.entries()].sort((a, b) => b[1] - a[1] || a[0].localeCompare(b[0])).slice(0, 8).map(x => x[0]);
}
function sortExperiments(list) {
  const {col, dir} = xpExpSort;
  if (!col) return list;
  const mul = dir === "asc" ? 1 : -1;
  return [...list].sort((a, b) => {
    let va, vb;
    if (col.startsWith("m:")) {
      const k = col.slice(2);
      va = expNum((a.metrics || {})[k]); vb = expNum((b.metrics || {})[k]);
      if (va === null && vb === null) return 0;
      if (va === null) return 1;
      if (vb === null) return -1;
      return (va - vb) * mul;
    }
    if (col === "step" || col === "seed") {
      va = expNum(a[col]); vb = expNum(b[col]);
      if (va === null && vb === null) return 0;
      if (va === null) return 1;
      if (vb === null) return -1;
      return (va - vb) * mul;
    }
    va = String(a[col] || "").toLowerCase(); vb = String(b[col] || "").toLowerCase();
    return va.localeCompare(vb) * mul;
  });
}
function expContext(e) {
  const kind = {scout:"Scout", test:"Test", build:"Build"}[e.directive_kind];
  const mode = {exploration:"Development", confirmation:"Confirmation"}[e.mode];
  return esc([kind, mode].filter(Boolean).join(" · "));
}

function expMetricLabel(k) {
  const s = String(k || "").replaceAll("_", " ").trim();
  return s ? s[0].toUpperCase() + s.slice(1) : "";
}
function metricValue(e, key) {
  const value = e.metrics[key];
  const fmt = typeof value === "boolean" ? (value ? "yes" : "no") : fmtExpNum(value);
  const unit = e.units?.[key] || (key === e.primary_metric && e.unit) || "";
  const denom = key === e.primary_metric && e.denominator ? " / " + e.denominator : "";
  return fmt + denom + (unit ? " " + unit : "");
}
function metricStrip(e) {
  const allEntries = Object.entries(e.metrics || {});
  const pairs = allEntries.filter(([, v]) => (typeof v === "number" && Number.isFinite(v)) || typeof v === "boolean");
  const limKeys = new Set(Object.keys(e.comparison_limits || {}));
  const pairedKeys = new Set(e.paired_metrics || []);
  const stem = e.primary_metric ? String(e.primary_metric).split("_").slice(0, -1).join("_") : "";
  const metricPrio = (k, v) => (k === e.primary_metric ? 5 : limKeys.has(k) ? 4 : pairedKeys.has(k) ? 3
    : stem && k.startsWith(stem) && /stay|flip|correct|acc|pass|score/i.test(k) ? 2
    : /stay|flip|correct|acc|pass|rate|score/i.test(k) ? 1
    : typeof v === "number" ? 0 : -1);
  pairs.sort(([a, va], [b, vb]) => metricPrio(b, vb) - metricPrio(a, va));
  const shown = pairs.slice(0, 4);
  const pills = shown.map(([key]) => `<span class="exp-value"><span class="exp-vk">${esc(expMetricLabel(key))}:</span>
    <strong>${esc(metricValue(e, key))}</strong></span>`).join("");
  const extra = allEntries.length - shown.length;
  return pills + (extra > 0 ? `<span class="hint exp-more-m">+${extra} more in details</span>` : "");
}
const OPS_ID_RE = /(?:^|[-_])(cleanup|custody|integrity|replay|help|freeze|smoke|audit|accounting|unity|checks?)$/i;
const OPS_METRIC_RE = /^(usd|unity_calls|reserve_reads|gpt2_forwards|allocated|archive_size|drift|prior_stamps|blocked|frozen_files|indexes|mtime_drift|duplicate_removed|jobs_remaining|remote_files_verified|mismatches|replayed|bytes|exit|flags|anthropic_remaining_microdollars|elapsed_s|wall_s|runtime_s|cpu|batches|combined|discovery)$/i;
const OPS_BAD_BOOL_RE = /(?:^|_)(?:ok|pass|passed|valid|clean|verified|intact|consistent)(?:$|_)/i;
const OPS_BAD_VAL_RE = /(?:^|_)(?:exit|exit_code|returncode|fail|failed|failure|failures|error|errors|mismatches|blocked|drift|overlaps|broken|corrupt|leaks?|invalid|violations?|missing|interrupted)(?:$|_)/i;
function hasOperationalIssue(e) {
  if (!e) return false;
  if (e.review_status === "disputed" || e.feasible === false || e.superseded_by || e.corrects_id) return true;
  if (e.evidence_status && e.evidence_status !== "current") return true;
  if (e.review_concerns && Object.values(e.review_concerns).some(v => Array.isArray(v) ? v.length : Boolean(v))) return true;
  if (/(?:fail|error|invalid|abort|disput|reject|broken|corrupt|leak)/i.test(String(e.outcome || ""))) return true;
  for (const [k, v] of Object.entries(e.metrics || {})) {
    if (OPS_BAD_BOOL_RE.test(k) && v === false) return true;
    if (OPS_BAD_VAL_RE.test(k)) {
      if (Array.isArray(v) ? v.length > 0 : (v && typeof v === "object") ? Object.keys(v).length > 0 : (v !== null && v !== undefined && v !== false && v !== 0 && v !== "0" && v !== ""))
        return true;
    }
  }
  return false;
}
function isOperationalRun(e) {
  if (!e || e.key_evidence || e.comparison_group || (e.claims && e.claims.length)
      || (e.hypothesis_ids && e.hypothesis_ids.length) || (e.declared_hypotheses && e.declared_hypotheses.length)
      || (e.questions && e.questions.length) || hasOperationalIssue(e)) return false;
  if (e.result_kind === "check") return true;
  if (e.result_kind === "measurement") return false;
  if (OPS_ID_RE.test(String(e.id || "")) || OPS_ID_RE.test(String(e.original_id || ""))) return true;
  const keys = Object.keys(e.metrics || {});
  return keys.length > 0 && keys.every(k => OPS_METRIC_RE.test(k));
}
function cleanGroupLabel(raw, step) {
  let s = String(raw || "").replace(/^(?:d\d+[-_]|m\d+[-_]|t\d+[-_]|s\d+[-_])+/i, "");
  if (step) s = s.replace(new RegExp(`^(?:step[-_]?)?${step}[-_]?`, "i"), "");
  s = s.replace(/[_-]+/g, " ").trim();
  return s ? s[0].toUpperCase() + s.slice(1) : "";
}
function comparisonLabel(rows) {
  const e = rows[0] || {};
  const split = /^(dev|development|exploration)$/i.test(e.split) ? "" : e.split;
  const bits = [cleanGroupLabel(e.comparison_group, e.step), cleanGroupLabel(e.target, e.step),
    cleanGroupLabel(split, e.step)].filter(Boolean);
  const uniq = [];
  for (const b of bits) if (!uniq.some(u => u.toLowerCase().includes(b.toLowerCase()))) uniq.push(b);
  return uniq.slice(0, 2).join(" · ");
}

function expChoice(id, name, values, current) {
  return values.length ? `<select id="exp-${id}" aria-label="Filter by ${name}"><option value="all">All ${name}</option>
    ${values.map(k => `<option value="${esc(k)}"${current === k ? " selected" : ""}>${esc(k)}</option>`).join("")}</select>` : "";
}

function experimentStep(rows) {
  const first = rows[0], key = first.group_key || "exp:" + first.id;
  const report = !SNAP && XP.experiment_reports?.[key];
  const ref = first.story?.ref || report?.event_ref;
  const step = first.story?.step ?? first.step;
  if (step == null || rows.some(e => e.step !== first.step || e.run !== first.run || e.team !== first.team)) return "";
  const label = `Step ${esc(step)}`;
  return ref && rows.every(e => (e.story?.ref || report?.event_ref) === ref)
    ? `<button class="link exp-step" data-story-step="${esc(ref)}" title="Open in Progress">${label}</button>` : label;
}
function runLabel(e, fallback = true, compact = false) {
  const cfg = e.config || {};
  const name = [...new Set([e.agent || e.model || cfg.model, e.arm || cfg.arm || e.method || cfg.method,
    e.variant || cfg.variant || e.label, !compact && e.is_baseline && "Baseline"].filter(v => typeof v === "string" && v.trim()))];
  return [name.join(" · ") || e.original_id || (fallback && e.id), !compact && e.team && teamName(e.team),
    e.swarm_slot && `Explorer ${e.swarm_slot}, round ${e.swarm_round}`, !compact && e.step && "Step " + e.step,
    !compact && when(e.t), !compact && e.split, typeof e.outcome === "string" && e.outcome].filter(Boolean).join(" · ");
}
function runLine(e) {
  return `<div class="run-line"><button class="link" data-xexp="${esc(e.id)}" title="${esc(e.id)}">${esc(runLabel(e, true, true))}</button> ${expBadgesHtml(e)} ${slideJump("result:"+e.id)}
    <div class="exp-values">${metricStrip(e) || "See the original run for the recorded details."}</div></div>`;
}
function experimentStory(key, {single = false, partial = false, individual = false, rows = [], total = 0} = {}) {
  if (partial) {
    const title = plainOf("expgrp:" + key)?.question;
    return `<div class="exp-subset">${title ? `<h3 class="exp-plain-q">${esc(title)}</h3>` : ""}
      <span class="hint">${rows.length} of ${total} runs match</span> · <button class="link" data-full-group="${esc(rows[0].id)}" data-matches="${esc(JSON.stringify(rows.map(r => r.id)))}">Show full comparison</button>
      ${rows.slice(0,3).map(runLine).join("")}</div>`;
  }
  const cacheKey = (individual ? "exp:" : "expgrp:") + key;
  const reviewed = XP.plain?.items?.[cacheKey]?.review?.pass === true && plainOf(cacheKey);
  const report = !individual && XP.experiment_reports?.[key];
  const verdicts = Object.values(report?.verdicts || {});
  const issue = verdicts.includes("CHANGES") ? "Reviewers requested changes at this step."
    : verdicts.includes("OFF_TRACK") ? "A reviewer questioned this approach." : "";
  const explain = !individual && !SNAP && XP.plain?.model_ok && XP.plain?.review_ok && !XP.plain.busy
    ? `<button class="link" data-plain="${reviewed ? "rewrite" : "refresh"}" data-plain-ms="comparison:${esc(key)}">${reviewed ? "Rewrite summary" : "Write reviewed summary"}</button>` : "";
  let story = "";
  if (reviewed) {
    story = `<h3 class="exp-plain-q">${esc(reviewed.question)}</h3><p class="exp-plain-t">${esc(reviewed.takeaway)}</p>
      ${reviewed.why ? `<p class="exp-plain-t"><strong>What this means</strong> · ${esc(reviewed.why)}</p>` : ""}`;
  } else if (report && (!report.shared || key.startsWith("cg:"))) {
    const context = report.shared ? '<div class="hint">From the report for the whole step</div>' : "";
    story = context + `<div class="exp-plain-q">${esc(report.headline)}</div>`;
  } else if (rows.length && !individual && !single) {
    story = rows.slice(0, 2).map(runLine).join("");
  }
  let body = report?.summary?.trim() || "";
  if (body && !reviewed) {
    const raw = body.replace(/^\*\*(.*?)\*\*/, "$1");
    if (raw === report.headline || raw.startsWith(report.headline + "\n"))
      body = raw.slice(report.headline.length).trim();
  }
  const original = body && !report?.event_ref ? qDrawer("exp-report:"+key, "Read the step report", `<div class="prose">${md(body)}</div>`) : "";
  return story + (issue ? `<p class="exp-review-note">${esc(issue)}</p>` : "") +
    (original || explain ? `<div class="exp-story-actions">${original}${explain}
    ${!SNAP && XP.plain?.items?.[cacheKey]?.has_previous ? `<button class="link" data-previous-summary="${esc(cacheKey)}">Earlier wording</button>` : ""}</div>` : "");
}

function pairedMeasures(rows, {inline=false, total=rows.length, matchedIds=null} = {}) {
  const first = rows[0], metric = first.primary_metric;
  if (!metric || rows.length < 2) return "";
  const limits = first.comparison_limits || {};
  const cache = !inline && XP?.plain?.items?.["expgrp:"+first.group_key];
  const labels = cache?.review?.pass ? cache.plain.labels || [] : [];
  const required = [...new Set([metric, ...Object.keys(limits), ...rows.flatMap(r => r.paired_metrics || []),
    ...labels.filter(l => rows.some(r => r.id === l.result && r.metrics?.[l.metric] === l.value)).map(l => l.metric)])];
  if (!inline && required.length === 1 && cache?.review?.pass && !rows.some(r => r.ranking_unknown)) return "";
  // Older experiments can report paired outcomes without saying which are requirements.
  const unknown = rows.some(r => r.ranking_unknown);
  if (unknown && required.length === 1) {
    const common = Object.keys(first.metrics || {}).filter(k => k !== metric &&
      rows.every(r => Number.isFinite(r.metrics?.[k])));
    // Put similarly named columns side by side. Column order implies no acceptance rule.
    const stem = metric.split("_").slice(0,-1).join("_");
    required.push(...common.sort((a,b) => Number(b.startsWith(stem)) - Number(a.startsWith(stem))
      || Number(/stay|flip|correct|acc|pass/i.test(b)) - Number(/stay|flip|correct|acc|pass/i.test(a))
      || a.localeCompare(b)));
  }
  const visibleCols = required.length > 6 ? required.slice(0, 6) : required;
  const hardCaveat = [
    rows.some(r => r.limit_conflict) ? "The reported requirements disagree. No ranking is possible." : "",
    rows.some(r => r.evidence_status !== "current" || r.review_status !== "reviewed") ?
      "Some results are unresolved or haven’t cleared both reviews." : "",
    !rows.some(r => r.is_baseline && r.review_status === "reviewed" && r.evidence_status === "current") ?
      "No reviewed baseline is shown." : ""
  ].filter(Boolean).join(" ");
  const softCaveat = [
    !rows.some(r => r.limit_conflict) && unknown ? "Compare the measurements together (not all ranking conditions are recorded)." : "",
    total > rows.length ? `Showing ${rows.length} of ${total} methods. Open the comparison for the remaining measurements.` : "",
  ].filter(Boolean).join(" ");
  const label = k => {
    const unit = first.units?.[k] || (k === metric && first.unit);
    return esc(expMetricLabel(k)) + (k === metric && first.denominator ? " out of " + esc(first.denominator) : "") +
      (unit ? " (" + esc(unit) + ")" : "");
  };
  const bound = k => [limits[k]?.min != null && "≥ " + esc(limits[k].min),
                      limits[k]?.max != null && "≤ " + esc(limits[k].max)].filter(Boolean).join(", ") || "—";
  const makeTable = (list, cols) => {
    const headers = cols.map(k => `<th scope="col">${label(k)}</th>`).join("");
    const bars = Object.keys(limits).length ? `<tr><th scope="row">Required</th>${cols.map(k =>
      `<td>${bound(k)}</td>`).join("")}</tr>` : "";
    const rowHtml = r => {
      const role = r.is_baseline ? (/^baseline$/i.test(r.arm) ? "" : " · baseline") : r.comparison_role ? " · " + esc(r.comparison_role) : "";
      const state = r.review_status === "disputed" ? " · Challenged in review" :
        r.review_status === "awaiting" ? " · Awaiting review" :
        r.evidence_status !== "current" || r.review_status !== "reviewed" ? " · check review" :
        r.eligible === false ? " · excluded" : "";
      const hit = matchedIds && matchedIds.has(r.id);
      const name = String(r.arm || r.method || r.agent || r.id).replaceAll("_", " ");
      return `<tr${hit ? ' class="exp-row-match"' : ""}><th scope="row"><button class="link" data-xexp="${esc(r.id)}">${esc(name)}</button>${role}${state}${hit ? ' <span class="exp-match">· match</span>' : ""}</th>${
        cols.map(k => {
          const annotation = labels.find(l => l.result === r.id && l.metric === k && l.value === r.metrics?.[k]);
          const value = Number.isFinite(r.metrics?.[k]) ? fmtExpNum(r.metrics[k]) : "—";
          return `<td>${esc(value)}${annotation ? `<div class="hint">${esc(annotation.label)}</div>` : ""}</td>`;
        }).join("")}</tr>`;
    };
    return `<div class="exp-paired"><table><thead><tr><th scope="col">Method</th>${headers}</tr></thead>
      <tbody>${bars}${list.map(rowHtml).join("")}</tbody></table></div>`;
  };
  const preview = !inline && XP?.comparison_previews?.[first.group_key];
  let previewRows = preview && preview.map(id => rows.find(r => r.id === id)).filter(Boolean);
  if (matchedIds && matchedIds.size) {
    const matchedInRows = rows.filter(r => matchedIds.has(r.id));
    if (matchedInRows.length) {
      const baseRows = rows.filter(r => r.is_baseline);
      const seed = previewRows?.length ? previewRows : rows.slice(0, 6);
      const merged = [];
      for (const r of [...matchedInRows, ...baseRows, ...seed]) {
        if (!merged.some(x => x.id === r.id)) merged.push(r);
        if (merged.length >= Math.max(6, matchedInRows.length + baseRows.length)) break;
      }
      previewRows = merged;
    }
  }
  const selected = previewRows?.length && previewRows.length < rows.length;
  const truncatedCols = required.length > visibleCols.length;
  return (hardCaveat ? `<p class="exp-review-note">${esc(hardCaveat)}</p>` : "") +
    (softCaveat ? `<p class="hint">${esc(softCaveat)}</p>` : "") +
    (selected ? `<p class="hint">Selected measurements · ${previewRows.length} of ${rows.length} methods</p>${makeTable(previewRows, visibleCols)}` : "") +
    (!inline && (rows.length > 6 || truncatedCols) ?
      (selected ? "" : makeTable(rows.slice(0, 6), visibleCols)) +
      qDrawer("paired:"+first.group_key, truncatedCols ? `Inspect all ${required.length} metrics across ${rows.length} methods` : `Inspect measurements for ${rows.length} methods`, makeTable(rows, required))
      : makeTable(rows, visibleCols));
}
function comparisonBar() {
  const p = XP.plain, q = p?.comparisons;
  if (!q || SNAP || p.busy) return "";
  const total = q.ready + q.recent + q.older;
  if (!total) return "";
  return `<div class="exp-toolbar">
    <span class="hint">${q.ready} of ${total} groups have reviewed summaries</span>
    ${q.recent && p.model_ok && p.review_ok ? `<button class="tool" data-plain="refresh" data-plain-ms="comparisons:recent">Summarize recent &amp; key comparisons (${q.recent})</button>` : ""}
    ${q.older && p.model_ok && p.review_ok ? `<button class="tool" data-plain="refresh" data-plain-ms="comparisons:older">Summarize next ${Math.min(q.older,20)} older comparisons (${q.older} remaining)</button>` : ""}
    ${!p.model_ok || !p.review_ok ? `<span class="hint">Choose an available writer and reviewer under Research summaries.</span>` : ""}
    ${p.last_error ? `<span class="busy err">${esc(p.last_error)}</span>` : ""}
  </div>`;
}
function explainButton(id, scope = "run") {
  return SNAP ? "" : `<button type="button" class="link exp-explain" data-explain-exp="${esc(id)}"
    data-explain-scope="${scope}" title="Ask the Research Advisor in a new conversation">Explain this experiment</button>`;
}
function browseExperiments(scope = "") {
  clearTimeout(xpExpQueryTimer);
  xpExpScope = scope;
  xpExpFocus = null; xpExpPinned = ""; xpExpQuery = ""; xpExpLimit = 30;
  xpExpKind = xpExpHyp = xpExpFilter = xpExpMode = xpExpMs = xpExpTeam = "all";
  xpExpOps = false;
  xpStart = true;
  if (!inStoryExperiments()) return showStory("experiments");
  renderExplorer();
  loadExplorer(true);
}
function experimentScopeTitle() {
  if (!xpExpScope) return "Experiments";
  if (xpExpScope === "unassigned") return "Outside the Story";
  for (const section of xpExpMeta?.sections || []) {
    if (section.key === xpExpScope) return section.title;
    const ch = section.chapters.find(c => c.key === xpExpScope);
    if (ch) return ch.title;
  }
  return "Chapter no longer available";
}
function experimentNav(previousIndex) {
  const sections = xpExpMeta?.sections || [];
  if (!sections.length && !xpExpScope) return "";
  const link = (key, title, date = "") => `<button class="xi${key === xpExpScope ? " sel" : ""}" data-exp-scope="${esc(key)}"
    ${key === xpExpScope ? 'aria-current="page"' : ""}><span class="xt">${esc(title)}</span>${date ? `<span class="xs">${date}</span>` : ""}</button>`;
  const expanded = new Map([...previousIndex?.querySelectorAll(".tl-era-head") || []].map(head =>
    [head.querySelector("[data-exp-scope]").dataset.expScope, head.querySelector(".tl-toggle").getAttribute("aria-expanded") === "true"]));
  return link("", "All experiments") + sections.map((section, i) => {
    const items = section.chapters.map(ch => link(ch.key, ch.title, tlRange([{t:ch.start},{t:ch.end}]))).join("");
    if (section.key.startsWith("arc:") && section.chapters.length === 1) return items;
    const open = expanded.get(section.key) ?? (section.key === xpExpScope || section.chapters.some(c => c.key === xpExpScope));
    const id = "exp-chapters-" + i;
    return `<div class="tl-era"><div class="tl-era-head">
      <button class="tl-toggle" aria-expanded="${open}" aria-controls="${id}" aria-label="Chapters in ${esc(section.title)}"></button>
      ${link(section.key, section.title)}</div>
      <div class="tl-chapters" id="${id}"${open ? "" : " hidden"}>${items}</div></div>`;
  }).join("") + (xpExpMeta?.unassigned ? link("unassigned", "Outside the Story") : "");
}
function experimentsHtml() {
  if (xpExpMeta && xpExpMeta.scope !== xpExpScope) return '<p class="hint" role="status">Loading experiments…</p>';
  const all = XP.experiments || [];
  const useMeta = !!(xpExpMeta && xpExpMeta.facets && xpExpMeta.loaded_ref === all);
  const fc = useMeta ? xpExpMeta.facets : null;
  xpExpCompare = xpExpCompare.filter(id => all.some(e => e.id === id));
  const hyps = new Map((XP.hypotheses || []).map(h => [h.id, h]));
  const hypText = id => [hyps.get(id)?.statement, hyps.get(id)?.status].filter(Boolean).join(" · ");
  const groupKey = e => e.group_key || "exp:" + e.id;
  const complete = new Map();
  for (const e of all) complete.set(groupKey(e), (complete.get(groupKey(e)) || 0) + 1);
  if (useMeta && xpExpMeta.group_totals) {
    for (const [k, tot] of xpExpMeta.group_totals.entries()) complete.set(k, Math.max(complete.get(k) || 0, tot));
  }
  const totalAll = fc ? fc.total_all : all.length;
  const keyN = fc ? fc.key_count : all.filter(e => e.key_evidence).length;
  const preregN = fc ? fc.prereg_count : all.filter(e => e.preregistered).length;
  const unlinkedN = fc ? fc.unlinked_count : all.filter(e => !(e.claims || []).length).length;
  const modes = fc ? (fc.modes || []) : [...new Set(all.map(e => e.mode).filter(Boolean))].sort();
  const mss = fc ? (fc.milestones || []) : [...new Set(all.map(e => e.milestone).filter(Boolean))].sort();
  const teams = fc ? (fc.teams || []) : [...new Set(all.map(e => e.team).filter(Boolean))].sort();
  const hypChoices = fc ? (fc.hypotheses || []) : [...new Set(all.flatMap(e => e.hypothesis_ids || []))].sort();
  const kindChoices = fc ? (fc.kinds || []) : ["scout","test","build"].filter(k => all.some(e => e.directive_kind === k));
  const q = xpExpQuery.trim().toLowerCase();
  const serverSearched = !!(useMeta && q && xpExpMeta.query === q);
  const scopedMatches = all.filter(e => {
    if (xpExpFilter === "key" && !e.key_evidence) return false;
    if (xpExpKind !== "all" && xpExpKind !== e.directive_kind) return false;
    if (xpExpHyp !== "all" && !e.hypothesis_ids?.includes(xpExpHyp)) return false;
    if (xpExpFilter === "prereg" && !e.preregistered) return false;
    if (xpExpFilter.startsWith("reg-") && e.registration_state !== xpExpFilter.slice(4)) return false;
    if (xpExpFilter === "scouting" && e.questions?.length && e.directive_kind !== "scout") return false;
    if (xpExpFilter === "unlinked" && (e.claims || []).length) return false;
    if (xpExpMode !== "all" && (e.mode || "") !== xpExpMode) return false;
    if (xpExpMs !== "all" && (e.milestone || "") !== xpExpMs) return false;
    if (xpExpTeam !== "all" && (e.team || "") !== xpExpTeam) return false;
    return true;
  });
  let searchMatched = new Set(), baseMatches = scopedMatches;
  if (q && serverSearched) {
    searchMatched = new Set(xpExpMeta.matched_ids || []);
    // Server already expanded matched cg: comparisons to complete groups (including baseline & siblings).
    baseMatches = all;
  } else if (q) {
    const matchedCg = new Set();
    for (const e of scopedMatches) {
      const gk = groupKey(e);
      const hay = JSON.stringify([e, XP.experiment_reports?.[gk], (e.hypothesis_ids || []).map(hypText),
        (e.claims || []).map(c => plainOf("cl:" + c.id)), plainOf("expgrp:" + gk), plainOf("exp:" + e.id)]).toLowerCase();
      if (hay.includes(q)) {
        searchMatched.add(e.id);
        if (gk.startsWith("cg:")) matchedCg.add(gk);
      }
    }
    baseMatches = all.filter(e => searchMatched.has(e.id) || (matchedCg.size && matchedCg.has(groupKey(e))));
  }
  const opsCount = fc ? fc.ops_count : all.filter(isOperationalRun).length;
  const focusIsOp = xpExpFocus && isOperationalRun(all.find(e => e.id === xpExpFocus));
  const hideOps = !xpExpOps && !focusIsOp && opsCount > 0;
  const sciMatches = hideOps ? baseMatches.filter(e => !isOperationalRun(e)) : baseMatches;
  const opsHidden = useMeta && xpExpMeta.hidden_ops ? xpExpMeta.hidden_ops : (hideOps ? baseMatches.length - sciMatches.length : 0);
  const filtered = (sciMatches.length || !opsHidden) ? sciMatches : baseMatches;
  const list = sortExperiments(filtered);
  const cmpHint = xpExpCompare.length === 0 ? "Select two records to inspect their differences"
    : xpExpCompare.length === 1 ? `1 selected (${xpExpCompare[0]}) — check 1 more to compare`
    : `Comparing 2 runs`;
  const summary = comparisonBar();
  const active = [!["all", "key"].includes(xpExpFilter) && ({
    prereg:"Verified pre-registration", scouting:"Scouting or no question", unlinked:"Not linked to a claim"
  }[xpExpFilter] || regLabels[xpExpFilter.slice(4)]), xpExpMs, xpExpTeam === "all" ? "" : teamName(xpExpTeam),
    xpExpHyp, xpExpMode, xpExpKind, xpExpOps && "Operational checks"].filter(v => v && v !== "all");
  const toggle = (name, label) => `<button type="button" class="link exp-toggle" data-exp-toggle="${name}"
    aria-expanded="${xpOpen.has(name)}" aria-controls="${name}">${label}</button>`;
  const toolbar = `<h2 class="xh">${esc(experimentScopeTitle())}${summary ? toggle("exp-summaries", "Summaries") : ""}</h2>
  ${summary ? `<div id="exp-summaries" class="exp-extra${xpOpen.has("exp-summaries") ? " show" : ""}">${summary}</div>` : ""}
  <div class="exp-toolbar">
    <div class="exp-filters">
      <button class="quiet${xpExpFilter === "all" ? " on" : ""}" data-expf="all">All (${totalAll - (hideOps ? opsCount : 0)})</button>
      <button class="quiet${xpExpFilter === "key" ? " on" : ""}" data-expf="key">Key evidence (${keyN})</button>
      ${toggle("exp-filters", active.length ? `Filters (${active.length})` : "Filters")}
    </div>
    <div class="exp-view-seg" role="group" aria-label="Experiment view">
      <button type="button" class="quiet${xpExpView === "cards" ? " on" : ""}" data-expv="cards">Cards</button>
      <button type="button" class="quiet${xpExpView === "table" ? " on" : ""}" data-expv="table">Table</button>
    </div>
  </div>
  <div id="exp-filters" class="exp-extra${xpOpen.has("exp-filters") ? " show" : ""}">
    <div class="exp-filters">
      <button class="quiet${xpExpFilter === "prereg" ? " on" : ""}" data-expf="prereg">Verified pre-registration (${preregN})</button>
      ${Object.entries(regLabels).map(([key,label]) => {
        const n = fc ? (fc.reg_counts?.[key] || 0) : all.filter(e => e.registration_state === key).length;
        return n ? `<button class="quiet${xpExpFilter==="reg-"+key ? " on" : ""}" data-expf="reg-${key}">${label} (${n})</button>` : "";
      }).join("")}
      <button class="quiet${xpExpFilter === "scouting" ? " on" : ""}" data-expf="scouting">Scouting or no question</button>
      <button class="quiet${xpExpFilter === "unlinked" ? " on" : ""}" data-expf="unlinked">Not yet linked to a claim (${unlinkedN})</button>
      ${opsCount ? `<button class="quiet${xpExpOps ? " on" : ""}" data-exp-ops>Operational checks (${opsCount})</button>` : ""}
    </div>
    <div class="exp-controls">
    ${modes.length ? `<select id="exp-mode" aria-label="Filter by mode"><option value="all">All modes</option>${modes.map(m => `<option value="${esc(m)}"${xpExpMode === m ? " selected" : ""}>${esc(m)}</option>`).join("")}</select>` : ""}
    ${mss.length > 1 ? `<select id="exp-ms" aria-label="Filter by milestone"><option value="all">All milestones</option>${mss.map(m => `<option value="${esc(m)}"${xpExpMs === m ? " selected" : ""}>${esc(m)}</option>`).join("")}</select>` : ""}
    ${teams.length > 1 ? `<select id="exp-team" aria-label="Filter by team"><option value="all">All teams</option>${teams.map(t => `<option value="${esc(t)}"${xpExpTeam === t ? " selected" : ""}>${esc(teamName(t))}</option>`).join("")}</select>` : ""}
    ${expChoice("hyp", "hypotheses", hypChoices, xpExpHyp)}
    ${expChoice("kind", "kinds", kindChoices, xpExpKind)}
    </div>
  </div>
  ${active.length ? `<div class="exp-applied">${esc(active.join(" · "))} <button type="button" class="link" data-exp-clear>Clear filters</button></div>` : ""}
  <div class="exp-controls">
    <input type="search" id="exp-q" placeholder="Search experiments" value="${esc(xpExpQuery)}" aria-label="Filter experiments">
    ${opsHidden && sciMatches.length ? `<span class="hint">Hiding ${opsHidden} operational check${opsHidden === 1 ? "" : "s"} · <button type="button" class="link" data-exp-ops>Show</button></span>` : ""}
    ${xpExpView === "table" ? `<span class="hint exp-cmp-hint" role="status">${esc(cmpHint)}</span>` : ""}
  </div>`;
  const drawer = xpExpView === "table" ? expCompareDrawerHtml(all) : "";
  if (!list.length) return `${toolbar}${drawer}<p class="hint">No experiments match here.</p>`;
  if (xpExpView === "table") {
    const mcols = numericMetricCols(list);
    const arrow = (col) => xpExpSort.col === col ? (xpExpSort.dir === "asc" ? " ▲" : " ▼") : "";
    const thSort = (col, lbl) => `<th><button type="button" class="exp-sort${xpExpSort.col === col ? " on" : ""}" data-expsort="${esc(col)}">${esc(lbl)}${arrow(col)}</button></th>`;
    const body = list.map(e => {
      const checked = xpExpCompare.includes(e.id);
      const linked = (e.claims || []).map(c => `<button class="link" data-xclaim="${esc(c.id)}">${pill("cs-" + c.status, c.id)}</button>`).join(" ");
      const badges = expBadgesHtml(e);
      return `<tr class="${e.superseded_by ? "exp-row-sup" : ""}${checked ? " exp-row-sel" : ""}" data-exp="${esc(e.id)}">
        <td class="exp-td-chk"><input type="checkbox" data-exp-cmp="${esc(e.id)}"${checked ? " checked" : ""} aria-label="Compare ${esc(e.id)}"></td>
        <td><div class="exp-td-id"><code title="${esc(e.id)}">${esc(e.original_id || e.id)}</code>${badges ? `<div class="exp-td-badges">${badges}</div>` : ""}</div></td>
        <td>${expContext(e) || "—"}</td>
        <td>${e.milestone ? `<button class="link" data-xsel="${esc(e.milestone)}">${esc(e.milestone)}</button>` : "—"}</td>
        <td class="exp-td-num">${[e.team && esc(teamName(e.team)), experimentStep([e])].filter(Boolean).join(", ") || "—"}</td>
        <td class="exp-td-num">${e.seed !== null && e.seed !== undefined && e.seed !== "" ? esc(String(e.seed)) : "—"}</td>
        ${mcols.map(k => `<td class="exp-td-num">${esc(fmtExpNum(expNum((e.metrics || {})[k])))}</td>`).join("")}
        <td>${linked || `<span class="hint">—</span>`}</td>
        <td class="exp-td-acts">
          ${e.commit ? `<button class="src" data-preview-commit="${esc(e.commit)}" title="Commit ${esc(e.commit)}">${esc(String(e.commit).slice(0, 7))}</button>` : ""}
          <button type="button" class="quiet" data-code="experiment" data-codeid="${esc(e.id)}">Code</button>
          <button type="button" class="quiet" data-viz="experiment" data-vizid="${esc(e.id)}">Visualize</button>
        </td>
      </tr>`;
    }).join("");
    return `${toolbar}${drawer}<div class="exp-table-wrap"><table class="exp-table">
      <thead><tr><th class="exp-td-chk">Inspect</th>${thSort("id", "ID")}${thSort("mode", "Mode")}${thSort("milestone", "Milestone")}${thSort("step", "Team / Step")}${thSort("seed", "Seed")}${mcols.map(k => thSort("m:" + k, k)).join("")}<th>Claims</th><th>Actions</th></tr></thead>
      <tbody>${body}</tbody></table></div>`;
  }
  function card(e, showStep = true) {
    const single = complete.get(groupKey(e)) === 1;
    const label = runLabel(e, !single, true);
    const declHyps = e.declared_hypotheses || [];
    const linked = (e.claims || []).map(c => {
      const gist = plainOf("cl:" + c.id)?.gist || c.statement || c.id;
      return `<div class="exp-inf-row">${pill("cs-" + c.status, CL_STATUS[c.status] || c.status)} <button class="link" data-xclaim="${esc(c.id)}">${esc(gist)}</button>${c.shows ? `<div class="hint exp-inf-shows">${esc(c.shows)}</div>` : ""}</div>`;
    }).join("");
    const citations = (e.planner_citations || []).map(c => {
      const h = hyps.get(c.id);
      const stPill = h ? pill("hyp-" + h.status, HYP_STATUS[h.status] || h.status) : "";
      const stmt = h?.statement ? ` <span class="exp-inf-stmt">${esc(h.statement)}</span>` : "";
      return `<div class="exp-inf-row">${stPill} <button class="link" data-xhyp="${esc(c.id)}" data-revision="${esc(c.eid || "")}">${c.retrospective ? "Retrospective link to" : "Cited by"} ${esc(c.id)}${c.checkpoint != null ? " at c" + esc(c.checkpoint) : ""}</button>${stmt}</div>`;
    }).join("");
    const imgs = (e.artifacts || []).filter(a => a.image && a.exists).slice(0, 3)
      .map(a => `<img class="thumb" alt="" src="${esc(fileUrl(SEL, a.path))}" data-preview-file="${esc(a.path)}">`).join("");
    const files = (e.artifacts || []).filter(a => !a.image)
      .map(a => `<button class="src" data-preview-file="${esc(a.path)}" title="${esc(a.path)}">${esc(a.path.split("/").pop())}</button>`).join("");
    const badges = expBadgesHtml(e);
    const predItems = [
      e.hypothesis ? `<div><strong>Hypothesis:</strong> ${esc(e.hypothesis)}</div>` : "",
      e.expected ? `<div><strong>${e.mode === "exploration" ? "Expected (informal):" : "Expected:"}</strong> ${esc(e.expected)}</div>` : "",
      ...declHyps.map(id => {
        const h = hyps.get(id);
        return `<div class="exp-hyp-row"><button class="src" data-xhyp="${esc(id)}">Tested ${esc(id)}</button>${h?.statement ? ` <span>${esc(h.statement)}</span>` : ""}</div>`;
      }),
      e.mode === "confirmation" && !e.preregistered ? `<div class="hint">${regLabels[e.registration_state] || "Registration timing unverified"}</div>` : "",
    ].filter(Boolean);
    const predCol = predItems.length
      ? `<div><span class="poe-lbl">${e.mode === "exploration" ? "At launch" : "Predicted"}</span>${predItems.join("")}</div>`
      : "";
    const mHtml = metricStrip(e);
    const showAgentNote = e.notes;
    const obsFallback = !mHtml && !showAgentNote
      ? `<div class="hint">${e.metrics_text ? "See the recorded measurements below." : "No metrics recorded."}</div>` : "";
    const obsCol = (mHtml || showAgentNote || obsFallback)
      ? `<div><span class="poe-lbl">Observed</span>
          ${mHtml ? `<div class="exp-values">${mHtml}</div>` : ""}
          ${showAgentNote ? `<div class="exp-agent-note"><span class="exp-note-lbl">Agent note:</span> ${esc(e.notes)}</div>` : ""}
          ${obsFallback}
        </div>`
      : "";
    const poeHtml = (predCol || obsCol)
      ? `<div class="poe-cols exp-poe${predCol && obsCol ? "" : " exp-poe-single"}">${predCol}${obsCol}</div>`
      : "";
    const techObj = {metrics: e.metrics ?? e.raw_metrics ?? null, notes: e.notes || undefined, command: e.command, seed: e.seed, config: e.config, commit: e.commit, run: e.run, comparison_group: e.comparison_group, dataset: e.dataset, split: e.split, target: e.target, budget: e.budget, constraints: e.constraints, artifacts: e.artifacts};
    return `<article class="exp-card${e.superseded_by ? " exp-card-sup" : ""}" data-exp="${esc(e.id)}">
      <div class="exp-h">
        ${xpTrail.at(-1)?.matches?.has(e.id) ? '<span class="exp-match">Matched your filters</span>'
          : (q && searchMatched.has(e.id) ? '<span class="exp-match">Matched search</span>' : "")}
        ${showStep ? experimentStep([e]) : ""}
        ${label ? `<strong>${esc(label)}</strong>` : ""}
        ${badges}
        ${slideJump("result:"+e.id)}
      </div>
      ${!plainOf("exp:"+e.id) && (!single || !plainOf("expgrp:"+groupKey(e))) ?
        `<div class="exp-values">${mHtml || (single && XP.experiment_reports?.[groupKey(e)] ? "" : "This run has no reviewed summary yet.")}</div>` : ""}
      ${e.review_status === "disputed" ? reviewConcernHtml(e.review_concerns) : ""}
      ${single ? experimentStory(groupKey(e), {single,rows:[e]}) : experimentStory(e.id, {individual:true})}
      ${explainButton(e.id)}
      ${adviceLink("exp-" + e.id)}${(e.questions || []).map(id => {
        const q = XP.questions.find(q => q.id === id && !q.suspended);
        return q ? `<button class="link" data-xquestion="${esc(id)}">${esc(qTitle(q))}</button>` : "";
      }).join(" ")}
      <details class="exp-details" data-open="run:${esc(e.id)}"${xpOpen.has("run:"+e.id) ? " open" : ""}>
      <summary>Run details and original evidence</summary>
      <div class="exp-meta">
        ${[e.split && esc(e.split), e.team && esc(teamName(e.team)), e.step && "Step " + esc(e.step), expContext(e), esc(when(e.t))].filter(Boolean).join(" · ")}
        <code>${esc(e.id)}</code>
        <button type="button" class="quiet" data-code="experiment" data-codeid="${esc(e.id)}">Code</button>
        <button type="button" class="quiet" data-viz="experiment" data-vizid="${esc(e.id)}">Visualize</button>
        ${e.milestone ? `<button class="link" data-xsel="${esc(e.milestone)}">${esc([e.milestone,e.milestone_title].filter(Boolean).join(" · "))}</button>` : ""}
        ${e.seed != null && e.seed !== "" ? `<span class="hint">Seed ${esc(e.seed)}</span>` : ""}
        ${e.commit ? `<button class="src" data-preview-commit="${esc(e.commit)}">commit ${esc(String(e.commit).slice(0, 7))}</button>` : ""}</div>
      ${poeHtml}
      ${linked || citations ? `<div class="exp-informed"><div class="poe-lbl">Later informed</div>${citations}${linked}</div>` : ""}
      <details><summary>Command, files and raw metrics</summary>
      <pre>${esc(JSON.stringify(techObj, null, 2))}</pre>
      ${files ? `<div class="exp-meta"><span class="lbl">Artifacts:</span> ${files}</div>` : ""}
      ${imgs ? `<div class="exp-imgs">${imgs}</div>` : ""}
      </details></details>
    </article>`;
  }
  const groups = new Map();
  for (const e of list) {
    const key = groupKey(e);
    if (!groups.has(key)) groups.set(key, []);
    groups.get(key).push(e);
  }
  if (xpExpFocus) {
    const pos = [...groups.values()].findIndex(rows => rows.some(e => e.id === xpExpFocus));
    if (pos >= 0) {
      xpExpLimit = Math.max(xpExpLimit, pos + 1);
      if (!xpGroupFocus) xpOpen.add("group:" + [...groups.keys()][pos]);
    }
  }
  function renderComparisonGroup(key, rows, {nested = false} = {}) {
    const e = rows[0], total = complete.get(key);
    if (total === 1 && !nested) return card(e);
    const open = xpOpen.has("group:" + key), comparison = key.startsWith("cg:");
    const title = comparison ? comparisonLabel(rows) || "Comparison" : "";
    const counts = [];
    const remaining = open && rows.length === total && !SNAP && XP.plain?.model_ok && XP.plain?.review_ok && !XP.plain?.busy ? rows.filter(r => !plainOf("exp:" + r.id)).length : 0;
    for (const [status, label] of [["corrected", "corrected"], ["withdrawn", "withdrawn"], ["ambiguous", "with duplicate IDs"]]) {
      const count = rows.filter(r => r.evidence_status === status).length;
      if (count) counts.push(`${count} ${label}`);
    }
    const reviewed = XP.plain?.items?.["expgrp:" + key]?.review?.pass === true && plainOf("expgrp:" + key);
    const showStory = !nested || reviewed || rows.length !== total;
    const matchCount = q && comparison ? rows.filter(r => searchMatched.has(r.id)).length : 0;
    const matchBanner = matchCount && matchCount < rows.length
      ? `<p class="hint"><span class="exp-match">${matchCount} of ${rows.length} methods matched your search</span> · full comparison kept for context.</p>` : "";
    const step = nested ? "" : experimentStep(rows);
    const inner = `<div class="exp-h hint">${step}
       ${title ? `<strong>${esc(title)}</strong>` : ""}</div>
      ${matchBanner}
      ${showStory ? experimentStory(key, {partial:rows.length !== total, rows, total}) : ""}
      ${comparison && rows.length === total ? pairedMeasures(rows, {matchedIds: q ? searchMatched : null}) : ""}
      ${counts.length ? `<div class="hint">${counts.join(" · ")}</div>` : ""}
      <button type="button" class="link" data-exp-group="${esc(key)}" aria-expanded="${open}">${open ? "Hide" : "View"} experiments (${rows.length})</button>
      ${!nested || open ? explainButton(e.id, "comparison") : ""}
      ${remaining ? `<button class="quiet" data-plain="refresh" data-plain-ms="runs:${esc(key)}">Summarize individual runs (${Math.min(remaining,20)})</button>` : ""}
      ${open ? rows.map(r => card(r, !nested && !step)).join("") : ""}`;
    return nested
      ? `<section class="exp-sub-cmp exp-group" data-comparison-key="${esc(key)}" data-representative="${esc(e.id)}">${inner}</section>`
      : `<article class="exp-card exp-group" data-comparison-key="${esc(key)}">${inner}</article>`;
  }
  // Only group tests that share a step. Their tables and rankings stay separate.
  const entries = [...groups].slice(0, xpExpLimit);
  const stepBuckets = new Map();
  const bucketKey = (key, rows) => {
    const e = rows[0];
    return key.startsWith("cg:") && e?.step != null && rows.every(r => r.step === e.step && r.team === e.team && r.run === e.run) ? `${e.run || ""}:${e.team || ""}:${e.step}` : "";
  };
  for (const [key, rows] of entries) {
    const bk = bucketKey(key, rows);
    if (bk) {
      if (!stepBuckets.has(bk)) stepBuckets.set(bk, []);
      stepBuckets.get(bk).push([key, rows]);
    }
  }
  const seenBuckets = new Set();
  const cards = [];
  for (const [key, rows] of entries) {
    const bk = bucketKey(key, rows);
    const bundled = bk && stepBuckets.get(bk);
    if (bundled && bundled.length >= 2) {
      if (seenBuckets.has(bk)) continue;
      seenBuckets.add(bk);
      const first = bundled[0][1][0];
      const sharedReport = bundled.map(([k]) => XP.experiment_reports?.[k]).find(r => r?.headline);
      cards.push(`<article class="exp-card exp-step-group" data-step-group="${esc(bk)}">
        <div class="exp-h hint">${experimentStep(bundled.flatMap(([,rs]) => rs))}${explainButton(first.id, "step")}</div>
        ${sharedReport?.headline ? `<h3 class="exp-plain-q">${esc(sharedReport.headline)}</h3>` : ""}
        ${bundled.map(([k, rs]) => renderComparisonGroup(k, rs, {nested: true})).join("")}
      </article>`);
    } else {
      cards.push(renderComparisonGroup(key, rows));
    }
  }
  const moreGroups = useMeta
    ? (xpExpMeta.has_more ? Math.max(1, (xpExpMeta.total_groups || 0) - Math.min(xpExpMeta.total_groups || 0, xpExpMeta.next_offset || entries.length)) : 0)
    : Math.max(0, groups.size - xpExpLimit);
  return `${toolbar}${drawer}${cards.join("")}` +
    (moreGroups > 0 ? `<button type="button" data-exp-more>Show older (${moreGroups} more)</button>` : "");
}

function capabilitiesHtml() {
  const caps = XP.capabilities || [];
  let h = `<h2 class="xh">Technical capabilities</h2>`;
  if (!caps.length) {
    h += `<p class="prose">Technical capabilities describe the parts of the system that make your scientific objective possible. Each piece separates its stable <strong>Idea</strong> (what it must accomplish) from its evolving <strong>Approach</strong> (current or planned method — ok to leave “Open” early on). Overview Slides uses them as its canonical Act 1 and Act 3 system pieces.</p>`;
    if (!SNAP) h += `<p><button type="button" data-reedit>Outline technical capabilities</button></p>`;
    return h;
  }
  const stCls = (st) => st === "partial" ? "ms-active" : `ms-${st || "planned"}`;
  h += `<p class="hint">Stable conceptual pieces (<strong>Idea</strong>) paired with their living technical implementations (<strong>Approach</strong>), kept current by the planner at checkpoints and mirrored in Overview Slides.</p>`;
  h += caps.map(c => {
    const st = c.status || "planned";
    const msChips = (c.milestones || []).map(mid => XP.milestones.some(m => m.id === mid)
      ? `<button type="button" class="src" data-xsel="${esc(mid)}">${esc(mid)}</button>`
      : `<span class="hint">${esc(mid)}</span>`).join(" ");
    const pend = (c.pending || []).map(p => `<span class="pend">waiting: ${esc(p.do === "capability_approach" ? "approach update" : (CAP_STATUS[p.status] || p.status))}</span>`).join(" ");
    return `<article class="cap-card" data-cap="${esc(c.id)}">
      <div class="cap-h"><span class="mid">${esc(c.id)}</span><strong>${esc(c.name || c.id)}</strong>${pill(stCls(st), CAP_STATUS[st] || st)}${pend}${msChips ? `<span class="cap-ms">${msChips}</span>` : ""}</div>
      ${c.idea ? `<div class="cap-row"><span class="lbl">Idea</span><div>${mdInline(c.idea)}</div></div>` : ""}
      ${c.approach ? `<div class="cap-row"><span class="lbl">Approach</span><div>${mdInline(c.approach)}</div></div>` : ""}
      ${c.success_bar ? `<div class="cap-row"><span class="lbl">Success bar</span><div>${mdInline(c.success_bar)}</div></div>` : ""}
      ${(c.notes || []).length ? `<div class="cap-notes">${md(c.notes.join("\n"))}</div>` : ""}
    </article>`;
  }).join("");
  return h;
}

function hypCardHtml(h) {
  const scopeEl = /^M\d+$/.test(h.scope) && XP.milestones.some(m => m.id === h.scope)
    ? `<button type="button" class="link" data-xsel="${esc(h.scope)}">${esc(h.scope)}</button>`
    : h.scope ? `<span class="hint">${esc(h.scope)}</span>` : "";
  const trs = h.transitions || [];
  const last = h.latest_transition;
  const exps = (h.experiments || []).map(e => e.in_registry
    ? `<button type="button" class="src" data-xexp="${esc(e.id)}" title="${esc(e.metrics_text || "")}">${esc(e.id)}</button>`
    : `<code>${esc(e.id)}</code>`).join(" ");
  const lastHtml = last && (last.prediction || last.observation || (last.interpretation && last.interpretation !== "Opened hypothesis"))
    ? `<div class="hyp-latest">
        ${last.prediction ? `<div><span class="lbl">Planner’s account of the prediction</span> ${mdInline(last.prediction)}</div>` : ""}
        ${last.observation ? `<div><span class="lbl">Observation</span> ${mdInline(last.observation)}</div>` : ""}
        ${last.interpretation ? `<div><span class="lbl">${last.retrospective ? "Historical interpretation" : "Why belief changed"}</span> ${mdInline(last.interpretation)}</div>` : ""}
      </div>` : "";
  const trKey = "hyp-tr:" + h.id;
  const histHtml = trs.length ? `<details class="hyp-hist" data-open="${esc(trKey)}"${xpOpen.has(trKey) ? " open" : ""}>
    <summary>Belief history (${trs.length} updates)</summary>
    <ol class="hyp-tr-list">${[...trs].reverse().map(tr => `<li data-update="${esc(tr.eid || "")}">
      ${tr.statement ? `<p>${esc(tr.statement)}</p>` : ""}
      ${tr.previous_status ? `${esc(tr.previous_status)} → ` : ""}
      <div class="hyp-tr-h">${pill("hyp-" + (tr.status || "active"), HYP_STATUS[tr.status] || tr.status)}
        <span class="hint">${esc([tr.retrospective ? "Reviewed retrospectively" : "", tr.checkpoint != null ? "c" + String(tr.checkpoint).padStart(2, "0") : "", tr.t ? when(tr.t) : ""].filter(Boolean).join(" · "))}</span></div>
      ${(tr.claims || []).map(id => `<button class="src" data-xclaim="${esc(id)}">${esc(id)}</button>`).join(" ")}
      ${(tr.findings || []).map(id => `<button class="src" data-xfinding="${esc(id)}">${esc(id)}</button>`).join(" ")}
      ${tr.prediction ? `<div class="hyp-tr-line"><strong>Planner’s account of the prediction</strong> ${mdInline(tr.prediction)}</div>` : ""}
      ${tr.observation ? `<div class="hyp-tr-line"><strong>Observed:</strong> ${mdInline(tr.observation)}</div>` : ""}
      ${tr.interpretation ? `<div class="hyp-tr-line">${mdInline(tr.interpretation)}</div>` : ""}
      ${(tr.evidence_ids || []).map(id => {
        const evidence = (h.experiments || []).find(e => e.id === id) || {};
        const a = evidence.assignment;
        return `<div class="hyp-tr-ev"><button class="src" data-xexp="${esc(id)}">${esc(id)}</button>
          ${evidence.evidence_status !== "current" ? esc(evidence.evidence_status || "") : ""}
          ${esc(evidence.metrics_text || "")}${assignmentHtml(a)}
          ${Object.values(evidence.objections || {}).flat().map(x => `<p>Review · ${esc(x)}</p>`).join("")}</div>`;
      }).join("")}
      ${tr.next_test ? `<div>Next test · ${esc(tr.next_test)}</div>` : ""}
    </li>`).join("")}</ol></details>` : "";
  return `<article class="hyp-card hyp-st-${esc(h.status)}" data-hyp="${esc(h.id)}">
    <div class="hyp-h"><code>${esc([h.id, ...(h.aliases || [])].join(" / "))}</code>${pill("hyp-" + h.status, HYP_STATUS[h.status] || h.status)}${scopeEl}</div>
    <div class="hyp-stmt">${mdInline(h.statement)}</div>
    ${h.next_test && ["active","weakened","favored"].includes(h.status) && (!last || !last.observation && !last.interpretation || last.next_test === h.next_test && last.previous_test !== h.next_test) ? `<div class="exp-meta"><span class="lbl">Next distinguishing test:</span> ${mdInline(h.next_test)}</div>` : ""}
    ${lastHtml}
    ${(h.experiments || []).length > 3 ? qDrawer("hyp-runs:"+h.id, `Linked experiments (${h.experiments.length})`, exps) : exps}
    ${histHtml}
  </article>`;
}
function hypothesesHtml() {
  const all = XP.hypotheses || [];
  let h = `<h2 class="xh">Hypotheses &amp; dead ends</h2>`;
  if (!all.length) {
    return h + `<p class="hint">No durable hypotheses recorded yet. The planner logs competing explanations and belief updates to <code>research/hypotheses.jsonl</code> via <code>HYPOTHESIS_SET</code> and <code>HYPOTHESIS_STATUS</code> at checkpoints.</p>`;
  }
  const historical = all.filter(x => x.latest_transition?.retrospective);
  const current = all.filter(x => !x.latest_transition?.retrospective);
  const live = current.filter(x => ["favored", "active", "weakened"].includes(x.status));
  const inconclusive = current.filter(x => x.status === "inconclusive");
  const closed = current.filter(x => ["falsified","abandoned"].includes(x.status));
  const recent = current.filter(x => x.latest_transition).sort((a,b) => (b.latest_transition.t || 0) - (a.latest_transition.t || 0))[0];
  if (recent) h += `<p>Latest change · <button class="link" data-xhyp="${esc(recent.id)}" data-revision="${esc(recent.latest_transition.eid || "")}">${esc(recent.id)} · ${esc(HYP_STATUS[recent.status])}</button> ${mdInline(recent.latest_transition.interpretation || recent.statement)}</p>`;
  if (inconclusive.length) h += "<h3>Inconclusive</h3>" + inconclusive.map(hypCardHtml).join("");
  if (live.length) {
    h += `<h3>Active &amp; contending (${live.length})</h3>` + live.map(hypCardHtml).join("");
  } else {
    h += `<p class="hint">No active hypotheses right now.</p>`;
  }
  if (closed.length) {
    const counts = ["falsified", "inconclusive", "abandoned"]
      .map(st => { const n = closed.filter(x => x.status === st).length; return n ? `${n} ${st}` : ""; })
      .filter(Boolean).join(" · ");
    const ck = "hyp-closed";
    h += `<details class="hyp-closed" data-open="${ck}"${xpOpen.has(ck) ? " open" : ""}>
      <summary>Ruled out &amp; closed (${closed.length}${counts ? ` — ${counts}` : ""})</summary>
      ${closed.map(hypCardHtml).join("")}
    </details>`;
  }
  if (historical.length) {
    h += `<h3>Historical review (${historical.length})</h3>
      <p class="hint">Reconstructed from earlier evidence. Dates show when the evidence was reviewed.</p>`
      + historical.map(hypCardHtml).join("");
  }
  return h;
}
function findingProvChips(prov) {
  if (!prov) return "";
  const out = [];
  const ms = prov.mode_summary || "unknown";
  if (ms === "confirmation") {
    out.push(`<span class="prov-chip prov-conf" tabindex="0" data-tip="Every linked experiment ran in confirmation mode." data-tip-title="Confirmation evidence">Confirmation</span>`);
  } else if (ms === "exploration") {
    out.push(`<span class="prov-chip prov-dev" tabindex="0" data-tip="Every linked experiment ran in exploration / development mode." data-tip-title="Development evidence">Development</span>`);
  } else if (ms === "mixed") {
    out.push(`<span class="prov-chip prov-mixed" tabindex="0" data-tip="Backing claims combine exploration and confirmation results." data-tip-title="Mixed provenance">Mixed mode</span>`);
  } else {
    const tip = (prov.linked_results || []).length
      ? "At least one linked result lacks a unique research mode (exploration vs confirmation)."
      : "No linked experiment row directly recorded a research mode.";
    out.push(`<span class="prov-chip prov-unk" tabindex="0" data-tip="${esc(tip)}" data-tip-title="Mode unknown">Mode unknown</span>`);
  }
  if ((prov.shared_results || []).length) {
    const ids = prov.shared_results.map(s => s.id).join(", ");
    out.push(`<span class="prov-chip prov-warn" tabindex="0" data-tip="Multiple backing claims cite the same result (${esc(ids)}). Count this as one observation, not independent replication." data-tip-title="Shared result">Shared result · 1 obs</span>`);
  }
  if ((prov.superseded_results || []).length) {
    const pairs = prov.superseded_results.map(s => `${s.id} → ${s.by}`).join("; ");
    out.push(`<span class="prov-chip prov-unk" tabindex="0" data-tip="A cited result has a later correction or clarification: ${esc(pairs)}." data-tip-title="Superseded result">Superseded result</span>`);
  }
  if ((prov.missing_result_claims || []).length && (prov.linked_results || []).length) {
    out.push(`<span class="prov-chip prov-unk" tabindex="0" data-tip="Backing claims without a direct result link: ${esc(prov.missing_result_claims.join(", "))}." data-tip-title="Unlinked claim">${prov.missing_result_claims.length} without result</span>`);
  }
  return out.join("");
}

function topicCardHtml(k) {
  const needs = k.state === "needs_review" && !k.refresh_only, susp = k.state === "suspended";
  const prov = findingProvChips(k.provenance);
  const revMeta = [k.retrospective ? "Retrospective" : "", k.revision ? `rev ${k.revision}` : "", k.checkpoint != null ? `c${String(k.checkpoint).padStart(2, "0")}` : ""].filter(Boolean).join(" · ");
  const wordingChip = (k.wording_changed || []).length
    ? `<span class="prov-chip prov-unk" tabindex="0" data-tip="Claim text changed since publication while status and evidence links stayed identical: ${esc(k.wording_changed.join(", "))}." data-tip-title="Wording edited">Claim wording edited</span>`
    : "";
  const reviewBanner = k.refresh_only && !susp
    ? '<p class="hint">New evidence is available. The planner will check whether this explanation needs updating.</p>'
    : needs && (k.needs_review_reasons || []).length
    ? `<div class="kb-review-note"><strong>Needs review (withheld from planner):</strong> ${mdInline(k.needs_review_reasons.join(" "))}</div>`
    : "";
  const sm = k.sources_meta || {};
  const srcChips = [
    ...(sm.findings || []).map(f => f.status !== "missing"
      ? `<button type="button" class="src" data-xfinding="${esc(f.id)}" title="${esc(f.statement || f.id)}">${esc(f.milestone ? `${f.milestone} · ${f.id}` : f.id)}</button>`
      : `<span class="hint"><code>${esc(f.id)}</code> (missing)</span>`),
    ...(sm.claims || []).map(c => c.status !== "missing"
      ? `<button type="button" class="src" data-xclaim="${esc(c.id)}" title="${esc(c.statement || c.id)}">${esc(c.milestone ? `${c.milestone} · ${c.id}` : c.id)}</button>`
      : `<span class="hint"><code>${esc(c.id)}</code> (missing)</span>`),
    ...((k.provenance?.linked_results || []).slice(0, 4).map(rid =>
      `<button type="button" class="src" data-xexp="${esc(rid)}">${esc(rid)}</button>`)),
  ].join("");
  const contrasts = (sm.contrasts || []).length
    ? `<div class="kb-row"><span class="lbl">Contrasts with</span><ul class="kb-contrasts">${sm.contrasts.map(c => {
        const link = c.kind === "finding"
          ? `<button type="button" class="link" data-xfinding="${esc(c.id)}"><code>${esc(c.id)}</code></button>`
          : c.kind === "claim"
            ? `<button type="button" class="link" data-xclaim="${esc(c.id)}"><code>${esc(c.id)}</code></button>`
            : `<code>${esc(c.id)}</code>`;
        return `<li>${link}${c.milestone ? ` <span class="hint">(${esc(c.milestone)})</span>` : ""} — ${esc(c.note)}</li>`;
      }).join("")}</ul></div>`
    : "";
  const acts = SNAP ? "" : `<div class="kb-acts">
    <button type="button" class="quiet" data-topic-ask="${esc(k.id)}">Question this</button>
    <button type="button" class="quiet" data-topic-op="${susp ? "restore" : "suspend"}" data-topic-id="${esc(k.id)}">${susp ? "Restore" : "Suspend"}</button>
  </div>`;
  const histKey = "kb-hist:" + k.id;
  const histHtml = (k.history || []).length
    ? `<details class="kb-hist" data-open="${esc(histKey)}"${xpOpen.has(histKey) ? " open" : ""}><summary>Revision history (${k.history.length} earlier)</summary>
        <ol class="kb-hist-list">${[...k.history].reverse().map(h => `<li><strong>rev ${esc(h.revision)}</strong>${h.checkpoint != null ? ` (c${String(h.checkpoint).padStart(2, "0")})` : ""}: ${esc(h.reason || "")}${h.takeaway ? `<div class="hint">${esc(h.takeaway)}</div>` : ""}</li>`).join("")}</ol>
      </details>`
    : "";
  return `<article class="kb-card${needs ? " kb-needs" : ""}${susp ? " kb-susp" : ""}" data-topic="${esc(k.id)}">
    <div class="kb-head">
      <strong class="kb-title">${esc(k.topic)}</strong>
      <span class="kb-badges">${needs ? pill("fs-in_question", "Needs review") : ""}${susp ? pill("hyp-abandoned", "Suspended") : ""}${wordingChip}</span>
      ${revMeta ? `<span class="hint kb-rev">${esc(revMeta)}</span>` : ""}
    </div>
    ${reviewBanner}
    <p class="kb-takeaway">${esc(k.takeaway)}</p>
    ${k.explanation ? `<p class="kb-exp">${esc(k.explanation)}</p>` : ""}
    <div class="kb-row kb-limits"><span class="lbl">Limits</span> ${esc(k.limits)}</div>
    ${contrasts}
    <div class="kb-foot">
      ${qDrawer("kb-src:"+k.id, "View evidence", prov + `<div class="kb-srcs">${srcChips}</div>`)}
      ${XP.questions.filter(q => q.topics.includes(k.id) && !q.suspended && xpSel !== "q:"+q.id).map(q =>
          `<button class="link" data-xquestion="${esc(q.id)}">${esc(qTitle(q))}</button>`).join(" ")}
      ${acts}
    </div>
    ${histHtml}
  </article>`;
}

function earlierSummaries() {
  const linked = new Set(XP.questions.filter(q => !q.suspended).flatMap(q => q.topics));
  const other = XP.knowledge.filter(t => !t.suspended && !linked.has(t.id));
  const held = SNAP ? [] : XP.knowledge.filter(t => t.suspended);
  return qDrawer("earlier-topics", `Earlier summaries (${other.length})`, other.map(topicCardHtml).join("")) +
    qDrawer("topics-suspended", `Suspended summaries (${held.length})`, held.map(topicCardHtml).join(""));
}

// References always come from the applied note, never from a plain-language rewrite.
const noteText = text => (text || "").replace(/\[([^\[\]\n]+)\]\(#[^)]+\)/g, "$1");
function noteLinks(links) {
  if (!links?.length) return "";
  const items = links.map(({kind, id, label, issue}) => {
    const [key, ...revision] = kind === "hyp" ? id.split(":") : [id];
    const attr = {claim: "xclaim", exp: "xexp", hyp: "xhyp", knowledge: "xknowledge"}[kind];
    const link = attr && !["missing", "ambiguous"].includes(issue)
      ? `<button class="link" data-${attr}="${esc(key)}" data-revision="${esc(revision.join(":"))}">${esc(label)}</button>` : esc(label);
    return `<span>${link}${issue ? ` <strong class="bad">(${esc(issue)})</strong>` : ""}</span>`;
  });
  return `<div class="note-links">${items.join("")}</div>`;
}

function detailHtml() {
  if (xpSel === "records") {
    const scopes = [...XP.milestones, XP.project || {}];
    return `<h2 class="xh">All claims</h2>` + evidenceHtml({id: "all", claims: Object.keys(XP.claims),
      new_claims: scopes.flatMap(m => m.new_claims || []), findings: Object.keys(XP.findings), new_findings: []}, true);
  }
  if (xpSel === "goals") {
    const changed = [...XP.decisions].reverse().find(d => d.kind === "goals_changed");
    const later = XP.decisions.some(d => d.kind === "milestones_changed" && d.t > (changed?.t || 0));
    const g = XP.goals.replace(/^\s*#\s+[^\n]*\n/, "");
    const drift = Array.isArray(XP.objective_drift) ? XP.objective_drift : [];
    const driftBox = drift.length ? `<div class="note obj-drift-box">
      <strong>Objective may be out of date with active research:</strong>
      <ul>${drift.map(d => `<li>${esc(d.summary)}</li>`).join("")}</ul>
      ${SNAP ? "" : '<div class="obj-drift-acts"><button type="button" class="tool" data-draft-objective>Draft objective amendment</button> <button type="button" class="link" data-reedit>Open full editor</button></div>'}
    </div>` : "";
    return `<h2 class="xh">Scientific objective</h2>
      ${changed ? `<p class="hint">Objective updated ${esc(when(changed.t))}</p>` : ""}
      ${driftBox}
      ${later && !drift.length ? '<p class="hint">Review the scope against <button class="link" data-xsel="decisions">milestone decisions</button>.' + (SNAP ? "" : ' <button class="link" data-reedit>Propose an update</button>') + '</p>' : ""}` + (g.trim() ? `<div class="prose">${md(g, {base: "research/", soft: true})}</div>${standardLinks("objective")}`
      : `<p class="hint">There's no <code>research/OBJECTIVE.md</code> yet. Add one with the scientific question, why it matters, and what success looks like.</p>`);
  }
  if (xpSel === "capabilities") return capabilitiesHtml();
  if (xpSel === "milestones") return researchHtml(null);
  if (xpSel === "hypotheses") return hypothesesHtml();
  if (xpSel === "experiments") return experimentsHtml();
  if (xpSel === "unlinked") return unlinkedHtml();
  if (xpSel === "decisions") return decisionsPage();
  if (xpSel === "knowledge") return knowledgePage();
  const m = XP.milestones.find(x => x.id === xpSel);
  const ps = m.pending.map(c => `<span class="pend">waiting: ${esc(MS_STATUS[c.status] || c.status)}${c.why ? ", " + esc(c.why) : ""}</span>`).join(" ");
  let h = `<h2 class="xh"><span class="mid">${esc(m.id)}</span> ${esc(m.title)} ${pill("ms-" + (m.status || "planned"), MS_STATUS[m.status] || "No status")} ${ps}</h2>${adviceLink(m.id)}`;
  if (m.evidence_warning) h += `<p class="note bad">${esc(m.evidence_warning)}</p>`;
  if (m.depends_on) h += `<p class="ms-dep">Depends on ${msLinks(m.depends_on)}</p>`;
  if ((m.capabilities || []).length) h += `<p class="ms-dep">Capabilities: ${m.capabilities.map(c => `<button class="link" data-xsel="capabilities">${esc(c.id)}: ${esc(c.name)}</button>`).join(" · ")}</p>`;
  const P = plainOf("ms:" + m.id), reviewed = plainDoubt("ms:" + m.id) === null && P;
  const stands = noteText(reviewed?.stands || m.stands);
  if (P) h += `<div class="pl-lead"><p class="pl-gist">${mdInline(P.gist)}</p>${P.why ? `<p class="pl-why">${mdInline(P.why)}</p>` : ""}${doubtChip("ms:" + m.id)}</div>`;
  else if (m.objective) h += `<div class="prose">${md(m.objective)}</div>`;
  const now = m.now.map(k => XP.subgoals[k]).filter(Boolean);
  if (stands || now.length) {
    h += `<div class="stands">${stands ? `<div class="slbl"><span>Where it stands${m.stands_at ? ` <span class="hint" title="${esc(where(m.stands_at).trim())}">updated ${esc(when(m.stands_at.t))}</span>` : ""}</span></div>
    <div class="prose">${md(stands)}</div>${noteLinks(m.stand_sources)}` : ""}${now.length ? `<div class="slbl now-lbl"><span>Being worked on now</span></div><ul class="now">${now.map(nowHtml).join("")}</ul>` : ""}</div>`;
  }
  const critList = () => `<ul class="crit">${m.done_when.map((d, i) => {
      const c = m.checks[i], st = (c && c.state) || "open";
      const pc = reviewed && P.checks && P.checks[i] && P.checks[i].what ? P.checks[i] : null;
      const how = stripStatusPrefix(noteText(pc?.how || c?.why));
      const glyph = CHECK_GLYPH[st] || "○", lbl = CHECK[st] || "Not yet", tip = CHECK_TIP[st] || "Not yet met";
      const partlyTag = st === "partly" && !how ? ` <span class="ck-tag">Partly met</span>` : "";
      return `<li data-crit="${i + 1}" class="${st === "moot" ? "crit-moot" : ""}"><span class="ck ck-${esc(st)}" tabindex="0" data-tip="${esc(tip)}" data-tip-title="${esc(lbl)}" aria-label="${esc(lbl)}">${glyph}</span><div><span class="crit-n">#${i + 1}</span> ${mdInline(pc ? pc.what : d)}${partlyTag}${how ? `<div class="ckwhy">${mdInline(how)}</div>` : ""}${noteLinks(c?.sources)}</div></li>`;
    }).join("")}</ul>`;
  if (m.done_when.length) h += `<h3>Done when</h3>${critList()}`;
  h += slideJump("milestone:"+m.id);
  const related = (XP.questions || []).filter(q => !q.suspended && q.milestones.includes(m.id));
  if (related.length) h += "<h3>Related research</h3>" + related.map(questionRow).join("");
  if (m.notes.length) h += `<div class="ms-notes">${md(m.notes.join("\n"))}</div>`;
  return h + evidenceHtml(m);
}

function filterClaims() {
  const list = $("#explorer .claims-list");
  if (!list) return;
  const q = xpClaimQuery.trim().toLowerCase();
  let shown = 0;
  for (const row of list.querySelectorAll("[data-claim]")) {
    const c = XP.claims[row.dataset.claim];
    row.hidden = (xpClaimMs !== "all" && (c.milestone || "project") !== xpClaimMs) || (xpClaimStatus !== "all" && c.status !== xpClaimStatus) ||
      (q && ![c.id, c.statement, row.textContent].join(" ").toLowerCase().includes(q));
    if (!row.hidden) shown++;
  }
  list.querySelector(".claim-empty").hidden = shown > 0;
}

function claimLink(c) {
  const text = noteText(plainOf("cl:" + c.id)?.gist || c.statement || c.id);
  return `<button type="button" class="link claim-ref" data-xclaim="${esc(c.id)}">${mdInline(text)}</button>`;
}

function evidenceHtml(m, expand = false) {
  const claims = [...new Set(m.claims)].map(id => XP.claims[id]).filter(Boolean);
  const live = sortClaims(claims.filter(c => c.status !== "retracted")), gone = claims.filter(c => c.status === "retracted");
  const issues = live.filter(c => c.status === "contested" || c.evidence_problems?.length || c.pending?.some(p => p.status === "contested"));
  const earlier = m.findings.map(id => XP.findings[id]).filter(Boolean);
  const drawer = (key, title, body) => `<details class="record-drawer" data-open="${esc(key)}"${xpOpen.has(key) ? " open" : ""}>
    <summary>${esc(title)}</summary>${body}</details>`;
  let h = "";
  if (issues.length) {
    const alerts = issues.map(c => {
      const objection = [...c.pending].reverse().find(p => p.status === "contested")
        || (c.status === "contested" && [...c.history].reverse().find(h => h.status === "contested"));
      const reason = [objection?.why, c.evidence_problems?.length && "Check the cited measurements."].filter(Boolean).join(" ");
      return {t: objection?.t || 0, html: `<div>${claimLink(c)} ${esc(reason)}</div>`};
    }).sort((a, b) => b.t - a.t).map(a => a.html);
    h += `<div class="claim-alert"><strong>${issues.length === 1 ? "One claim needs review" : issues.length + " claims need review"}</strong>
      ${alerts[0]}${alerts.length > 1 ? drawer("issues:" + m.id, "Other concerns", alerts.slice(1).join("")) : ""}</div>`;
  }
  h += correctionNotice(live, "milestone:" + m.id);
  const n = m.new_claims?.length || 0;
  if (n) h += drawer("pending:" + m.id, `${n} new claim${n === 1 ? "" : "s"} awaiting checkpoint`, m.new_claims.map(newClaimHtml).join(""));
  if (live.length) {
    const opts = Object.entries(CL_STATUS).filter(([s]) => s === xpClaimStatus || live.some(c => c.status === s))
      .map(([s, label]) => `<option value="${s}"${s === xpClaimStatus ? " selected" : ""}>${label}</option>`);
    const list = `<div class="claims-list"><div class="claim-filters">
      <input type="search" id="claim-q" aria-label="Search claims" placeholder="Search claims and evidence" value="${esc(xpClaimQuery)}">
      ${expand && XP.milestones.length ? `<select id="claim-ms" aria-label="Filter claims by milestone">
        <option value="all">All milestones</option>${[...new Set(live.map(c => c.milestone || "project"))].map(id =>
        `<option value="${esc(id)}"${xpClaimMs === id ? " selected" : ""}>${id === "project" ? "Project-wide" : esc(id)}</option>`).join("")}</select>` : ""}
      <select id="claim-sort" aria-label="Sort claims">${[["recent","Newest first"],["old","Oldest first"],["status","Review status"]].map(([id,label]) => `<option value="${id}"${xpClaimSort === id ? " selected" : ""}>${label}</option>`).join("")}</select>
      <select id="claim-status" aria-label="Filter claims by status"><option value="all">All statuses</option>${opts.join("")}</select></div>
      <p class="claim-empty hint" hidden>No matching claims.</p>${live.map(claimHtml).join("")}</div>`;
    h += XP.milestones.length && !expand ? drawer("claims:" + m.id, `All claims (${live.length})`, list) : list;
  } else if (!n) h += `<p class="hint">No current claims.</p>`;
  if (gone.length) h += drawer("gone:" + m.id, `Withdrawn or replaced (${gone.length})`, gone.map(claimHtml).join(""));
  if (earlier.length || m.new_findings.length) h += drawer("earlier:" + m.id, `Earlier findings (${earlier.length})`,
    `<p class="hint">Earlier planner interpretations. The labels describe the backing claims. The interpretations received no separate verdict.</p>`
    + earlier.map(findingHtml).join("") + m.new_findings.map(newFindingHtml).join(""));
  return h;
}

const workTitle = (s) => s.title || s.workstream || s.directive;
const workMeta = (s) => [teamName(s.team), s.steps ? `${s.steps} step${s.steps === 1 ? "" : "s"}` : "no steps yet", s.last_t && "last " + when(s.last_t)].filter(Boolean).join(", ");
function nowHtml(s) {
  return `<li><div class="now-h"><button class="link" data-work="${esc(s.id)}">${esc(workTitle(s))}</button> <span class="hint">${esc(workMeta(s))}</span></div>
    ${s.summary ? `<div class="now-sum">${mdInline(s.summary)}</div>` : ""}</li>`;
}
function workHtml(s, row) {
  const summary = !row.querySelector(".now-sum") && s.summary !== workTitle(s) ? s.summary : "";
  const objective = s.objective && ![s.summary,workTitle(s)].includes(s.objective) ? s.objective : "";
  const criteria = s.done_when;
  const milestone = XP.milestones.find(m => m.id === s.milestone);
  const task = (objective ? `<h4>Objective</h4>${md(objective)}` : "")
    + (criteria ? `<h4>Done when</h4>${md(criteria)}` : "");
  const long = s.summary && (objective || "").length + (criteria || "").length > 450;
  return `${summary ? `<p>${mdInline(summary)}</p>` : ""}
    ${long ? `<details><summary>Full objective and criteria</summary>${task}</details>` : task}
    <div class="inline-meta">${row.querySelector(".now-h") ? "" : esc(workMeta(s))}
      ${milestone && xpSel !== milestone.id ? `<button class="link" data-xsel="${esc(milestone.id)}">${esc(milestone.id + " · " + milestone.title)}</button>` : ""}
     </div>`;
}
function inlineKey(b) {
  const d = b.dataset;
  return JSON.stringify([xpSel, b.closest("[data-claim]")?.dataset.claim, d.work, d.src, d.srci]);
}
function showInline(b) {
  const row = b.closest(".corigin,li");
  if (!row) return;
  const open = b.getAttribute("aria-expanded") === "true";
  for (const other of row.querySelectorAll('[aria-expanded=true]:is([data-src],[data-work])')) {
    other.setAttribute("aria-expanded","false");
    xpOpen.delete(inlineKey(other));
  }
  row.querySelector(":scope > .x-inline")?.remove();
  if (open) return;
  const d = b.dataset, work = (inStoryHow() && XP.storySubgoals?.[d.work]) || XP.subgoals?.[d.work], ev = XP.claims[d.src]?.evidence?.[+d.srci];
  const info = document.createElement("div");
  info.className = "x-inline prose";
  info.innerHTML = work ? workHtml(work, row) : ev ? sourceHtml(ev, d.src, +d.srci)
    : "<p>The source is no longer available.</p>";
  row.append(info);
  b.setAttribute("aria-expanded","true");
  xpOpen.add(inlineKey(b));
  markTerms(info);
}
function stepRange(ns) {
  const runs = [];
  for (const n of ns) { const r = runs[runs.length - 1]; if (r && n === r[1] + 1) r[1] = n; else runs.push([n, n]); }
  const parts = runs.map(([a, b]) => a === b ? `${a}` : `${a}–${b}`);
  return (ns.length === 1 ? "step " : "steps ") + (parts.length > 1 ? parts.slice(0, -1).join(", ") + " and " + parts[parts.length - 1] : parts[0]);
}
const originHtml = (c) => c.origin.length ? `<div class="corigin"><span class="lbl">From</span> ${c.origin.map(o =>
  `<button class="link" data-work="${esc(o.work)}">${esc(o.title)}</button> <span class="hint">(${esc(teamName(o.team))}${o.steps.length ? ", " + stepRange(o.steps) : ""})</span>`).join("; ")}</div>` : "";

const CL_ORDER = {contested: 0, supported: 1, proposed: 2, refuted: 3};
const claimDate = c => Math.max(0,...[...(c.history||[]),...(c.evidence||[])].map(r => Number(r.t)||0));
const sortClaims = cs => [...cs].sort((a,b) =>
  (xpClaimSort === "status" && (CL_ORDER[a.status] ?? 9) - (CL_ORDER[b.status] ?? 9)) ||
  (Number(!!claimDate(b))-Number(!!claimDate(a))) ||
  (xpClaimSort === "old" ? 1 : -1)*(claimDate(a)-claimDate(b)) || a.id.localeCompare(b.id));
function findingHtml(f) {
  const key = "finding:" + f.id, live = (f.claims || []).map(id => XP.claims[id]).filter(Boolean);
  const pend = f.pending.length ? `<div class="cmeta"><span class="pend">waiting: ${f.pending.length === 1 ? "a change" : f.pending.length + " changes"}</span></div>` : "";
  const critChips = (f.criteria || []).map(n => `<button type="button" class="src crit-chip" data-jump-crit="${n}">Criterion ${n}</button>`).join("");
  const P = !f.dropped && plainOf("fd:" + f.id), why = stripStatusPrefix((P && P.why) || f.why);
  const whyRow = f.dropped
    ? (f.drop_why ? `<div class="cwhy"><span class="lbl">Dropped</span> ${mdInline(f.drop_why)}</div>` : "")
    : (why || critChips) ? `<div class="cwhy">${why ? `<span class="lbl">Why it matters</span> ${mdInline(why)} ` : ""}${critChips}</div>` : "";
  const provRow = !f.dropped && live.length && f.provenance ? `<div class="fprov">${findingProvChips(f.provenance)}</div>` : "";
  return `<div class="finding fs-${esc(f.status)}" data-finding="${esc(f.id)}"><div class="chead">${pill("fs-" + f.status, FS[f.status] || f.status, FS_HELP[f.status])}<span class="fstate">${mdInline(P ? P.gist : f.statement)}</span></div>
    ${provRow}${whyRow}${pend}${P ? doubtChip("fd:" + f.id) : ""}
    ${live.length ? `<details data-open="${esc(key)}"${xpOpen.has(key) ? " open" : ""}><summary>${live.length} claim${live.length === 1 ? "" : "s"}</summary>${live.map(c => `<div>${claimLink(c)} · ${esc(CL_STATUS[c.status])}</div>`).join("")}</details>`
      : `<p class="hint">No claims under it yet.</p>`}</div>`;
}
function newFindingHtml(f) {
  return `<div class="finding pending-new"><div class="chead">${pill("fs-new", "New")}<span class="fstate">${mdInline(f.statement)}</span></div>
    <div class="cmeta"><span class="hint">from the planner; it joins the record at the next checkpoint</span></div></div>`;
}
const clipText = (t, n) => { t = String(t || "").replace(/\s+/g, " ").trim(); return t.length <= n ? t : t.slice(0, n).replace(/\s+\S*$/, "") + "…"; };

function srcKind(e) {
  if (e.kind === "result") return "experiment";
  if (e.kind === "commit") return "commit";
  const f = String(e.ref).toLowerCase();
  if (e.image) return "figure";
  if (/(^|\/)tests?\/|(^|\/)test_[^/]*$|_test\.[a-z]+$/.test(f)) return "test";
  if (/review/.test(f)) return "review";
  if (/report/.test(f)) return "report";
  if (/\.(py|js|ts|rs|go|c|cc|cpp|h|java|jl|r|sh)$/.test(f)) return "code";
  if (/\.(json|jsonl|csv|tsv|xml|npz|npy|parquet|pkl|pt|h5)$/.test(f)) return "data";
  if (/\.(md|txt|tex|pdf|html)$/.test(f)) return "document";
  return "file";
}
const srcTag = (c, e, i) => `<button class="src" data-src="${esc(c.id)}" data-srci="${i}" title="${esc(e.ref)}">${esc(srcKind(e))}</button>`;
function evidenceList(c, P) {
  const groups = [], byText = {}, bare = [];
  c.evidence.forEach((e, i) => {
    const k = String(e.shows || "").trim();
    if (!k) return bare.push(i);
    if (!byText[k]) groups.push(byText[k] = {text: k, idx: []});
    byText[k].idx.push(i);
  });
  let h = groups.map(g => `<li>${mdInline((P && P.evidence && P.evidence[String(g.idx[0])]) || g.text)} <span class="srcs">${g.idx.map(i => srcTag(c, c.evidence[i], i)).join("")}</span></li>`).join("");
  if (bare.length) h += `<li class="bare"><span class="hint">${groups.length ? "Other sources" : "Sources"}</span> <span class="srcs">${bare.map(i => srcTag(c, c.evidence[i], i)).join("")}</span></li>`;
  return h ? `<ul class="evid">${h}</ul>` : `<p class="hint">No evidence linked yet.</p>`;
}
function sourceHtml(e, claimId = "", evIdx = -1) {
  const row = (k, v) => v ? `<div><span class="lbl">${k}</span> ${v}</div>` : "";
  const by = [e.team && esc(teamName(e.team)), e.step && "step " + esc(e.step), e.checkpoint !== undefined && e.checkpoint !== null && "checkpoint " + esc(e.checkpoint)].filter(Boolean).join(", ");
  let h = "";  // the source now sits directly beneath the sentence it supports
  if (e.kind === "result") {
    const reg = XP.experiments?.find(x => x.id === e.ref);
    const r = e.result ? {...(reg || {}), ...e.result, command: e.result.command || reg?.command} : reg;
    if (e.evidence_status === "corrected") {
      const head = XP.experiments.find(x => x.id === e.ref)?.lineage_head;
      const latest = XP.experiments.find(x => x.id === head && x.evidence_status === "current");
      h += latest ? `<p class="hint">This is an earlier version. <button class="link" data-xexp="${esc(head)}">Open corrected result</button></p>`
        : '<p class="note bad">Check the replacement measurement before using this result.</p>';
    } else if (e.evidence_status === "ambiguous") {
      h += '<p class="note bad">Multiple measurements share this ID. The reference needs clarification.</p>';
    } else if (e.evidence_status && e.evidence_status !== "current") {
      h += `<p class="note bad">This measurement is ${esc(e.evidence_status)}. Check the claim before relying on it.</p>`;
    }
    h += row("Experiment", `<code>${esc(e.ref)}</code> <button type="button" class="quiet" data-xexp="${esc(e.ref)}">Open in Experiments</button> <button type="button" class="quiet" data-code="experiment" data-codeid="${esc(e.ref)}">Code</button> <button type="button" class="quiet" data-viz="experiment" data-vizid="${esc(e.ref)}">Open in Visualization</button>`) + (!r ? ""
      : row("Research mode", esc(r.mode || "unknown")) + row("Hypothesis", esc(r.hypothesis)) + row("Expected", esc(r.expected)) + row("Measured", r.metrics && `<code>${esc(r.metrics)}</code>`)
        + row("Notes", esc(r.notes)) + row("Command", r.command && `<code>${esc(r.command)}</code>`)
        + row("Commit", r.commit && `<button type="button" class="link" data-preview-commit="${esc(String(r.commit))}"><code>${esc(String(r.commit).slice(0, 10))}</code>${SNAP ? "" : " (open diff in File Explorer)"}</button>`));
  } else if (e.kind === "commit") {
    h += row("Commit", `<code>${esc(e.ref)}</code>`) + row("Message", e.subject ? esc(e.subject) : `<span class="hint">not found in this repository</span>`)
      + (e.subject ? `<div style="margin:8px 0"><button type="button" data-preview-commit="${esc(e.ref)}">${SNAP ? "Show the commit" : "Open diff in File Explorer"}</button></div>` : "");
  } else {
    const vizAttr = claimId && evIdx >= 0 ? `data-viz="evidence" data-vizid="${esc(claimId + ":" + evIdx)}"` : `data-viz="file" data-vizid="${esc(e.ref)}"`;
    h += row("File", `<code>${esc(e.ref)}</code>${e.exists === false ? ` <span class="hint">(missing now)</span>` : ""}`)
      + (e.image && e.exists ? `<div><img class="thumb" alt="" src="${esc(fileUrl(SEL, e.ref))}"></div>`
        : e.exists !== false ? `<div class="row" style="margin:8px 0"><button type="button" data-preview-file="${esc(e.ref)}">${SNAP ? "Open" : "Open in File Explorer"}</button><button type="button" class="quiet" ${vizAttr}>Open in Visualization</button></div>` : "");
  }
  return h + row("Linked by", esc(whoName(e.by)) + (by ? ` <span class="hint">(${by})</span>` : "") + `, ${esc(when(e.t))}`);
}
const WHY_LABEL = {supported: "Basis", contested: "In doubt", refuted: "Why refuted", retracted: "Withdrawn", proposed: "Note"};
function claimWhy(c) { const h = [...c.history].reverse().find(h => h.status === c.status && h.why); return h ? h.why : ""; }
function historyHtml(c) {
  return `<ol class="trail">${[...c.history].reverse().map(h => `<li title="${esc(where(h).trim())}">${pill("cs-" + h.status, CL_STATUS[h.status] || h.status)}
    <span class="hint">${esc(whoName(h.by))}, ${esc(when(h.t))}</span>${h.why ? `<div class="hwhy">${mdInline(h.why)}</div>` : ""}</li>`).join("")}</ol>`;
}
function claimHtml(c) {
  const key = "claim:" + c.id, why = claimWhy(c);
  const evn = c.pending.filter(p => p.do === "claim_evidence").length;
  const pend = [...c.pending.filter(p => p.do === "claim_status").map(p => `<span class="pend">waiting: ${esc(CL_STATUS[p.status] || p.status)}</span>`),
                ...(evn ? [`<span class="pend">waiting: ${evn === 1 ? "a new source" : evn + " new sources"}</span>`] : [])].join(" ");
  const canChallenge = running() && !["contested", "refuted", "retracted"].includes(c.status) && !c.pending.some(p => p.status === "contested");
  const n = c.evidence.length, P = c.status !== "retracted" && plainOf("cl:" + c.id), pwhy = stripStatusPrefix((P && P.why) || why);
  const badges = c.badges.map(b => `<span class="badge" tabindex="0" data-tip="${esc(BADGE_HELP[b] || "")}" data-tip-title="${esc(b)}">${esc(b)}</span>`).join("");
  const meta = (badges || pend) ? `<div class="cmeta">${badges}${pend ? ` ${pend}` : ""}</div>` : "";
  return `<div class="claim cs-${esc(c.status)}" data-claim="${esc(c.id)}"><div class="chead">${pill("cs-" + c.status, CL_STATUS[c.status] || c.status)}<span class="cstate">${mdInline(P ? P.gist : c.statement)}</span></div>
    <div class="hint claim-ref-line"><code>${esc(c.id)}</code> ${esc([c.milestone,when(claimDate(c))].filter(Boolean).join(" · "))} ${slideJump("claim:"+c.id)}</div>
    ${pwhy ? `<div class="cwhy"><span class="lbl">${esc(WHY_LABEL[c.status] || "Why")}</span> ${mdInline(pwhy)}</div>` : ""}${meta}${P ? doubtChip("cl:" + c.id) : ""}
    <details data-open="${esc(key)}"${xpOpen.has(key) ? " open" : ""}><summary>${n ? `Evidence (${n}) &amp; history` : "History"}</summary>
      ${n ? `<h4>What it rests on</h4>${evidenceList(c, P)}` : ""}
      ${originHtml(c)}
      <h4>How it got here</h4>${historyHtml(c)}
      ${(n || c.origin.length || canChallenge) ? `<div class="row">${(n || c.origin.length) ? `<button type="button" class="quiet" data-code="claim" data-codeid="${esc(c.id)}">View code</button>` : ""}${n ? `<button type="button" class="quiet" data-viz="claim" data-vizid="${esc(c.id)}">Visualize evidence</button>` : ""}${canChallenge ? `<button data-challenge="${esc(c.id)}">Challenge this claim…</button>` : ""}</div>` : ""}
    </details></div>`;
}
function newClaimHtml(c) {
  return `<div class="claim pending-new"><div class="chead">${pill("cs-proposed", "New")}<span class="cstate">${mdInline(c.statement)}</span></div>
    <div class="cmeta"><code>${esc(c.id)}</code><span class="hint">proposed by ${esc(whoName(c.by))}; it joins the record at the next checkpoint</span></div></div>`;
}

function boxDecision(index) {
  const el = $("#explorer").querySelector(`[data-decision="${CSS.escape(index)}"]`);
  if (!el) return;
  const det = el.closest("details");
  if (det) det.open = true;
  el.tabIndex = -1;
  el.focus();
  el.scrollIntoView({block:"start"});
}
function standardLinks(owner) {
  const rows = XP.assessments?.[owner] || [];
  if (!rows.length) return "";
  return qDrawer("standards:"+owner, "Review of success criteria", rows.map(row => {
    const links = row.result ? `<button class="link" data-xclaim="${esc(row.claim)}">Claim</button> · <button class="link" data-xexp="${esc(row.result)}">Experiment</button>` : "";
    const verdict = row.issue || "Independently reviewed";
    return `<p>${esc(row.text)}</p><p class="hint">${esc(verdict)}${row.t ? " · "+esc(when(row.t)) : ""} ${links}</p>`;
  }).join(""));
}
function knowledgePage() {
  const all = XP.knowledge || [];
  const active = all.filter(k => !k.suspended);
  const held = SNAP ? [] : all.filter(k => k.suspended);
  return `<h2 class="xh">Historical knowledge</h2>
    <p class="hint">Evidence-backed cross-study syntheses preserved for agent planning and audit.</p>
    ${active.length ? active.map(topicCardHtml).join("") : '<p class="hint">No saved knowledge syntheses yet.</p>'}
    ${held.length ? qDrawer("topics-suspended", `Suspended summaries (${held.length})`, held.map(topicCardHtml).join("")) : ""}`;
}
function decisionsPage() {
  const rows = [...XP.decisions, ...(XP.steering || []).map(e => ({...e, kind:"steering"}))].sort((a,b) => (b.t||0)-(a.t||0));
  const ops = rows.filter(d => d.kind === "answer" && /\b(login|log in|sign in|password|docker|restart|relay|terminal|keychain|reconnect)\b/i.test(d.question || ""));
  const main = rows.filter(d => !ops.includes(d));
  return `<h2 class="xh">Your decisions</h2>${rows.length ? decisionsHtml(main.slice(0,xpDecisionLimit)) : '<p class="hint">None yet.</p>'}
    ${main.length > xpDecisionLimit ? '<button class="link" data-more-decisions>Earlier decisions</button>' : ""}
    ${ops.length ? qDrawer("operations", `Setup and access questions (${ops.length})`, decisionsHtml(ops)) : ""}`;
}
function decisionsHtml(ds) {
  const text = (d) => d.kind === "steering" ? `<strong>Direct the Planner · ${esc(d.id)}</strong><p>${esc(d.prompt)}</p>${esc(d.done.join(" · "))}`
    : d.kind === "proposal" ? `Proposal ${esc(d.proposal)} · ${esc(d.status)} ${esc(d.why || "")}`
    : d.kind === "objective_conversion" ? "You reviewed the earlier milestones and moved current commitments to the objective and research plan."
    : d.kind === "standard_met" ? `Science review of ${esc(d.owner)} · ${d.wording ? esc(d.wording) + " · " : ""}${esc(d.why || "")} <button class="link" data-xexp="${esc(d.result)}">Original evidence</button>`
    : d.kind === "capability_approach" ? `${esc(d.capability)} · ${mdInline(d.text || "")}`
    : d.kind === "answer" ? `${d.question ? "<p>"+esc(d.question)+"</p>" : ""}You answered ${esc(d.agent ? whoIs(d.agent) : "an agent")}${d.qid ? ` (${esc(d.qid)})` : ""}: ${esc(d.answer || "")}`
    : d.kind === "milestone_status" ? `${esc(whoName(d.by))} set ${esc(d.milestone)} to ${esc(MS_STATUS[d.status] || d.status)}${d.why ? ": " + esc(d.why) : ""}`
    : d.kind === "capability_status" ? `${esc(whoName(d.by))} set ${esc(d.capability)} to ${esc(CAP_STATUS[d.status] || d.status)}${d.why ? ": " + esc(d.why) : ""}`
    : d.kind === "capabilities_changed" ? "You edited the technical capabilities" + (d.why ? ": " + esc(d.why) : "")
    : d.kind === "milestones_changed" ? (d.proposal ? `The milestones changed (proposal ${esc(d.proposal)} approved)` : "You edited the milestones") + (d.why ? ": " + esc(d.why) : "")
    : d.kind === "goals_changed" ? "You edited the scientific objective" + (d.why ? ": " + esc(d.why) : "")
      + (d.previous ? `<details><summary>Previous goal</summary>${md(d.previous)}</details>` : "")
    : d.kind === "proposal_rejected" ? `You rejected milestone proposal ${esc(d.proposal || "")}${d.why ? ": " + esc(d.why) : ""}`
    : esc(d.kind || "decision");
  return `<ul class="plain decisions">${ds.map(d => `<li data-decision="${XP.decisions.indexOf(d)}"><span class="grow">${text(d)}${d.proposal_reason && d.proposal_reason !== d.why ? `<p>${esc(d.proposal_reason)}</p>` : ""}</span><span class="hint">${esc(when(d.t))}</span></li>`).join("")}</ul>`;
}

function unlinkedHtml() {
  const u = XP.unlinked || {}, project = XP.project || u;
  const findings = project.findings || [], claims = project.claims || [];
  const title = XP.milestones.length ? "Not tied to a milestone" : "Claims";
  let h = `<h2 class="xh">${title}</h2>`;
  if (!XP.milestones.length || claims.length || findings.length || project.new_claims?.length || project.new_findings?.length) {
    h += evidenceHtml({id: "project", findings, claims, new_claims: project.new_claims || [],
      new_findings: project.new_findings || []});
  }
  if (!XP.milestones.length) return h;
  if (u.subgoals.length) h += `<h3>Work without a milestone</h3><ul class="plain">` + u.subgoals.map(k => XP.subgoals[k]).filter(Boolean).map(s =>
    `<li><button class="link" data-work="${esc(s.id)}">${esc(workTitle(s))}</button> <span class="hint">${esc(workMeta(s))}</span></li>`).join("") + `</ul>`;
  if (u.steps.length) h += `<h3>Steps <span class="hint">${u.steps_total} in all${u.steps_total > u.steps.length ? `, the last ${u.steps.length} shown` : ""}</span></h3>
    <ul class="plain">${[...u.steps].reverse().map(s => `<li><strong>${esc(teamName(s.team))}</strong><span class="grow">step ${esc(s.step)}${s.workstream ? ` (${esc(s.workstream)})` : ""}${s.summary ? ": " + esc(s.summary) : ""}</span><span class="hint">${esc(when(s.t))}</span></li>`).join("")}</ul>`;
  if (u.results.length) h += `<h3>Experiments not used as evidence <span class="hint">${u.results_total} in all${u.results_total > u.results.length ? `, the last ${u.results.length} shown` : ""}</span></h3>
    <ul class="plain">${[...u.results].reverse().map(r => `<li><button class="link" data-xexp="${esc(r.id)}"><code>${esc(r.id)}</code></button><span class="grow">${esc(r.what)}</span><span class="hint">${esc([r.team && teamName(r.team), r.step && "step " + r.step].filter(Boolean).join(", "))}</span></li>`).join("")}</ul>`;
  return h;
}

// ── actions ──
document.addEventListener("click", async (e) => {   // write/rewrite summaries now, or stop writing them
  const b = e.target.closest("[data-plain]"); if (!b || !SEL) return;
  const op = b.dataset.plain, milestone = b.dataset.plainMs || "";
  b.disabled = true;
  const payload = {repo: SEL, op};
  if (milestone) payload.milestone = milestone;
  const r = await post("/api/plain", payload);
  if (!r.ok) { b.disabled = false; tell(op === "stop" ? "Couldn't cancel generation" : "Couldn't rewrite summaries", `<p>${esc(r.msg || "Something went wrong.")}</p>`); }
  else if (r.up_to_date) { b.disabled = false; toast("All summaries are already up to date."); }
  else if (op === "stop") toast("Canceling summaries…");
  else if (milestone === "timeline") toast("Writing the latest chapters…");
  else if (milestone.startsWith("comparison:")) toast("Writing this experiment summary…");
  else if (op === "rewrite") toast(milestone ? `Rewriting ${milestone} summaries…` : "Rewriting all milestone summaries from scratch…");
  else if (op === "refresh") toast("Updating changed summaries…");
  loadExplorer(true);
});
document.addEventListener("change", (e) => {
  const t = e.target;
  if (t.matches && t.matches("[data-exp-cmp]")) {
    const id = t.dataset.expCmp;
    if (t.checked) {
      if (!xpExpCompare.includes(id)) xpExpCompare = [...xpExpCompare.slice(-1), id];
    } else {
      xpExpCompare = xpExpCompare.filter(x => x !== id);
    }
    renderExplorer();
    return;
  }
  if (t.id === "exp-hyp") { xpExpHyp = t.value; renderExplorer(); refreshExperimentsIfPaged(); return; }
  if (t.id === "exp-kind") { xpExpKind = t.value; renderExplorer(); refreshExperimentsIfPaged(); return; }
  if (t.id === "exp-mode") { xpExpMode = t.value; renderExplorer(); refreshExperimentsIfPaged(); return; }
  if (t.id === "exp-ms") { xpExpMs = t.value; renderExplorer(); refreshExperimentsIfPaged(); return; }
  if (t.id === "exp-team") { xpExpTeam = t.value; renderExplorer(); refreshExperimentsIfPaged(); return; }
  if (t.id === "claim-sort") { xpClaimSort = t.value; renderExplorer(); return; }
  if (t.id === "claim-ms") { xpClaimMs = t.value; filterClaims(); return; }
  if (t.id === "claim-status") { xpClaimStatus = t.value; filterClaims(); }
});
document.addEventListener("input", (e) => {
  if (e.target && e.target.id === "exp-q") {
    xpExpQuery = e.target.value;
    xpExpPinned = "";
    renderExplorer();
    if (xpExpMeta?.server_paged) {
      clearTimeout(xpExpQueryTimer);
      xpExpQueryTimer = setTimeout(() => { if (inStoryExperiments()) { xpExpLimit = 30; loadExplorer(true); } }, 180);
    }
  }
  if (e.target.id === "claim-q") { xpClaimQuery = e.target.value; filterClaims(); }
});
document.addEventListener("click", async (e) => {
  const b = e.target.closest("[data-open-records],[data-open-viz],[data-draft-objective],[data-exp-toggle],[data-exp-clear],[data-exp-scope],[data-exp-ops],[data-xback],[data-xpart],[data-full-group],[data-xslide],[data-xdecision],[data-more-decisions],[data-xquestion],[data-organize],[data-exp-more],[data-exp-group],[data-xsel],[data-xms],[data-xclaim],[data-xfinding],[data-xexp],[data-xknowledge],[data-xhyp],[data-topic-ask],[data-topic-op],[data-expf],[data-expv],[data-expsort],[data-exp-cmp-clear],[data-jump-crit],[data-src],[data-work],[data-challenge],[data-approve],[data-reject]"); if (!b) return;
  const d = b.dataset;
  if (d.openRecords !== undefined) return openRecords(d.openRecords || "records");
  if (d.openViz) { if (typeof openVizItem === "function") openVizItem(d.openViz); return; }
  if (d.draftObjective !== undefined && !SNAP) return draftObjectiveAmendment();
  if (d.expToggle) {
    const panel = document.getElementById(d.expToggle);
    const open = panel.classList.toggle("show");
    b.setAttribute("aria-expanded", String(open));
    if (open) xpOpen.add(d.expToggle); else xpOpen.delete(d.expToggle);
    return;
  }
  if (d.expScope !== undefined) {
    xpTrail = [];
    browseExperiments(d.expScope);
    return;
  }
  if (d.expOps !== undefined) {
    xpExpOps = !xpExpOps;
    renderExplorer();
    refreshExperimentsIfPaged();
    return;
  }
  if (d.expClear !== undefined) {
    xpExpOps = false;
    xpExpKind = xpExpHyp = xpExpMode = xpExpTeam = xpExpMs = "all";
    if (xpExpFilter !== "key") xpExpFilter = "all";
    renderExplorer();
    refreshExperimentsIfPaged();
    $("#exp-q")?.focus();
    return;
  }
  if (d.xback !== undefined) return readingBack();
  if (d.xslide !== undefined) return openResearchSlide(JSON.parse(d.xslide));
  if (d.organize !== undefined) return organizeQuestions();
  if (b.closest(".q-path") && d.xquestion !== undefined) return upReading(d.xquestion);
  if (b.closest(".xlist")) xpTrail = [];
  else if (b.closest(".xdetail") && b.matches("[data-xquestion],[data-xpart],[data-xclaim],[data-xsel],[data-xms],[data-xknowledge],[data-xhyp],[data-xexp],[data-full-group],[data-xdecision],[data-xfinding]")) {
    const target = d.xpart ? "part:" + d.xpart : d.xquestion ? "q:" + d.xquestion : d.xsel || d.xms;
    if (target === xpSel) return;
    const i = target ? xpTrail.map(p => p.sel).lastIndexOf(target) : -1;
    if (i >= 0) { xpTrail.length = i + 1; return readingBack(); }
    rememberReading(b);
  }
  if (d.xpart) return readPart(d.xpart);
  if (d.xquestion !== undefined) return openQuestion(d.xquestion);
  if (d.fullGroup) return openExperiment(d.fullGroup);
  if (d.moreDecisions !== undefined) { xpDecisionLimit += 30; renderExplorer(); return; }
  if (d.xdecision !== undefined) {
    xpSel = xpRecordSel = "decisions";
    store.set("xpRecord:" + SEL, "decisions");
    xpDecisionLimit = Math.max(xpDecisionLimit, XP.decisions.length + (XP.steering || []).length);
    if (!inRecords()) showStory("records"); else renderExplorer();
    boxDecision(d.xdecision);
    return;
  }
  if (d.topicAsk) {
    const k = (XP?.knowledge || []).find(x => x.id === d.topicAsk);
    const label = k ? `“${k.topic}” (\`${k.id}\`)` : `\`${d.topicAsk}\``;
    fillPlannerComposer(`Regarding the topic synthesis ${label}: `);
    return;
  }
  if (d.topicOp && d.topicId) {
    b.disabled = true;
    const r = await post("/api/knowledge", {repo: SEL, op: d.topicOp, id: d.topicId});
    if (!r.ok) { b.disabled = false; toast(r.msg || "Couldn't update topic synthesis"); return; }
    toast(d.topicOp === "suspend" ? "Synthesis suspended" : "Synthesis restored");
    loadExplorer(true);
    return;
  }
  if (d.xfinding) { if ($("#dlg").open) $("#dlg").close(); openFinding(d.xfinding); return; }
  if (d.jumpCrit) {
    const li = $("#explorer")?.querySelector(`.crit li[data-crit="${CSS.escape(d.jumpCrit)}"]`);
    if (li) { li.classList.remove("flash"); void li.offsetWidth; li.classList.add("flash"); li.scrollIntoView({block: "start", behavior: "smooth"}); }
    return;
  }
  if (d.expMore !== undefined) {
    if (xpExpMeta?.server_paged && xpExpMeta.has_more) {
      b.disabled = true;
      loadMoreExperiments();
    } else {
      xpExpLimit += 30;
      renderExplorer();
    }
    return;
  }
  if (d.expGroup) {
    const key = "group:" + d.expGroup;
    xpOpen.has(key) ? xpOpen.delete(key) : xpOpen.add(key);
    renderExplorer();
    return;
  }
  if (d.expf) { xpExpFilter = d.expf; renderExplorer(); refreshExperimentsIfPaged(); return; }
  if (d.expv) { xpExpView = d.expv; store.set("xpExpView:" + SEL, xpExpView); renderExplorer(); return; }
  if (d.expsort) {
    xpExpSort = xpExpSort.col === d.expsort ? {col: d.expsort, dir: xpExpSort.dir === "desc" ? "asc" : "desc"} : {col: d.expsort, dir: "desc"};
    renderExplorer(); return;
  }
  if (d.expCmpClear !== undefined) { xpExpCompare = []; renderExplorer(); return; }
  if (d.xknowledge) { if ($("#dlg").open) $("#dlg").close(); openTopic(d.xknowledge); return; }
  if (d.xhyp !== undefined) { if ($("#dlg").open) $("#dlg").close(); openHypothesis(d.xhyp, d.revision); return; }
  if (d.xexp) { if ($("#dlg").open) $("#dlg").close(); openExperiment(d.xexp, d.comparison !== undefined); return; }
  if (d.work || d.src) return showInline(b);
  if (d.xms) return openMilestone(d.xms);
  if (d.xclaim) return openClaim(d.xclaim);
  if (d.xsel) {
    if (d.xsel === "experiments") return showStory("experiments");
    if (d.xsel === "plan") return openRecords("goals");
    if (isRecordPage(d.xsel)) {
      xpSel = xpRecordSel = d.xsel;
      store.set("xpRecord:" + SEL, d.xsel);
      if (!inRecords()) return showStory("records");
      renderExplorer(); $("#explorer .xdetail").scrollTop = 0; return;
    }
    xpSel = xpStorySel = d.xsel;
    store.set("xpStory:" + SEL, d.xsel);
    if (!inStoryHow()) return showStory("how");
    renderExplorer(); $("#explorer .xdetail").scrollTop = 0; return;
  }
  if (d.challenge) {
    const why = await ask({title: "Challenge this claim?", body: `<p>It's marked <strong>contested</strong> at the next checkpoint, and the planner is told why, so the teams can work out what would settle it.</p><p>What makes you doubt it?</p>`, input: "", ok: "Challenge"});
    if (why === null || !why.trim()) return;
    const r = await runCmd("record_change", [JSON.stringify({do: "claim_status", claim: d.challenge, status: "contested", why: why.trim()})]);
    toast(r.ok ? "Challenged" : "Couldn't challenge it"); if (!r.ok) tell("Couldn't challenge it", `<p>${esc(r.msg)}</p>`);
    loadExplorer(true); return;
  }
  if (d.approve) {
    if (!await ask({title: "Approve the new milestones?", body: "<p>They replace the current milestones at the next checkpoint. Statuses changed since the planner wrote them are kept.</p>", ok: "Approve"})) return;
    const r = await runCmd("approve", [d.approve]); toast(r.ok ? "Approved" : "Couldn't approve it"); if (!r.ok) tell("Couldn't approve it", `<p>${esc(r.msg)}</p>`);
    loadExplorer(true); return;
  }
  if (d.reject) {
    const why = await ask({title: "Reject the proposal?", body: "<p>The milestones stay as they are, and the planner is told why.</p><p>Why?</p>", input: "", ok: "Reject"});
    if (why === null) return;
    const r = await runCmd("reject", [d.reject, why.trim()]); toast(r.ok ? "Rejected" : "Couldn't reject it"); if (!r.ok) tell("Couldn't reject it", `<p>${esc(r.msg)}</p>`);
    loadExplorer(true);
  }
});
setInterval(() => { if (inExplorerView() && (!window.SSE_OK || (XP && XP.plain && XP.plain.busy))) loadExplorer(); }, 3000);

// The research outline is a reading guide. Its links never grant scientific status.
function openQuestion(id = "") {
  startReading();
  if ($("#dlg")?.open) $("#dlg").close();
  xpSel = xpStorySel = id ? "q:" + id : "research";
  store.set("xpStory:" + SEL, xpSel);
  if (!inStoryHow() || !XP) { showStory("how"); return; }
  renderExplorer();
  $("#explorer .xdetail").scrollTop = 0;
  $("#explorer .research h2")?.focus({preventScroll: true});
}
function answerFor(q) {
  const a = plainOf("q:" + q.id);
  if (a && !q.suspended) return a;
  const t = q.legacy && !q.issues.length && XP.knowledge.find(t => t.id === q.id && t.state === "current");
  return t ? {short_answer: t.takeaway, what_we_know: t.explanation, why_uncertain: t.limits} : {};
}
function researchWarning(q) {
  const alerts = q.alerts || q.issues || [];
  return (alerts.length ? `<span class="q-warning">${esc(alerts.join(" "))}</span>` : "") +
    (q.dev_only ? `<span class="hint q-scope">Development data only</span>` : "");
}
function correctionNotice(claims, key) {
  const pending = claims.filter(c => c?.status === "supported" && Object.keys(c.corrections || {}).length);
  if (!pending.length) return "";
  const count = pending.length === 1 ? "1 claim" : pending.length + " claims";
  const links = pending.map(c => {
    const ids = [...new Set(Object.values(c.corrections))];
    const replacements = ids.map((id, i) => `<button class="link" data-xexp="${esc(id)}" title="${esc(id)}">Corrected result${ids.length > 1 ? " " + (i+1) : ""}</button>`);
    const author = c.history?.[0]?.by;
    const independent = /^t\d+-science$/.test(author) ? '<span class="hint">Requires another team’s science reviewer.</span>' : "";
    return `<li>${claimLink(c)}<div>${replacements.join(" · ")} ${independent}</div></li>`;
  });
  return qDrawer("corrections:" + key, `Corrected results awaiting review · ${count}`,
    `<p>These measurements have newer versions. A science reviewer needs to check whether the conclusions still hold.</p>
     <ul class="q-corrections">${links.join("")}</ul>`);
}
function questionRow(q) {
  const a = answerFor(q);
  const n = XP.questions.filter(t => t.parent === q.id && !t.earlier && !t.suspended).length;
  return `<button type="button" class="q-row" data-xquestion="${esc(q.id)}">
    <span><strong>${esc(qTitle(q))}</strong>${researchWarning(q)}
    ${a.short_answer ? `<span class="q-short">${esc(a.short_answer)}</span>` : ""}</span>
    <span class="q-arrow">${n ? `<span class="hint">${n} related</span>` : ""}<span aria-hidden="true">›</span></span></button>`;
}
const qDrawer = (id, title, html) => !html ? "" : `<details class="record-drawer" data-open="${esc(id)}"${xpOpen.has(id) ? " open" : ""}><summary>${esc(title)}</summary>${html}</details>`;
function questionEvidence(q) {
  const experiments = new Map(storyExperiments().map(e => [e.id, e]));
  const rows = q.experiments.map(i => experiments.get(i)).filter(Boolean);
  const groups = new Map();
  for (const r of rows) {
    const key = r.group_key || "exp:" + r.id;
    if (!groups.has(key)) groups.set(key, []);
    groups.get(key).push(r);
  }
  const counts = new Map();
  for (const e of experiments.values()) counts.set(e.group_key, (counts.get(e.group_key) || 0) + 1);
  const picks = new Set(q.key_results || []), direct = new Set(q.direct || []);
  const chosen = picks.size ? picks : direct;
  const seen = new Set(), highlights = [], other = [];
  const date = rs => Math.max(...rs.map(r => r.t || 0));
  const ordered = [...groups].sort(([a,x],[b,y]) => date(y) - date(x) || a.localeCompare(b));
  const concerns = [];
  for (const [key, rs] of ordered) {
    const selected = rs.some(r => chosen.has(r.id));
    const total = counts.get(key) || rs.length;
    const links = new Set(), notes = [];
    for (const r of rs) {
      if (direct.has(r.id)) links.add("Directly linked");
      for (const c of r.claims || []) if (q.claims.includes(c.id)) links.add("Claim " + c.id);
      for (const id of r.hypothesis_ids || []) if (q.hypotheses.includes(id)) links.add(id);
      for (const [role,items] of Object.entries(q.objections[r.id] || {})) {
        for (const text of items) {
          const tag = JSON.stringify([r.run,r.team,r.step,role,text]);
          if (seen.has(tag)) continue;
          seen.add(tag);
          const label = [r.step && "Step "+r.step, role === "science" ? "Science review" : "Bug review"].filter(Boolean).join(" · ");
          notes.push(`<div><strong>${esc(label)}</strong><div class="prose">${md(text)}</div></div>`);
        }
      }
    }
    if (notes.length) concerns.push(qDrawer("review:"+q.id+key, `Review at the time · ${runLabel(rs[0])}`, notes.join("")));
    const preview = rs.slice().sort((a,b) => Number(chosen.has(b.id)) - Number(chosen.has(a.id)));
    const story = experimentStory(key, {single:total === 1,rows:rs});
    const label = [rs[0].step && "Step " + rs[0].step, when(date(rs)), total !== rs.length && `${rs.length} of ${total} runs linked`].filter(Boolean).join(" · ");
    const provenance = [...links].map(esc).join(" · ");
    (selected ? highlights : other).push(`<section class="q-comparison">
      <div class="hint">${esc(label)}</div>
      ${total !== rs.length ? `<strong>Full group</strong> · <button class="link" data-full-group="${esc(rs[0].id)}">View all ${total} runs</button>` : ""}
      ${story}
      ${total === rs.length && key.startsWith("cg:") ? pairedMeasures(rs) : ""}
      ${preview.slice(0,3).map(runLine).join("")}
      ${qDrawer("runs:"+q.id+key, `${Math.max(0,rs.length-3)} more runs`, preview.slice(3).map(runLine).join(""))}
      ${qDrawer("links:"+q.id+key, "Why this is linked", provenance)}
    </section>`);
  }
  const comparisons = highlights.join("") + qDrawer("other:"+q.id, `All other linked work (${other.length})`, other.join("")) +
    qDrawer("reviews:"+q.id, "Earlier reviewer concerns", concerns.join(""));
  const history = q.hypotheses.map(id => XP.hypotheses.find(h => h.id === id)).filter(Boolean).map(hypCardHtml).join("");
  const claims = q.claims.map(id => XP.claims[id]).filter(Boolean).map(claimHtml).join("");
  const topics = q.topics.map(id => XP.knowledge.find(t => t.id === id))
    .filter(t => t && !t.suspended).map(topicCardHtml).join("");
  const plan = XP.milestones.filter(m => q.milestones.includes(m.id))
    .map(m => `<button class="link" data-xsel="${esc(m.id)}">${esc(m.id)} · ${esc(m.title)}</button>`).join("");
  const challenges = q.claims.map(i => XP.claims[i]).filter(c => c && (["refuted","contested","retracted"].includes(c.status) ||
    c.pending?.some(e => ["refuted","contested","retracted"].includes(e.status))));
  const challenge = c => {
    const pending = c.pending?.find(e => ["contested","refuted","retracted"].includes(e.status));
    const label = pending ? "Challenge awaiting review" : CL_STATUS[c.status];
    const reason = pending?.why || (!pending && claimWhy(c));
    return `<p>${claimLink(c)} · ${esc(label)}${reason ? `<br>${mdInline(reason)}` : ""}</p>`;
  };
  return (challenges.length ? `<h3>Challenges and contrary evidence</h3>${challenges.map(challenge).join("")}` : "") +
    (plan ? `<div class="q-plan">Plan ${plan}</div>` : "") +
    qDrawer("results:"+q.id, "Experiments and comparisons", comparisons) +
    qDrawer("ideas:"+q.id, "How our thinking changed", history) +
    qDrawer("sources:"+q.id, "Original evidence and review history", topics + claims);
}
function focusHtml() {
  const jobs = Object.values(XP.storySubgoals || XP.subgoals || {}).filter(s => s.status === "active");
  const active = XP.milestones.filter(m => ["blocked","active"].includes(m.status));
  const status = SNAP ? XP.focus || {} : ST?.state || XP.focus || {};
  const label = SNAP ? "At export" : !running() ? "Stopped" : status.waiting_checkin ? "Waiting for your next task"
    : status.paused ? "Paused" : status.pending?.length ? "Waiting for you" : jobs.length ? "Assigned work" : "Between assignments";
  const cards = jobs.map(job => {
    const q = XP.questions.find(q => !q.suspended && q.id === job.question);
    const summary = job.title || job.summary || job.objective || teamText(job.workstream || "Open assignment");
    const ask = q ? `<button class="link" data-xquestion="${esc(q.id)}">${esc(qTitle(q))}</button>` : "";
    const t = status.teams?.[job.team];
    const state = !running() || status.paused ? "Last assignment" : t?.phase === "wait" ? "Waiting for a job"
      : t?.phase === "error" ? "Blocked" : "";
    return `<li><span class="focus-team">${esc(teamName(job.team))}${state ? " · " + state : ""}</span>
      <button class="link" data-work="${esc(job.id)}">${esc(summary)}</button>
      ${ask && qTitle(q) !== summary ? `<div class="hint">Related question · ${ask}</div>` : ""}</li>`;
  });
  const plans = active.filter(m => !jobs.some(j => j.milestone === m.id)).map(m => {
    const status = m.status === "blocked" ? "Blocked" : "In the plan";
    return `<li>${status} · <button class="link" data-xsel="${esc(m.id)}">${esc(m.title)}</button></li>`;
  });
  const latest = XP.timeline?.[0];
  if ((!running() || status.waiting_checkin) && latest && !cards.length)
    cards.push(`<li>Last change · ${mdInline(latest.reason || latest.label)}</li>`);
  const requests = (XP.proposals || []).map(p => {
    const title = p.diff?.map(m => m.title || m.id).filter(Boolean).join(", ");
    return `<li><button class="link" data-xsel="plan">Review proposed milestone changes</button> · ${esc(title || p.id)}</li>`;
  });
  if (!cards.length && !plans.length && !requests.length && !status.waiting_checkin) return "";
  return `<section class="research-focus"><h3>Current focus <span class="hint">${label}</span></h3>
    <ul>${requests.concat(cards,plans).join("")}</ul></section>`;
}
function timelineHtml(part = null) {
  const related = XP.questions.filter(q => part?.questions?.includes(q.id) && !q.suspended);
  const changes = (XP.timeline || []).filter(e => !part || part.id === e.part ||
    related.some(q => q.hypotheses.includes(e.hypothesis)));
  if (!changes.length) return "";
  const item = e => {
    const attr = e.hypothesis ? `data-xhyp="${esc(e.hypothesis)}" data-revision="${esc(e.eid || "")}"` : `data-xdecision="${e.decision}"`;
    const label = [e.part, e.milestone, noteText(e.label)].filter(Boolean).join(" · ");
    const time = [e.t && when(e.t), e.checkpoint != null && "Checkpoint " + e.checkpoint].filter(Boolean).join(" · ");
    return `<li><button class="link" ${attr}>${esc(label)}</button> <span class="hint">${esc(time)}</span>
      ${e.reason ? `<p>${mdInline(e.reason)}</p>` : ""}</li>`;
  };
  return `<h3>How the approach evolved</h3><ol class="research-arc">${changes.slice(0,3).reverse().map(item).join("")}</ol>` +
    (changes.length > 3 ? qDrawer("arc:"+(part?.id || "all"), "Full history from the beginning",
      `<ol class="research-arc">${changes.slice().reverse().map(item).join("")}</ol>`) : "");
}
function slidePartSummary(id) {
  const list = XP?.slide_nav?.summaries?.parts?.[id] || [];
  return list.map(s => s.sub || s.headline).filter(Boolean);
}
function partsHtml(parts) {
  if (!parts.length) return "";
  const rows = parts.map(c => {
    const text = plainOf("part:" + c.id)?.short_answer || slidePartSummary(c.id)[0] || c.idea || c.approach;
    return `<button type="button" class="q-row" data-xpart="${esc(c.id)}"><span>
      <strong><span class="part-no">${esc(c.id)}</span> ${esc(c.name)}</strong>
      ${text ? `<span class="q-short">${mdInline(text)}</span>` : ""}</span>
      <span class="q-arrow"><span class="hint">${esc(CAP_STATUS[c.status] || "Planned")}</span> ›</span></button>`;
  }).join("");
  return `<h3>How the system works ${slideJump("system")}</h3><div class="q-list">${rows}</div>`;
}
function partComparison(c) {
  const [lead, base, ...rest] = (c.comparison || []).map(id => storyExperiments().find(e => e.id === id));
  if (!lead || !base) return "";
  const key = lead.primary_metric;
  const scope = [c.comparison_shared ? "Shared multi-capability comparison" : "",
    ({exploration:"Development", confirmation:"Confirmation"})[lead.mode], lead.split,
    ["min","lower","minimize","down"].includes(lead.metric_direction) ? "lower is better" : "higher is better"];
  return `<section class="q-comparison part-comparison">
    <span class="hint">${esc(scope.filter(Boolean).join(" · "))}</span>
    ${pairedMeasures([lead, base, ...rest.filter(Boolean)], {inline:true})}
    <button class="link" data-story-result="${esc(lead.id)}" data-from-part="${esc(c.id)}">Read this comparison in Progress →</button>
  </section>`;
}
function plainLifecycleNotices(key) {
  const it = plainItem(key);
  if (!it) return "";
  const out = [];
  const dt = it.as_of ? new Date(it.as_of * 1000).toLocaleDateString([], {month:"short", day:"numeric"}) : "";
  if (it.state === "invalidated") {
    const items = Object.entries(it.invalidated || {}).map(([id, reason]) => {
      const btn = XP.claims?.[id] ? `<button class="link" data-xclaim="${esc(id)}">${esc(id)}</button>`
        : storyExperiments().some(e => e.id === id) ? `<button class="link" data-xexp="${esc(id)}">${esc(id)}</button>`
        : `<code>${esc(id)}</code>`;
      return `<li>${btn} — ${esc(reason)}</li>`;
    }).join("");
    out.push(`<div class="note bad"><strong>Earlier conclusion withheld — cited evidence changed.</strong>${items ? `<ul>${items}</ul>` : ""}</div>`);
  } else if (it.state === "legacy") {
    out.push(`<p class="hint">Earlier summary${dt ? " (as of " + esc(dt) + ")" : ""} · newer work exists and has not been revalidated.</p>`);
  } else if (it.state === "stale_evidence") {
    out.push(`<p class="hint">Summary as of ${esc(dt || "earlier work")} · newer measurements are available below.</p>`);
  }
  if (it.design_ok === false) {
    out.push('<p class="hint">Method updated since this overview was written — showing the updated specification until re-reviewed.</p>');
  }
  if (it.contrary_since?.length) {
    const rows = it.contrary_since.map(c => {
      const btn = c.kind === "claim" ? `<button class="link" data-xclaim="${esc(c.id)}">${esc(c.id)}</button>`
        : `<button class="link" data-xexp="${esc(c.id)}">${esc(c.id)}</button>`;
      return `<li>${btn} · ${esc(c.label || c.status)}</li>`;
    }).join("");
    out.push(`<div class="note bad"><strong>Contrary evidence recorded since this summary:</strong><ul>${rows}</ul></div>`);
  }
  return out.join("");
}
function matchingStoryVisuals(scope, cap = null) {
  if (typeof VZ === "undefined" || !VZ || vzRepo !== SEL) return [];
  const ready = (VZ.items || []).filter(it => !it.busy && (it.version > 0 || it.versions > 0));
  if (!ready.length) return [];
  if (scope === "part" && cap) {
    const idRe = new RegExp(`\\b${cap.id.replace(/[.*+?^${}()|[\]\\]/g, "\\$&")}\\b`, "i");
    const resSet = new Set(cap.results || []);
    return ready.filter(it => {
      const r = it.ref || {};
      if (r.kind === "capability" && r.id === cap.id) return true;
      if (r.kind === "experiment" && resSet.has(r.id)) return true;
      return idRe.test(`${it.title || ""} ${it.caption || ""}`);
    }).slice(0, 3);
  }
  if (scope === "overview") {
    return ready.filter(it => it.kind === "explainer" || !it.ref?.kind || it.ref?.kind === "milestone").slice(0, 2);
  }
  return [];
}
function storyVizHtml(scope, cap = null) {
  const items = matchingStoryVisuals(scope, cap);
  if (!items.length) return "";
  return items.map(it => {
    const key = `sviz:${scope}:${cap?.id || "all"}:${it.id}`;
    const open = xpOpen.has(key);
    const openBtn = SNAP && !SNAP.tabs.includes("viz") ? "" : `<button type="button" class="link" data-open-viz="${esc(it.id)}">Open in Visualizations ↗</button>`;
    return `<details class="story-viz-box" data-open="${esc(key)}"${open ? " open" : ""}>
      <summary><span class="story-viz-head"><span><strong>Visual · ${esc(it.title)}</strong>${it.caption ? ` <span class="hint">— ${esc(it.caption)}</span>` : ""}</span>${openBtn}</span></summary>
      <div class="story-viz-stage" data-vz-id="${esc(it.id)}" data-vz-ver="${esc(it.version || 0)}"></div>
    </details>`;
  }).join("");
}
function partHtml(c) {
  const it = plainItem("part:" + c.id);
  const a = plainOf("part:" + c.id) || {};
  const howItWorks = (it?.design_ok !== false && it?.plain?.how_it_works) || c.idea || "";
  const lifecycle = plainLifecycleNotices("part:" + c.id);
  const slideNotes = slidePartSummary(c.id);
  const associations = (XP.reading_links || []).filter(l => l.part === c.id);
  const latest = Math.max(c.last_progress_t || 0, ...associations.filter(l => l.curated).map(l => l.progress_t || 0));
  const stepDate = row => row.progress_t ? ` · ${esc(tlDate(row.progress_t))}` : "";
  const qs = XP.questions.filter(q => !q.suspended && c.questions?.includes(q.id));
  const linked = new Set([...(c.results || []), ...qs.flatMap(q => q.experiments)]);
  const rows = storyExperiments().filter(r => linked.has(r.id));
  const sharedIds = new Set((c.shared_results || []).filter(id => !linked.has(id)));
  const sharedRowsAll = storyExperiments().filter(r => sharedIds.has(r.id));
  // Deduplicate shared multi-capability runs to one representative per comparison group / step,
  // prioritizing scientific comparisons (cg: non-operational) before isolated single runs.
  const sharedOrdered = [
    ...sharedRowsAll.filter(r => (r.group_key || "").startsWith("cg:") && !isOperationalRun(r)),
    ...sharedRowsAll.filter(r => !(r.group_key || "").startsWith("cg:") && !isOperationalRun(r)),
    ...sharedRowsAll.filter(isOperationalRun),
  ];
  const sharedSeen = new Set(), sharedRows = [];
  for (const r of sharedOrdered) {
    const gk = r.group_key || ("id:" + r.id);
    if (sharedSeen.has(gk)) continue;
    sharedSeen.add(gk);
    sharedRows.push(r);
    if (sharedRows.length >= 16) break;
  }
  const alerts = [...new Set(qs.flatMap(q => q.alerts || []))];
  const unresolved = rows.filter(r => c.concerns?.[r.id] || r.review_status === "disputed" || r.evidence_status !== "current");
  const activeWork = Object.values(XP.storySubgoals || XP.subgoals || {}).filter(s => s.status === "active" && (
    s.primary_capability === c.id || (s.capabilities || []).includes(c.id) ||
    new RegExp(`\\b${c.id}\\b`).test(`${s.title || ""} ${s.objective || ""}`)
  ));
  const paragraph = v => v ? `<p>${mdInline(v)}</p>` : "";
  const runs = list => list.map(e => `<p><button class="link" data-xexp="${esc(e.id)}">${esc(runLabel(e))}</button>
    ${e.review_step || e.step ? ` · <button class="link" data-story-result="${esc(e.id)}" data-from-part="${esc(c.id)}">Step ${esc(e.review_step || e.step)} in Progress</button>${stepDate(e)}` : ""}
    ${e.review_status === "disputed" ? " · Challenged in review" : e.evidence_status !== "current" ? " · Check evidence" : ""}</p>`).join("");
  const caps = XP.capabilities.filter(k => k.status !== "dropped");
  const next = caps[caps.indexOf(c)+1];
  const hasStandards = !!(XP.assessments?.[c.id]?.length);
  const alertSummary = alerts.length === 1 ? `<p class="hint">${esc(alerts[0])}</p>`
    : alerts.length > 1 ? qDrawer("part-alerts:"+c.id, `${alerts.length} evidence notices`, alerts.map(paragraph).join("")) : "";
  const liveBits = [];
  if (activeWork.length) {
    liveBits.push(`<div class="part-live"><strong>Active work</strong><ul>${activeWork.map(s => `<li><button class="link" data-work="${esc(s.id)}">${esc(workTitle(s))}</button> <span class="hint">${esc(workMeta(s))}</span></li>`).join("")}</ul></div>`);
  }
  if (qs.length && qs.every(q => q.dev_only)) liveBits.push("<p>The linked experiments cover only development data.</p>");
  if (a.why_uncertain) liveBits.push(paragraph(a.why_uncertain));
  if (c.verification_issue) liveBits.push(paragraph(c.verification_issue));
  if (a.whats_next) liveBits.push(`<p><strong>Next:</strong> ${mdInline(a.whats_next)}</p>`);
  if (alertSummary) liveBits.push(alertSummary);
  if (unresolved.length) liveBits.push(qDrawer("issues:"+c.id, `Check evidence on ${plural(unresolved.length,"run")}`, runs(unresolved)));
  const learnedBody = XP.summary_only
    ? '<p class="hint">Loading full validated evidence…</p>'
    : (a.short_answer || a.what_we_know)
      ? `${paragraph(a.short_answer)}${a.what_we_know && a.what_we_know !== a.short_answer ? paragraph(a.what_we_know) : ""}`
      : (it?.state !== "invalidated" && slideNotes.length)
        ? `${slideNotes.map(s => `<p>${esc(s)}</p>`).join("")}<p class="hint">From the latest Slides ${slideJump("part:"+c.id)}</p>`
        : (!linked.size && !qs.length && !sharedIds.size ? '<p class="hint">No evidence has been linked yet.</p>'
           : !linked.size && !qs.length && sharedIds.size ? '<p class="hint">Tested in shared multi-capability experiments below alongside other system parts.</p>'
           : '<p class="hint">No reviewed plain-language summary yet. Inspect the linked comparisons below.</p>');
  const curatedLinks = associations.filter(l => l.curated);
  const otherLinks = associations.filter(l => !l.curated);
  const CURATED_ROLE = {win: "What worked", limit: "Where it fell short", turning_point: "Turning point", evidence: "Key test"};
  const curatedHtml = curatedLinks.length ? `<section class="part-curated">
    <h4>Key experiments for this component</h4>
    <ul class="part-curated-list">${curatedLinks.map(l => {
      const stale = !!l.interpretation_stale;
      const roleLbl = stale
        ? (l.claim_status === "retracted" ? "Backing claim retracted"
          : l.claim_status === "refuted" ? "Backing claim refuted"
          : l.claim_status === "contested" ? "Backing claim contested"
          : l.review_status === "disputed" ? "Challenged in review"
          : l.review_status === "awaiting" ? "Awaiting review"
          : "Evidence status changed")
        : (CURATED_ROLE[l.role] || "Key test");
      const issue = l.claim_issue || (l.evidence_status !== "current" ? `Evidence ${l.evidence_status}.` : "");
      const statusNote = stale && issue ? `<span class="q-warning">${esc(issue)}</span>` : "";
      const stepBtn = l.step ? ` · <button class="link" data-story-result="${esc(l.result)}" data-from-part="${esc(c.id)}">Step ${esc(l.step)} in Progress</button>${stepDate(l)}` : "";
      const claimBtn = stale && l.claim && XP.claims?.[l.claim] ? ` · <button class="link" data-xclaim="${esc(l.claim)}">Inspect claim</button>` : "";
      const meta = [roleLbl, l.milestone].filter(Boolean).join(" · ");
      const titleText = stale ? `Original experiment (${l.result})` : l.test;
      const bodyText = stale
        ? "The earlier explanation needs review before it can be shown again."
        : l.why;
      const cmpAttr = String(l.group || "").startsWith("cg:") ? " data-comparison" : "";
      return `<li${stale ? ' class="part-curated-stale"' : ""}><div class="part-curated-head"><span class="part-curated-role">${esc(meta)}</span>${statusNote}</div>
        <div><button class="link" data-xexp="${esc(l.result)}"${cmpAttr}>${esc(titleText)}</button>${stepBtn}${claimBtn}</div>
        <p class="hint">${esc(bodyText)}${!stale && l.claim_caution ? ` (${esc(l.claim_caution)})` : ""}</p></li>`;
    }).join("")}</ul>
    <p class="hint">Curated reading links for context. Original review and claim status are checked live; links do not certify claims.</p>
  </section>` : "";
  return `<article class="research"><div class="q-path"><button class="link" data-xsel="research">Capabilities</button></div>
    <h2 class="xh" tabindex="-1">${esc(c.id)} · ${esc(c.name)}</h2>
    ${latest ? `<div class="hint">Most recent progress made on ${esc(tlDate(latest))}.</div>` : ""}
    <div class="hint">${esc(c.verified ? "Verified" : CAP_STATUS[c.status] || "Planned")} · <button class="link" data-open-records="capabilities">Specification</button> ${slideJump("part:"+c.id)}</div>
    <h3>Current approach</h3>
    ${howItWorks ? `<p class="q-lead">${mdInline(howItWorks)}</p>` : '<p class="hint">No plain-language overview written yet.</p>'}
    ${storyVizHtml("part", c)}
    <h3>What we’ve learned</h3>
    ${lifecycle}
    ${learnedBody}
    ${partComparison(c)}
    ${curatedHtml}
    ${otherLinks.length ? qDrawer("reading:"+c.id, "Related earlier tests ("+otherLinks.length+")",
      '<p class="hint">Links you reviewed for context. These do not establish scientific support.</p>' +
      otherLinks.map(l => `<p><button class="link" data-xexp="${esc(l.result)}" data-comparison>${esc(l.test)}</button>
        <br><span class="hint">Step ${esc(l.step)} · ${esc(l.why)}</span></p>`).join("")) : ""}
    ${liveBits.length ? `<h3>What’s happening now</h3>${liveBits.join("")}` : ""}
    ${XP.plain?.outdated?.includes("part:" + c.id) ? '<p class="hint">This chapter has an update awaiting review.</p>' : ""}
    ${hasStandards ? standardLinks(c.id) : (c.success_bar ? qDrawer("bar:"+c.id, "Acceptance criteria", paragraph(c.success_bar)) : "")}
    ${c.approach && c.approach !== c.idea ? qDrawer("approach:"+c.id, "Technical specification & approach", paragraph(c.approach)) : ""}
    ${rows.length ? qDrawer("runs:"+c.id, `Experiments and comparisons (${rows.length})`, runs(rows)) : ""}
    ${sharedRows.length ? qDrawer("shared:"+c.id, `Shared multi-capability experiments (${sharedIds.size})`,
      '<p class="hint">Runs tagged with 3+ capabilities — shown here for context alongside whole-system integration.</p>' + runs(sharedRows)) : ""}
    ${next ? `<p><button class="link" data-xpart="${esc(next.id)}">Next · ${esc(next.name)} →</button></p>` : '<p><button class="link" data-xsel="synthesis">Putting it together →</button></p>'}
    </article>`;
}

function synthesisHtml() {
  const it = plainItem("research");
  const a = plainOf("research") || {};
  const lifecycle = plainLifecycleNotices("research");
  const slideSum = XP?.slide_nav?.summaries || {};
  const qs = (XP.questions || []).filter(q => !q.suspended);
  const remainder = qs.filter(q => !q.earlier && q.capabilities?.length !== 1);
  const fallback = remainder.slice(0,3).map(q => answerFor(q).what_we_know || answerFor(q).short_answer).filter(Boolean);
  const slideBlocks = (!a.what_we_know && !a.short_answer && it?.state !== "invalidated") ? [
    slideSum.main_point ? `<p class="q-lead">${esc(slideSum.main_point)}</p>` : "",
    ...(slideSum.status || []).map(s => `<p><strong>${esc(s.headline)}</strong>${s.sub ? ` — ${esc(s.sub)}` : ""}</p>`),
    (slideSum.main_point || slideSum.status?.length) ? `<p class="hint">From the latest Slides ${slideJump("status")}</p>` : "",
  ].filter(Boolean) : [];
  const hasProse = !!(a.what_we_know || a.short_answer || lifecycle || slideBlocks.length || fallback.length);
  return `<article class="research"><h2 class="xh" tabindex="-1">Putting it together ${slideJump("status")}</h2>
    ${lifecycle}
    ${[a.what_we_know || a.short_answer, a.why_uncertain, a.whats_next].filter(Boolean).map(v => `<p>${esc(v)}</p>`).join("")}
    ${slideBlocks.join("")}
    ${!a.what_we_know && !slideBlocks.length && it?.state !== "invalidated" ? fallback.map(v => `<p>${esc(v)}</p>`).join("") : ""}
    ${!hasProse ? '<p>There is no reviewed end-to-end account yet. <button class="link" data-tl-latest>Read the latest reports</button></p>' : ""}
    ${qDrawer("cross", "Cross-cutting evidence", remainder.map(questionRow).join(""))}
    ${qDrawer("all-questions", "Earlier research questions", qs.map(questionRow).join(""))}${earlierSummaries()}</article>`;
}
function researchIndex() {
  const parts = XP.capabilities.filter(c => c.status !== "dropped");
  const example = XP.goals?.match(/^##\s+Running examples?[ \t]*\n([\s\S]*?)(?=^##\s|(?![\s\S]))/im);
  return (example ? `<h3>Running example</h3>${md(example[1])}` : "") + storyVizHtml("overview") + partsHtml(parts) +
    (parts.length ? `<p><button class="link" data-xsel="synthesis">Putting it together →</button></p>` : synthesisHtml());
}

function researchHtml(q) {
  const root = !q, parent = q?.parent && XP.questions.find(t => !t.suspended && t.id === q.parent);
  const a = q ? answerFor(q) : plainOf("research") || {};
  const kids = (XP.questions || []).filter(t => !t.suspended && (t.parent === (q?.id || "") ||
    (root && t.parent && !XP.questions.some(p => p.id === t.parent && !p.suspended))));
  const active = kids.filter(t => !t.earlier), earlier = kids.filter(t => t.earlier);
  const section = (title, text) => text ? `<h3>${title}</h3><p>${esc(text)}</p>` : "";
  let h = `<article class="research">`;
  if (q) h += `<div class="q-path"><button class="link" data-xsel="research">Capabilities</button>
    ${parent ? `<span>›</span><button class="link" data-xquestion="${esc(parent.id)}">${esc(qTitle(parent))}</button>` : ""}</div>`;
  const title = q && qTitle(q);
  h += `<h2 class="xh" tabindex="-1">${title ? esc(title) : "Scientific objective"}</h2>${q ? adviceLink("q-" + q.id) : ""}`;
  if (root) {
    const objective = objectiveGist();
    if (XP.goals) h += `<p class="q-lead">${objective} <button class="link" data-open-records="goals">View objective specification →</button></p>`;
    if ((XP.objective_drift || []).length) {
      h += `<div class="note obj-drift-box"><strong>Objective may be out of date with active research</strong> — ${esc(XP.objective_drift[0].summary)} <button type="button" class="link" data-open-records="goals">Review in Records →</button></div>`;
    }
    if (a.short_answer && !kids.some(c => answerFor(c).short_answer === a.short_answer) && a.short_answer !== noteText(objective)) h += `<p>${esc(a.short_answer)}</p>`;

    if (!kids.length && !XP.capabilities.some(c => c.status !== "dropped")) {
      if (!a.short_answer && !a.what_we_know) h += "<p>Reviewed results will appear here as the project progresses.</p>";
      h += '<p><button class="link" data-tl-latest>Follow the work in Progress →</button></p>';
    }
  } else {
    h += researchWarning(q);
    const parts = XP.capabilities.filter(c => q.capabilities?.includes(c.id));
    h += `<div class="q-plan">${parts.map(partLink).join(" · ")} ${slideJump("q:"+q.id)}</div>`;
    h += section("What we know", a.what_we_know || a.short_answer);
    h += section("Why we’re uncertain", a.why_uncertain);
    h += section("What we’re trying next", a.whats_next);
    if (!a.what_we_know && !a.short_answer && !q.suspended && !XP.plain?.outdated?.includes("q:" + q.id))
      h += `<p class="hint">No reviewed answer yet.${q.claims.length || q.experiments.length || q.hypotheses.length ? " You can still inspect the evidence below." : ""}</p>`;
    if (!a.whats_next && q.work.length) h += `<h3>Current work</h3><ul class="now">${q.work.map(i => (XP.storySubgoals || XP.subgoals)[i]).filter(Boolean).map(nowHtml).join("")}</ul>`;
  }
  if (XP.plain?.outdated?.includes(q ? "q:" + q.id : "research"))
    h += `<p class="hint">${q ? "Answer" : "Overview"} pending review. The latest evidence is available below.</p>`;
  const linked = root ? (XP.questions || []).filter(t => !t.suspended) : [q];
  const claims = new Set(linked.flatMap(t => t.claims || []));
  h += correctionNotice([...claims].map(id => XP.claims[id]), q?.id || "research");
  if (root) h += researchIndex(active, earlier);
  else {
    if (active.length) h += `<h3>Related questions</h3><div class="q-list">${active.map(questionRow).join("")}</div>`;
    h += qDrawer("earlier-q:"+q.id, "Earlier questions", earlier.map(questionRow).join(""));
    h += questionEvidence(q);
  }
  if (!SNAP) {
    if (XP.plain?.busy) h += plainBar();
    else if (XP.capabilities.length || storyExperiments().some(e =>
      e.review_status === "reviewed" && e.evidence_status === "current")) {
      const missing = !a.short_answer || XP.plain?.research_stale;
      h += qDrawer("q-tools", "Chapter summaries", plainBar(true));
      if (missing && XP.plain?.model_ok && XP.plain?.review_ok)
        h += `<button class="tool" data-plain="refresh" data-plain-ms="chapters">Update chapters</button>`;
    }
  }
  return h + "</article>";
}

const outlineDrafts = new Map();
async function draftObjectiveAmendment() {
  if (SNAP || !SEL) return;
  const repo = SEL, version = selectionVersion;
  let r;
  try {
    r = await post("/api/record/draft_objective", {repo});
  } catch {
    return toast("Couldn’t draft an objective amendment.");
  }
  if (version !== selectionVersion || repo !== SEL) return;
  if (!r || !r.ok) return tell("Couldn’t draft amendment", esc(r?.msg || "Unable to draft an update."));
  const driftItems = (r.drift || []).map(x => `<li>${esc(x.summary)}</li>`).join("");
  const diffLines = (r.diff || []).map(d => `<div class="obj-diff-line ${esc(d.kind || "ctx")}">${esc(d.text || "")}</div>`).join("");
  const preservedNote = (r.preserved_mixed || []).length
    ? `<p class="hint">Mixed Out of scope restrictions were preserved verbatim so unrelated constraints are never dropped automatically.</p>` : "";
  const ok = await ask({
    title: "Review proposed objective amendment",
    ok: running() ? "Queue amendment for next checkpoint" : "Save objective amendment",
    body: `<p>Nothing has been changed on disk yet. Review the before-and-after changes and edit the proposed <code>research/OBJECTIVE.md</code> below before saving.</p>
      ${driftItems ? `<ul class="plain">${driftItems}</ul>` : ""}${preservedNote}
      ${diffLines ? `<details class="obj-diff-wrap" open><summary>Before &amp; after diff</summary><pre class="obj-diff">${diffLines}</pre></details>` : ""}
      <label class="obj-amend-lbl">Reason<input type="text" id="obj-amend-why" value="${esc(r.why || "")}"></label>
      <label class="obj-amend-lbl">Proposed <code>research/OBJECTIVE.md</code><textarea id="obj-amend-txt" rows="12">${esc(r.proposed || r.current || "")}</textarea></label>`,
  });
  if (!ok || version !== selectionVersion || repo !== SEL) return;
  const goals = $("#obj-amend-txt")?.value || "";
  const why = $("#obj-amend-why")?.value || r.why || "Objective amendment";
  const saved = await post("/api/record/save", {repo, goals, expected_goals: r.current, why});
  if (!saved.ok) return tell("Couldn’t save objective amendment", esc(saved.msg || ""));
  toast(saved.held ? "Objective amendment queued for the next checkpoint." : "Saved updated OBJECTIVE.md.");
  loadExplorer(true);
}

async function organizeQuestions() {
  const repo = SEL;
  if (xpOutlineBusy) return toast("An outline is already in progress.");
  const relink = !!XP.has_outline;
  let draft = outlineDrafts.get(repo);
  if (!!draft?.relink !== relink) draft = null;
  if (!draft) {
    if (!await ask(relink ? {title:"Suggest links for existing questions?", ok:"Preview links",
      body:`The summary writer (${esc(XP.plain?.model_effective || "configured model")}) will use one model call to suggest related system parts and key results. You can review every change before saving.`} : {title:"Organize existing research?", ok:"Preview questions",
      body:`<p>The summary writer (${esc(XP.plain?.model_effective || "configured model")}) will group your objective, claims, hypotheses, milestones and Knowledge into questions. This uses one model call. Preview the result before saving.</p>`})) return;
    xpOutlineBusy = repo;
    renderExplorer();
    try {
      draft = await post("/api/questions", {repo, op:"preview", relink});
      if (!draft.ok) return tell("Couldn’t prepare questions", esc(draft.msg));
      if (!draft.questions.length) return toast("No link changes suggested.");
      outlineDrafts.set(repo, draft);
    } catch (err) { return tell("Couldn’t prepare questions", esc(String(err))); }
    finally { xpOutlineBusy = ""; if (SEL === repo && inStoryHow()) renderExplorer(); }
    if (SEL !== repo || !inStoryHow()) return;
  }
  const row = q => `<li>${esc(q.question)}<div class="hint">${esc(["topics","claims","hypotheses","experiments","milestones"].flatMap(k => q[k]).join(", "))}</div></li>`;
  const changes = draft.questions.map(edit => {
    const q = XP.questions.find(q => q.id === edit.id);
    if (!q) return "";
    const source = id => {
      const run = XP.experiments.find(e => e.id === id);
      return XP.capabilities.find(c => c.id === id)?.name || (run && (run.hypothesis || run.notes || run.metrics_text)) || "";
    };
    return `<h4>${esc(qTitle(q))}</h4>` + ["capabilities","key_results"].filter(k => edit[k]).map(k => {
      const before = q[k] || [], after = edit[k];
      return [...before.filter(i => !after.includes(i)).map(i => ["Remove",i]),
              ...after.filter(i => !before.includes(i)).map(i => ["Add",i])].map(([act,id]) =>
         `<p>${act} <code>${esc(id)}</code> ${esc(source(id))}</p>`).join("");
    }).join("");
  }).join("");
  const body = relink ? changes : draft.questions.filter(q => !q.parent).map(q => `<ul>${row(q)}<li style="list-style:none"><ul>${draft.questions.filter(c => c.parent === q.id).map(row).join("")}</ul></li></ul>`).join("");
  if (!await ask({title:relink ? "Review suggested links" : "Review the proposed outline", wide:true, body:body +
    "<p>Save commits only the outline in your research record. Pause active work before saving. Update summaries separately when ready.</p>", ok:relink ? "Save links" : "Save outline",cancel:"Discard"})) {
    outlineDrafts.delete(repo); if (SEL === repo) renderExplorer(); return;
  }
  const r = await post("/api/questions", {repo, op:"apply", relink, questions:draft.questions, stamp:draft.stamp});
  if (r.ok || r.msg?.includes("changed")) outlineDrafts.delete(repo);
  if (SEL === repo) loadExplorer(true);
  if (!r.ok) tell("Couldn’t save outline", esc(r.msg));
  else toast("Research outline saved");
}
