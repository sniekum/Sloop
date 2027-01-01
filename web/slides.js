// The Slides tab: the reporter's deck about where the project stands (from /api/slides, so it works with no loop
// running), one slide at a time, with version comparison, standalone HTML export, and print view (?print=slides).

let SL = null, slSig = "", slRepo = null, slIdx = 0, slVer = 0, slLoading = false, slPendingForce = false, slCompare = false, slViewMode = "slides";
const slFitSent = new Map();
function reportSlideFit(repo, v, n, slide, res) {
  if (SNAP || !repo || !v || !res) return;
  const key = `${repo}|${v}|${n}`, val = `${res.fit}|${res.overflow ? 1 : 0}`;
  if (slFitSent.get(key) === val) return;
  slFitSent.set(key, val);
  post("/api/slides/fit", {repo, v, slides: [{n, id: slide.id || "", title: slide.title || "", fit: res.fit, overflow: !!res.overflow}]}).catch(() => {});
}
const slWhen = (t) => t ? new Date(t * 1000).toLocaleString([], {month: "short", day: "numeric", hour: "2-digit", minute: "2-digit"}) : "";

const slHtml = (r) => r && r.format === "html";
const slList = (r) => slHtml(r) ? deckSlides(r.deck) : splitSlides(r.deck);
const slPrevList = (r) => !r || !r.prev_deck ? [] : (r.prev_format === "html" ? deckSlides(r.prev_deck) : splitSlides(r.prev_deck));

