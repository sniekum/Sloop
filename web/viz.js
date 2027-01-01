// The Visualization tab supports data-backed charts and interactive explainers.
// and conceptual visual explainers (sandboxed HTML/SVG/Canvas). Always read-only against the project repo.
let VZ = null, vzRepo = null, vzSig = "", vzSidebarSig = "", vzPoll = null;
let vzMode = "view", vzSel = null, vzVer = 0, vzDetail = null, vzDetailSig = "";
let vzRef = null, vzDraftPrompt = "", vzRefineOpen = false, vzFrameKey = "", vzLoading = false;
let vzPendingReload = false, vzPendingForce = false, vzMainDeferred = false;
let vzScope = {mode: "strict", experiments: [], files: []}, vzSrcFilter = "";
let vzRefineScope = {mode: "strict", experiments: [], files: []}, vzRefineFilter = "", vzRefineDraft = "";

const VZ_SCOPE_LABELS = {
  strict: "Current & comparable only",
  historical: "Allow historical comparison",
  selected: "Only selected sources",
};
const VZ_SCOPE_HINTS = {
  strict: "Never backfills missing data from older, superseded, or retracted runs — omits missing items and explains why.",
  historical: "Allows comparing across milestones or earlier runs; every series is labeled with its milestone or era.",
  selected: "Enforced at runtime: the extraction script can read ONLY the experiments and files checked below.",
};
function cloneScope(sc) {
  const s = sc && typeof sc === "object" ? sc : {};
  const mode = VZ_SCOPE_LABELS[s.mode] ? s.mode : "strict";
  return {mode, experiments: [...(s.experiments || [])], files: [...(s.files || [])]};
}
function vzScopeLabel(sc) {
  const s = cloneScope(sc);
  if (s.mode === "selected") {
    const n = s.experiments.length + s.files.length;
    return n ? `Selected sources (${n})` : "Selected sources";
  }
  return VZ_SCOPE_LABELS[s.mode] || VZ_SCOPE_LABELS.strict;
}

const vzDark = () => matchMedia("(prefers-color-scheme: dark)").matches;
function vzAge(t) {
  if (!t) return "";
  const s = Math.max(0, Math.round((SNAP ? SNAP.taken : Date.now() / 1000) - t));   // a snapshot: as of when it was taken
  if (s < 60) return "just now";
  const m = Math.round(s / 60);
  if (m < 60) return `${m}m ago`;
  const h = Math.round(m / 60);
  if (h < 48) return `${h}h ago`;
  return `${Math.round(h / 24)}d ago`;
}
function vzElapsed(t) {
  if (!t) return "";
  const s = Math.max(0, Math.round(Date.now() / 1000 - t));
  if (s < 60) return `${s}s`;
  return `${Math.floor(s / 60)}m ${String(s % 60).padStart(2, "0")}s`;
}
function vzCurrent() { return vzMode === "view" ? vzDetail : null; }

function vzAboutDetail(id) {
  const d = (vzDetail && vzDetail.id === id) ? vzDetail : (VZ && (VZ.items || []).find(x => x.id === id));
  if (!d) return null;
  const L = [
    `Visualization “${d.title}” (${d.kind === "explainer" ? "conceptual explainer" : "data-backed chart"}, built by ${d.model || "Visualization model"}).`,
  ];
  if (d.caption) L.push(`Takeaway: ${d.caption}`);
  if (d.how_to_read) L.push(`How to read: ${d.how_to_read}`);
  if (d.caveats) L.push(`Caveats: ${d.caveats}`);
  if (d.milestone) L.push(`Milestone: ${d.milestone}`);
  if (d.scope && d.scope.mode) L.push(`Data scope: ${vzScopeLabel(d.scope)}`);
  const {severe: sW, notes: nW} = classifyVizWarnings(d.warnings);
  if (sW.length || nW.length) L.push("Data notes:", ...[...sW, ...nW].map(w => `- ${w}`));
  if (d.review && d.review.pass === false) {
    L.push(`Reviewer flagged (${d.review.reviewer || "reviewer"}): ${d.review.summary || "See issues below."}`);
    for (const iss of (d.review.issues || [])) L.push(`- [${iss.area || "Visual"}] ${iss.problem || ""}`);
  }
  if ((d.omitted || []).length) L.push("Omitted (no comparable data):", ...d.omitted.map(o => `- ${o.item}: ${o.reason}`));
  if (d.prompt) L.push(`Prompt: ${d.prompt}`);
  if ((d.sources || []).length) L.push("Source files:", ...d.sources.map(s => `- \`${s.path}\``));
  if ((d.table || []).length) L.push("Summary data (sample):", "```json\n" + JSON.stringify(d.table.slice(0, 12), null, 2).slice(0, 2000) + "\n```");
  return {kind: "other", label: `the visualization “${d.title.slice(0, 65)}”`, detail: L.join("\n")};
}

// ── unified context-handoff bus (Explorer, preview modal, future Advisor/Brief/Feed hooks) ──
function vizRefFrom(kind, id) {
  if (kind === "file") {
    const p = String(id || "").trim();
    return p ? {kind: "file", id: p, label: `file \`${p}\``, files: [p], detail: `Referenced project file: \`${p}\``} : null;
  }
  if (kind === "experiment" && XP && XP.on) {
    const e = (XP.experiments || []).find(x => x.id === id);
    if (!e) return {kind: "experiment", id, label: `experiment ${id}`, files: [".herdr-loop/results.jsonl"]};
    const files = [".herdr-loop/results.jsonl", ...(e.artifacts || []).filter(a => !a.image && a.path).map(a => a.path)];
    const lines = [`Experiment \`${e.id}\`${e.milestone ? ` (${e.milestone})` : ""}`];
    if (e.hypothesis) lines.push(`Hypothesis: ${e.hypothesis}`);
    if (e.expected) lines.push(`Expected: ${e.expected}`);
    if (e.metrics_text) lines.push(`Observed metrics: ${e.metrics_text}`);
    if (e.notes) lines.push(`Notes: ${e.notes}`);
    return {kind: "experiment", id: e.id, label: `experiment ${e.id}`, milestone: e.milestone || "", files, detail: lines.join("\n")};
  }
  if (kind === "claim" && XP && XP.claims && XP.claims[id]) {
    const c = XP.claims[id];
    const files = [];
    const lines = [`Claim \`${c.id}\` [${c.status}] (${c.milestone || "no milestone"}): ${c.statement}`];
    if ((c.evidence || []).length) {
      lines.push("Evidence:");
      for (const ev of c.evidence) {
        lines.push(`- ${ev.kind} \`${ev.ref}\`${ev.shows ? `: ${ev.shows}` : ""}`);
        if (ev.kind === "result") files.push(".herdr-loop/results.jsonl");
        else if (ev.kind === "file" && !ev.image && ev.ref) files.push(ev.ref);
      }
    }
    return {kind: "claim", id: c.id, label: `claim ${c.id}`, milestone: c.milestone || "", files, detail: lines.join("\n")};
  }
  if (kind === "evidence" && XP && XP.claims) {
    const s = String(id || ""), sep = s.lastIndexOf(":");
    const cid = sep >= 0 ? s.slice(0, sep) : s, idxStr = sep >= 0 ? s.slice(sep + 1) : "0";
    const c = XP.claims[cid], ev = c && (c.evidence || [])[+idxStr];
    if (!c || !ev) return null;
    if (ev.kind === "result") return vizRefFrom("experiment", ev.ref);
    const files = ev.kind === "file" && ev.ref ? [ev.ref] : [];
    const lines = [`Evidence for claim \`${c.id}\` (${c.milestone || ""}): ${c.statement}`,
                   `Source: ${ev.kind} \`${ev.ref}\`${ev.shows ? ` — ${ev.shows}` : ""}`];
    return {kind: "evidence", id: ev.ref, label: `${ev.ref} (from ${c.id})`, milestone: c.milestone || "", files, detail: lines.join("\n")};
  }
  if (kind === "finding" && XP && XP.findings && XP.findings[id]) {
    const f = XP.findings[id];
    const files = [];
    const lines = [`Finding \`${f.id}\` [${f.status}] (${f.milestone || ""}): ${f.statement}`];
    if (f.why) lines.push(`Why it matters: ${f.why}`);
    for (const cid of f.claims || []) {
      const c = XP.claims[cid];
      if (!c) continue;
      lines.push(`- Claim \`${cid}\` [${c.status}]: ${c.statement}`);
      for (const ev of c.evidence || []) {
        if (ev.kind === "result") files.push(".herdr-loop/results.jsonl");
        else if (ev.kind === "file" && !ev.image && ev.ref) files.push(ev.ref);
      }
    }
    return {kind: "finding", id: f.id, label: `finding ${f.id}`, milestone: f.milestone || "", files, detail: lines.join("\n")};
  }
  if (kind === "milestone" && XP && XP.milestones) {
    const m = XP.milestones.find(x => x.id === id);
    if (!m) return null;
    return {kind: "milestone", id: m.id, label: `${m.id}: ${m.title}`, milestone: m.id, files: [".herdr-loop/results.jsonl"],
            detail: `Milestone ${m.id} (${m.title}). ${m.objective || ""} ${m.stands || ""}`.trim()};
  }
  return id ? {kind: kind || "other", id: String(id), label: String(id), files: []} : null;
}

