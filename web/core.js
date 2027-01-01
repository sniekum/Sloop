// Helpers shared by the page's scripts: requests, storage, dialogs, clipboard, glossary popover, artifact preview, state.
const $ = (s) => document.querySelector(s);
const esc = (s) => String(s ?? "").replace(/[&<>"']/g, c => ({"&":"&amp;","<":"&lt;",">":"&gt;",'"':"&quot;","'":"&#39;"}[c]));
function visualReviewLabel(review) {
  const v = review?.visual;
  if (!v) return "";
  if (v.status === "before_refresh") return " · reviewed before data refresh";
  if (v.status === "reviewed") return " · visual review confirmed";
  if (v.status === "unavailable") return " · text only (preview unavailable)";
  return " · image inspection unconfirmed";
}
function visualReviewNote(review) {
  const v = review?.visual;
  return v?.status === "reviewed" && v.summary ? ` <span class="hint">${esc(v.summary)}</span>` : "";
}
const store = {get(k, d) { try { const v = localStorage.getItem(k); return v === null ? d : JSON.parse(v); } catch (e) { return d; } },
               set(k, v) { try { localStorage.setItem(k, JSON.stringify(v)); } catch (e) {} }};
const withT = (p) => p + (p.includes("?") ? "&" : "?") + "t=" + encodeURIComponent(TOKEN);
const SNAP = typeof SNAPSHOT === "undefined" ? null : SNAPSHOT;   // an exported, read-only snapshot (web/snapshot.js)
async function get(path) { if (SNAP) return snapGet(path); const r = await fetch(withT(path), {cache: "no-store"}); return r.json(); }
// A project can be closed and selected again before an earlier response arrives.
let selectionVersion = 0;
async function readSelected(path) {
  const version = selectionVersion, repo = SEL;
  const data = await get(path);
  return version === selectionVersion && repo === SEL ? data : null;
}
async function post(path, body) {
  if (SNAP) return {ok: false, msg: "This is a read-only snapshot."};
  const r = await fetch(path, {method: "POST", headers: {"Content-Type": "application/json", "X-Token": TOKEN}, body: JSON.stringify(body || {})});
  try { return await r.json(); } catch (e) { return {ok: false, msg: "HTTP " + r.status}; }
}
const inWindow = () => !!(window.pywebview && window.pywebview.api);
const IS_MAC = /Mac|iPhone|iPad/.test(navigator.platform);
let toastTimer = null;
function toast(text) { const el = $("#toast"); el.textContent = text; el.classList.add("on"); clearTimeout(toastTimer); toastTimer = setTimeout(() => el.classList.remove("on"), 1400); }
async function copyText(text) {   // the window's own clipboard first (WebKit in an app can refuse the web clipboard)
  if (!text) return;
  let ok = false;
  try { if (inWindow() && window.pywebview.api.copy_text) ok = !!(await window.pywebview.api.copy_text(text)); } catch (e) {}
  if (!ok) try { await navigator.clipboard.writeText(text); ok = true; } catch (e) {}
  if (!ok) { const ta = document.createElement("textarea"); ta.value = text; ta.style.cssText = "position:fixed;opacity:0;top:0";
    document.body.appendChild(ta); ta.select(); try { ok = document.execCommand("copy"); } catch (e) {} ta.remove(); if (curTerm) curTerm.term.focus(); }
  toast(ok ? "Copied" : "Couldn't copy");
}
async function readClipboard() {
  try { if (inWindow() && window.pywebview.api.paste_text) { const t = await window.pywebview.api.paste_text(); if (t !== null && t !== undefined) return t; } } catch (e) {}
  try { return await navigator.clipboard.readText(); } catch (e) { return null; }
}

// ── a small modal instead of the browser's alert/confirm/prompt ──
function ask({title, body = "", input = null, ok = "OK", cancel = "Cancel", danger = false, wide = false, rows = 3}) {
  const d = $("#dlg");
  if (d.open) d.close();
  d.classList.toggle("wide", !!wide);
  $("#dlg-title").textContent = title; $("#dlg-body").innerHTML = body;
  $("#dlg-input-wrap").hidden = input === null; $("#dlg-input").value = input || ""; $("#dlg-input").rows = rows;
  $("#dlg-ok").textContent = ok; $("#dlg-cancel").textContent = cancel; $("#dlg-cancel").hidden = cancel === null;
  $("#dlg-ok").className = danger ? "danger" : "primary";
  return new Promise(res => {
    d.onclose = () => { d.classList.remove("wide"); $("#dlg-input").rows = 3; res(d.returnValue === "ok" ? (input === null ? true : $("#dlg-input").value) : (input === null ? false : null)); };
    d.returnValue = ""; d.showModal(); (input === null ? $("#dlg-ok") : $("#dlg-input")).focus();
  });
}
const tell = (title, body, wide = false) => ask({title, body, cancel: null, wide});
// an Ask button: opens the read-only Advisor about one item (aboutItem in chat.js says what it is told)
const askBtn = (kind, id) => `<button class="askit" data-ask="${kind}" data-askid="${esc(id)}" title="Ask the Research Advisor about this">Ask</button>`;

// ── universal instant glossary popover (OBJECTIVE.md + auto-harvested brief terms + core fallback + on-demand Explain) ──
let GLOSSARY = [], GLOSS_MAP = new Map(), GLOSS_RE = null;
let glossRepo = null, glossFullRepo = null, glossLoading = false, popHideTimer = null, explainTarget = null;

function parseGlossaryText(goalsText) {
  const out = [], lines = String(goalsText || "").split("\n");
  let on = false;
  for (const line of lines) {
    if (/^#{1,3}\s/.test(line)) { on = /^#{1,3}\s+(Terms|Glossary)\b/i.test(line); continue; }
    if (!on) continue;
    let m = /^\s*[-*]\s+\*\*(.+?)\*\*\s*[:—–-]?\s*(.+)$/.exec(line);
    if (!m) m = /^\s*[-*]\s+([^:]{2,50}?)\s*:\s*(.+)$/.exec(line);
    if (!m) continue;
    const rawName = m[1].replace(/\*|`/g, "").trim();
    const def = m[2].replace(/^[:—–-]\s*/, "").replace(/\*\*|`/g, "").trim();
    const names = [rawName.replace(/\s*\([^)]*\)\s*$/, ""), ...(/\(([^)]+)\)/.exec(rawName) || [, ""])[1].split(/[,;/]| or /)]
      .map(x => x.trim()).filter(x => x.length >= 2);
    if (names.length && def) out.push({term: rawName, names, definition: def, example: "", source: "objective"});
  }
  return out;
}
function _compileGlossary(items) {
  const flat = [], seen = new Set();
  for (const it of items || []) {
    const def = it.definition || it.def || "";
    if (!def) continue;
    const names = (it.names && it.names.length ? it.names : [it.name || it.term]).filter(x => x && String(x).trim().length >= 2);
    for (const raw of names) {
      const n = String(raw).trim(), k = n.toLowerCase();
      if (n.length < 2 || seen.has(k)) continue;
      seen.add(k);
      const caps = n === n.toUpperCase() && /[A-Z]/.test(n);
      flat.push({name: n, full: it.term || it.full || n, def, example: it.example || "", source: it.source || "", caps});
    }
  }
  flat.sort((a, b) => b.name.length - a.name.length);
  GLOSSARY = flat;
  GLOSS_MAP = new Map();
  const alts = [];
  for (const t of flat) {
    GLOSS_MAP.set(t.name.toLowerCase(), t);
    const escW = t.name.replace(/[.*+?^${}()|[\]\\]/g, "\\$&");
    const allowPlural = (t.caps && t.name.length >= 2 && !t.name.endsWith("S"))
      || (!t.caps && t.name.length >= 4 && /[a-rt-z]$/i.test(t.name));
    alts.push(allowPlural ? `${escW}s?` : escW);
  }
  GLOSS_RE = alts.length ? new RegExp(`(^|[^\\w-])(${alts.join("|")})(?![\\w-])`, "gi") : null;
}
function setGlossaryList(repo, items, full = true) {
  glossRepo = repo;
  if (full) glossFullRepo = repo;
  _compileGlossary(items);
  markVisibleTerms();
}
function setGlossary(repo, goalsText) {
  const objItems = parseGlossaryText(goalsText);
  if (!objItems.length && glossRepo === repo && GLOSSARY.length) return;
  const rest = glossRepo === repo
    ? GLOSSARY.filter(t => t.source !== "objective").map(t => ({term: t.full, names: [t.name], definition: t.def, example: t.example, source: t.source}))
    : [];
  setGlossaryList(repo, [...objItems, ...rest], glossFullRepo === repo);
}
async function ensureGlossary(repo, force = false) {
  if (!repo || (!force && glossFullRepo === repo) || glossLoading) return;
  glossLoading = true;
  try {
    const r = await get("/api/glossary?repo=" + encodeURIComponent(repo));
    if (r && Array.isArray(r.terms) && repo === SEL) setGlossaryList(repo, r.terms, true);
  } catch (e) {} finally { glossLoading = false; }
}
function markTerms(root) {
  if (!GLOSS_RE || !root) return;
  const skip = "code, pre, button, a, input, textarea, select, h1, h2, .katex, .term, .pill, .spill, .ck, .hint, .mid, .badge, .badge-ro, .badge-live, summary";
  const walk = document.createTreeWalker(root, NodeFilter.SHOW_TEXT, {acceptNode: n => {
    const p = n.parentElement;
    if (!p || p.closest(skip)) return NodeFilter.FILTER_REJECT;
    const det = p.closest("details");
    if (det && !det.open) return NodeFilter.FILTER_REJECT;
    return NodeFilter.FILTER_ACCEPT;
  }});
  const nodes = [];
  for (let n = walk.nextNode(); n; n = walk.nextNode()) nodes.push(n);
  for (const n of nodes) {
    const txt = n.nodeValue;
    if (!txt || txt.length < 2) continue;
    GLOSS_RE.lastIndex = 0;
    let m; const matches = [];
    while ((m = GLOSS_RE.exec(txt)) !== null) {
      const lead = m[1], hit = m[2], at = m.index + lead.length;
      const low = hit.toLowerCase();
      let entry = GLOSS_MAP.get(low);
      if (!entry && low.endsWith("s")) entry = GLOSS_MAP.get(low.slice(0, -1));
      if (!entry) { GLOSS_RE.lastIndex = at + 1; continue; }
      if (entry.caps && hit.slice(0, entry.name.length) !== entry.name) {
        GLOSS_RE.lastIndex = at + hit.length;
        continue;
      }
      matches.push({at, len: hit.length, text: hit, entry});
      GLOSS_RE.lastIndex = at + hit.length;
    }
    if (!matches.length) continue;
    const frag = document.createDocumentFragment();
    let pos = 0;
    for (const x of matches) {
      if (x.at > pos) frag.appendChild(document.createTextNode(txt.slice(pos, x.at)));
      const span = document.createElement("span");
      span.className = "term"; span.tabIndex = 0;
      span.dataset.term = x.entry.full; span.dataset.def = x.entry.def;
      if (x.entry.example) span.dataset.ex = x.entry.example;
      span.textContent = x.text;
      frag.appendChild(span);
      pos = x.at + x.len;
    }
    if (pos < txt.length) frag.appendChild(document.createTextNode(txt.slice(pos)));
    if (n.parentNode) n.parentNode.replaceChild(frag, n);
  }
}
function markVisibleTerms() {
  if (!GLOSS_RE) return;
  for (const sel of ["#cc-objective", "#requests", "#status-slot", "#briefing-slot", "#notes", "#convo", "#feed", "#slides .slide", "#viz .vz-cap", "#code .cd-md", "#chat-msgs"]) {
    const el = $(sel);
    if (el && !el.hidden) markTerms(el);
  }
  const memory = $("#memory-body");
  if (memory && !$("#v-memory").hidden) markTerms(memory);
  const xd = $("#explorer .xdetail");
  if (xd && inExplorerView() && (typeof xpSel === "undefined" || xpSel !== "goals")) markTerms(xd);
}
function positionTermPop(rect) {
  const pop = $("#term-pop"); if (!pop || !rect) return;
  const pw = Math.min(350, window.innerWidth - 20);
  pop.style.maxWidth = pw + "px";
  const left = Math.max(10, Math.min(window.innerWidth - pw - 10, rect.left));
  const ph = pop.offsetHeight || 90;
  const top = (rect.bottom + 8 + ph < window.innerHeight) ? (rect.bottom + 8) : Math.max(10, rect.top - ph - 8);
  pop.style.left = left + "px"; pop.style.top = top + "px";
}
function showTermPopContent(term, def, rect, ex = "", loading = false, isErr = false, showAsk = true) {
  const pop = $("#term-pop"); if (!pop || !rect) return;
  clearTimeout(popHideTimer);
  const ask = showAsk && !SNAP && !loading && !isErr && def
    ? `<button type="button" class="quiet" data-ask-term="${esc(term)}" data-ask-def="${esc(def)}">Ask Advisor</button>`
    : "";
  const body = loading ? `<div class="tp-b hint">${esc(def || "Explaining…")}</div>`
    : `<div class="tp-b${isErr ? " err" : ""}">${esc(def)}</div>${ex ? `<div class="tp-ex">Example: ${esc(ex)}</div>` : ""}`;
  pop.innerHTML = (term || ask ? `<div class="tp-h"><strong>${esc(term)}</strong>${ask}</div>` : "") + body;
  pop.hidden = false;
  positionTermPop(rect);
}
function showTermPop(el) {
  if (!el) return;
  if (el.dataset.tip) {
    const title = el.dataset.tipTitle || "";
    showTermPopContent(title, el.dataset.tip, el.getBoundingClientRect(), "", false, false, false);
    return;
  }
  const term = el.dataset.term || el.textContent, def = el.dataset.def || "";
  if (!def) return;
  showTermPopContent(term, def, el.getBoundingClientRect(), el.dataset.ex || "", false, false, true);
}
function hideTermPop(delay = 0) {
  const pop = $("#term-pop"); if (!pop) return;
  clearTimeout(popHideTimer);
  if (delay) popHideTimer = setTimeout(() => { pop.hidden = true; }, delay);
  else pop.hidden = true;
}
function ensureExplainPill() {
  let el = $("#explain-pill");
  if (!el) {
    el = document.createElement("button");
    el.id = "explain-pill"; el.type = "button"; el.className = "explain-pill"; el.hidden = true;
    el.addEventListener("mousedown", e => e.preventDefault());
    document.body.appendChild(el);
  }
  return el;
}
function hideExplainPill() {
  explainTarget = null;
  const el = $("#explain-pill"); if (el) el.hidden = true;
}
function selectionContext(node, term) {
  const host = (node && node.nodeType === 3 ? node.parentElement : node)?.closest?.("p, li, td, .prose, .oc-d, .ctx, .br-lead, .mem-kv, .mem-card-title");
  const raw = ((host && host.textContent) || "").replace(/\s+/g, " ").trim();
  if (!raw) return "";
  if (raw.length <= 300) return raw;
  const idx = raw.toLowerCase().indexOf(term.toLowerCase());
  if (idx < 0) return raw.slice(0, 300);
  return raw.slice(Math.max(0, idx - 120), Math.min(raw.length, idx + term.length + 140));
}
function showExplainPillForSelection() {
  if (!SEL || SNAP) { hideExplainPill(); return; }   // a snapshot can't ask for an explanation
  const sel = window.getSelection();
  if (!sel || sel.isCollapsed || sel.rangeCount === 0) { hideExplainPill(); return; }
  const range = sel.getRangeAt(0), anc = range.commonAncestorContainer;
  const el = anc.nodeType === 3 ? anc.parentElement : anc;
  if (!el || el.closest("input, textarea, select, code, pre, #term-pop, #explain-pill, dialog, .side")) { hideExplainPill(); return; }
  if (!el.closest("#v-overview, #v-story, #v-evidence, #v-viz, #v-memory, #v-code, #instr, #chat-msgs")) { hideExplainPill(); return; }
  const raw = sel.toString().trim();
  const termEl = el.closest(".term");
  if (termEl && raw.toLowerCase() === termEl.textContent.trim().toLowerCase()) { hideExplainPill(); return; }
  if (!raw || raw.includes("\n") || raw.length < 2 || raw.length > 60) { hideExplainPill(); return; }
  if (raw.split(/\s+/).length > 5 || !/[a-zA-Z]/.test(raw)) { hideExplainPill(); return; }
  const rect = range.getBoundingClientRect();
  if (!rect || (!rect.width && !rect.height)) { hideExplainPill(); return; }
  const pill = ensureExplainPill();
  explainTarget = {term: raw, context: selectionContext(anc, raw), rect: {left: rect.left, right: rect.right, top: rect.top, bottom: rect.bottom}};
  pill.textContent = `Explain “${raw.length > 26 ? raw.slice(0, 25) + "…" : raw}”`;
  pill.hidden = false;
  const pw = pill.offsetWidth || 110, ph = pill.offsetHeight || 28;
  const left = Math.max(10, Math.min(window.innerWidth - pw - 10, rect.left + (rect.width - pw) / 2));
  const top = rect.top - ph - 8 > 8 ? rect.top - ph - 8 : rect.bottom + 8;
  pill.style.left = left + "px"; pill.style.top = top + "px";
  const sa = $(".selask"); if (sa) sa.hidden = true;
}
async function explainTermAt(term, context, rect) {
  if (!SEL || !term || SNAP) return;
  hideExplainPill();
  const repo = SEL;
  showTermPopContent(term, "Explaining in project context…", rect, "", true);
  try {
    const r = await post("/api/glossary/explain", {repo, term, context: context || ""});
    if (repo !== SEL) return;
    if (r && r.ok && r.definition) {
      showTermPopContent(r.term || term, r.definition, rect, r.example || "");
      if (Array.isArray(r.terms)) setGlossaryList(repo, r.terms);
    } else {
      showTermPopContent(term, (r && r.msg) || "Couldn't explain this term right now.", rect, "", false, true);
    }
  } catch (e) {
    showTermPopContent(term, "Couldn't reach Sloop to explain this term.", rect, "", false, true);
  }
}
function wordAtPoint(x, y) {
  let range = null;
  if (document.caretRangeFromPoint) range = document.caretRangeFromPoint(x, y);
  else if (document.caretPositionFromPoint) {
    const pos = document.caretPositionFromPoint(x, y);
    if (pos) { range = document.createRange(); range.setStart(pos.offsetNode, pos.offset); range.collapse(true); }
  }
  if (!range || range.startContainer.nodeType !== 3) return null;
  const node = range.startContainer, txt = node.nodeValue || "";
  let i = range.startOffset, j = i;
  while (i > 0 && /[\w-]/.test(txt[i - 1])) i--;
  while (j < txt.length && /[\w-]/.test(txt[j])) j++;
  const word = txt.slice(i, j).replace(/^-+|-+$/g, "");
  if (word.length < 2 || !/[a-zA-Z]/.test(word)) return null;
  const wr = document.createRange(); wr.setStart(node, i); wr.setEnd(node, j);
  return {term: word, context: selectionContext(node, word), rect: wr.getBoundingClientRect()};
}
document.addEventListener("mouseover", e => { const t = e.target.closest(".term, [data-tip]"); if (t) showTermPop(t); });
document.addEventListener("mouseout", e => { if (e.target.closest(".term, [data-tip]") && !e.relatedTarget?.closest?.("#term-pop")) hideTermPop(180); });
document.addEventListener("focusin", e => { const t = e.target.closest(".term, [data-tip]"); if (t) showTermPop(t); });
document.addEventListener("focusout", e => { if (e.target.closest(".term, [data-tip]") && !e.relatedTarget?.closest?.("#term-pop")) hideTermPop(120); });
document.addEventListener("mouseup", e => {
  if (e.target.closest("#explain-pill, #term-pop")) return;
  setTimeout(showExplainPillForSelection, 0);
});
document.addEventListener("keyup", e => {
  if (e.key === "Escape") { hideExplainPill(); hideTermPop(0); return; }
  if (e.shiftKey) showExplainPillForSelection();
});
document.addEventListener("click", e => {
  if (e.target.closest("#explain-pill")) {
    e.preventDefault(); e.stopPropagation();
    const tgt = explainTarget;
    if (tgt) explainTermAt(tgt.term, tgt.context, tgt.rect);
    return;
  }
  const askT = e.target.closest("[data-ask-term]");
  if (askT) {
    hideTermPop(0);
    if (typeof askAbout === "function") askAbout({kind: "term", label: `the term “${askT.dataset.askTerm}”`, detail: `Glossary term: **${askT.dataset.askTerm}** — ${askT.dataset.askDef}`});
    return;
  }
  const t = e.target.closest(".term, [data-tip]");
  if (t && !t.matches("button, a")) { showTermPop(t); return; }
  if (e.altKey && !e.target.closest("a, button, input, textarea, select, code, pre, #term-pop, .side")
      && e.target.closest("#v-overview, #v-story, #v-evidence, #v-viz, #v-memory, #v-code, #instr, #chat-msgs")) {
    const hit = wordAtPoint(e.clientX, e.clientY);
    if (hit) { e.preventDefault(); explainTermAt(hit.term, hit.context, hit.rect); return; }
  }
  hideExplainPill();
  if (!e.target.closest("#term-pop")) hideTermPop(0);
});
document.addEventListener("scroll", () => { hideTermPop(0); hideExplainPill(); }, true);
$("#term-pop")?.addEventListener("mouseenter", () => clearTimeout(popHideTimer));
$("#term-pop")?.addEventListener("mouseleave", () => hideTermPop(120));

// ── read-only artifact & commit diff preview modal ──
function diffHtml(patch) {
  return `<pre class="diff-view">${String(patch || "").split("\n").map(l => {
    const cls = l.startsWith("+++") || l.startsWith("---") ? "dh" : l.startsWith("@@") ? "du"
      : l.startsWith("+") ? "da" : l.startsWith("-") ? "dd" : "";
    return cls ? `<span class="${cls}">${esc(l)}</span>` : esc(l);
  }).join("\n")}</pre>`;
}
async function openPreview(kind, ref) {
  if (!SEL || !ref) return;
  try {
    const r = await get(`/api/preview?repo=${encodeURIComponent(SEL)}&kind=${encodeURIComponent(kind)}&ref=${encodeURIComponent(ref)}`);
    if (!r || r.ok === false) return tell("Couldn't preview it", `<p>${esc((r && r.msg) || "File or commit not found.")}</p>`);
    if (r.kind === "commit") {
      const body = `<div class="prev-meta"><code>${esc(r.short)}</code> · ${esc(r.author)} · ${esc(r.date)}</div>
        <p><strong>${esc(r.subject)}</strong></p>
        ${r.stat ? `<pre class="prev-stat">${esc(r.stat)}</pre>` : ""}
        ${diffHtml(r.patch)}
        ${r.truncated ? `<p class="hint">Showing the first part of this diff.</p>` : ""}`;
      return tell(`Commit ${r.short}`, body, true);
    }
    if (r.kind === "image") {
      return tell(r.path, `<img class="prev-img" alt="" src="${esc(fileUrl(SEL, r.path))}">`, true);
    }
    const isDataFile = /\.(csv|tsv|json|jsonl|npz|npy|parquet|pkl|pt|h5)$/i.test(r.path || "");
    const vizBtn = isDataFile ? `<div class="row" style="margin:0 0 8px"><button type="button" data-viz="file" data-vizid="${esc(r.path)}">Open in Visualization</button></div>` : "";
    if (r.kind === "binary") {
      return tell(r.path, `${vizBtn}<p class="hint">Binary file (${r.size} bytes) — can't be previewed as text.</p>`);
    }
    const base = r.path.includes("/") ? r.path.replace(/[^/]*$/, "") : "";
    const content = r.markdown ? `<div class="prose">${md(r.content, {repo: SEL, base, verbatim: true})}</div>`
      : `<pre class="prev-code">${esc(r.content)}</pre>`;
    tell(r.path, `${vizBtn}${content}${r.truncated ? `<p class="hint">Showing the first 60 KB of this file (${r.size} bytes total).</p>` : ""}`, true);
  } catch (e) {
    tell("Couldn't preview it", `<p>${esc(e.message || "Preview failed.")}</p>`);
  }
}

// ── inline Model + Thinking Effort pickers (per-surface, synced via /api/models & /api/config) ──
let MODEL_CAT = null, modelCatLoading = null, modelSaveSeq = 0;
const EFFORT_LABELS_FALLBACK = {persistent: "Persistent", ultra: "Ultra", max: "Max", xhigh: "XHigh", high: "High", medium: "Medium", low: "Low"};
function effortLabel(e) {
  const k = String(e || "").toLowerCase();
  return (MODEL_CAT && MODEL_CAT.efforts && MODEL_CAT.efforts[k]) || EFFORT_LABELS_FALLBACK[k] || e;
}
function splitModelSpec(raw) {
  let s = String(raw || "").trim();
  if (MODEL_CAT && MODEL_CAT.agy_reverse && MODEL_CAT.agy_reverse[s]) s = MODEL_CAT.agy_reverse[s];
  const at = s.lastIndexOf("@");
  if (at > 0) {
    const eff = s.slice(at + 1).trim().toLowerCase();
    if (EFFORT_LABELS_FALLBACK[eff] || (MODEL_CAT && MODEL_CAT.efforts && MODEL_CAT.efforts[eff])) {
      return {base: s.slice(0, at).trim(), effort: eff};
    }
  }
  return {base: s, effort: ""};
}
function findModelOption(base) {
  if (!base || !MODEL_CAT || !Array.isArray(MODEL_CAT.groups)) return null;
  for (const grp of MODEL_CAT.groups) {
    for (const o of grp.options || []) if (o.value === base) return o;
  }
  return null;
}
function refreshModelPickers() {
  if (typeof renderBriefing === "function" && typeof BR !== "undefined" && BR) renderBriefing();
  if (typeof renderChat === "function" && typeof chOpen !== "undefined" && chOpen && typeof CH !== "undefined" && CH) renderChat();
  if (typeof renderRecordChat === "function" && typeof RE !== "undefined" && RE && typeof RC !== "undefined" && RC) renderRecordChat();
  if (typeof renderViz === "function" && VIEW === "viz" && typeof VZ !== "undefined" && VZ) renderViz();
  if (typeof renderExplorer === "function" && inExplorerView() && typeof XP !== "undefined" && XP) renderExplorer();
  if (typeof renderSlides === "function" && inStorySlides() && typeof SL !== "undefined" && SL) renderSlides();
}
async function ensureModels(force = false) {
  if (SNAP || (MODEL_CAT && !force)) return MODEL_CAT;
  // The import prompt can arrive during startup. Wait for the catalog so effort choices are available.
  if (modelCatLoading) return modelCatLoading;
  modelCatLoading = get("/api/models" + (force ? "?refresh=1" : "")).then(r => {
    if (r && Array.isArray(r.groups)) {
      MODEL_CAT = r;
      refreshModelPickers();
    }
    return MODEL_CAT;
  }).catch(() => MODEL_CAT).finally(() => { modelCatLoading = null; });
  return modelCatLoading;
}
function modelSelectHtml(settingKey, currentVal, {ariaLabel = "Model", autoLabel = "", cls = "", deferSave = false} = {}) {
  if (SNAP) return "";
  const raw = currentVal !== undefined && currentVal !== null
    ? String(currentVal)
    : String((MODEL_CAT && MODEL_CAT.values && MODEL_CAT.values[settingKey]) || "");
  const {base, effort} = splitModelSpec(raw);
  const defAuto = autoLabel || ((settingKey === "PLAIN_REVIEW_MODEL" || settingKey === "SLIDES_REVIEW_MODEL" || settingKey === "DATAVIZ_REVIEW_MODEL") ? "Auto (other provider)" : "Auto");
  let matched = base === "";
  let opts = `<option value=""${base === "" ? " selected" : ""}>${esc(defAuto)}</option>`;
  for (const grp of (MODEL_CAT && MODEL_CAT.groups) || []) {
    const gLabel = grp.label + (grp.ok ? "" : " (not installed)");
    opts += `<optgroup label="${esc(gLabel)}">` + (grp.options || []).map(o => {
      const sel = o.value === base;
      if (sel) matched = true;
      return `<option value="${esc(o.value)}"${sel ? " selected" : ""}${o.ok === false && !sel ? " disabled" : ""}>${esc(o.label)}</option>`;
    }).join("") + `</optgroup>`;
  }
  if (!matched && base) {
    const lbl = (MODEL_CAT && MODEL_CAT.labels && MODEL_CAT.labels[base]) || base;
    opts += `<option value="${esc(base)}" selected>${esc(lbl)}</option>`;
  }
  const opt = findModelOption(base);
  const effs = (opt && opt.efforts) || [];
  let effHtml = "";
  if (effs.length) {
    const defTip = opt.default_effort ? `Thinking effort (default: ${effortLabel(opt.default_effort)})` : "Thinking effort";
    const effOpts = `<option value=""${effort === "" ? " selected" : ""}>Default</option>` + effs.map(e =>
      `<option value="${esc(e)}"${effort === e ? " selected" : ""}>${esc(effortLabel(e))}</option>`).join("");
    effHtml = `<select class="msel msel-eff" data-effort-key="${esc(settingKey)}" aria-label="${esc(ariaLabel)} thinking effort" title="${esc(defTip)}">${effOpts}</select>`;
  }
  const deferAttr = deferSave ? ` data-defer-save="1"` : "";
  return `<span class="mpick${effHtml ? " has-eff" : ""}${cls ? " " + esc(cls) : ""}" data-mpick-key="${esc(settingKey)}" data-mpick-val="${esc(raw)}" data-mpick-aria="${esc(ariaLabel)}" data-mpick-auto="${esc(autoLabel)}" data-mpick-cls="${esc(cls)}"${deferAttr}>`
    + `<select class="msel" data-model-key="${esc(settingKey)}" aria-label="${esc(ariaLabel)}" title="${esc(ariaLabel)}">${opts}</select>${effHtml}</span>`;
}
document.addEventListener("change", async (e) => {
  const mSel = e.target && e.target.closest && e.target.closest("select[data-model-key]");
  const eSel = !mSel && e.target && e.target.closest && e.target.closest("select[data-effort-key]");
  if ((!mSel && !eSel) || SNAP) return;
  const sel = mSel || eSel;
  const wrap = sel.closest(".mpick");
  const key = mSel ? mSel.dataset.modelKey : eSel.dataset.effortKey;
  const defer = !!(wrap && wrap.dataset.deferSave === "1");
  const prev = (wrap && wrap.dataset.mpickVal !== undefined)
    ? String(wrap.dataset.mpickVal)
    : String((MODEL_CAT && MODEL_CAT.values && MODEL_CAT.values[key]) ?? "");
  let nextVal = "";
  if (mSel) {
    const newBase = mSel.value;
    const prevEff = splitModelSpec(prev).effort;
    const opt = findModelOption(newBase);
    const keepEff = newBase && prevEff && opt && Array.isArray(opt.efforts) && opt.efforts.includes(prevEff) ? prevEff : "";
    nextVal = newBase ? (keepEff ? `${newBase}@${keepEff}` : newBase) : "";
  } else {
    const curBase = (wrap && wrap.querySelector("select[data-model-key]")?.value) || splitModelSpec(prev).base;
    const newEff = eSel.value;
    nextVal = curBase ? (newEff ? `${curBase}@${newEff}` : curBase) : "";
  }
  if (defer) {
    const tmp = document.createElement("div");
    tmp.innerHTML = modelSelectHtml(key, nextVal, {
      ariaLabel: wrap.dataset.mpickAria, autoLabel: wrap.dataset.mpickAuto, cls: wrap.dataset.mpickCls, deferSave: true,
    });
    if (tmp.firstElementChild) wrap.replaceWith(tmp.firstElementChild);
    return;
  }
  if (wrap) for (const s of wrap.querySelectorAll("select")) s.disabled = true;
  const r = await post("/api/config", {values: {[key]: nextVal}});
  if (wrap) for (const s of wrap.querySelectorAll("select")) s.disabled = false;
  if (!r || !r.ok) {
    refreshModelPickers();
    tell("Couldn't change model", `<p>${esc((r && r.msg) || "Failed to save model setting.")}</p>`);
    return;
  }
  const savedVal = (r.values && key in r.values) ? String(r.values[key] ?? "") : nextVal;
  modelSaveSeq++;
  if (MODEL_CAT && MODEL_CAT.values) MODEL_CAT.values[key] = savedVal;
  // Sync live cached tab objects immediately so local re-renders or in-flight polls cannot snap back
  if (key === "DATAVIZ_MODEL" && typeof VZ !== "undefined" && VZ) VZ.model_configured = savedVal;
  if (key === "DATAVIZ_REVIEW_MODEL" && typeof VZ !== "undefined" && VZ) VZ.review_configured = savedVal;
  if (key === "BRIEFING_MODEL" && typeof BR !== "undefined" && BR) BR.model_configured = savedVal;
  if (key === "ADVISOR_MODEL") {
    if (typeof CH !== "undefined" && CH) CH.model_configured = savedVal;
    if (typeof RC !== "undefined" && RC) RC.model_configured = savedVal;
  }
  if (key === "PLAIN_MODEL" && typeof XP !== "undefined" && XP && XP.plain) XP.plain.model_configured = savedVal;
  if (key === "PLAIN_REVIEW_MODEL" && typeof XP !== "undefined" && XP && XP.plain) XP.plain.review_configured = savedVal;
  if (key === "REPORTER_MODEL" && typeof SL !== "undefined" && SL) SL.model_configured = savedVal;
  if (key === "SLIDES_REVIEW_MODEL" && typeof SL !== "undefined" && SL) SL.review_configured = savedVal;
  for (const p of document.querySelectorAll(`.mpick[data-mpick-key="${CSS.escape(key)}"]`)) {
    const tmp = document.createElement("div");
    tmp.innerHTML = modelSelectHtml(key, savedVal, {ariaLabel: p.dataset.mpickAria, autoLabel: p.dataset.mpickAuto, cls: p.dataset.mpickCls});
    if (tmp.firstElementChild) p.replaceWith(tmp.firstElementChild);
  }
  toast("Model updated");
  if (key === "BRIEFING_MODEL" && typeof loadBriefing === "function") loadBriefing(true);
  if (key === "ADVISOR_MODEL") {
    if (typeof loadChat === "function" && typeof chOpen !== "undefined" && chOpen) loadChat();
    if (typeof loadRecordChat === "function" && typeof RE !== "undefined" && RE) loadRecordChat();
  }
  if ((key === "DATAVIZ_MODEL" || key === "DATAVIZ_REVIEW_MODEL") && typeof loadViz === "function" && VIEW === "viz") loadViz(true);
  if ((key === "PLAIN_MODEL" || key === "PLAIN_REVIEW_MODEL") && typeof loadExplorer === "function" && inExplorerView()) loadExplorer(true);
  if ((key === "REPORTER_MODEL" || key === "SLIDES_REVIEW_MODEL") && typeof loadSlides === "function" && inStorySlides()) loadSlides(true);
});

// ── state ──
const VALID_VIEWS = new Set(["overview", "story", "evidence", "viz", "memory", "code", "agents"]);
const PRIMARY_VIEWS = ["overview", "story", "evidence"];
const WORKSPACE_VIEWS = {agents: "Agents", memory: "Agent Skills", viz: "Visualizations", code: "File Explorer"};
let storyMode = "progress", evMode = "experiments";
const inStoryProgress = () => VIEW === "story" && storyMode === "progress";
const inStoryHow = () => VIEW === "story" && storyMode === "how";
const inStorySlides = () => VIEW === "story" && storyMode === "slides";
const inEvidenceExperiments = () => VIEW === "evidence" && evMode === "experiments";
const inEvidenceActivity = () => VIEW === "evidence" && evMode === "activity";
const inEvidenceRecords = () => VIEW === "evidence" && evMode === "records";
const inExplorerView = () => inStoryHow() || inEvidenceExperiments() || inEvidenceRecords();
const inTimelineExperiments = () => inEvidenceExperiments();
let OV = null, SEL = SNAP ? SNAP.repo : store.get("sel", null), ST = null, startSig = "", seenQ = new Set(), firstLoad = true;
function savedView(repo = SEL) {
  let v = repo ? store.get("view:" + repo, "overview") : "overview";
  if (v === "timeline" || v === "explorer" || v === "slides") v = "story";
  return VALID_VIEWS.has(v) ? v : "overview";
}
let VIEW = savedView(SEL);
const nice = {coder: "Coder", bugs: "Bug reviewer", science: "Science reviewer", planner: "Planner", reporter: "Reporter", explorer: "Explorer", synthesizer: "Synthesizer"};
function refactorNow() {
  const c = ST && (ST.running ? ST.state.cleanup?.now : ST.setup?.run?.code_cleanup);
  return c?.mode === "refactor" && !["drain", "complete"].includes(c.stage) ? c : null;
}
function activeRole(role) {
  const roles = {planner: "Lead architect", coder: "Refactoring engineer", bugs: "Correctness reviewer", science: "Architecture reviewer"};
  return (refactorNow() && roles[role]) || nice[role] || role;
}
// Use the team's actual wait, even while the checkpoint holds all its agent turns.
const JOB_RUNNING = /^(background job running|waiting on its job)$/;   // the second from loops started before Dec 21
function refactorWait(s, team) {
  const c = s?.cleanup?.now;
  if (c?.mode !== "refactor" || c.stage === "complete" || c.error || s.starting || s.stopping || s.paused || s.phase === "done") return null;
  const t = (s.teams || []).find(t => (!team || t.id === team) && !t.error &&
    (t.wait || JOB_RUNNING.test(t.agents?.coder?.[0] || "")));
  if (!t) return null;
  const p = t.test_progress || {};
  const tests = p.suite || /pytest|run_checks\.py/.test(t.wait_log?.tail || "");
  const baseline = t.id === "t1" && (c.stage === "inspect" || (c.stage === "drain" && c.upgrading && !!tests));
  const label = baseline ? "baseline tests" : c.stage === "validate" ? "integrated tests" : tests ? "tests" : "a background job";
  return {label, baseline, t, p};
}
function agentActivity(activity, team) {
  const wait = ST?.running && refactorWait(ST.state, team);
  if (!wait || (activity !== "idle" && !JOB_RUNNING.test(activity))) return activity;
  return wait.baseline ? "held for baselines" : "waiting for " + wait.label;
}
// The saved stage and merged waves measure work completed. Test percentages belong to one suite.
const refactorStages = ["Baselines", "Planning", "Code changes", "Verification", "Apply changes", "Wrap up"];
function refactorStage(c, cpStage = "") {
  const wrapDetail = ({
    reviews: "Running post-refactor checkpoint reviews",
    planner: "Planner restoring research assignments",
    apply: "Applying restored research plan",
  })[cpStage] || "Restoring research assignments";
  const [index, detail] = ({
    drain: [0, "Finishing earlier work"], inspect: [0, "Inspecting code and checking baselines"],
    plan: [1, "Planning changes and assigning files"], prepare: [2, "Preparing worktrees"],
    implement: [2, "Editing and reviewing"], integrate: [2, "Combining changes"],
    validate: [3, "Testing and reviewing the combined result"], publish: [4, "Applying the reviewed commit"],
    complete: [5, wrapDetail]
  })[c.stage] || [0, "Preparing"];
  const total = index === 2 && c.waves?.length, merged = c.wave || 0;
  return {index, fraction: total ? merged / total : 0,
    detail: total ? `${detail} · Wave ${merged + 1} of ${total}` : detail};
}
function refactorProgress(c, cpStage = "") {
  if (c.error) return "Refactor paused · " + c.error + ". Resolve the issue before resuming";
  return "Refactoring · " + refactorStage(c, cpStage).detail;
}
const kindName = {agy: "Antigravity", codex: "Codex", claude: "Claude Code"};
const phaseText = {coder: "coding", review: "reviewing", wait: "background job running", swarm: "swarm exploration"};
function teamName(tid) {
  const s = String(tid || "").trim();
  const m = /^(?:team\s+)?t(\d+)$/i.exec(s);
  return m ? `Team ${m[1]}` : s;
}
// Older checkpoints and generated prose can already contain the prefix "Team".
function teamText(text) {
  return String(text ?? "").replace(/\bteam[ \t\u00a0]+(t\d+)\b(?![-/\\]|\.\w|:\d)/gi, (_, id) => teamName(id));
}
function swarmSlotName(slot) {
  const s = String(slot || "").trim().toLowerCase();
  if (s === "synth") return "Synthesizer";
  const m = /^s(\d+)$/.exec(s);
  return m ? `Explorer ${m[1]}` : (s || "Explorer");
}
const agentTitle = (a) => {
  if (!a) return "";
  if (a.role === "explorer" && a.team) {
    const nm = swarmSlotName(a.swarm_slot || (a.label || "").split("-").slice(1).join("-"));
    return `${teamName(a.team)} · ${nm}${a.approach ? ` (${a.approach})` : ""}`;
  }
  return a.team ? `${teamName(a.team)} · ${activeRole(a.role)}` : activeRole(a.role);
};

function fmtProgElapsed(startedAt) {
  const s0 = Number(startedAt);
  if (!s0 || !isFinite(s0)) return "";
  const sec = Math.max(0, Math.floor(Date.now() / 1000 - s0));
  if (sec < 5) return "";
  if (sec < 60) return `${sec}s`;
  const m = Math.floor(sec / 60), rem = sec % 60;
  if (m < 60) return `${m}m ${String(rem).padStart(2, "0")}s`;
  const h = Math.floor(m / 60), rm = m % 60;
  return `${h}h ${String(rm).padStart(2, "0")}m`;
}
function progressBarHtml({pct = 0, ariaLabel = "Progress", detail = "", steps = null, startedAt = 0} = {}) {
  const p = Math.max(0, Math.min(100, Math.round(Number(pct) || 0)));
  const elTxt = fmtProgElapsed(startedAt);
  const elSpan = startedAt ? `<span class="prog-el" data-prog-since="${esc(String(startedAt))}">${esc(elTxt)}</span>` : "";
  const stepsHtml = Array.isArray(steps) && steps.length
    ? `<span class="prog-steps">${steps.map(st => {
        const cls = st.state === "done" ? "done" : st.state === "active" ? "active" : "";
        const mark = st.state === "done" ? "✓ " : st.state === "active" ? "● " : "";
        return `<span class="prog-step ${cls}">${mark}${esc(st.label || "")}</span>`;
      }).join(`<span class="prog-sep" aria-hidden="true">·</span>`)}</span>`
    : (detail ? `<span class="prog-detail">${esc(detail)}</span>` : `<span></span>`);
  return `<div class="prog-wrap">
    <div class="prog-track" role="progressbar" aria-label="${esc(ariaLabel)}" aria-valuemin="0" aria-valuemax="100" aria-valuenow="${p}">
      <div class="prog-fill" style="width:${p}%"></div>
    </div>
    <div class="prog-foot">${stepsHtml}<span class="prog-meta"><span class="prog-pct">${p}%</span>${elSpan}</span></div>
  </div>`;
}
if (!SNAP) {
  setInterval(() => {
    const els = document.querySelectorAll("[data-prog-since]");
    for (const el of els) {
      const txt = fmtProgElapsed(el.dataset.progSince);
      if (el.textContent !== txt) el.textContent = txt;
    }
  }, 1000);
}