function splitSlides(text) {   // the same rule as split_slides() in herdr_loop.py (for a Markdown deck)
  const parts = [[]]; let fence = false;
  for (const line of String(text || "").split("\n")) {
    if (/^\s*(```|~~~)/.test(line)) fence = !fence;
    if (!fence && line.trim() === "---") parts.push([]); else parts[parts.length - 1].push(line);
  }
  return parts.map(l => l.join("\n").trim()).filter(Boolean).map(body => {
    const m = /^#{1,3}\s+(.+?)\s*#*$/m.exec(body);
    return {title: m ? m[1].trim() : body.split("\n")[0].slice(0, 80), text: body};
  });
}

let slDestination = null;
function slideJump(key) {
  if (SNAP && !SNAP.tabs.includes("slides")) return "";
  const source = xpTrail.find(page => page.slide)?.slide;
  const nav = source && SL?.v === source.v ? SL : XP?.slide_nav;
  if (!nav?.links) return "";
  const id = Object.keys(nav.links).find(id => key === "system" ? nav.links[id].some(s => s.startsWith("part:")) : nav.links[id].includes(key));
  if (!id) return "";
  return `<button type="button" class="link slide-jump" data-xslide="${esc(JSON.stringify({id,v:nav.v}))}">View slide ↗</button>`;
}
function openResearchSlide(slide) {
  slDestination = {...slide, repo:SEL};
  slViewMode = "slides";
  slCompare = false;
  showStory("slides");
}
function currentSlideRef() {
  return {id:slList(SL)[slIdx]?.id, v:SL.v, index:slIdx};
}
function exploreSlide(target) {
  const sep = target.indexOf(":"), id = target.slice(sep + 1);
  switch (target.slice(0,sep)) {
    case "part": return readPart(id);
    case "q": return openQuestion(id);
    case "milestone": return openMilestone(id);
    case "claim": return openClaim(id);
    case "result": return openExperiment(id);
    default: return openQuestion();
  }
}
async function loadSlides(force = false) {
  if (!SEL) return;
  // Coalesce background updates too. null means none, false means recheck the signature.
  if (slLoading) { slPendingForce = !!(slPendingForce || force); return; }
  slLoading = true;
  slPendingForce = null;
  try {
    const want = SEL, seq0 = typeof modelSaveSeq !== "undefined" ? modelSaveSeq : 0;
    if (slRepo !== SEL) { slRepo = SEL; slVer = 0; slCompare = false; slViewMode = "slides"; slIdx = store.get("slide:" + SEL, 0); force = true; }
    const target = slDestination?.repo === SEL ? slDestination : null;
    if (target) slVer = target.v;
    const r = await readSelected(`/api/slides?repo=${encodeURIComponent(SEL)}&v=${slVer}`);
    if (want !== SEL || !r || r.ok === false) return;
    if (target && target === slDestination) {
      const index = target.id ? slList(r).findIndex(x => x.id === target.id) : target.index;
      slIdx = index >= 0 ? index : 0;
      slDestination = null;
      if (index < 0) toast("That slide is unavailable in this version.");
    }
    if (typeof modelSaveSeq !== "undefined" && modelSaveSeq !== seq0 && MODEL_CAT && MODEL_CAT.values) {
      if ("REPORTER_MODEL" in MODEL_CAT.values) r.model_configured = MODEL_CAT.values.REPORTER_MODEL;
      if ("SLIDES_REVIEW_MODEL" in MODEL_CAT.values) r.review_configured = MODEL_CAT.values.SLIDES_REVIEW_MODEL;
      slPendingForce = true;
    }
    const live = ST && ST.running ? ST.state.slides : null;
    const sig = JSON.stringify([r, live, !!(ST && ST.running)]);
    if (!force && sig === slSig) return;
    slSig = sig; SL = r; renderSlides();
  } catch (e) { } finally {
    slLoading = false;
    if (slPendingForce !== null && SEL && inStorySlides()) return loadSlides(slPendingForce);
  }
}
function resetSlides() { slDestination = null; SL = null; slSig = ""; slRepo = null; slCompare = false; slViewMode = "slides"; $("#slides").innerHTML = ""; }

function slidePlainLines(s) {
  const txt = s && s.sec ? s.sec.textContent : (s && s.text) || "";
  return txt.split(/\n+/).map(x => x.replace(/\s+/g, " ").trim()).filter(Boolean);
}
function simpleLineDiff(oldLines, newLines) {
  const oldSet = new Set(oldLines), newSet = new Set(newLines);
  const removed = oldLines.filter(l => !newSet.has(l));
  const added = newLines.filter(l => !oldSet.has(l));
  if (!removed.length && !added.length) return `<p class="hint">Visual layout or formatting changed (text is identical).</p>`;
  return `<div class="sldiff-lines">${removed.map(l => `<div class="dd">− ${esc(l)}</div>`).join("")}${added.map(l => `<div class="da">+ ${esc(l)}</div>`).join("")}</div>`;
}

function slideIdxFor(slides, {id, title}) {
  if (id) { const i = slides.findIndex(x => x.id && x.id === id); if (i >= 0) return i; }
  return title ? slides.findIndex(x => x.title === title) : -1;
}
function slideLink(slides, {id, title}, label) {
  const i = slideIdxFor(slides, {id, title}), txt = label || title || id || "";
  return i < 0 ? esc(txt) : `<button class="link" data-sl="${i}">${esc(txt)}</button>`;
}
function linkNoteIds(html, slides) {
  return String(html || "").replace(/\[([a-z0-9][a-z0-9_-]{1,63})\]/gi, (m, id) => {
    const i = slides.findIndex(x => x.id && x.id.toLowerCase() === id.toLowerCase());
    return i >= 0 ? `<button class="link" data-sl="${i}">${esc(slides[i].title)}</button>` : m;
  });
}
function versionChanges(ver) {
  if (!ver) return {belief: [], added: [], evidence: [], removed: [], wording: 0, structured: false};
  if (Array.isArray(ver.changes)) {
    const ch = ver.changes;
    return {
      belief: ch.filter(x => x.kind === "belief"),
      added: ch.filter(x => x.kind === "new"),
      evidence: ch.filter(x => x.kind === "evidence"),
      removed: ch.filter(x => x.kind === "removed"),
      wording: Number(ver.wording_count || 0),
      structured: true,
    };
  }
  return {
    belief: [],
    added: (ver.added || []).map(t => ({id: "", kind: "new", title: t})),
    evidence: (ver.changed || []).map(t => ({id: "", kind: "evidence", title: t})),
    removed: (ver.removed || []).map(t => ({id: "", kind: "removed", title: t})),
    wording: 0,
    structured: false,
  };
}

function storyMainPoint(storyText) {
  const m = String(storyText || "").match(/^##\s+The main point\s*\n+([\s\S]*?)(?=\n##\s|$)/im);
  return m ? m[1].replace(/\s+/g, " ").trim() : "";
}
function renderStorylineHtml(slides) {
  const sl = SL && SL.storyline && Array.isArray(SL.storyline.slides) && SL.storyline.slides.length ? SL.storyline : null;
  const mainPt = (sl && sl.main_point) || storyMainPoint(SL && SL.story) || "";
  const conceptLabels = {};
  if (sl && Array.isArray(sl.concepts)) {
    for (const c of sl.concepts) if (c && c.id) conceptLabels[c.id] = c.label || c.id;
  }
  const secMeta = raw => parseSlideSection(raw) || {key: "other", label: "Slides", color: "slate"};
  const items = sl
    ? (() => {
        const covered = new Set();
        const out = sl.slides.map((entry, idx) => {
          const matchIdx = slideIdxFor(slides, {id: entry.id, title: entry.headline});
          if (matchIdx >= 0) covered.add(matchIdx);
          return {
            n: matchIdx >= 0 ? matchIdx + 1 : idx + 1,
            targetIdx: matchIdx,
            headline: entry.headline || `Slide ${idx + 1}`,
            sub: entry.sub || "",
            teaches: (entry.teaches || []).map(id => conceptLabels[id] || id),
            sec: secMeta(entry.section),
          };
        });
        slides.forEach((s, idx) => {
          if (!covered.has(idx)) {
            out.push({n: idx + 1, targetIdx: idx, headline: s.title, sub: "", teaches: [],
                      sec: s.section || {key: "other", label: "Slides", color: "slate"}});
          }
        });
        return out;
      })()
    : slides.map((s, idx) => ({
        n: idx + 1,
        targetIdx: idx,
        headline: s.title,
        sub: "",
        teaches: [],
        sec: s.section || {key: "other", label: "Slides", color: "slate"},
      }));
  const groups = [];
  for (const it of items) {
    if (!groups.length || groups[groups.length - 1].key !== it.sec.key) {
      groups.push({key: it.sec.key, label: it.sec.label, color: it.sec.color, items: []});
    }
    groups[groups.length - 1].items.push(it);
  }
  const groupsHtml = groups.map(g => `<div class="sl-st-sec slsec-${esc(g.color)}">
    <div class="slsec-h"><span class="slsec-dot"></span><span>${esc(g.label)}</span></div>
    <ol class="sl-st-list">${g.items.map(it => `<li class="sl-st-item">
      <span class="sln">${it.n}</span>
      <div class="sl-st-body">
        ${it.targetIdx >= 0 ? `<button type="button" class="link sl-st-link" data-sl="${it.targetIdx}">${esc(it.headline)}</button>` : `<strong>${esc(it.headline)}</strong>`}
        ${it.sub ? `<p class="sl-st-sub">${esc(it.sub)}</p>` : ""}
        ${it.teaches.length ? `<div class="sl-st-teaches">Introduces: ${it.teaches.map(esc).join(", ")}</div>` : ""}
      </div>
    </li>`).join("")}</ol>
  </div>`).join("");
  const acts = SNAP ? "" : `<div class="sl-st-acts">
    <button type="button" class="tool" data-slstory-edit>Edit story</button>
    <button type="button" class="tool" data-slexport-quiz>Export HTML + “Check yourself” quiz</button>
  </div>`;
  const contractHtml = SL && SL.story
    ? `<details class="sl-st-contract"><summary>Show story contract (<code>story.md</code>)</summary><div class="prose">${md(SL.story)}</div></details>`
    : "";
  return `<div class="sl-storyline">
    <div class="sl-st-head">
      <div><h2>Storyline</h2><p class="hint">Read the whole argument in a minute. Click any headline to open its slide.</p></div>
      ${acts}
    </div>
    ${mainPt ? `<div class="sl-st-main"><span class="hint">Main point</span>${esc(mainPt)}</div>` : ""}
    ${groupsHtml}
    ${contractHtml}
  </div>`;
}

function renderSlides() {
  const box = $("#slides");
  if (!SL) { box.innerHTML = ""; return; }
  if (!SL.on) {
    box.innerHTML = `<div class="start"><section><h2>Overview Slides need a project record</h2><div class="prose">
      <p>The overview slides show where the project stands by its objective, milestones and claims, so they're made from the project record. Start with an objective in Research Record.</p></div></section></div>`;
    return;
  }
  const running = !!(ST && ST.running), live = running ? ST.state.slides : null;
  const saBusy = !!(SL.busy && !SNAP), loopBusy = !!(live && live.busy), loopQueued = !!(live && live.queued);
  const anyBusy = saBusy || loopBusy || loopQueued;
  const slides = slList(SL), n = slides.length;
  slIdx = Math.max(0, Math.min(slIdx, n - 1));
  const cur = SL.versions.find(x => x.v === SL.v), vc = versionChanges(cur);
  const changedKeys = new Set([...vc.belief, ...vc.evidence].map(x => x.id || x.title));
  const addedKeys = new Set(vc.added.map(x => x.id || x.title));
  const s = slides[slIdx];
  const prevSlides = slPrevList(SL);
  const prevMatch = s && ((s.id && prevSlides.find(x => x.id && x.id === s.id)) || prevSlides.find(x => x.title === s.title));
  const curChangedAll = new Set(cur ? cur.changed : []);
  const canCompare = !!(prevMatch && SL.v > 1 && (curChangedAll.has(s.title) || changedKeys.has(s.id || s.title)));
  if (!canCompare) slCompare = false;

  const saStage = SL.busy && SL.busy.stage;
  const loopStage = live && live.stage;
  const busyObj = saBusy ? SL.busy : (loopBusy ? live : (loopQueued ? {stage: "queued", pct: 5} : null));
  const stageFallbackPct = {queued: 5, storyline: 12, critiquing: 28, writing: 46, fixing_lint: 58, cold_reading: 68, reviewing: 82, revising: 88};
  const status = cur
    ? `Version ${cur.v}, ${slWhen(cur.t)}${cur.reasons && cur.reasons.length ? ", after " + cur.reasons.join(", ") : ""}${anyBusy ? " · updating…" : ""}`
    : anyBusy ? (loopQueued && !saBusy && !loopBusy ? "Update queued…" : "Generating slides…") : "";
  const curRev = cur && cur.review;
  const viewToggle = n ? `<div class="sl-view-toggle" role="group" aria-label="View mode">
      <button type="button" data-slview="slides" aria-pressed="${slViewMode === "slides" ? "true" : "false"}">Slides</button>
      <button type="button" data-slview="storyline" aria-pressed="${slViewMode === "storyline" ? "true" : "false"}">Storyline</button>
    </div>` : "";
  const tools = `<div class="sltool">
      <select id="sl-ver" aria-label="Version"><option value="0">Newest saved</option>${SL.versions.map(x => `<option value="${x.v}"${x.v === slVer ? " selected" : ""}>Version ${x.v}, ${esc(slWhen(x.t))}</option>`).join("")}</select>
      ${viewToggle}
      <span class="hint grow">${esc(status)}</span>
      ${slViewMode === "slides" && canCompare ? `<button data-slcmp class="tool${slCompare ? " primary" : ""}">${slCompare ? "Hide diff" : `Compare with v${SL.v - 1}`}</button>` : ""}
      ${n ? `<button class="tool" data-ask="slide" data-askid="${slIdx}">Ask Advisor</button><button class="tool" data-slexport>Export HTML</button><button class="tool" data-slprint>Print / PDF</button>` : ""}</div>`;
  const autoLbl = SL.model_default ? `Default (${SL.model_default})` : "Default";
  const writerSel = typeof modelSelectHtml === "function"
    ? `<span class="msel-lbl"><span>Writer</span>${modelSelectHtml("REPORTER_MODEL", SL.model_configured, {ariaLabel: "Overview Slides writer model", autoLabel: autoLbl})}</span>`
    : "";
  const revSel = typeof modelSelectHtml === "function"
    ? `<span class="msel-lbl"><span>Reviewer</span>${modelSelectHtml("SLIDES_REVIEW_MODEL", SL.review_configured, {ariaLabel: "Overview Slides reviewer model", autoLabel: "Auto (other provider)"})}</span>`
    : "";
  const saRnd = (SL.busy && SL.busy.round) || 0;
  const loopRnd = (live && live.round) || 0;
  const rndTag = (r, st) => (r >= 2 && (st === "cold_reading" || st === "reviewing")) ? ` · pass ${r}` : (r >= 2 && st === "revising") ? ` ${r}` : "";
  const saStageTxt = !saBusy ? ""
    : saStage === "storyline" ? `Planning story${SL.busy.model ? ` (${esc(SL.busy.model)})` : ""}…`
    : saStage === "critiquing" ? `Critiquing storyline${SL.busy.reviewer ? ` (${esc(SL.busy.reviewer)})` : ""}…`
    : saStage === "fixing_lint" ? `Fixing automatic checks${SL.busy.model ? ` (${esc(SL.busy.model)})` : ""}…`
    : saStage === "cold_reading" ? `Cold-reading${rndTag(saRnd, saStage)}${SL.busy.reviewer ? ` (${esc(SL.busy.reviewer)})` : ""}…`
    : saStage === "reviewing" ? `Reviewing${rndTag(saRnd, saStage)}${SL.busy.reviewer ? ` (${esc(SL.busy.reviewer)})` : ""}…`
    : saStage === "revising" ? `Revising${rndTag(saRnd, saStage)}${SL.busy.model ? ` (${esc(SL.busy.model)})` : ""}…`
    : `Writing slides${SL.busy.model ? ` (${esc(SL.busy.model)})` : ""}…`;
  const loopStageTxt = !(loopBusy || loopQueued) ? ""
    : loopStage === "storyline" ? "Planning story…"
    : loopStage === "critiquing" ? `Critiquing storyline${live.reviewer ? ` (${esc(live.reviewer)})` : ""}…`
    : loopStage === "fixing_lint" ? "Fixing automatic checks…"
    : loopStage === "cold_reading" ? `Cold-reading${rndTag(loopRnd, loopStage)}${live.reviewer ? ` (${esc(live.reviewer)})` : ""}…`
    : loopStage === "reviewing" ? `Reviewing slides${rndTag(loopRnd, loopStage)}${live.reviewer ? ` (${esc(live.reviewer)})` : ""}…`
    : loopStage === "revising" ? `Revising slides${rndTag(loopRnd, loopStage)}…`
    : loopBusy ? "Writing slides…" : "Update queued…";
  const updateAct = n ? (SL.up_to_date
    ? '<button type="button" class="tool" data-slupdate disabled title="The latest deck covers the current project record">Up to date</button>'
    : '<button type="button" class="tool primary" data-slupdate title="Bring the latest deck up to date with new work and keep unaffected slides">Update</button>') : "";
  const genActs = anyBusy
    ? `<span class="dot working"></span><span class="hint">${saBusy ? saStageTxt : loopStageTxt}</span><button type="button" class="tool" data-slstop>Cancel generation</button>`
    : `${updateAct}<button type="button" class="tool${n ? "" : " primary"}" data-slregen title="${n ? "Rebuild the entire deck from scratch" : "Create the first deck"}">${n ? "Regenerate" : "Generate slides"}</button><button type="button" class="tool" data-slask>Ask for a change…</button>`;
  const slProg = anyBusy && busyObj ? progressBarHtml({
    pct: busyObj.pct != null ? busyObj.pct : (stageFallbackPct[busyObj.stage] || 15),
    ariaLabel: "Overview Slides generation progress",
    steps: Array.isArray(busyObj.steps) && busyObj.steps.length ? busyObj.steps : null,
    detail: busyObj.stage === "queued" ? (live?.waiting_summaries ? "Waiting for research summaries" :
      "Waiting for the reporter to start") : "",
    startedAt: busyObj.started_at || 0,
  }) : "";
  const deckDate = SL.deck_t ? new Date(SL.deck_t * 1000).toLocaleDateString([], {month: "short", day: "numeric"}) : "";
  const freshCue = (!SNAP && n && !SL.up_to_date && !anyBusy && (SL.checkpoints_behind > 0 || SL.research_changed))
    ? `<div class="sl-fresh hint">Deck${deckDate ? " as of " + esc(deckDate) : ""} · ${SL.checkpoints_behind > 0
      ? `${SL.checkpoints_behind} checkpoint${SL.checkpoints_behind === 1 ? "" : "s"} behind live evidence`
      : "newer evidence available"} · <button type="button" class="link" data-slupdate>Update deck</button></div>`
    : "";
  const genBar = SNAP ? "" : `<div class="slgen${anyBusy ? " slgen-busy" : ""}">
      <details class="writing-options"${box.querySelector(".writing-options")?.open ? " open" : ""}><summary>Models</summary>${writerSel}${revSel}</details>
      <span class="slgen-acts">${genActs}</span>
      ${slProg}
      ${freshCue}
      ${SL.last_error && !anyBusy ? `<div class="plbar-err">${esc(SL.last_error)}</div>` : ""}
    </div>`;
  if (!n) {
    box.innerHTML = `<div class="slmain solo">${tools}${genBar}<section><h2>No slides yet</h2><p class="prose">Overview Slides summarize the project record after each checkpoint, or right now if you press <em>Generate slides</em> above.</p></section></div>`;
    return;
  }
  const revProbes = curRev && curRev.probes != null ? ` · cold-read ${curRev.probes}/5` : "";
  const revStuck = curRev && curRev.cold_read && (curRev.cold_read.stuck_terms || []).length && !curRev.pass
    ? `<p><span class="hint">Terms that stalled the cold reader:</span> ${curRev.cold_read.stuck_terms.map(esc).join(", ")}</p>` : "";
  const revDetails = curRev
    ? `<p><span class="hint">Reviewed by ${esc(curRev.reviewer || "reviewer")}${curRev.rounds > 1 ? ` (${curRev.rounds} passes)` : ""}${esc(revProbes)}${visualReviewLabel(curRev)}:</span> ${curRev.pass ? (esc(curRev.summary || "Passed.")) : `<strong>Flagged</strong>${curRev.summary ? ` — ${esc(curRev.summary)}` : ""}`}${visualReviewNote(curRev)}</p>`
      + revStuck
      + (!curRev.pass && (curRev.issues || []).length ? `<ul class="plain">${curRev.issues.map(x => `<li><strong>${esc(x.slide)}:</strong> ${esc(x.problem)}${x.fix ? ` <span class="hint">(${esc(x.fix)})</span>` : ""}</li>`).join("")}</ul>` : "")
    : "";
  // Automatic checks (sloop/slides_lint.py): shown just when something was flagged
  const curLint = cur && cur.lint && cur.lint.total ? cur.lint : null;
  const lintWarn = (w) => `<li>${w.level === "fail" ? "<strong>[fix]</strong> " : ""}${w.n && w.n <= n ? `<button class="link" data-sl="${w.n - 1}">Slide ${w.n}</button>` : "Deck"}: ${esc(w.detail)}</li>`;
  const lintDetails = curLint
    ? `<p><span class="hint">Automatic checks:</span> ${esc(curLint.summary || `${curLint.total} item${curLint.total === 1 ? "" : "s"}`)}</p>`
      + ((curLint.warnings || []).length ? `<details class="sllint"><summary class="hint">Show what was flagged</summary><ul class="plain">${curLint.warnings.map(lintWarn).join("")}${curLint.total > curLint.warnings.length ? `<li class="hint">…and ${curLint.total - curLint.warnings.length} more</li>` : ""}</ul></details>` : "")
    : "";
  const chgSummaryBits = [
    vc.belief.length && `${vc.belief.length} belief${vc.belief.length === 1 ? "" : "s"} changed`,
    vc.added.length && `${vc.added.length} new`,
    vc.evidence.length && `${vc.evidence.length} ${vc.structured ? "evidence updated" : "changed"}`,
    vc.removed.length && `${vc.removed.length} removed`,
  ].filter(Boolean);
  const chgSummary = chgSummaryBits.join(", ") || (vc.wording ? "minor wording updates" : "see the reporter's note");
  const hasChg = cur && (vc.belief.length || vc.added.length || vc.evidence.length || vc.removed.length || vc.wording
    || (cur.claim_shifts || []).length || cur.note || (cur.requests || []).length || curRev || curLint);
  const beliefHtml = vc.belief.length
    ? `<div class="sl-chg-grp"><span class="hint">Beliefs changed:</span><ul class="sl-belief-list">${vc.belief.map(b =>
        `<li><span class="sl-was">${esc(b.was || "")}</span> → ${slideLink(slides, b, b.now || b.title)}</li>`
      ).join("")}</ul></div>` : "";
  const shiftsHtml = (cur && cur.claim_shifts && cur.claim_shifts.length)
    ? `<p><span class="hint">Claims moved:</span> ${cur.claim_shifts.map(cs =>
        `<button class="link" data-xclaim="${esc(cs.claim)}"><code>${esc(cs.claim)}</code></button> (${esc(cs.from)} → ${esc(cs.to)})`
      ).join(", ")}</p>` : "";
  const chg = hasChg
    ? `<details class="slchg"${slSig && store.get("slchg:" + SEL, false) ? " open" : ""}><summary><strong>What changed in version ${cur.v}</strong>: ${esc(chgSummary)}</summary>
      ${(cur.requests || []).length ? `<p><span class="hint">You asked:</span> ${cur.requests.map(esc).join("; ")}</p>` : ""}
      ${beliefHtml}
      ${vc.added.length ? `<p><span class="hint">New:</span> ${vc.added.map(x => slideLink(slides, x)).join(", ")}</p>` : ""}
      ${vc.evidence.length ? `<p><span class="hint">${vc.structured ? "Evidence updated" : "Changed"}:</span> ${vc.evidence.map(x => slideLink(slides, x)).join(", ")}</p>` : ""}
      ${vc.removed.length ? `<p><span class="hint">Removed:</span> ${vc.removed.map(x => esc(x.title)).join(", ")}</p>` : ""}
      ${shiftsHtml}
      ${revDetails}
      ${lintDetails}
      ${cur.note ? `<div class="prose">${linkNoteIds(md(cur.note), slides)}</div>` : ""}</details>` : "";
  const oldList = box.querySelector(".sllist"), oldMain = box.querySelector(".slmain");
  const keep = {list: oldList ? oldList.scrollTop : 0, main: oldMain && +box.dataset.idx === slIdx ? oldMain.scrollTop : 0};
  box.dataset.idx = slIdx;

  let view;
  if (slViewMode === "storyline") {
    view = renderStorylineHtml(slides);
  } else if (slCompare && prevMatch) {
    view = `<div class="slcmp">
      <div class="slcmp-col"><div class="slcmp-lbl">Previous (v${SL.v - 1})</div>${SL.prev_format === "html" ? `<div class="dslot-prev"></div>` : `<div class="stage"><div class="slide prose">${md(prevMatch.text, {repo: SEL, base: ""})}</div></div>`}</div>
      <div class="slcmp-col"><div class="slcmp-lbl">Current (v${SL.v})</div>${slHtml(SL) ? `<div class="dslot"></div>` : `<div class="stage"><div class="slide prose">${md(s.text, {repo: SEL, base: ""})}</div></div>`}</div>
    </div>
    <div class="sldiff-box"><strong>Text changes in “${esc(s.title)}”</strong>${simpleLineDiff(slidePlainLines(prevMatch), slidePlainLines(s))}</div>`;
  } else {
    view = slHtml(SL) ? `<div class="dslot"></div>`
      : `<div class="stage"><div class="slide prose">${md(s.text, {repo: SEL, base: ""})}</div></div>`;
  }

  const slideBtn = (x, i) => {
    const isAdded = addedKeys.has(x.id) || addedKeys.has(x.title);
    const isChanged = changedKeys.has(x.id) || changedKeys.has(x.title);
    return `<button class="sli${i === slIdx ? " sel" : ""}${x.divider ? " sli-div" : ""}" data-sl="${i}">
        <span class="sln">${i + 1}</span><span class="slt">${esc(x.title)}</span>${isAdded ? `<span class="slbadge">new</span>` : isChanged ? `<span class="slbadge">changed</span>` : ""}</button>`;
  };
  const hasSections = slides.some(x => x.section);
  let listHtml;
  if (hasSections) {
    const groups = [];
    for (let i = 0; i < slides.length; i++) {
      const sec = slides[i].section || {key: "other", label: "Slides", color: "slate"};
      if (!groups.length || groups[groups.length - 1].key !== sec.key) {
        groups.push({key: sec.key, label: sec.label, color: sec.color, items: []});
      }
      groups[groups.length - 1].items.push(slideBtn(slides[i], i));
    }
    listHtml = groups.map(g => `<div class="slsec slsec-${esc(g.color)}"><div class="slsec-h"><span class="slsec-dot"></span><span>${esc(g.label)}</span></div>${g.items.join("")}</div>`).join("");
  } else {
    listHtml = slides.map(slideBtn).join("");
  }
  const navSec = s && s.section ? `<span class="slnav-sec slsec-${esc(s.section.color)}">${esc(s.section.label)}</span>` : "";

  const targets = SL.links?.[s?.id] || [];
  const target = targets.find(t => t.startsWith("part:")) || targets.find(t => t.startsWith("q:")) ||
    targets.find(t => t.startsWith("claim:")) || targets.find(t => t.startsWith("milestone:")) || "research";
  const results = targets.filter(t => t.startsWith("result:"));
  const expHint = ref => {
    const rid = ref.startsWith("result:") ? ref.slice(7) : "";
    const row = rid && XP?.experiments?.find(e => e.id === rid);
    if (!row) return "";
    const lbl = typeof cleanGroupLabel === "function" ? cleanGroupLabel(row.comparison_group || row.arm || row.target, row.step) : "";
    return lbl || (row.step ? `Step ${row.step}` : "");
  };
  const action = (SNAP && !SNAP.tabs.includes("explorer") ? "" :
    `<button type="button" class="link" data-slresearch="${esc(target)}">${target === "research" ? "How it works overview" : "Explore in How it works"} ↗</button>`) +
    (SNAP && !SNAP.tabs.includes("explorer") ? "" : results.map((id,i) => {
      const hint = expHint(id);
      const lbl = hint ? `Experiment: ${hint}` : `Follow the experiment${results.length > 1 ? " " + (i+1) : ""}`;
      return `<button type="button" class="link" data-slresearch="${esc(id)}">${esc(lbl)} ↗</button>`;
    }).join(""));
  const dated = (cur?.t ? `<span class="hint">Saved ${esc(slWhen(cur.t))}${SL.research_changed ? " · Research has changed since this version" : ""}</span>` : "")
    + (live?.summary_fallback && (loopQueued || loopBusy) ? `<p class="hint">Using the last available summaries. ${esc(live.summary_fallback)}</p>` : "");
  const navBar = slViewMode === "slides"
    ? `<div class="row slnav"><button data-slgo="-1"${slIdx ? "" : " disabled"}>← Previous</button>${navSec}<span class="hint">${slIdx + 1} of ${n}</span><button data-slgo="1"${slIdx < n - 1 ? "" : " disabled"}>Next →</button>${action}</div>`
    : "";
  box.innerHTML = `<div class="sl"><nav class="sllist">${listHtml}</nav>
      <div class="slmain">${tools}${genBar}${dated}${chg}
        ${view}
        ${navBar}
      </div></div>`;
  if (slViewMode === "slides") {
    if (slHtml(SL)) {
      const st = deckStage(s, {repo: SEL, n: slIdx + 1, total: n, foot: deckFooter(slides, SL.project || "", cur && cur.t)});
      if (!SNAP && SEL && SL.v > 0) {
        const repRepo = SEL, repV = SL.v, repN = slIdx + 1, repSlide = s;
        st._onFit = (res) => reportSlideFit(repRepo, repV, repN, repSlide, res);
      }
      box.querySelector(".dslot").replaceWith(st);
      deckShow(st);
    } else {
      markTerms(box.querySelector(".slide"));
    }
    if (slCompare && prevMatch && SL.prev_format === "html") {
      const pst = deckStage(prevMatch, {repo: SEL, n: slIdx + 1, total: prevSlides.length, foot: `Version ${SL.v - 1}`});
      box.querySelector(".dslot-prev").replaceWith(pst);
      deckShow(pst);
    }
  } else {
    const stBox = box.querySelector(".sl-storyline");
    if (stBox) markTerms(stBox);
  }
  const list = box.querySelector(".sllist"); list.scrollTop = keep.list; box.querySelector(".slmain").scrollTop = keep.main;
  const sel = list.querySelector(".sli.sel"); if (sel) sel.scrollIntoView({block: "nearest"});
  const d = box.querySelector(".slchg"); if (d) d.ontoggle = () => { if (SEL) store.set("slchg:" + SEL, d.open); };
  $("#sl-ver").onchange = (e) => { slVer = +e.target.value; slCompare = false; loadSlides(true); };
}
function titleLink(slides, t) { const i = slides.findIndex(x => x.title === t); return i < 0 ? esc(t) : `<button class="link" data-sl="${i}">${esc(t)}</button>`; }
function goSlide(i) { if (!SL) return; slIdx = i; slViewMode = "slides"; slCompare = false; store.set("slide:" + SEL, i); renderSlides(); }

function openStoryEditor() {
  if (!SL || SNAP) return;
  const dlg = $("#story-dlg"), ta = $("#story-text"), err = $("#story-err"), busy = $("#story-busy");
  if (!dlg || !ta) return;
  ta.value = (SL.story && SL.story.trim()) ? SL.story : (SL.story_template || "");
  err.hidden = true; err.textContent = ""; busy.textContent = "";
  $("#story-save").disabled = false;
  dlg.showModal();
  ta.focus();
}
$("#story-cancel")?.addEventListener("click", () => $("#story-dlg").close());
$("#story-text")?.addEventListener("keydown", (e) => {
  if ((e.metaKey || e.ctrlKey) && e.key === "Enter") { e.preventDefault(); $("#story-form")?.requestSubmit(); }
});
$("#story-form")?.addEventListener("submit", async (e) => {
  e.preventDefault();
  if (!SEL) return;
  const ta = $("#story-text"), err = $("#story-err"), busy = $("#story-busy"), btn = $("#story-save");
  err.hidden = true; err.textContent = "";
  busy.textContent = "Saving…"; btn.disabled = true;
  try {
    const r = await post("/api/slides/story", {repo: SEL, story: ta.value});
    if (!r.ok) {
      err.textContent = r.msg || "Please include every required ## section heading.";
      err.hidden = false;
      return;
    }
    $("#story-dlg").close();
    toast(r.msg || "Saved story contract");
    loadSlides(true);
    refreshProject();
  } finally {
    busy.textContent = ""; btn.disabled = false;
  }
});

document.addEventListener("click", async (e) => {
  const b = e.target.closest("[data-slresearch],[data-sl],[data-slgo],[data-slcmp],[data-slview],[data-slstory-edit],[data-slregen],[data-slstop],[data-slupdate],[data-slask],[data-slprint],[data-slexport],[data-slexport-quiz]"); if (!b) return;
  const d = b.dataset;
  if (d.slresearch) return exploreSlide(d.slresearch);
  if (d.sl !== undefined) return goSlide(+d.sl);
  if (d.slgo) return goSlide(slIdx + +d.slgo);
  if (d.slview !== undefined) { slViewMode = d.slview === "storyline" ? "storyline" : "slides"; renderSlides(); return; }
  if (d.slstoryEdit !== undefined) { openStoryEditor(); return; }
  if (d.slcmp !== undefined) { slCompare = !slCompare; renderSlides(); return; }
  if (d.slexport !== undefined || d.slexportQuiz !== undefined) {
    const quiz = d.slexportQuiz !== undefined ? "&quiz=1" : "";
    const url = withT(`/api/slides/export?repo=${encodeURIComponent(SEL)}&v=${slVer}${quiz}`);
    const a = document.createElement("a"); a.href = url; a.download = ""; document.body.appendChild(a); a.click(); a.remove();
    toast(quiz ? "Exporting HTML with Check yourself quiz" : "Exporting standalone HTML"); return;
  }
  if (d.slstop !== undefined) {
    b.disabled = true;
    const r = await post("/api/slides", {repo: SEL, op: "stop"});
    if (r.ok) { toast("Canceling slide generation…"); refreshProject(); }
    else { b.disabled = false; tell("Couldn't cancel slide generation", esc(r.msg || "Try again.")); }
    loadSlides(true);
    return;
  }
  if (d.slregen !== undefined || d.slupdate !== undefined) {
    const op = d.slregen !== undefined ? "regenerate" : "update";
    b.disabled = true;
    const r = await post("/api/slides", {repo: SEL, op});
    toast(r.unchanged ? "The slides are up to date" : r.ok ? (op === "regenerate" ? "Regenerating the slides" : "Updating the slides") : "Couldn't start slide update");
    if (!r.ok) { b.disabled = false; tell("Couldn't update the slides", `<p>${esc(r.msg || "Unknown error.")}</p>`); }
    else { slVer = 0; slCompare = false; loadSlides(true); refreshProject(); }
    return;
  }
  if (d.slask !== undefined) {
    const text = await ask({title: "Ask for a change to the slides", body: "<p>The slides agent makes this change in a new version that starts now. For example: “add a slide comparing the two ablations”, or “explain the evidence standard more simply”.</p>", input: "", ok: "Send"});
    if (!text || !text.trim()) return;
    const r = await post("/api/slides", {repo: SEL, op: "change", request: text.trim()});
    toast(r.ok ? "Updating the slides" : "Couldn't send it");
    if (!r.ok) tell("Couldn't send it", `<p>${esc(r.msg || "Unknown error.")}</p>`);
    else { loadSlides(true); refreshProject(); }
    return;
  }
  if (d.slprint !== undefined) {
    if (inWindow() && window.pywebview.api.open_print) { await window.pywebview.api.open_print(SEL); toast("Opened in your browser, to print"); }
    else window.open(withT(`/?print=slides&repo=${encodeURIComponent(SEL)}`), "_blank");
  }
});
document.addEventListener("keydown", (e) => {
  if (!inStorySlides() || slViewMode !== "slides" || !SL || e.metaKey || e.ctrlKey || e.altKey || $("#dlg").open || $("#search-dlg")?.open || $("#story-dlg")?.open || e.target.closest("input,textarea,select,.xterm")) return;
  const n = slList(SL).length; if (!n) return;
  const to = {ArrowRight: slIdx + 1, ArrowDown: slIdx + 1, PageDown: slIdx + 1, " ": slIdx + 1, ArrowLeft: slIdx - 1, ArrowUp: slIdx - 1, PageUp: slIdx - 1, Home: 0, End: n - 1}[e.key];
  if (to === undefined) return;
  e.preventDefault(); if (to >= 0 && to < n && to !== slIdx) goSlide(to);
});
setInterval(() => { if (inStorySlides() && (!window.SSE_OK || (SL && SL.busy))) loadSlides(); }, 2500);

// ── the print view: every slide, one per page ──
async function printDeck(repo) {
  document.body.classList.add("print-mode");
  const box = $("#print-deck"); box.hidden = false;
  const r = (await get(`/api/slides?repo=${encodeURIComponent(repo)}`)) || {deck: ""};
  const slides = slList(r), html = slHtml(r);
  box.innerHTML = `<div class="print-bar"><button class="primary" id="print-go">Print or save as PDF</button>
      <span class="hint">${slides.length} slides. In the print dialog, choose “Save as PDF” for a file${html ? "" : ", and landscape"}.</span></div>`
    + (html ? "" : slides.map(s => `<div class="stage"><div class="slide prose">${md(s.text, {repo, base: ""})}</div></div>`).join(""));
  if (html) {
    const latest = (r.versions || [])[0], foot = deckFooter(slides, r.project || "", latest && latest.t);
    const stages = slides.map((s, i) => deckStage(s, {repo, n: i + 1, total: slides.length, foot}));
    box.append(...stages);
    stages.forEach(deckShow);
  }
  $("#print-go").onclick = () => window.print();
  for (const im of box.querySelectorAll("img")) im.loading = "eager";
  for (let i = 0; i < 50 && document.querySelector(".mmd[data-pending]"); i++) await new Promise(res => setTimeout(res, 200));
  await Promise.all([...box.querySelectorAll("img")].map(im => im.complete ? 0 : new Promise(res => { im.onload = im.onerror = res; })));
  window.print();
}