function vizSuggestionsFor(ref) {
  if (!ref) return (VZ && VZ.starters) || [];
  if (ref.kind === "experiment") {
    return [
      {label: "Predicted vs. observed", prompt: `Plot the observed metrics from experiment ${ref.id} alongside its expected targets or baselines, clearly showing any gap.`},
      {label: "Plot raw artifact data", prompt: `Inspect the data artifact(s) from experiment ${ref.id} and build the clearest interactive chart of the underlying measurements.`},
      {label: "Explain visually", prompt: `Create an interactive visual explanation of what experiment ${ref.id} tested and why its outcome matters for ${ref.milestone || "the project"}.`},
    ];
  }
  if (ref.kind === "claim" || ref.kind === "finding") {
    return [
      {label: "Plot supporting evidence", prompt: `Plot the actual experimental data behind ${ref.label}, including thresholds, comparisons, and any caveats.`},
      {label: "Explain mechanism visually", prompt: `Build an interactive visual explainer illustrating ${ref.label} using our concrete running example.`},
      {label: "Compare across runs", prompt: `Compare all related experiment runs or seeds relevant to ${ref.label} so I can see how consistent the result is.`},
    ];
  }
  if (ref.kind === "file" || ref.kind === "evidence") {
    return [
      {label: "Visualize this data", prompt: `Inspect ${ref.label} and create the most informative interactive chart summarizing its key variables and patterns.`},
      {label: "Distributions & outliers", prompt: `Plot the distribution across samples or groups in ${ref.label} and highlight outliers or failure cases.`},
      {label: "Interactive slice viewer", prompt: `Build a data-backed interactive explainer letting me inspect individual slices or entries from ${ref.label}.`},
    ];
  }
  return (VZ && VZ.starters) || [];
}

function openVisualization({ref = null, prompt = "", autoRun = false, scope = null} = {}) {
  if ($("#dlg") && $("#dlg").open) $("#dlg").close();
  vzRef = ref;
  vzDraftPrompt = String(prompt || "");
  vzScope = scope ? cloneScope(scope) : {mode: "strict", experiments: [], files: []};
  vzSrcFilter = "";
  vzMode = "create";
  vzRefineOpen = false;
  setView("viz");
  renderViz();
  if (autoRun && vzDraftPrompt.trim()) {
    submitVizCreate(vzDraftPrompt.trim());
  } else {
    requestAnimationFrame(() => $("#vz-prompt")?.focus());
  }
}

function openVizItem(id) {
  if (!id) return setView("viz");
  vzSel = id;
  vzVer = 0;
  vzMode = "view";
  vzRefineOpen = false;
  setView("viz");
  loadViz(true);
}

function resetViz() {
  VZ = null; vzRepo = null; vzSig = ""; vzSidebarSig = ""; vzSel = null; vzVer = 0;
  vzDetail = null; vzDetailSig = ""; vzRef = null; vzDraftPrompt = "";
  vzPendingReload = false; vzPendingForce = false; vzMainDeferred = false;
  vzScope = {mode: "strict", experiments: [], files: []}; vzSrcFilter = "";
  vzRefineScope = {mode: "strict", experiments: [], files: []}; vzRefineFilter = ""; vzRefineDraft = "";
  vzRefineOpen = false; vzFrameKey = ""; vzMode = "view";
  clearTimeout(vzPoll);
  const el = $("#viz"); if (el) el.innerHTML = "";
}

// ── loading & polling ──
function vzCreateSig() {
  return JSON.stringify({
    mc: VZ && VZ.model_configured,
    me: VZ && VZ.model_effective,
    ok: VZ && VZ.model_ok,
    rc: VZ && VZ.review_configured,
    re: VZ && VZ.review_effective,
    st: VZ && VZ.starters,
    cat: VZ && VZ.catalog,
    ref: vzRef,
    sc: vzScope,
    fl: vzSrcFilter,
  });
}

async function loadViz(force = false) {
  if (!SEL) return;
  if (vzLoading) {
    vzPendingReload = true;
    if (force) vzPendingForce = true;
    return;
  }
  vzLoading = true;
  vzPendingReload = false;
  vzPendingForce = false;
  clearTimeout(vzPoll);
  try {
    const repo = SEL;
    const seq0 = typeof modelSaveSeq !== "undefined" ? modelSaveSeq : 0;
    const r = await readSelected("/api/viz?repo=" + encodeURIComponent(repo));
    if (repo !== SEL || !r || r.ok === false) return;
    // If a model change completed while this GET was in flight, never overwrite it with stale server state
    if (typeof modelSaveSeq !== "undefined" && modelSaveSeq !== seq0) {
      if (MODEL_CAT && MODEL_CAT.values) {
        if ("DATAVIZ_MODEL" in MODEL_CAT.values) r.model_configured = MODEL_CAT.values.DATAVIZ_MODEL;
        if ("DATAVIZ_REVIEW_MODEL" in MODEL_CAT.values) r.review_configured = MODEL_CAT.values.DATAVIZ_REVIEW_MODEL;
      }
      vzPendingReload = true;
      vzPendingForce = true;
    }
    if (vzRepo !== repo) { vzRepo = repo; vzSel = store.get("vz:" + repo, null); vzVer = 0; vzDetail = null; vzDetailSig = ""; vzSig = ""; vzSidebarSig = ""; vzFrameKey = ""; force = true; }
    VZ = r;
    const items = VZ.items || [];
    if (vzMode === "view") {
      if (!items.length) {
        vzSel = null; vzDetail = null; vzMode = "create";
      } else if (!vzSel || !items.some(x => x.id === vzSel)) {
        vzSel = items[0].id; vzVer = 0; store.set("vz:" + repo, vzSel);
      }
    }
    if (vzMode === "view" && vzSel) {
      // Update sidebar progress independently so background jobs never tear down the main pane / Refine dropdowns
      renderViz({sidebar: true, main: false, background: !force});
      await loadVizDetail(vzSel, vzVer, force);
    } else {
      const cSig = vzCreateSig();
      const mainChanged = force || cSig !== vzSig;
      if (mainChanged) vzSig = cSig;
      renderViz({sidebar: true, main: mainChanged, background: !force});
    }
    if (items.some(x => x.busy)) vzPoll = setTimeout(() => loadViz(false), 1500);
  } catch (e) { } finally {
    vzLoading = false;
    if (vzPendingReload && SEL && VIEW === "viz") {
      const nextForce = vzPendingForce;
      vzPendingReload = false;
      vzPendingForce = false;
      loadViz(nextForce);
    }
  }
}

