// Reading state belongs to a source event. Rewording or regrouping it keeps the reader's place.
let tlData = null, tlRef = "", tlRequest = 0;
let tlJump = null, tlOrigin = null, tlDetail = null;
function storyPosition() {
  const reader = $("#tl-story .tl-reader");
  return {story: tlRef || timelineChapters().at(-1)?.events.at(-1)?.ref || "",
    scroll:reader?.scrollTop || 0, expanded:!!reader?.querySelector(".tl-evidence")?.open,
    focus:reader ? [...reader.querySelectorAll("button,a")].indexOf(document.activeElement) : -1,
    origin:tlOrigin, detail:tlDetail};
}
function returnToStory(page) {
  tlOrigin = page.origin; tlDetail = page.detail;
  tlJump = null; tlRef = page.story;
  showStory("progress");
  const reader = $("#tl-story .tl-reader");
  if (!reader) return;
  if (page.expanded && $(".tl-evidence")) $(".tl-evidence").open = true;
  reader.scrollTop = page.scroll;
  reader.querySelectorAll("button,a")[page.focus]?.focus({preventScroll:true});
}
function mountExplorer(hostId) {
  const host = $("#" + hostId), ex = $("#explorer"), ed = $("#record-ed");
  if (!host || !ex) return;
  if (ex.parentElement !== host) host.prepend(ex);
  if (ed && ed.parentElement !== host) host.append(ed);
}
const storyPanes = ["progress", "how", "experiments", "slides", "activity", "records"];
function availableStoryMode(mode) {
  if (!storyPanes.includes(mode)) return "progress";
  if (SNAP && ["how", "experiments", "records"].includes(mode) && !SNAP.tabs.includes("explorer")) return "progress";
  if (SNAP && mode === "slides" && !SNAP.tabs.includes("slides")) return "progress";
  return mode;
}
function resetTimeline() {
  tlJump = tlOrigin = tlDetail = null;
  const legacy = SEL && store.get("view:" + SEL) === "evidence";
  storyMode = availableStoryMode(SEL && store.get((legacy ? "evMode:" : "storyMode:") + SEL, legacy ? "experiments" : "progress"));
  tlData = null; tlRef = ""; tlRequest++;
  $("#tl-story").innerHTML = "";
  mountExplorer("st-how");
}
function showStory(mode = storyMode, ref) {
  if (ref !== undefined) { tlRef = ref; tlOrigin = tlJump = tlDetail = null; }
  storyMode = availableStoryMode(mode);
  if (SEL) store.set("storyMode:" + SEL, storyMode);
  setView("story");
}
function showTimeline(mode, ref) {
  if (mode === "experiments") return showStory("experiments");
  if (mode === "steps") return showStory("activity");
  return showStory("progress", ref);
}
function enterStory({restore = false} = {}) {
  storyMode = availableStoryMode(storyMode);
  const parent = {activity:"progress", records:"how"}[storyMode] || storyMode;
  for (const b of document.querySelectorAll("[data-story-mode]"))
    b.setAttribute("aria-pressed", String(b.dataset.storyMode === parent));
  for (const pane of storyPanes) $("#st-" + pane).hidden = pane !== storyMode;
  const extra = $("#story-extra");
  const target = {progress:"activity", how:"records", activity:"progress", records:"how"}[storyMode];
  extra.hidden = !target;
  if (target) {
    extra.dataset.storyExtra = target;
    extra.textContent = {activity:"Activity", records:"Records", progress:"← Progress", how:"← Capabilities"}[target];
  }
  if (storyMode === "progress") {
    if (tlData) renderTimeline();
    updateCatchUp();
    refreshTimeline(true);
    return;
  }
  $("#tl-catch").hidden = true;
  $("#tl-latest").hidden = true;
  if (storyMode === "how") {
    mountExplorer("st-how");
    if (typeof syncExplorerForHost === "function") syncExplorerForHost("how");
    if (XP && (!XP._slices || XP._slices.story)) renderExplorer();
    else if ($("#explorer")) $("#explorer").innerHTML = '<div class="xlist"></div><div class="xdetail"><p class="hint" style="padding:24px 28px">Loading research story…</p></div>';
    loadExplorer(!restore || !XP?._slices?.story);
    if (typeof ensureStoryViz === "function") ensureStoryViz();
    if (!SNAP) loadBriefing();
    return;
  }
  if (storyMode === "slides") return loadSlides(true);
  if (storyMode === "experiments") {
    mountExplorer("st-experiments");
    if (typeof syncExplorerForHost === "function") syncExplorerForHost("experiments");
    if (!xpExpFocus) xpExpPinned = "";
    const hasFocusRow = hasLoadedExperiment(xpExpFocus);
    const needFocusFetch = !!(xpExpFocus && !hasFocusRow);
    if (XP && (!XP._slices || XP._slices.experiments) && !needFocusFetch) renderExplorer();
    else if ($("#explorer")) $("#explorer").innerHTML = '<div class="xdetail"><p class="hint" style="padding:24px 28px">Loading experiments…</p></div>';
    if (!hasFocusRow) loadExplorer(!restore || !XP?._slices?.experiments || needFocusFetch);
    return;
  }
  if (storyMode === "records") {
    mountExplorer("st-records");
    if (typeof syncExplorerForHost === "function") syncExplorerForHost("records");
    if (XP && (!XP._slices || XP._slices.records)) renderExplorer();
    else if ($("#explorer")) $("#explorer").innerHTML = '<div class="xlist"></div><div class="xdetail"><p class="hint" style="padding:24px 28px">Loading records…</p></div>';
    loadExplorer(!restore || !XP?._slices?.records);
    return;
  }
  if (storyMode === "activity") loadFeed(false);
}
async function refreshTimeline(force = false) {
  if (!SEL) return;
  if (inActivity()) return loadFeed(force);
  if (inStoryExperiments()) return loadExplorer(force || !XP?._slices?.experiments);
  if (!inStoryProgress()) return;
  const request = ++tlRequest;
  try {
    const data = await readSelected("/api/timeline?repo=" + encodeURIComponent(SEL));
    if (request !== tlRequest || !data || !inStoryProgress()) return;
    if (!data.arcs) throw Error("No timeline");
    if (!tlJump && tlData && sigOf(data) === sigOf(tlData)) return;
    // A refresh must not take a reader to a new chapter while they are reading.
    if (!tlRef && !tlJump && tlData && $("#tl-story .tl-reader")) {
      const last = timelineChapters().at(-1)?.events.at(-1)?.ref;
      if (last && data.arcs.some(a => a.chapters.some(c => c.events.some(e => e.ref === last))) &&
          data.arcs.at(-1)?.chapters.at(-1)?.events.at(-1)?.ref !== last) tlRef = last;
    }
    tlData = data;
    const direct = tlJump;
    if (tlJump) {
      const matches = timelineChapters().flatMap(c => c.events).filter(e =>
        tlJump.through ? e.kind === "step" && e.run === tlJump.run && String(e.step) === tlJump.through :
        tlJump.ref ? e.ref === tlJump.ref && (!tlJump.run || tlJump.run === e.run) : e.results.includes(tlJump.result));
      const target = matches.length === 1 ? matches[0] : null;
      const jump = tlJump; tlJump = null;
      if (!target) {
        if (jump.through) {
          renderTimeline();
          return toast("No unique published step was found for that assessment.");
        }
        if (jump.ref) return openFeedEvent(jump.ref, jump.run);
        toast("The comparison has no published chapter here. Opening its experiment.");
        return openExperiment(jump.result);
      }
      tlOrigin = jump; tlDetail = null;
      tlRef = target.ref;
    }
    if (tlDetail && !chapterFor(tlDetail.event_ref)) tlDetail = null;
    renderTimeline();
    if (direct) await expandStoryStep(tlRef);
    else if (tlDetail) await expandStoryStep(tlDetail.event_ref, false);
  } catch (error) {
    if (tlJump?.ref && request === tlRequest) {
      const {ref, run} = tlJump; tlJump = null;
      return openFeedEvent(ref, run);
    }
    if (request === tlRequest && !tlData) $("#tl-story").innerHTML =
      '<p class="empty-state">Couldn’t load this history. <button class="link" data-tl-retry>Retry</button></p>';
  }
}
const timelineChapters = () => tlData?.arcs.flatMap(a => a.chapters) || [];
const chapterFor = (ref) => timelineChapters().find(c => c.events.some(e => e.ref === ref));
function unreadEvent() {
  const seen = store.get("tlSeen:" + SEL, "");
  const all = timelineChapters().flatMap(c => c.events);
  const read = new Set(store.get("tlRead:" + SEL, []));
  const prior = all.findIndex(e => e.ref === seen);
  return all.find((e,i) => i > prior && !read.has(e.ref));
}
function updateCatchUp() {
  const reading = inStoryProgress() && tlData?.arcs.length;
  $("#tl-catch").hidden = !reading || SNAP || !unreadEvent();
  $("#tl-latest").hidden = !reading || !tlRef;
}
const tlDate = t => t ? new Date(t * 1000).toLocaleDateString([], {month:"short", day:"numeric", year:"numeric"}) : "";
function tlRange(events) {
  const a = tlDate(events[0].t), b = tlDate(events.at(-1).t);
  return esc(a === b ? a : [a,b].filter(Boolean).join(" – "));
}
// The same outline drives the sidebar, Project history, and chapter breadcrumbs.
// Era membership comes from the published timeline, including in offline snapshots.
function historySections(arcs, eras, chapters) {
  if (!eras.length) return [...arcs].reverse().map(arc => ({
    chapters: arc.chapters, overview: arc.overview,
    title: arc.chapters.length === 1 ? arc.chapters[0].title : arc.title || "Earlier research"
  }));
  const remaining = new Map(chapters.map(c => [c.ref, c]));
  const sections = [...eras].reverse().map(era => {
    const owned = [];
    for (const ref of era.chapter_refs || []) {
      if (!remaining.has(ref)) continue;
      owned.push(remaining.get(ref));
      remaining.delete(ref);
    }
    return {era, title:era.title, chapters:owned};
  });
  // An older or incomplete outline may not yet cover every report.
  if (remaining.size) sections.push({title:"Other chapters", chapters:[...remaining.values()]});
  return sections;
}
function timelineNav(sections, current, activeEra) {
  const chapter = c => `<button class="xi${c === current ? " sel" : ""}" data-chapter="${esc(c.ref)}"${c === current ? ' aria-current="page"' : ""}>
    <span class="xt">${esc(c.title)}</span><span class="xs">${tlRange(c.events)}</span></button>`;
  const hasHistory = sections.length > 1 || sections[0]?.era;
  const index = hasHistory ? `<button class="xi${!current && !activeEra ? " sel" : ""}" data-chapter="history"${!current && !activeEra ? ' aria-current="page"' : ""}><span class="xt">Project history</span></button>` : "";
  return index + sections.map(({era, title, chapters}, i) => {
    const inside = chapters.includes(current);
    if (!era) {
      if (chapters.length === 1) return chapter(chapters[0]);
      if (!hasHistory) {
        // Keep a large import manageable before an outline exists.
        const first = chapters.findIndex(c => c.paragraphs.length);
        const cut = Math.min(first < 0 ? Infinity : first, chapters.length - 6);
        if (cut <= 6) return chapters.map(chapter).join("");
        return `<details${chapters.slice(0, cut).includes(current) ? " open" : ""}><summary>Earlier reports</summary>
          ${chapters.slice(0, cut).map(chapter).join("")}</details>` + chapters.slice(cut).map(chapter).join("");
      }
      return `<details${inside ? " open" : ""}><summary>${esc(title)}</summary>${chapters.map(chapter).join("")}</details>`;
    }
    const open = inside || activeEra === era;
    const meta = [era.date_range, chapters.length ? plural(chapters.length, "chapter") : ""].filter(Boolean).join(" · ");
    const id = "tl-chapters-" + i;
    return `<div class="tl-era">
      <div class="tl-era-head">
        ${chapters.length ? `<button class="tl-toggle" aria-expanded="${open}" aria-controls="${id}" aria-label="Chapters in ${esc(title)}"></button>` : ""}
        <button class="xi${activeEra === era ? " sel" : ""}" data-era="${esc(era.id)}"${activeEra === era ? ' aria-current="page"' : ""}>
          <span class="xt">${esc(title)}</span>${meta ? `<span class="xs">${esc(meta)}</span>` : ""}
        </button>
      </div>
      ${chapters.length ? `<div class="tl-chapters" id="${id}"${open ? "" : " hidden"}>${chapters.map(chapter).join("")}</div>` : ""}
    </div>`;
  }).join("");
}
function historyOverview(sections) {
  const cards = sections.map(({era, title, overview, chapters}) => {
    const target = era ? `data-era="${esc(era.id)}"` : `data-chapter="${esc(chapters[0].ref)}"`;
    const date = era ? esc(era.date_range || "") : tlRange(chapters.flatMap(c => c.events));
    const meta = [date, chapters.length > 1 ? plural(chapters.length, "chapter") : ""].filter(Boolean).join(" · ");
    const intro = era ? era.motivation || era.question : overview;
    return `<section class="tl-arc">
      <h3><button class="link" ${target}>${esc(title)}</button></h3>
      ${meta ? `<div class="tl-meta">${meta}</div>` : ""}
      ${intro ? `<p>${esc(intro)}</p>` : ""}
      ${era?.takeaway ? `<p>${esc(era.takeaway)}</p>` : ""}</section>`;
  }).join("");
  return "<h2>Project history</h2>" + (tlData.main_point ? `<p class="hint">${esc(tlData.main_point)}</p>` : "") + cards;
}
function eventTitle(e) {
  return e.kind === "step" ? `Step ${esc(e.step)}` : e.kind === "swarm" ? "Swarm" : `Checkpoint ${esc(e.checkpoint)}`;
}
function eventLink(e) {
  const link = e.kind === "step" ? "data-story-step" : "data-feed-ref";
  return `<button class="link" ${link}="${esc(e.ref)}">${eventTitle(e)}</button>`;
}
function selectedComparison(e) {
  if (e.comparisons?.length === 1) return e.comparisons[0];
  return e.results.length === 1 ? e.results[0] : "";
}
function reportLinks(e) {
  const links = e.comparisons || [];
  if (!links.length && e.results.length === 1)
    return `<button class="link" data-xexp="${esc(e.results[0])}">See the result</button>`;
  const labels = e.comparison_labels || {};
  return links.map((id,i) => {
    const lbl = links.length === 1 ? "See how the methods compared"
      : labels[id] ? `Compare ${labels[id]}` : `See comparison ${i+1}`;
    return `<button class="link" data-xexp="${esc(id)}" data-comparison>${esc(lbl)}</button>`;
  }).join(" · ");
}
async function expandStoryStep(ref, focus = true) {
  const repo = SEL;
  const find = () => $("#tl-story")?.querySelector(`[data-tl-event="${CSS.escape(ref)}"]`);
  if (!find()) return;
  const entry = tlDetail?.event_ref === ref && focus ? tlDetail :
    (await readSelected("/api/feed?repo="+encodeURIComponent(repo)+"&limit=3&around="+encodeURIComponent(ref)))
      ?.entries?.find(e => e.event_ref === ref && e.kind === "step" && !e.rolled_back);
  if (repo !== SEL || !inStoryProgress() || !find() || tlRef !== ref) return;
  if (!entry) return openFeedEvent(ref);
  tlDetail = entry;
  renderTimeline();
  const node = find();
  if (focus && node) {
    node.focus({preventScroll:true});
    node.scrollIntoView({block:"start"});
  }
}
function tlConcern(e) {
  const note = [];
  if (e.objections.length) note.push(e.missing_reason ?
    "Reviewers raised concerns. Some explanations are unavailable" : "Reviewers raised concerns");
  if (e.changed) note.push("Some results have changed or need review");
  if (e.partial) note.push("Review incomplete");
  return note.length ? `<p class="tl-concern">${eventLink(e)} · ${note.join(". ")}.</p>` : "";
}
// Carry the actual investigation across chapters. A nearby step by another
// team is not evidence for why this team changed course.
function stepContext(e, heading, showPrior) {
  const prior = showPrior && e.prior_ref && chapterFor(e.prior_ref)?.events.find(x => x.ref === e.prior_ref);
  const earlier = prior?.headline && !prior.changed && !prior.partial && !prior.objections?.length
    ? `<p><button class="link" data-chapter="${esc(prior.ref)}">Previously in step ${esc(prior.step)}</button> · ${esc(prior.headline)}</p>` : "";
  const goal = e.purpose?.summary || (e.purpose?.title !== heading && e.purpose?.title);
  if (!earlier && !goal) return "";
  return `<div class="tl-context">${earlier}${goal ? `<p><strong>What we set out to learn</strong> ${mdInline(goal)}</p>` : ""}</div>`;
}
function reportProse(body) {
  // Preserve qualifications in full. Read a headline and short bullet sentences
  // as one account, leaving tables, code and other Markdown to the normal reader.
  const lines = body.split("\n").map(x => x.trim()).filter(Boolean);
  if (!/^\*\*.+\*\*$/.test(lines[0]) || lines.length < 2 ||
      !lines.slice(1).every(x => /^[-*] .+[.!?]["”)]?$/.test(x))) return md(body);
  const sentences = lines.slice(1).map(x => x.slice(2));
  // Keep a stated next move distinct from what already happened.
  const next = sentences.findIndex(x => /^(?:Next\b|We(?: will|’ll|'ll)\b|The next\b|Our next\b)/i.test(x));
  const prose = list => list.map(x => mdInline(x)).join(" ");
  return `<p>${mdInline(lines[0])} ${prose(next < 0 ? sentences : sentences.slice(0,next))}</p>` +
    (next < 0 ? "" : `<p>${prose(sentences.slice(next))}</p>`);
}
function eventPassage(e, heading, context, reviewed) {
  const comparison = reportLinks(e);
  const detail = tlDetail?.event_ref === e.ref && tlDetail;
  let body = String(e.summary || "").trim();
  if (heading && body) {
    const norm = s => s.replace(/^\*\*|\*\*$/g, "").replace(/^\s*#+\s*/, "").trim();
    const lines = body.split("\n");
    if (norm(lines[0]) === norm(heading)) body = lines.slice(1).join("\n").trim();
  }
  const text = !body && heading ? "" : reportProse(body || "Open the report for details.");
  const navLinks = [
    comparison,
    e.launch_ref ? `<button class="link" data-chapter="${esc(e.launch_ref)}">See launch</button>` : "",
    e.result_ref ? `<button class="link" data-chapter="${esc(e.result_ref)}">See follow-up</button>` : "",
  ].filter(Boolean);
  return `<section tabindex="-1" data-tl-event="${esc(e.ref)}" class="tl-event${detail || tlOrigin && tlRef === e.ref ? " target" : ""}">
    ${e.restart ? '<p class="tl-meta">Research resumed in a new run</p>' : ""}
    ${(e.replacements || []).map(id => `<p><button class="link" data-xexp="${esc(id)}">See corrected measurement</button></p>`).join("")}
    ${e.previous_key && !SNAP ? `<button class="link" data-previous-summary="${esc(e.previous_key)}">Earlier wording</button>` : ""}
    ${e.earlier ? `<details><summary>Earlier account · ${esc(fdWhen(e.earlier.date))} · evidence changed</summary><p>${esc(e.earlier.account)}</p></details>` : ""}
    ${detail ? `<button class="link" data-tl-collapse>← Back to the chapter</button>
        ${reviewed ? `<p>${esc(reviewed)}</p>` : stepContext(e, "", true)}${entryHtml(detail, true)}
        ${(detail.tests || []).map(t => pairedMeasures(t.rows,{inline:true,total:t.total})).join("")}` :
      `${context}<div class="tl-meta">${eventLink(e)}${e.team ? " · " + esc(teamName(e.team)) : ""} · ${esc(fdWhen(e.t))}</div>
      ${text ? `<div class="prose">${text}</div>` : ""}`}${navLinks.length ? `<div class="tl-meta">${navLinks.join(" · ")}</div>` : ""}</section>`;
}
function chapterBody(c, arc, chapters, ownerEra) {
  const i = chapters.indexOf(c), before = chapters[i-1], after = chapters[i+1];
  const narrative = c.paragraphs.map((p,i) => {
    const related = c.events.filter(e => c.sources?.[i]?.includes(e.ref));
    const target = related.find(e => selectedComparison(e));
    const citations = (c.citations?.[i] || []).map(v =>
      `<button class="link" data-xexp="${esc(v.result)}">${esc(expMetricLabel(v.metric))} ${esc(v.value)} ${esc(v.unit)}</button>`);
    const links = [...citations, target && reportLinks(target), ...related.filter(e => e.kind === "step").map(eventLink)].filter(Boolean);
    return `${related[0]?.restart ? '<div class="tl-meta">Research resumed in a new run</div>' : ""}<p>${esc(p)}</p>${links.length ? `<div class="tl-meta">${links.join(" · ")}</div>` : ""}`;
  }).join("");
  const shown = new Set();
  const sources = c.events.map(e => {
    const same = c.events.some(x => x.ref === e.prior_ref);
    const goal = e.team + ":" + (e.purpose?.title || "");
    const context = e.kind === "step" && !narrative && !shown.has(goal) ? stepContext(e, c.title, !same) : "";
    shown.add(goal);
    const reviewed = c.paragraphs[c.sources?.findIndex(refs => refs.includes(e.ref))];
    return eventPassage(e, c.title, context, reviewed);
  }).join("");
  const part = tlOrigin?.part && tlData.capabilities?.[tlOrigin.part];
  const latest = !SNAP && !after && !narrative && c.events.some(e => e.summary);
  const update = tlData.canWrite ? '<button class="link" data-plain="refresh" data-plain-ms="timeline">Summarize recent activity</button>' : "";
  const warnings = c.events.map(tlConcern).join("");
  const retries = !SNAP && tlData.ranges?.filter(r => r.reason && c.events.some(e =>
    e.ref === r.first || e.ref === (r.retry_end || r.last))) || [];
  const firstUnread = !SNAP && unreadEvent();
  const read = new Set(store.get("tlRead:" + SEL, []));
  const mark = firstUnread && chapters.indexOf(chapterFor(firstUnread.ref)) <= i && c.events.some(e => !read.has(e.ref));
  const mode = [...new Set(c.events.map(e => e.mode).filter(Boolean))];
  const capLinks = [...new Set(c.events.flatMap(e => e.capabilities || []))].map(id => {
    const cap = tlData.capabilities?.[id] || XP?.capabilities?.find(x => x.id === id && x.status !== "dropped")?.name;
    return cap ? `<button class="link" data-xpart="${esc(id)}">${esc(cap)}</button>` : "";
  }).filter(Boolean);
  const pivots = (c.decisions || []).map(d => `<div class="tl-pivot">
    <div class="tl-meta"><strong>${esc(d.label || "Decision")}</strong>${d.t ? " · " + esc(fdWhen(d.t)) : ""}</div>
    <p>${esc(d.summary || "")}</p></div>`).join("");
  // The next chapter may belong to another team. Only bridge to a documented
  // change in this investigation, without claiming that one caused the other.
  const prior = new Set(c.events.map(e => e.ref));
  const follow = chapters.slice(i+1).flatMap(x => x.events).find(e =>
    prior.has(e.prior_ref) && e.purpose?.title && e.purpose.title.length <= 98 &&
    !c.events.some(x => x.purpose?.title === e.purpose.title));
  return `${tlOrigin?.fromOverview ? '<button class="link" data-return-overview>← Return to Overview</button>' : ""}
    ${tlOrigin?.fromReader && xpTrail.length ? `<button class="link" data-xback>← Return to ${tlOrigin.fromExperiment ? "Experiments" : tlOrigin.fromRecords ? "Records" : "Capabilities"}</button>` : ""}
    ${tlOrigin?.activity ? '<button class="link" data-return-activity>← Return to Activity</button>' : ""}
    ${part ? `<button class="link" data-xpart="${esc(tlOrigin.part)}">← ${esc(part)}</button>` : ""}
    ${ownerEra ? `<button class="link" data-era="${esc(ownerEra.id)}">← ${esc(ownerEra.title)}</button>` : ""}
    <div class="tl-meta">${tlRange(c.events)}${mode.length === 1 ? " · " + esc(mode[0]) : ""}</div>
    ${!ownerEra && arc.chapters.length > 1 && arc.title ? `<div class="tl-arc-title">${esc(arc.title)}</div>` : ""}
    <h2>${esc(c.title)}</h2>
    ${capLinks.length ? `<div class="tl-meta">Part of · ${capLinks.join(" · ")}</div>` : ""}
    ${arc.overview && arc.chapters[0] === c ? `<p class="hint">${esc(arc.overview)}</p>` : ""}${warnings}${pivots}
    ${narrative ? narrative + `<details class="tl-evidence"><summary>Read ${plural(c.events.length, "source report")}</summary>${sources}</details>` :
      sources}
    ${c.events.some(e => e.results?.length) && (!SNAP || SNAP.tabs.includes("explorer")) ?
      `<p class="tl-meta"><button class="link" data-tl-experiments="${esc(c.ref)}">Experiments in this chapter →</button></p>` : ""}
    ${follow ? `<p class="tl-meta">Next in this investigation · <button class="link" data-chapter="${esc(follow.ref)}">${esc(follow.purpose.title)} →</button></p>` : ""}
    ${!SNAP && tlData.writing ? `<p class="hint">Updating reading history · ${(tlData.progress || []).join(" of ")} <button class="link" data-plain="stop">Cancel generation</button></p>` :
      !SNAP && tlData.canWrite ? retries.map(r => `<p class="hint">Story review needs a retry. ${esc(r.reason)}
        <button class="link" data-tl-history="${esc(r.first)}">Preview retry</button></p>`).join("") +
      (latest && !retries.length ? update : "") + '<p class="tl-meta"><button class="link" data-tl-history="">Update reading history</button> · <button class="link" data-tl-outline>Refresh narrative outline</button></p>' : ""}
    <div class="tl-actions">
      ${before ? `<button class="link" data-chapter="${esc(before.ref)}">← Earlier</button>` : ""}
      ${mark ? `<button class="link" data-tl-read="${esc(c.events.at(-1).ref)}">Mark chapter as read</button>` : ""}
      ${after ? `<button class="link" data-chapter="${esc(after.ref)}">Next chapter →</button>` : ""}
    </div>`;
}
function eraEvidenceLinks(refs) {
  return (refs || []).slice(0, 6).map(ref => {
    if (ref.startsWith("claim:")) return `<button class="link" data-xclaim="${esc(ref.slice(6))}">${esc(ref.slice(6))}</button>`;
    if (ref.startsWith("result:")) return `<button class="link" data-xexp="${esc(ref.slice(7))}">Experiment</button>`;
    if (ref.startsWith("milestone:")) return `<button class="link" data-xms="${esc(ref.slice(10))}">${esc(ref.slice(10))}</button>`;
    return "";
  }).filter(Boolean).join(" · ");
}
function eraBody({era, chapters:owned}, eras, latestCh) {
  const idx = eras.indexOf(era), prev = eras[idx - 1], next = eras[idx + 1];
  const beats = (era.beats || []).map(b => {
    const ev = eraEvidenceLinks(b.evidence);
    const sl = b.id && XP?.slide_nav?.v ? `<button class="link" data-xslide="${esc(JSON.stringify({id:b.id, v:XP.slide_nav.v}))}">View slide ↗</button>` : "";
    const meta = [ev, sl].filter(Boolean).join(" · ");
    return `<section class="tl-era-beat"><h3>${esc(b.headline)}</h3>${b.sub ? `<p>${esc(b.sub)}</p>` : ""}${meta ? `<div class="tl-meta">${meta}</div>` : ""}</section>`;
  }).join("");
  const ev = !beats ? eraEvidenceLinks(era.evidence) : "";
  const chRow = c => {
    const decs = (c.decisions || []).map(d => `<span class="hint"> · ${esc(d.label || "Decision")}</span>`).join("");
    return `<div class="tl-era-ch"><button class="link" data-chapter="${esc(c.ref)}">${esc(c.title)}</button> <span class="hint">${tlRange(c.events)}${c.paragraphs?.length ? " · reviewed" : ""}</span>${decs}</div>`;
  };
  let chBlock = "";
  if (owned.length) {
    if (owned.length <= 12) {
      chBlock = `<section class="tl-era-chapters"><h3>Chapters in this era (${owned.length})</h3>${owned.map(chRow).join("")}</section>`;
    } else {
      const keySet = new Set();
      const picked = [];
      for (const c of [owned[0], ...owned.filter(x => x.paragraphs?.length || x.decisions?.length), owned.at(-1)]) {
        if (c && !keySet.has(c.ref)) { keySet.add(c.ref); picked.push(c); }
      }
      chBlock = `<section class="tl-era-chapters"><h3>Chapters in this era (${owned.length})</h3>
        ${picked.slice(0, 8).map(chRow).join("")}
        <details class="tl-era-all"><summary>Browse all ${owned.length} chronological chapters in this era</summary>${owned.map(chRow).join("")}</details></section>`;
    }
  }
  const metaBits = [era.date_range, owned.length ? plural(owned.length, "chapter") : "",
    era.decision_count ? plural(era.decision_count, "decision") : "",
    era.derived ? "Summarized from the project outline" : "From the narrative outline"].filter(Boolean);
  return `<div class="tl-meta">${metaBits.map(esc).join(" · ")}</div>
    <h2>${esc(era.title)}</h2>
    ${era.motivation ? `<h3>Why we took this direction</h3><p>${esc(era.motivation)}</p>` :
      prev?.takeaway ? `<div class="tl-context"><p><button class="link" data-era="${esc(prev.id)}">Where the previous era left us</button> · ${esc(prev.takeaway)}</p></div>` : ""}
    ${era.question ? `<h3>What we wanted to find out</h3><p>${esc(era.question)}</p>` : ""}
    ${era.takeaway ? `<h3>What we learned</h3><p>${esc(era.takeaway)}</p>` : ""}
    ${next?.question ? `<p class="tl-meta"><button class="link" data-era="${esc(next.id)}">The next question</button> · ${esc(next.question)}</p>` : ""}
    ${ev ? `<div class="tl-meta">${ev}</div>` : ""}
    ${beats}
    ${owned.some(c => c.events.some(e => e.results?.length)) && (!SNAP || SNAP.tabs.includes("explorer")) ?
      `<p class="tl-meta"><button class="link" data-tl-experiments="era:${esc(era.id)}">Experiments in this era →</button></p>` : ""}
    ${chBlock}
    <div class="tl-actions">
      ${prev ? `<button class="link" data-era="${esc(prev.id)}">← ${esc(prev.title)}</button>` : ""}
      ${next ? `<button class="link" data-era="${esc(next.id)}">${esc(next.title)} →</button>` : (latestCh ? `<button class="link" data-chapter="${esc(latestCh.ref)}">Recent chapters →</button>` : "")}
    </div>`;
}
function renderTimeline() {
  const box = $("#tl-story"), arcs = tlData.arcs, chapters = timelineChapters(), eras = tlData.eras || [];
  const warning = (tlData.warning ? `<p class="note">${esc(tlData.warning)}</p>` : "") +
    (tlData.truncated ? '<p class="hint">This snapshot contains only recent history.</p>' : "");
  if (!chapters.length) {
    box.innerHTML = `<div class="empty-state">${warning}<h2>No published research yet</h2>
      <p>Reviewed work will appear here. All activity includes questions and other events.</p></div>`;
    updateCatchUp(); return;
  }
  const activeEra = tlRef?.startsWith("era:") ? eras.find(e => e.id === tlRef.slice(4)) || null : null;
  const history = !activeEra && tlRef === "history" && (arcs.length > 1 || eras.length > 0);
  const current = (history || activeEra) ? null : chapterFor(tlRef) || chapters.at(-1);
  const active = arcs.find(a => a.chapters.includes(current));
  const sections = historySections(arcs, eras, chapters);
  const section = sections.find(s => activeEra ? s.era === activeEra : s.chapters.includes(current));
  const body = activeEra ? eraBody(section, eras, chapters.at(-1)) :
    history ? historyOverview(sections) : chapterBody(current, active, chapters, section?.era);
  const page = activeEra ? "era:" + activeEra.id : (current?.ref || "history"), staying = box.dataset.page === page;
  const top = staying ? box.querySelector(".tl-reader")?.scrollTop || 0 : 0;
  const expanded = staying && box.querySelector(".tl-evidence")?.open;
  box.dataset.page = page;
  box.classList.toggle("single", chapters.length === 1 && !eras.length);
  box.innerHTML = `<nav class="tl-nav xlist" aria-label="Research history">
    <button class="link tl-contents" aria-controls="tl-index" aria-expanded="false">Show chapters</button>
    <div class="xlist-nav" id="tl-index">${timelineNav(sections, current, activeEra)}</div></nav>
    <div class="tl-reader"><article>${warning}${body}</article></div>`;
  if ((expanded || tlOrigin || tlDetail) && $(".tl-evidence")) $(".tl-evidence").open = true;
  for (const d of box.querySelectorAll(".tl-event .step details[data-open]")) d.open = true;
  const nav = box.querySelector(".xlist-nav"), selected = nav.querySelector(".sel");
  function reveal() {
    if (selected) nav.scrollTop = Math.max(0, nav.scrollTop + selected.getBoundingClientRect().bottom - nav.getBoundingClientRect().bottom + 20);
  }
  const contents = box.querySelector(".tl-contents");
  contents.onclick = () => {
    const open = contents.getAttribute("aria-expanded") !== "true";
    contents.setAttribute("aria-expanded", String(open));
    contents.textContent = open ? "Hide chapters" : "Show chapters";
    if (open) reveal();
  };
  reveal();
  const reader = box.querySelector(".tl-reader");
  markTerms(reader);
  syncAdviceLinks(reader);
  reader.scrollTop = top;
  updateCatchUp();
}
function chooseChapter(ref) {
  tlJump = tlOrigin = tlDetail = null;
  tlRef = ref;
  renderTimeline();
}
$("#tl-catch").onclick = () => chooseChapter(unreadEvent()?.ref || "");
$("#tl-latest").onclick = () => chooseChapter("");
document.addEventListener("click", e => {
  const button = e.target.closest("button");
  if (!button) return;
  const d = button.dataset;
  if (d.previousSummary && !SNAP) return compareSummary(d.previousSummary).catch(() => toast("Couldn’t load that earlier version."));
  if (d.tlHistory !== undefined) return previewReadingHistory(d.tlHistory).catch(() => toast("Couldn’t load the history update."));
  if (d.tlCollapse !== undefined) {
    tlDetail = null; renderTimeline();
    if ($(".tl-evidence")) $(".tl-evidence").open = false;
    const link = $("#tl-story").querySelector(`[data-story-step="${CSS.escape(tlRef)}"]`);
    link?.focus(); return;
  }
  if (d.returnOverview !== undefined) {
    tlOrigin = tlDetail = null;
    setView("overview");
    return;
  }
  if (d.returnActivity !== undefined) {
    const ref = tlOrigin.ref;
    tlOrigin = tlDetail = null; renderTimeline();
    showStory("activity");
    $("#feed").querySelector(`[data-story-step="${CSS.escape(ref)}"]`)?.focus();
    return;
  }
  if (d.storyThrough) {
    tlJump = {through:d.storyThrough, run:d.run, fromOverview:VIEW === "overview"}; return showStory("progress");
  }
  if (d.storyStep) {
    if (inStoryProgress() && chapterFor(d.storyStep)) {
      tlRef = d.storyStep;
      return expandStoryStep(tlRef).catch(() => openFeedEvent(d.storyStep));
    }
    if (button.closest(".xdetail")) rememberReading(button);
    tlJump = {ref:d.storyStep, activity:d.fromActivity !== undefined, fromOverview:VIEW === "overview" || d.fromOverview !== undefined, fromExperiment:inStoryExperiments(), fromRecords:inRecords(), fromReader:!!button.closest(".xdetail")};
    return showStory("progress");
  }
  if (d.storyResult) {
    tlJump = {result:d.storyResult, part:d.fromPart};
    return showStory("progress");
  }
  if (d.tlExperiments) {
    startReading();
    return browseExperiments(d.tlExperiments);
  }
  if (d.storyMode) {
    if (d.storyMode !== storyMode) xpTrail = [];
    return showStory(d.storyMode);
  }
  if (d.storyExtra) { xpTrail = []; return showStory(d.storyExtra); }
  if (d.tlMode) return showTimeline(d.tlMode);
  if (d.tlLatest !== undefined) return showStory("progress", "");
  if (d.tlRetry !== undefined) return refreshTimeline(true);
  if (button.classList.contains("tl-toggle")) {
    const list = document.getElementById(button.getAttribute("aria-controls"));
    list.hidden = !list.hidden;
    button.setAttribute("aria-expanded", String(!list.hidden));
    return;
  }
  if (d.era) return chooseChapter("era:" + d.era);
  if (d.tlOutline !== undefined && !SNAP) {
    post("/api/slides", {repo: SEL, op: "outline"}).then(r => {
      if (!r.ok) return tell("Couldn’t refresh outline", esc(r.msg || ""));
      toast("Refreshing narrative outline (Stage 1 only)…");
    }).catch(() => toast("Couldn’t refresh outline."));
    return;
  }
  if (d.chapter) return chooseChapter(d.chapter);
  if (d.tlRead && !SNAP) {
    const read = new Set(store.get("tlRead:" + SEL, []));
    for (const e of chapterFor(d.tlRead)?.events || []) read.add(e.ref);
    store.set("tlRead:" + SEL, [...read]);
    chooseChapter(unreadEvent()?.ref || "");
  }
});

async function compareSummary(key) {
  const args = {repo:SEL, op:"previous_summary", key}, version = selectionVersion;
  const before = await post("/api/plain", args);
  if (version !== selectionVersion) return;
  if (!before.ok) return tell("Couldn’t load earlier wording", esc(before.msg));
  const body = before.text.map(t => `<p>${esc(t)}</p>`).join("");
  const title = "Earlier wording · " + fdWhen(before.date);
  if (!before.token) return tell(title, "<p>The source changed. This account is for reference only.</p>" + body);
  if (!await ask({title, body, ok:"Restore this wording"}) || version !== selectionVersion) return;
  const r = await post("/api/plain", {...args,restore:before.token});
  if (version !== selectionVersion) return;
  if (!r.ok) return tell("Couldn’t restore the earlier version", esc(r.msg));
  toast("Earlier wording restored.");
  if (inStoryProgress()) refreshTimeline(true); else loadExplorer(true);
}

// A range is picked and priced locally. Only the second confirmation starts a paid job.
async function previewReadingHistory(retry) {
  const ranges = tlData?.ranges;
  if (SNAP || !tlData?.canWrite || !ranges?.length) return;
  const repo = SEL, version = selectionVersion;
  const current = () => repo === SEL && version === selectionVersion;
  const events = timelineChapters().flatMap(c => c.events);
  const byRef = new Map(events.map(e => [e.ref,e]));
  const prior = tlData.update;
  const resume = !retry && prior?.remaining && byRef.has(prior.last) && ranges.find(r => r.first === prior.first);
  const range = resume || ranges.find(r => r.first === retry) || ranges.at(-4) || ranges[0];
  const option = (e, chosen, note) => `<option value="${esc(e.ref)}"${chosen ? " selected" : ""}>${eventTitle(e)} · ${esc(fdWhen(e.t))}${note}</option>`;
  const starts = ranges.map(r => option(byRef.get(r.first), r === range, " · "+esc(r.state))).join("");
  const ends = events.map(e => option(e, e.ref === (resume ? prior.last : retry ? range.retry_end || range.last : events.at(-1).ref), "")).join("");
  if (!await ask({title:"Update reading history", ok:"Preview", body:`
    <p>Fill missing and changed summaries or retry a failed review. Choose up to 100 entries, starting at a Story batch boundary.</p>
    ${prior ? `<p>Last update · ${esc(fdWhen(prior.date))} · ${prior.turns} of ${prior.cap} model turns used · ${prior.approved} approved · ${prior.remaining} unfinished.${resume ? " The same range is selected for retry." : ""}</p>` : ""}
    <div class="tl-picker"><label>From<select id="tl-from">${starts}</select></label>
    <label>Through<select id="tl-through">${ends}</select></label>
    <label>Include<select id="tl-scope"><option value="story">Story</option>
    <option value="both" ${resume && prior.mode === "both" ? "selected" : ""}>Story and Experiments</option>
    <option value="links">Review links to Research (no model calls)</option></select></label></div>
    <p class="hint">Previewing uses no model calls. This never reruns an experiment.</p>`}) || !current()) return;
  const first = $("#tl-from").value, last = $("#tl-through").value, mode = $("#tl-scope").value;
  if (mode === "links") {
    const args = {repo, op:"reading_links", first, last};
    const result = await post("/api/plain", args);
    if (!current()) return;
    if (!result.ok) return tell("Couldn’t load links", esc(result.msg));
    if (!result.links.length) return tell("Research links", "No complete reviewed groups in this range have suggested links.");
    const choices = result.links.map(l => `<label class="tl-association"><input type="checkbox"
        data-reading-link="${esc(l.pin)}" ${l.selected ? "checked" : ""}>
        <span><strong>${esc(l.name)}</strong> · Step ${esc(l.step)}<br>${esc(l.test)}
        <br><small>${esc(l.why)} · ${esc(l.result)}</small></span></label>`).join("");
    if (!await ask({title:"Review links to Research", ok:"Save selected links", body:`<p>Choose tests that help explain each component. The next chapter update will use these tests as context. Selecting a test leaves the scientific record and review decisions unchanged.</p>${choices}`}) || !current()) return;
    const selected = Object.fromEntries([...document.querySelectorAll("#dlg [data-reading-link]")].map(
      b => [b.dataset.readingLink, b.checked]));
    const done = await post("/api/plain", {...args, choices:selected});
    if (!current()) return;
    if (!done.ok) return tell("Couldn’t save links", esc(done.msg));
    toast(`Saved ${plural(done.saved,"Research link")}.`);
    return loadExplorer(true);
  }
  const r = await post("/api/plain", {repo, op:"preview_history", first, last, mode});
  if (!current()) return;
  if (!r.ok) return tell("Couldn’t preview this range", esc(r.msg));
  const n = r.counts;
  const scope = `<p>${eventTitle(byRef.get(first))} through ${eventTitle(byRef.get(last))} · ${r.events} entries</p>
    <p>${n.story || 0} Story batches and ${n.experiment || 0} experiment groups to update.</p>
    <p>${n.missing||0} missing · ${n.changed||0} changed · ${n.failed||0} failed · ${n.current||0} current</p>
    ${n.partial ? `<p>${n.partial} of the changed batches already have a reviewed beginning.</p>` : ""}
    ${n.failed ? `<p>Needs another pass · ${Object.entries(r.failure_reasons).map(([k,v])=>esc(k)+" ("+v+")").join(" · ")}</p>` : ""}
    ${n.missing_reviews ? `<p>${n.missing_reviews} steps lack a complete review.</p>` : ""}
    <p>Research across this project · ${r.research.current || 0} current · ${r.research.changed || 0} changed · ${r.research.missing || 0} missing. This pass leaves Research unchanged.</p>
    ${n.disputed ? `<p>${n.disputed} measurements have unresolved objections.</p>` : ""}
    ${n.unavailable ? `<p>${n.unavailable} measurements lack current support or are unavailable.</p>` : ""}
    ${n.review_gaps ? `<p>${n.review_gaps} review objections have a verdict but no surviving explanation.</p>` : ""}
    ${n.later || n.outside ? `<p>${(n.later || 0) + (n.outside || 0)} groups or chapters extend beyond this selection and will be left alone.</p>` : ""}`;
  if (!r.calls) return tell("No updates needed", scope);
  if (!await ask({title:"Review this update", ok:"Start update", body:scope + `
    <p>Send about ${Math.ceil(r.size/1024)} KiB of summaries, review excerpts and measurements plus project context to ${esc(r.writer)} and ${esc(r.reviewer)}.</p>
    <p>Estimated ${r.calls} model turns, up to ${r.max_calls} with revisions. Provider retries may add calls. Dollar cost is unknown.</p>`}) || !current()) return;
  const result = await post("/api/plain", {repo, op:"refresh", milestone:r.scope});
  if (!current()) return;
  if (!result.ok) return tell("Couldn’t start this update", esc(result.msg));
  toast(result.up_to_date ? "Already up to date." : "Updating reading history…");
  refreshTimeline(true);
}