function vzViewSig(d) {
  const barMeta = [
    VZ && VZ.model_configured,
    VZ && VZ.model_effective,
    VZ && VZ.model_ok,
    VZ && VZ.review_configured,
    vzRefineOpen ? (VZ && VZ.catalog) : null,
  ];
  return JSON.stringify([d, vzRefineOpen, barMeta]);
}

async function loadVizDetail(vid, v = 0, force = false) {
  if (!SEL || !vid) return;
  const repo = SEL;
  try {
    const r = await readSelected(`/api/viz/item?repo=${encodeURIComponent(repo)}&id=${encodeURIComponent(vid)}&v=${encodeURIComponent(v || 0)}`);
    if (!r || repo !== SEL || vid !== vzSel) return;
    const sig = vzViewSig(r);
    vzDetail = r;
    if (force || sig !== vzDetailSig) {
      vzDetailSig = sig;
      renderViz({sidebar: true, main: true, background: !force});
    }
  } catch (e) {
    if (repo !== SEL || vid !== vzSel) return;
    vzDetail = null;
    renderViz({sidebar: true, main: true, background: !force});
  }
}

// ── sandboxed iframe loading & safe auto-height ──
async function mountVizFrame(d) {
  const host = $("#vz-stage");
  if (!host || !d || d.busy || (!d.has_spec && !d.has_html)) return;
  const theme = vzDark() ? "dark" : "light";
  const key = `${SEL}|${d.id}|${d.v}|${d.t}|${theme}`;
  let iframe = host.querySelector("iframe.viz-frame");
  if (iframe && vzFrameKey === key) return;
  vzFrameKey = key;
  try {
    let docHtml = SNAP && await snapFrame(d.id, d.v, theme);
    if (!SNAP) {
      const url = withT(`/api/viz/frame?repo=${encodeURIComponent(SEL)}&id=${encodeURIComponent(d.id)}&v=${encodeURIComponent(d.v)}&theme=${theme}`);
      const resp = await fetch(url);
      if (!resp.ok || vzFrameKey !== key) return;
      docHtml = await resp.text();
    }
    if (!docHtml || vzFrameKey !== key) return;
    iframe = document.createElement("iframe");
    iframe.className = "viz-frame";
    iframe.setAttribute("sandbox", "allow-scripts allow-downloads");
    iframe.setAttribute("referrerpolicy", "no-referrer");
    iframe.setAttribute("title", d.title || "Visualization");
    iframe.style.height = "480px";
    iframe.srcdoc = docHtml;
    host.innerHTML = "";
    host.append(iframe);
  } catch (e) {
    host.innerHTML = `<p class="hint">Couldn't load visualization frame.</p>`;
  }
}

window.addEventListener("message", (e) => {
  if (!e.data || typeof e.data.sloopVizHeight !== "number") return;
  for (const iframe of document.querySelectorAll("iframe.viz-frame")) {
    if (e.source === iframe.contentWindow) {
      const h = Math.max(300, Math.min(2200, Math.round(e.data.sloopVizHeight)));
      iframe.style.height = h + "px";
      break;
    }
  }
});
let vzStoryFetching = false;
async function ensureStoryViz() {
  if (!SEL || vzStoryFetching || (VZ && vzRepo === SEL)) return;
  if (SNAP && !SNAP.tabs.includes("viz")) return;
  vzStoryFetching = true;
  const repo = SEL;
  try {
    const r = await readSelected("/api/viz?repo=" + encodeURIComponent(repo));
    if (repo !== SEL || !r || r.ok === false) return;
    vzRepo = repo;
    VZ = r;
    if (inStoryHow() && typeof renderExplorer === "function" && XP) renderExplorer();
  } catch (e) {} finally { vzStoryFetching = false; }
}
async function mountEmbeddedViz(host, vid, ver) {
  if (!host || !SEL || !vid) return;
  const theme = vzDark() ? "dark" : "light";
  const key = `${SEL}|${vid}|${ver}|${theme}`;
  if (host.dataset.vzKey === key && host.querySelector("iframe.viz-frame")) return;
  host.dataset.vzKey = key;
  host.innerHTML = `<p class="hint">Loading visualization…</p>`;
  try {
    let docHtml = SNAP && await snapFrame(vid, ver, theme);
    if (!SNAP) {
      const url = withT(`/api/viz/frame?repo=${encodeURIComponent(SEL)}&id=${encodeURIComponent(vid)}&v=${encodeURIComponent(ver || 0)}&theme=${theme}`);
      const resp = await fetch(url);
      if (!resp.ok || host.dataset.vzKey !== key) return;
      docHtml = await resp.text();
    }
    if (!docHtml || host.dataset.vzKey !== key) return;
    const iframe = document.createElement("iframe");
    iframe.className = "viz-frame";
    iframe.setAttribute("sandbox", "allow-scripts allow-downloads");
    iframe.setAttribute("referrerpolicy", "no-referrer");
    iframe.setAttribute("title", "Embedded visualization");
    iframe.style.height = "420px";
    iframe.srcdoc = docHtml;
    host.innerHTML = "";
    host.append(iframe);
  } catch (e) {
    host.innerHTML = `<p class="hint">Couldn't load embedded visualization.</p>`;
  }
}
matchMedia("(prefers-color-scheme: dark)").addEventListener("change", () => {
  if (VIEW === "viz" && vzMode === "view" && vzDetail) { vzFrameKey = ""; mountVizFrame(vzDetail); }
  for (const h of document.querySelectorAll(".story-viz-stage[data-vz-id]")) {
    if (h.closest("details")?.open) { h.dataset.vzKey = ""; mountEmbeddedViz(h, h.dataset.vzId, +h.dataset.vzVer || 0); }
  }
});

// ── rendering ──
function vizRefLinkHtml(ref) {
  if (!ref || !ref.kind || !ref.id) return "";
  if (ref.kind === "experiment") return `<button type="button" class="link" data-vz-go="exp:${esc(ref.id)}">${esc(ref.id)}</button>`;
  if (ref.kind === "claim") return `<button type="button" class="link" data-vz-go="claim:${esc(ref.id)}">${esc(ref.id)}</button>`;
  if (ref.kind === "milestone") return `<button type="button" class="link" data-vz-go="ms:${esc(ref.id)}">${esc(ref.id)}</button>`;
  if (ref.kind === "file") return `<button type="button" class="link" data-preview-file="${esc(ref.id)}"><code>${esc(ref.id)}</code></button>`;
  return `<span class="hint">${esc(ref.label || ref.id)}</span>`;
}

function vizTableHtml(rows) {
  if (!rows || !rows.length || typeof rows[0] !== "object") return "";
  const cols = [...new Set(rows.flatMap(r => (r && typeof r === "object") ? Object.keys(r) : []))].slice(0, 12);
  if (!cols.length) return "";
  return `<div class="vz-tbl-wrap"><table class="vz-tbl"><thead><tr>${cols.map(c => `<th>${esc(c)}</th>`).join("")}</tr></thead><tbody>`
    + rows.slice(0, 25).map(r => `<tr>${cols.map(c => `<td>${esc(r[c] === undefined || r[c] === null ? "" : typeof r[c] === "object" ? JSON.stringify(r[c]) : String(r[c]))}</td>`).join("")}</tr>`).join("")
    + `</tbody></table></div>`;
}

function vizScopePickerHtml(which, sc, filterTxt) {
  const s = cloneScope(sc);
  const modeId = which === "refine" ? "vz-refine-scope-mode" : "vz-scope-mode";
  const filtId = which === "refine" ? "vz-refine-src-filter" : "vz-src-filter";
  const cat = (VZ && VZ.catalog) || {experiments: [], files: []};
  const exps = cat.experiments || [], files = cat.files || [];
  const q = String(filterTxt || "").trim().toLowerCase();
  const matchExp = (e) => !q || `${e.id} ${(e.capabilities || []).join(" ")} ${e.assignment || ""} ${e.milestone || ""} ${e.summary || ""} ${e.date || ""}`.toLowerCase().includes(q);
  const matchFile = (f) => !q || `${f.path} ${(f.milestones || []).join(" ")} ${(f.experiments || []).join(" ")}`.toLowerCase().includes(q);
  let pickerBody = "";
  if (s.mode === "selected") {
    const expSet = new Set(s.experiments), fileSet = new Set(s.files);
    const visExps = exps.filter(matchExp), visFiles = files.filter(matchFile);
    const totalCount = exps.length + files.length;
    const selCount = expSet.size + fileSet.size;
    const expRows = visExps.map(e => {
      const warnTag = ["retracted", "superseded", "refuted", "contested"].includes(e.status)
        ? ` <span class="vz-st-tag vz-st-${esc(e.status)}">${esc(e.status)}</span>` : "";
      const meta = [(e.capabilities || []).join(", "), e.assignment, e.milestone, e.date, e.artifact_files && e.artifact_files.length ? `${e.artifact_files.length} file${e.artifact_files.length === 1 ? "" : "s"}` : ""].filter(Boolean).join(" · ");
      return `<label class="vz-pick-row"><input type="checkbox" data-vz-pick="${esc(which)}" data-pick-kind="exp" value="${esc(e.id)}"${expSet.has(e.id) ? " checked" : ""}>`
        + `<span class="vz-pick-main"><strong>${esc(e.id)}</strong>${warnTag}${meta ? ` <span class="hint">${esc(meta)}</span>` : ""}`
        + `${e.summary ? `<span class="vz-pick-sub">${esc(e.summary)}</span>` : ""}</span></label>`;
    }).join("");
    const fileRows = visFiles.map(f => {
      const warnTag = f.retracted ? ` <span class="vz-st-tag vz-st-retracted">retracted</span>` : !f.linked ? ` <span class="vz-st-tag">unlinked</span>` : "";
      const meta = [(f.milestones || []).join(", "), f.date].filter(Boolean).join(" · ");
      return `<label class="vz-pick-row"><input type="checkbox" data-vz-pick="${esc(which)}" data-pick-kind="file" value="${esc(f.path)}"${fileSet.has(f.path) ? " checked" : ""}>`
        + `<span class="vz-pick-main"><code>${esc(f.path)}</code>${warnTag}${meta ? ` <span class="hint">${esc(meta)}</span>` : ""}</span></label>`;
    }).join("");
    pickerBody = `<div class="vz-picker">
      <div class="vz-picker-head">
        ${totalCount > 6 ? `<input type="search" id="${esc(filtId)}" class="vz-pick-search" data-vz-filter="${esc(which)}" value="${esc(filterTxt || "")}" placeholder="Filter experiments or files…">` : ""}
        <span class="hint grow">${selCount ? `${selCount} selected` : "Select experiments or files below"}</span>
        ${selCount ? `<button type="button" class="link" data-vz-pick-clear="${esc(which)}">Clear</button>` : ""}
      </div>
      ${totalCount ? `<div class="vz-picker-list">
        ${visExps.length ? `<div class="vz-pick-sec">Experiments</div>${expRows}` : ""}
        ${visFiles.length ? `<div class="vz-pick-sec">Project data files</div>${fileRows}` : ""}
        ${(!visExps.length && !visFiles.length) ? `<p class="hint">No sources match “${esc(filterTxt)}”.</p>` : ""}
      </div>` : `<p class="hint">No recorded experiments or data files found in this project yet.</p>`}
    </div>`;
  }
  return `<div class="vz-scope-box">
    <div class="vz-scope-row">
      <label class="msel-lbl" for="${esc(modeId)}"><span>Data scope</span>
        <select id="${esc(modeId)}" class="msel vz-scope-sel" data-vz-scope="${esc(which)}">
          <option value="strict"${s.mode === "strict" ? " selected" : ""}>Current &amp; comparable only</option>
          <option value="historical"${s.mode === "historical" ? " selected" : ""}>Allow historical comparison</option>
          <option value="selected"${s.mode === "selected" ? " selected" : ""}>Only selected sources…</option>
        </select>
      </label>
      <span class="hint vz-scope-hint">${esc(VZ_SCOPE_HINTS[s.mode] || "")}</span>
    </div>
    ${pickerBody}
  </div>`;
}

function vizSidebarHtml() {
  const items = (VZ && VZ.items) || [];
  const list = items.map(it => {
    const sel = vzMode === "view" && vzSel === it.id;
    const sub = it.busy ? `${it.stage || "Generating…"}${it.pct ? ` (${it.pct}%)` : ""}`
      : [it.milestone, it.kind === "explainer" ? "Explainer" : "", (it.error && !it.versions) ? (it.error === "Generation canceled." ? "Canceled" : "Failed") : "", vzAge(it.updated_t)].filter(Boolean).join(" · ");
    return `<button type="button" class="xi${sel ? " sel" : ""}" data-vz-sel="${esc(it.id)}">
      <span class="xt">${esc(it.title || "Untitled visual")}</span>
      <span class="xs">${esc(sub)}</span>
    </button>`;
  }).join("");
  return `<nav class="xlist vz-list">
    <button type="button" class="xedit${vzMode === "create" ? " sel" : ""}" id="vz-new">+ New visual</button>
    ${items.length ? `<h3>Saved</h3>${list}` : `<p class="hint vz-empty-rail">Visualizations you build appear here.</p>`}
  </nav>`;
}

function vizComposerHtml() {
  const modelLbl = (VZ && VZ.model_effective) || "configured model";
  const modelOk = !VZ || VZ.model_ok !== false;
  const sugs = vizSuggestionsFor(vzRef);
  const refHasFiles = !!(vzRef && ((vzRef.files || []).length || vzRef.kind === "experiment"));
  const lockChecked = vzScope.mode === "selected" && refHasFiles;
  const refChip = vzRef ? `<div class="vz-refbar">
    <span class="grow">Referencing <strong>${esc(vzRef.label)}</strong>${(vzRef.files || []).length ? ` <span class="hint">(${esc(vzRef.files.slice(0, 3).join(", "))}${vzRef.files.length > 3 ? ` +${vzRef.files.length - 3}` : ""})</span>` : ""}</span>
    ${refHasFiles ? `<label class="vz-ref-lock"><input type="checkbox" id="vz-ref-lock"${lockChecked ? " checked" : ""}> Only these sources</label>` : ""}
    <button type="button" class="quiet" id="vz-ref-clear" aria-label="Remove reference" title="Remove reference">×</button>
  </div>` : "";
  const chips = sugs.length ? `<div class="vz-chips">${sugs.map(s =>
    `<button type="button" class="qchip" data-vz-sug="${esc(s.prompt)}">${esc(s.label)}</button>`).join("")}</div>` : "";
  const modelSel = !SNAP ? `<span class="msel-lbl"><span>Model</span>${modelSelectHtml("DATAVIZ_MODEL", VZ && VZ.model_configured, {ariaLabel: "Visualization model"})}</span>` : "";
  const revSel = !SNAP ? `<span class="msel-lbl"><span>Reviewer</span>${modelSelectHtml("DATAVIZ_REVIEW_MODEL", VZ && VZ.review_configured, {ariaLabel: "Visualization reviewer model", autoLabel: "Auto (other provider)"})}</span>` : "";
  return `<div class="vz-create">
    <h2>Create a visualization or visual explainer</h2>
    <p class="hint">Plot real measurements from project files (verified at runtime with plain-language captions and strict comparability checks) or ask for an interactive diagram explaining a mechanism.</p>
    ${refChip}
    <form id="vz-form">
      <textarea id="vz-prompt" rows="4" placeholder="${vzRef ? "Describe what you want to plot or explain from this reference (or pick a suggestion below)" : "e.g. “Compare held-out accuracy across current M1 experiments against the 80% target” or “Build an interactive explainer of the direct vs. MLP path”"}">${esc(vzDraftPrompt)}</textarea>
      ${chips}
      ${vizScopePickerHtml("create", vzScope, vzSrcFilter)}
      <div class="row vz-form-foot">
        <div class="vz-model-row">${modelSel}${revSel}</div>
        <div class="vz-go-row">
          <span id="vz-busy" class="busy${modelOk ? "" : " err"}">${modelOk ? "⌘↵ to create" : `${esc(modelLbl)} isn't installed — pick another model.`}</span>
          <button type="submit" class="primary" id="vz-go"${modelOk ? "" : " disabled"}>Create</button>
        </div>
      </div>
    </form>
  </div>`;
}

function vizDataUsedHtml(d) {
  if (!d || d.busy || (!d.has_spec && !d.has_html)) return "";
  if (d.kind === "explainer" && !(d.series || []).length && !(d.sources || []).length) {
    return `<div class="vz-used vz-used-expl"><span class="hint">Illustrative visual explainer — no measured experiment data plotted.</span></div>`;
  }
  const series = d.series || [];
  const openedCnt = (d.opened_files || []).length || (d.sources || []).filter(s => s.opened_at_runtime !== false).length;
  const scopeTxt = vzScopeLabel(d.scope);
  const editBtn = SNAP ? "" : `<button type="button" class="quiet" id="vz-edit-sources">Edit sources</button>`;
  const rows = series.map(s => {
    const expLinks = (s.experiments || []).map(eid => `<button type="button" class="link" data-vz-go="exp:${esc(eid)}">${esc(eid)}</button>`).join(", ");
    const msLink = s.milestone ? `<button type="button" class="link" data-vz-go="ms:${esc(s.milestone)}">${esc(s.milestone)}</button>` : "";
    const whereHtml = [msLink, expLinks].filter(Boolean).join(" · ") || `<span class="hint">—</span>`;
    const fileHtml = (s.files || []).length
      ? s.files.map(p => `<button type="button" class="src" data-preview-file="${esc(p)}" title="${esc(p)}">${esc(p)}</button>`).join(" ")
      : `<span class="hint">—</span>`;
    const warnTag = ["retracted", "superseded", "unlinked"].includes(s.status)
      ? `<span class="vz-st-tag vz-st-${esc(s.status)}">${esc(s.status)}</span> ` : "";
    const detBits = [s.date, s.n != null ? `n = ${s.n}` : "", s.note].filter(Boolean).join(" · ");
    return `<tr><td><strong>${esc(s.name)}</strong></td><td>${whereHtml}</td><td>${fileHtml}</td><td class="vz-used-det">${warnTag}${esc(detBits || "—")}</td></tr>`;
  }).join("");
  const summaryBits = [
    scopeTxt,
    series.length ? `${series.length} series` : "",
    openedCnt ? `${openedCnt} file${openedCnt === 1 ? "" : "s"} verified at runtime` : "",
  ].filter(Boolean).join(" · ");
  return `<section class="vz-used">
    <div class="vz-used-head">
      <span class="vz-used-title">Data used</span>
      <span class="hint grow">${esc(summaryBits)}</span>
      ${editBtn}
    </div>
    ${series.length ? `<div class="vz-tbl-wrap"><table class="vz-tbl vz-used-tbl">
      <thead><tr><th>Series / group</th><th>Milestone / run</th><th>Source file(s)</th><th>Scope &amp; details</th></tr></thead>
      <tbody>${rows}</tbody>
    </table></div>` : `<div class="vz-used-fallback">${(d.sources || []).map(s => `<button type="button" class="src" data-preview-file="${esc(s.path)}">${esc(s.path)}</button>`).join(" ") || `<span class="hint">No source files recorded.</span>`}</div>`}
  </section>`;
}

function classifyVizWarnings(warnings) {
  const severe = [], notes = [];
  for (const raw of (warnings || [])) {
    const w = String(raw || "").trim();
    if (!w) continue;
    // Skip internal file-plumbing messages (especially from older saved charts); all files are already listed in Data used.
    if (/^(Extraction read file\(s\) not listed|Reads unlinked file\(s\) not tied)/i.test(w)) continue;
    if (/\b(retracted|superseded|check evidence|evidence changed)\b/i.test(w)) severe.push(w);
    else notes.push(w);
  }
  return {severe, notes};
}

function vizViewHtml(d) {
  if (!d) return `<p class="hint">Loading visualization…</p>`;
  const metaBits = [];
  if (d.kind === "explainer") metaBits.push(`<span class="vz-kind-note">Conceptual explainer (illustrative)</span>`);
  else if (d.scope && d.scope.mode) metaBits.push(`<span>${esc(vzScopeLabel(d.scope))}</span>`);
  if (d.milestone) metaBits.push(`<button type="button" class="link" data-vz-go="ms:${esc(d.milestone)}">${esc(d.milestone)}</button>`);
  const rLink = vizRefLinkHtml(d.ref);
  if (rLink && (!d.milestone || d.ref.kind !== "milestone")) metaBits.push(rLink);
  if (d.model) metaBits.push(`<span>${esc(d.model)}</span>`);
  if (d.t) metaBits.push(`<span>${esc(vzAge(d.t))}</span>`);
  const rev = d.review && typeof d.review === "object" ? d.review : null;
  if (!SNAP && !d.busy && rev && rev.pass === false) {
    const revTip = [rev.summary, ...(rev.issues || []).map(x => `${x.area || "Visual"}: ${x.problem || ""}`)].filter(Boolean).join(" · ");
    metaBits.push(`<span class="pl-doubt" tabindex="0" data-tip="${esc(revTip || "The Visualization reviewer flagged remaining issues.")}" data-tip-title="Visualization reviewer note">Visual flagged</span>`);
  }

  const verSel = (d.versions || []).length > 1
    ? `<select id="vz-ver" class="vz-ver" aria-label="Version">${d.versions.map(v =>
        `<option value="${v.v}"${v.v === d.v ? " selected" : ""}>v${v.v}${v.v === d.versions[0].v ? " (latest)" : ""}</option>`).join("")}</select>`
    : "";

  const {severe: vzSevereWarns, notes: vzDataNotes} = classifyVizWarnings(d.warnings);
  const warnBanner = !d.busy && vzSevereWarns.length
    ? `<div class="vz-warn" role="alert">
        <div class="vz-warn-body">
          <strong>Check the evidence</strong>
          <ul>${vzSevereWarns.map(w => `<li>${esc(w)}</li>`).join("")}</ul>
        </div>
        ${SNAP ? "" : `<button type="button" class="quiet" id="vz-warn-edit">Edit sources</button>`}
      </div>`
    : "";
  const dataNotesHtml = !d.busy && vzDataNotes.length
    ? `<details class="vz-notes">
        <summary>Data note${vzDataNotes.length > 1 ? `s (${vzDataNotes.length})` : ""}</summary>
        <div class="vz-notes-body">
          <ul>${vzDataNotes.map(w => `<li>${esc(w)}</li>`).join("")}</ul>
          ${SNAP ? "" : `<button type="button" class="quiet" data-vz-edit-sources="1">Edit sources</button>`}
        </div>
      </details>`
    : "";

  const omitNote = !d.busy && (d.omitted || []).length
    ? `<div class="vz-omit">
        <strong>Not shown (no comparable current data):</strong>
        <ul>${d.omitted.map(o => `<li><strong>${esc(o.item)}:</strong> ${esc(o.reason)}</li>`).join("")}</ul>
      </div>`
    : "";

  const staleBar = d.stale && !d.busy
    ? `<div class="vz-stale"><span>Source data changed since this visual was built.</span><button type="button" class="tool" data-vz-rerun="${esc(d.id)}">Re-run data</button></div>`
    : "";

  const exportUrl = withT(`/api/viz/export?repo=${encodeURIComponent(SEL)}&id=${encodeURIComponent(d.id)}&v=${encodeURIComponent(d.v || 0)}&theme=${vzDark() ? "dark" : "light"}`);
  const acts = d.busy
    ? ""
    : `${verSel}
       <button type="button" class="tool" id="vz-refine-btn">${vzRefineOpen ? "Close refine" : "Refine"}</button>
       <button type="button" class="tool" data-ask="viz" data-askid="${esc(d.id)}">Ask Advisor</button>
       ${(d.has_spec || d.has_html) ? `<a class="btn-link tool" href="${esc(exportUrl)}" download>Export HTML</a>` : ""}
       <button type="button" class="tool danger" data-vz-del="${esc(d.id)}">Delete</button>`;

  const modelOk = !VZ || VZ.model_ok !== false;
  const modelLbl = (VZ && VZ.model_effective) || "configured model";
  const viewModelSel = !SNAP ? `<span class="msel-lbl"><span>Model</span>${modelSelectHtml("DATAVIZ_MODEL", VZ && VZ.model_configured, {ariaLabel: "Visualization model"})}</span>` : "";
  const viewRevSel = !SNAP ? `<span class="msel-lbl"><span>Reviewer</span>${modelSelectHtml("DATAVIZ_REVIEW_MODEL", VZ && VZ.review_configured, {ariaLabel: "Visualization reviewer model", autoLabel: "Auto (other provider)"})}</span>` : "";
  const regenBar = !SNAP ? `<div class="vz-genbar">
    ${SNAP ? "" : `<details class="writing-options"><summary>Models</summary>${viewModelSel}${viewRevSel}</details>`}
    <span class="vz-genbar-acts">
      ${!modelOk ? `<span class="busy err">${esc(modelLbl)} isn't installed</span>` : ""}
      ${d.busy
        ? `<button type="button" class="tool" data-vz-stop="${esc(d.id)}">Cancel generation</button>`
        : `<button type="button" class="tool" data-vz-regen="${esc(d.id)}" title="Rebuild this visualization from scratch with the selected model and reviewer"${!modelOk ? " disabled" : ""}>Regenerate</button>`}
    </span>
  </div>` : "";
  const refineBox = vzRefineOpen && !d.busy ? `<form id="vz-refine-form" class="vz-refine">
    <textarea id="vz-refine-text" rows="2" placeholder="Describe how to adjust this visual (or just change Data scope / sources below and press Update visual)">${esc(vzRefineDraft)}</textarea>
    ${vizScopePickerHtml("refine", vzRefineScope, vzRefineFilter)}
    <div class="row end"><span id="vz-refine-busy" class="busy">⌘↵ to update</span>
      <button type="submit" class="primary" id="vz-refine-go"${modelOk ? "" : " disabled"}>Update visual</button></div>
  </form>` : "";

  const canceled = d.error === "Generation canceled.";
  let stageHtml;
  if (d.busy) {
    const prog = typeof progressBarHtml === "function"
      ? progressBarHtml({
          pct: d.pct || 18,
          ariaLabel: "Visualization generation progress",
          steps: Array.isArray(d.steps) && d.steps.length ? d.steps : null,
          detail: "Inspecting project files read-only and verifying data comparability",
          startedAt: d.started_t || d.t || 0,
        })
      : "";
    stageHtml = `<div class="vz-working"><div class="prog-head"><span class="dot working"></span><span class="prog-head-title">${esc(d.stage || "Building visualization…")}</span></div>${prog}</div>`;
  } else if (d.error && !d.has_spec && !d.has_html) {
    stageHtml = `<div class="vz-failed"><p class="${canceled ? "hint" : "busy err"}">${esc(d.error)}</p><div class="row"><button type="button" id="vz-retry">Edit prompt &amp; retry</button></div></div>`;
  } else {
    stageHtml = `${d.error && !canceled ? `<div class="hint br-err">Last update issue: ${esc(d.error)}</div>` : ""}<div id="vz-stage" class="vz-stage"><p class="hint">Rendering…</p></div>`;
  }

  const explainBox = (!d.busy && (d.caption || d.how_to_read || d.caveats))
    ? `<section class="vz-explain">
        ${d.caption ? `<p class="vz-cap">${mdInline(d.caption)}</p>` : ""}
        ${d.how_to_read ? `<p class="vz-how"><span class="vz-elbl">How to read this:</span> ${mdInline(d.how_to_read)}</p>` : ""}
        ${d.caveats ? `<p class="vz-cav"><span class="vz-elbl">Caveats:</span> ${mdInline(d.caveats)}</p>` : ""}
      </section>`
    : "";

  const srcList = (d.sources || []).length
    ? `<div class="vz-prov-row"><span class="lbl">Verified files read:</span> ${d.sources.map(s =>
        `<button type="button" class="src" data-preview-file="${esc(s.path)}" title="${esc(s.path)}">${esc(s.path)}${s.auto_detected ? " (auto-detected)" : ""}</button>`).join(" ")}</div>`
    : "";
  const provHint = (d.sources || []).length
    ? ` — ${d.sources.length} file${d.sources.length === 1 ? "" : "s"} audited${d.has_extract ? " · verified by extract.py" : ""}`
    : d.kind === "explainer" ? " — illustrative visual explainer" : "";
  const revRow = rev ? `<div class="vz-prov-row"><span class="lbl">Review${rev.reviewer ? ` (${esc(rev.reviewer)})` : ""}${visualReviewLabel(rev)}:</span> ${esc(rev.summary || (rev.pass === false ? "Flagged remaining issues." : "Passed review."))}${visualReviewNote(rev)}${(rev.issues || []).length ? `<ul class="vz-rev-issues">${rev.issues.map(x => `<li><strong>${esc(x.area || "Visual")}:</strong> ${esc(x.problem || "")}${x.fix ? ` <span class="hint">(${esc(x.fix)})</span>` : ""}</li>`).join("")}</ul>` : ""}</div>` : "";
  const provDrawer = (!d.busy && (d.has_spec || d.has_html)) ? `<details class="vz-prov">
    <summary>Data &amp; provenance<span class="hint">${esc(provHint)}</span></summary>
    <div class="vz-prov-body">
      ${d.prompt ? `<div class="vz-prov-row"><span class="lbl">Prompt:</span> ${esc(d.prompt)}</div>` : ""}
      ${revRow}
      ${srcList}
      ${d.has_extract ? `<div class="row" style="margin:6px 0"><button type="button" data-vz-rerun="${esc(d.id)}">Re-run data (no LLM)</button><span class="hint">Re-executes the saved read-only extraction script against current files under the same data scope.</span></div>` : ""}
      ${vizTableHtml(d.table)}
      ${d.extract_py ? `<details class="vz-code-det"><summary>Extraction script (<code>extract.py</code>)</summary><pre class="prev-code">${esc(d.extract_py)}</pre></details>` : ""}
    </div>
  </details>` : "";

  return `<div class="vz-view">
    <div class="vz-head">
      <div class="vz-title-col">
        <h2>${esc(d.title || "Untitled visual")}</h2>
        <div class="vz-meta">${metaBits.join('<span class="br-sep">·</span>')}</div>
      </div>
      <div class="vz-acts">${acts}</div>
    </div>
    ${regenBar}
    ${warnBanner}
    ${omitNote}
    ${staleBar}
    ${refineBox}
    ${stageHtml}
    ${explainBox}
    ${dataNotesHtml}
    ${vizDataUsedHtml(d)}
    ${provDrawer}
  </div>`;
}

function renderViz({sidebar = true, main = true, background = false} = {}) {
  const box = $("#viz");
  if (!box) return;
  if (!SEL) { box.innerHTML = ""; vzSidebarSig = ""; return; }
  const layout = box.querySelector(":scope > .vz-layout");
  const sbEl = layout && layout.querySelector(":scope > .vz-list");
  const mainEl = layout && layout.querySelector(":scope > .vz-main");

  if (!layout || !sbEl || !mainEl) {
    const sbHtml = vizSidebarHtml();
    const mainHtml = vzMode === "create" ? vizComposerHtml() : vizViewHtml(vzDetail);
    vzSidebarSig = sbHtml;
    if (vzMode === "create") vzSig = vzCreateSig();
    else if (vzDetail) vzDetailSig = vzViewSig(vzDetail);
    vzMainDeferred = false;
    box.innerHTML = `<div class="xp vz-layout">${sbHtml}<div class="xdetail vz-main">${mainHtml}</div></div>`;
    if (vzMode === "view" && vzDetail && !vzDetail.busy && (vzDetail.has_spec || vzDetail.has_html)) {
      vzFrameKey = "";
      mountVizFrame(vzDetail);
    }
    markTerms(box.querySelector(".vz-explain"));
    return;
  }

  if (sidebar) {
    const sbHtml = vizSidebarHtml();
    if (sbHtml !== vzSidebarSig) {
      vzSidebarSig = sbHtml;
      const tmp = document.createElement("div");
      tmp.innerHTML = sbHtml;
      if (tmp.firstElementChild) sbEl.replaceWith(tmp.firstElementChild);
    }
  }
  if (!main) return;

  // Never tear down .vz-main while the user has a <select> dropdown open/focused inside it
  const activeEl = document.activeElement;
  if (activeEl && mainEl.contains(activeEl) && activeEl.tagName === "SELECT"
      && (background || activeEl.closest(".mpick"))) {
    vzMainDeferred = true;
    return;
  }
  vzMainDeferred = false;

  // Preserve active input focus and caret across re-renders
  const focusId = activeEl && mainEl.contains(activeEl) && activeEl.id ? activeEl.id : "";
  const selA = (focusId && typeof activeEl.selectionStart === "number") ? activeEl.selectionStart : 0;
  const selB = (focusId && typeof activeEl.selectionEnd === "number") ? activeEl.selectionEnd : 0;
  if ($("#vz-prompt")) vzDraftPrompt = $("#vz-prompt").value;
  if ($("#vz-refine-text")) vzRefineDraft = $("#vz-refine-text").value;
  const mainHtml = vzMode === "create" ? vizComposerHtml() : vizViewHtml(vzDetail);
  // Keep existing iframe intact if the exact same frame key is still active
  const existingFrame = (vzMode === "view" && vzDetail && !vzDetail.busy) ? $("#vz-stage iframe.viz-frame") : null;
  const keepKey = existingFrame && vzFrameKey === `${SEL}|${vzDetail.id}|${vzDetail.v}|${vzDetail.t}|${vzDark() ? "dark" : "light"}`;
  if (vzMode === "create") vzSig = vzCreateSig();
  else if (vzDetail) vzDetailSig = vzViewSig(vzDetail);
  mainEl.innerHTML = mainHtml;
  if (focusId) {
    const el = document.getElementById(focusId);
    if (el) { el.focus(); if (typeof el.setSelectionRange === "function") try { el.setSelectionRange(selA, selB); } catch (e) {} }
  }
  if (vzMode === "view" && vzDetail && !vzDetail.busy && (vzDetail.has_spec || vzDetail.has_html)) {
    if (keepKey) {
      const st = $("#vz-stage");
      if (st) { st.innerHTML = ""; st.append(existingFrame); }
    } else {
      vzFrameKey = "";
      mountVizFrame(vzDetail);
    }
  }
  markTerms(mainEl.querySelector(".vz-explain"));
}

// ── actions ──
async function submitVizCreate(promptText) {
  if (!SEL || !promptText) return;
  const btn = $("#vz-go"), busy = $("#vz-busy");
  if (vzScope.mode === "selected" && !vzScope.experiments.length && !vzScope.files.length) {
    if (busy) { busy.className = "busy err"; busy.textContent = "Select at least one experiment or data file, or switch Data scope."; }
    return;
  }
  if (btn) btn.disabled = true;
  if (busy) { busy.className = "busy"; busy.textContent = "Starting…"; }
  const r = await post("/api/viz", {repo: SEL, op: "create", prompt: promptText, ref: vzRef, scope: vzScope});
  if (!r.ok) {
    if (btn) btn.disabled = false;
    if (busy) { busy.className = "busy err"; busy.textContent = r.msg || "Couldn't start visualization."; }
    return;
  }
  vzSel = r.id; vzVer = 0; vzMode = "view"; vzRef = null; vzDraftPrompt = "";
  vzScope = {mode: "strict", experiments: [], files: []}; vzSrcFilter = "";
  vzRefineOpen = false; vzFrameKey = "";
  store.set("vz:" + SEL, vzSel);
  loadViz(true);
}

async function submitVizRefine(promptText) {
  if (!SEL || !vzSel) return;
  const btn = $("#vz-refine-go"), busy = $("#vz-refine-busy");
  if (vzRefineScope.mode === "selected" && !vzRefineScope.experiments.length && !vzRefineScope.files.length) {
    if (busy) { busy.className = "busy err"; busy.textContent = "Select at least one experiment or data file, or switch Data scope."; }
    return;
  }
  const cleanPrompt = String(promptText || "").trim()
    || "Rebuild this visualization using the updated data scope and selected sources.";
  if (btn) btn.disabled = true;
  if (busy) { busy.className = "busy"; busy.textContent = "Updating…"; }
  const r = await post("/api/viz", {repo: SEL, op: "refine", id: vzSel, prompt: cleanPrompt, scope: vzRefineScope});
  if (!r.ok) {
    if (btn) btn.disabled = false;
    if (busy) { busy.className = "busy err"; busy.textContent = r.msg || "Couldn't refine visualization."; }
    return;
  }
  vzVer = 0; vzRefineOpen = false; vzRefineDraft = ""; vzFrameKey = "";
  loadViz(true);
}

function openRefineSources(d, forceSelected = false) {
  if (!d) return;
  const base = cloneScope(d.scope);
  if (forceSelected) {
    base.mode = "selected";
    if (!base.experiments.length && !base.files.length) {
      const exps = new Set(), files = new Set();
      for (const s of (d.series || [])) {
        for (const e of (s.experiments || [])) exps.add(e);
        for (const f of (s.files || [])) files.add(f);
      }
      if (!exps.size && !files.size) {
        for (const s of (d.sources || [])) if (s.path) files.add(s.path);
      }
      base.experiments = [...exps];
      base.files = [...files];
    }
  }
  vzRefineScope = base;
  vzRefineFilter = "";
  vzRefineOpen = true;
  renderViz();
  requestAnimationFrame(() => $("#vz-refine-text")?.focus());
}

document.addEventListener("click", async (e) => {
  // Global extensible handoff: [data-viz] from Explorer, preview modal, Advisor, etc.
  const trigger = e.target.closest("[data-viz]");
  if (trigger) {
    e.preventDefault(); e.stopPropagation();
    openVisualization({ref: vizRefFrom(trigger.dataset.viz, trigger.dataset.vizid)});
    return;
  }
  if (!e.target.closest("#viz")) return;
  const b = e.target.closest("button"); if (!b) return;
  if (b.id === "vz-new") {
    vzMode = "create"; vzRef = null; vzDraftPrompt = "";
    vzScope = {mode: "strict", experiments: [], files: []}; vzSrcFilter = "";
    vzRefineOpen = false; renderViz();
    requestAnimationFrame(() => $("#vz-prompt")?.focus());
    return;
  }
  if (b.id === "vz-ref-clear") { vzRef = null; renderViz(); $("#vz-prompt")?.focus(); return; }
  if (b.dataset.vzPickClear) {
    const tgt = b.dataset.vzPickClear === "refine" ? vzRefineScope : vzScope;
    tgt.experiments = []; tgt.files = [];
    renderViz();
    return;
  }
  if (b.dataset.vzSel) {
    vzSel = b.dataset.vzSel; vzVer = 0; vzMode = "view"; vzRefineOpen = false; vzFrameKey = "";
    store.set("vz:" + SEL, vzSel);
    loadVizDetail(vzSel, 0, true);
    return;
  }
  if (b.dataset.vzSug) {
    vzDraftPrompt = b.dataset.vzSug;
    submitVizCreate(b.dataset.vzSug);
    return;
  }
  if (b.id === "vz-refine-btn") {
    if (!vzRefineOpen && vzDetail) { openRefineSources(vzDetail, false); return; }
    vzRefineOpen = !vzRefineOpen; renderViz();
    return;
  }
  if (b.id === "vz-edit-sources" || b.id === "vz-warn-edit" || b.dataset.vzEditSources) {
    openRefineSources(vzDetail, true);
    return;
  }
  if (b.id === "vz-retry" && vzDetail) {
    openVisualization({ref: vzDetail.ref && vzDetail.ref.id ? vzDetail.ref : null, prompt: vzDetail.prompt || "", scope: vzDetail.scope});
    return;
  }
  if (b.dataset.vzStop) {
    b.disabled = true;
    const r = await post("/api/viz", {repo: SEL, op: "stop", id: b.dataset.vzStop});
    if (r.ok) toast("Canceling visualization…");
    else { b.disabled = false; tell("Couldn't cancel generation", esc(r.msg || "Try again.")); }
    loadViz(true);
    return;
  }
  if (b.dataset.vzRegen) {
    b.disabled = true;
    const r = await post("/api/viz", {repo: SEL, op: "regenerate", id: b.dataset.vzRegen});
    if (r.ok) { vzVer = 0; vzRefineOpen = false; vzFrameKey = ""; loadViz(true); }
    else { b.disabled = false; tell("Couldn't regenerate", `<p>${esc(r.msg || "Regeneration failed.")}</p>`); }
    return;
  }
  if (b.dataset.vzRerun) {
    b.disabled = true;
    const r = await post("/api/viz", {repo: SEL, op: "rerun", id: b.dataset.vzRerun, v: vzVer});
    if (r.ok) { toast("Data refreshed"); vzFrameKey = ""; loadViz(true); }
    else { b.disabled = false; tell("Couldn't re-run data", `<p>${esc(r.msg || "Extraction failed.")}</p>`); }
    return;
  }
  if (b.dataset.vzDel) {
    if (!await ask({title: "Delete this visualization?", body: "<p>This removes the saved visualization and its version history. Your project files aren't touched.</p>", ok: "Delete", danger: true})) return;
    const r = await post("/api/viz", {repo: SEL, op: "delete", id: b.dataset.vzDel});
    if (r.ok) {
      toast("Deleted");
      if (vzSel === b.dataset.vzDel) { vzSel = null; vzDetail = null; vzFrameKey = ""; }
      loadViz(true);
    }
    return;
  }
  if (b.dataset.vzGo) {
    const s = b.dataset.vzGo, sep = s.indexOf(":"), k = s.slice(0, sep), id = s.slice(sep + 1);
    if (k === "ms") openMilestone(id);
    else if (k === "claim") openClaim(id);
    else if (k === "exp") openExperiment(id);
  }
});

document.addEventListener("change", (e) => {
  const t = e.target;
  if (!t) return;
  if (t.id === "vz-ver" && vzSel) {
    vzVer = parseInt(t.value, 10) || 0;
    vzFrameKey = "";
    loadVizDetail(vzSel, vzVer, true);
  } else if (t.id === "vz-ref-lock" && vzRef) {
    if (t.checked) {
      vzScope = {
        mode: "selected",
        experiments: vzRef.kind === "experiment" && vzRef.id ? [vzRef.id] : [],
        files: [...(vzRef.files || [])],
      };
    } else {
      vzScope = {mode: "strict", experiments: [], files: []};
    }
    renderViz();
  } else if (t.dataset && t.dataset.vzScope) {
    const tgt = t.dataset.vzScope === "refine" ? vzRefineScope : vzScope;
    tgt.mode = t.value;
    if (tgt.mode === "selected" && !tgt.experiments.length && !tgt.files.length && t.dataset.vzScope === "create" && vzRef) {
      if (vzRef.kind === "experiment" && vzRef.id) tgt.experiments = [vzRef.id];
      if ((vzRef.files || []).length) tgt.files = [...vzRef.files];
    }
    renderViz();
  } else if (t.dataset && t.dataset.vzPick) {
    const tgt = t.dataset.vzPick === "refine" ? vzRefineScope : vzScope;
    const list = t.dataset.pickKind === "exp" ? tgt.experiments : tgt.files;
    const val = t.value;
    if (t.checked) { if (!list.includes(val)) list.push(val); }
    else { const idx = list.indexOf(val); if (idx >= 0) list.splice(idx, 1); }
    renderViz();
  }
});

document.addEventListener("focusout", (e) => {
  if (vzMainDeferred && e.target && e.target.tagName === "SELECT" && e.target.closest("#viz .vz-main")) {
    setTimeout(() => {
      if (!vzMainDeferred) return;
      const cur = document.activeElement;
      if (cur && cur.tagName === "SELECT" && cur.closest("#viz .vz-main")) return;
      vzMainDeferred = false;
      renderViz({sidebar: false, main: true, background: false});
    }, 0);
  }
});

document.addEventListener("input", (e) => {
  const t = e.target;
  if (t && t.dataset && t.dataset.vzFilter) {
    if (t.dataset.vzFilter === "refine") vzRefineFilter = t.value;
    else vzSrcFilter = t.value;
    renderViz();
  }
});

document.addEventListener("submit", (e) => {
  if (e.target && e.target.id === "vz-form") {
    e.preventDefault();
    const txt = ($("#vz-prompt")?.value || "").trim();
    if (txt) submitVizCreate(txt);
  } else if (e.target && e.target.id === "vz-refine-form") {
    e.preventDefault();
    const txt = ($("#vz-refine-text")?.value || "").trim();
    const scopeChanged = vzDetail && JSON.stringify(cloneScope(vzDetail.scope)) !== JSON.stringify(cloneScope(vzRefineScope));
    if (txt || scopeChanged) submitVizRefine(txt);
  }
});

document.addEventListener("keydown", (e) => {
  if ((e.metaKey || e.ctrlKey) && e.key === "Enter") {
    if (e.target && e.target.id === "vz-prompt") { e.preventDefault(); $("#vz-form")?.requestSubmit(); }
    else if (e.target && e.target.id === "vz-refine-text") { e.preventDefault(); $("#vz-refine-form")?.requestSubmit(); }
  }
});
