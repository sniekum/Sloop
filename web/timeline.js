// Reading state belongs to a source event. Rewording or regrouping it keeps the reader's place.
let tlMode = "story", tlData = null, tlRef = "", tlRequest = 0;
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
  showTimeline("story");
  const reader = $("#tl-story .tl-reader");
  if (!reader) return;
  if (page.expanded && $(".tl-evidence")) $(".tl-evidence").open = true;
  reader.scrollTop = page.scroll;
  reader.querySelectorAll("button,a")[page.focus]?.focus({preventScroll:true});
}
const inTimelineExperiments = () => VIEW === "timeline" && tlMode === "experiments";
function resetTimeline() {
  tlJump = tlOrigin = tlDetail = null;
  tlMode = "story"; tlData = null; tlRef = ""; tlRequest++;
  $("#tl-story").innerHTML = "";
  $("#v-explorer").prepend($("#explorer"));
}
function mountResearch() {
  if (xpSel === "experiments") xpSel = store.get("xp:" + SEL, "research");
  if (xpSel === "experiments") xpSel = "research";
  if ($("#explorer").parentElement !== $("#v-explorer")) {
    $("#v-explorer").prepend($("#explorer"));
    if (XP && !xpHypFocus && !xpTopicFocus && !xpFocus && !xpFindingFocus) renderExplorer();
  }
}
function showTimeline(mode, ref) {
  if (ref !== undefined) { tlRef = ref; tlOrigin = tlJump = tlDetail = null; }
  tlMode = mode;
  setView("timeline");
}
function enterTimeline() {
  for (const b of document.querySelectorAll("[data-tl-mode]")) {
    const active = b.dataset.tlMode === tlMode;
    b.setAttribute("aria-pressed", String(active));
    $("#tl-" + b.dataset.tlMode).hidden = !active;
  }
  if (tlMode === "experiments") {
    xpSel = "experiments";
    $("#tl-experiments").append($("#explorer"));
    if (XP) renderExplorer();
  }
  if (tlMode === "story" && tlData) renderTimeline();
  updateCatchUp();
  refreshTimeline(true);
}
async function refreshTimeline(force = false) {
  if (!SEL) return;
  if (tlMode === "steps") return loadFeed(force);
  if (tlMode === "experiments") return loadExplorer(force && !XP);
  const request = ++tlRequest;
  try {
    const data = await readSelected("/api/timeline?repo=" + encodeURIComponent(SEL));
    if (request !== tlRequest || !data || tlMode !== "story") return;
    if (!data.arcs) throw Error("No timeline");
    if (!tlJump && tlData && sigOf(data) === sigOf(tlData)) return;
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
  return all[all.findIndex(e => e.ref === seen) + 1];
}
function updateCatchUp() {
  const reading = tlMode === "story" && tlData?.arcs.length;
  $("#tl-catch").hidden = !reading || SNAP || !unreadEvent();
  $("#tl-latest").hidden = !reading || !tlRef;
}
const tlDate = t => t ? new Date(t * 1000).toLocaleDateString([], {month:"short", day:"numeric", year:"numeric"}) : "";
function tlRange(events) {
  const a = tlDate(events[0].t), b = tlDate(events.at(-1).t);
  return esc(a === b ? a : [a,b].filter(Boolean).join(" – "));
}
function timelineNav(arcs, current, active) {
  const chapter = c => `<button class="xi${c === current ? " sel" : ""}" data-chapter="${esc(c.ref)}"${c === current ? ' aria-current="page"' : ""}>
    <span class="xs">${tlRange(c.events)}</span><span class="xt">${esc(c.title)}</span></button>`;
  const rows = a => {
    // Keep a long, unedited import reachable without filling the outline with hundreds of rows.
    const first = a.chapters.findIndex(c => c.paragraphs.length);
    const cut = Math.min(first < 0 ? Infinity : first, a.chapters.length - 6);
    const early = a.chapters.slice(0, cut);
    if (cut <= 6) return a.chapters.map(chapter).join("");
    return `<details${early.includes(current) ? " open" : ""}><summary>Earlier reports</summary>
      ${early.map(chapter).join("")}</details>` + a.chapters.slice(cut).map(chapter).join("");
  };
  if (arcs.length === 1) return rows(arcs[0]);
  return `<button class="xi${!current ? " sel" : ""}" data-chapter="history"><span class="xt">Project history</span></button>` +
    [...arcs].reverse().map(a => `<details data-tl-arc="${esc(a.ref)}"${a === active ? " open" : ""}>
      <summary>${esc(a.title || tlDate(a.chapters[0].events[0].t) || "Research history")}</summary>${rows(a)}</details>`).join("");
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
  return links.map((id,i) => `<button class="link" data-xexp="${esc(id)}" data-comparison>${
    links.length === 1 ? "See how the methods compared" : "See comparison " + (i+1)}</button>`).join(" · ");
}
async function expandStoryStep(ref, focus = true) {
  const repo = SEL;
  const find = () => $("#tl-story")?.querySelector(`[data-tl-event="${CSS.escape(ref)}"]`);
  if (!find()) return;
  const entry = tlDetail?.event_ref === ref && focus ? tlDetail :
    (await readSelected("/api/feed?repo="+encodeURIComponent(repo)+"&limit=3&around="+encodeURIComponent(ref)))
      ?.entries?.find(e => e.event_ref === ref && e.kind === "step" && !e.rolled_back);
  if (repo !== SEL || VIEW !== "timeline" || tlMode !== "story" || !find() || tlRef !== ref) return;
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
function eventPassage(e, heading) {
  const comparison = reportLinks(e);
  const detail = tlDetail?.event_ref === e.ref && tlDetail;
  const text = e.summary.trim() === heading ? "" : md(e.summary || "Open the report for details.");
  return `<section tabindex="-1" data-tl-event="${esc(e.ref)}" class="tl-event${detail || tlOrigin && tlRef === e.ref ? " target" : ""}">
    ${detail ? `<button class="link" data-tl-collapse>← Back to the chapter</button> ${entryHtml(detail, true)}` :
      `<div class="tl-meta">${eventLink(e)}${e.team ? " · " + esc(teamName(e.team)) : ""} · ${esc(fdWhen(e.t))}</div>
      <div class="prose">${text}</div>`}${comparison}
    ${e.launch_ref ? `<button class="link" data-chapter="${esc(e.launch_ref)}">See launch</button>` : ""}
    ${e.result_ref ? `<button class="link" data-chapter="${esc(e.result_ref)}">See follow-up</button>` : ""}</section>`;
}
function chapterBody(c, arc, chapters) {
  const i = chapters.indexOf(c), before = chapters[i-1], after = chapters[i+1];
  const narrative = c.paragraphs.map((p,i) => {
    const related = c.events.filter(e => c.sources?.[i]?.includes(e.ref));
    const target = related.find(e => selectedComparison(e));
    const links = [target && reportLinks(target), ...related.filter(e => e.kind === "step").map(eventLink)].filter(Boolean);
    return `<p>${esc(p)}</p>${links.length ? `<div class="tl-meta">${links.join(" · ")}</div>` : ""}`;
  }).join("");
  const sources = c.events.map(e => eventPassage(e, c.events.length === 1 ? c.title : "")).join("");
  const part = tlOrigin?.part && tlData.capabilities?.[tlOrigin.part];
  const latest = !SNAP && !after && !narrative && c.events.some(e => e.summary);
  const update = tlData.canWrite ? '<button class="link" data-plain="refresh" data-plain-ms="timeline">Summarize recent activity</button>' : "";
  const warnings = c.events.map(tlConcern).join("");
  const retries = !SNAP && tlData.ranges?.filter(r => r.reason && c.events.some(e =>
    e.ref === r.first || e.ref === (r.retry_end || r.last))) || [];
  const firstUnread = !SNAP && unreadEvent();
  const mark = firstUnread && c.events.some(e => e.ref === firstUnread.ref);
  const mode = [...new Set(c.events.map(e => e.mode).filter(Boolean))];
  return `${tlOrigin?.fromReader ? `<button class="link" data-xback>← Return to ${tlOrigin.fromExperiment ? "Experiments" : "Research"}</button>` : ""}
    ${part ? `<button class="link" data-xpart="${esc(tlOrigin.part)}">← ${esc(part)}</button>` : ""}
    <div class="tl-meta">${tlRange(c.events)}${mode.length === 1 ? " · " + esc(mode[0]) : ""}</div>
    ${arc.title ? `<div class="tl-arc-title">${esc(arc.title)}</div>` : ""}
    <h2>${esc(c.title)}</h2>
    ${arc.overview ? `<p class="hint">${esc(arc.overview)}</p>` : ""}${warnings}
    ${narrative ? narrative + `<details class="tl-evidence"><summary>Read ${plural(c.events.length, "source report")}</summary>${sources}</details>` :
      '<div class="tl-meta">Original reports</div>' + sources}
    ${[...new Set(c.events.flatMap(e => e.capabilities || []))].map(id => {
      const cap = tlData.capabilities?.[id] || XP?.capabilities?.find(c => c.id === id && c.status !== "dropped")?.name;
      return cap ? `<p><button class="link" data-xpart="${esc(id)}">${esc(cap)} in Research →</button></p>` : "";
    }).join("")}
    ${!SNAP && tlData.writing ? `<p class="hint">Updating reading history · ${(tlData.progress || []).join(" of ")} <button class="link" data-plain="stop">Cancel generation</button></p>` :
      !SNAP && tlData.canWrite ? retries.map(r => `<p class="hint">Story review needs a retry. ${esc(r.reason)}
        <button class="link" data-tl-history="${esc(r.first)}">Preview retry</button></p>`).join("") +
      (latest && !retries.length ? update : "") + '<p><button class="link" data-tl-history="">Update reading history</button></p>' : ""}
    <div class="tl-actions">
      ${before ? `<button class="link" data-chapter="${esc(before.ref)}">← Earlier</button>` : ""}
      ${mark ? `<button class="link" data-tl-read="${esc(c.events.at(-1).ref)}">Mark chapter as read</button>` : ""}
      ${after ? `<button class="link" data-chapter="${esc(after.ref)}">Next chapter →</button>` : ""}
    </div>`;
}
function renderTimeline() {
  const box = $("#tl-story"), arcs = tlData.arcs, chapters = timelineChapters();
  const warning = (tlData.warning ? `<p class="note">${esc(tlData.warning)}</p>` : "") +
    (tlData.truncated ? '<p class="hint">This snapshot contains only recent history.</p>' : "");
  if (!chapters.length) {
    box.innerHTML = `<div class="empty-state">${warning}<h2>No published research yet</h2>
      <p>Reviewed work will appear here. Steps includes questions and other activity.</p></div>`;
    updateCatchUp(); return;
  }
  const history = tlRef === "history" && arcs.length > 1;
  const current = history ? null : chapterFor(tlRef) || chapters.at(-1);
  const active = arcs.find(a => a.chapters.includes(current));
  const overview = () => "<h2>Project history</h2>" + arcs.map(a => `<section class="tl-arc">
    <h3><button class="link" data-chapter="${esc(a.ref)}">${esc(a.title || a.chapters[0].title)}</button></h3>
    <div class="tl-meta">${tlRange(a.chapters.flatMap(c => c.events))}</div>
    <p>${esc(a.overview || a.chapters.at(-1).title)}</p></section>`).join("");
  const page = current?.ref || "history", staying = box.dataset.page === page;
  const top = staying ? box.querySelector(".tl-reader")?.scrollTop || 0 : 0;
  const expanded = staying && box.querySelector(".tl-evidence")?.open;
  box.dataset.page = page;
  box.classList.toggle("single", chapters.length === 1);
  box.innerHTML = `<nav class="tl-nav xlist" aria-label="Research history">
    <button class="link tl-contents" aria-controls="tl-index" aria-expanded="false">Show chapters</button>
    <div class="xlist-nav" id="tl-index">${timelineNav(arcs, current, active)}</div></nav>
    <div class="tl-reader"><article>${warning}${history ? overview() : chapterBody(current, active, chapters)}</article></div>`;
  if ((expanded || tlOrigin || tlDetail) && $(".tl-evidence")) $(".tl-evidence").open = true;
  for (const d of box.querySelectorAll(".tl-event .step details[data-open]")) d.open = true;
  const nav = box.querySelector(".xlist-nav"), selected = nav.querySelector(".sel");
  function reveal() {
    if (selected) nav.scrollTop = Math.max(0, selected.offsetTop + selected.offsetHeight - nav.clientHeight + 20);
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
  if (d.tlHistory !== undefined) return previewReadingHistory(d.tlHistory).catch(() => toast("Couldn’t load the history update."));
  if (d.tlCollapse !== undefined) {
    tlDetail = null; renderTimeline();
    if ($(".tl-evidence")) $(".tl-evidence").open = false;
    const link = $("#tl-story").querySelector(`[data-story-step="${CSS.escape(tlRef)}"]`);
    link?.focus(); return;
  }
  if (d.storyThrough) {
    tlJump = {through:d.storyThrough, run:d.run}; return showTimeline("story");
  }
  if (d.storyStep) {
    if (tlMode === "story" && VIEW === "timeline" && chapterFor(d.storyStep)) {
      tlRef = d.storyStep;
      return expandStoryStep(tlRef).catch(() => openFeedEvent(d.storyStep));
    }
    if (button.closest(".xdetail")) rememberReading(button);
    tlJump = {ref:d.storyStep, fromExperiment:inTimelineExperiments(), fromReader:!!button.closest(".xdetail")};
    return showTimeline("story");
  }
  if (d.storyResult) {
    tlJump = {result:d.storyResult, part:d.fromPart};
    return showTimeline("story");
  }
  if (d.tlMode && tlMode === "story" && tlRef && tlRef !== "history") {
    const c = chapterFor(tlRef);
    if (c && d.tlMode === "steps") return openFeedEvent(tlRef);
    if (c && d.tlMode === "experiments") {
      const source = c.events.find(e => e.ref === tlRef);
      const rid = source && selectedComparison(source);
      if (rid) return openExperiment(rid, !!source.comparisons?.length);
    }
  }
  if (d.tlMode) return showTimeline(d.tlMode);
  if (d.tlLatest !== undefined) return showTimeline("story", "");
  if (d.tlRetry !== undefined) return refreshTimeline(true);
  if (d.chapter) return chooseChapter(d.chapter);
  if (d.tlRead && !SNAP) {
    store.set("tlSeen:" + SEL, d.tlRead);
    chooseChapter(unreadEvent()?.ref || "");
  }
});

// A range is picked and priced locally. Only the second confirmation starts a paid job.
async function previewReadingHistory(retry) {
  const ranges = tlData?.ranges;
  if (SNAP || !tlData?.canWrite || !ranges?.length) return;
  const repo = SEL, version = selectionVersion;
  const current = () => repo === SEL && version === selectionVersion;
  const events = timelineChapters().flatMap(c => c.events);
  const byRef = new Map(events.map(e => [e.ref,e]));
  const range = ranges.find(r => r.first === retry) || ranges.at(-4) || ranges[0];
  const option = (e, chosen, note) => `<option value="${esc(e.ref)}"${chosen ? " selected" : ""}>${eventTitle(e)} · ${esc(fdWhen(e.t))}${note}</option>`;
  const starts = ranges.map(r => option(byRef.get(r.first), r === range, " · "+esc(r.state))).join("");
  const ends = events.map(e => option(e, e.ref === (retry ? range.retry_end || range.last : events.at(-1).ref), "")).join("");
  if (!await ask({title:"Update reading history", ok:"Preview", body:`
    <p>Fill missing and changed summaries or retry a failed review. Choose up to 100 entries, starting at a Story batch boundary.</p>
    <div class="tl-picker"><label>From<select id="tl-from">${starts}</select></label>
    <label>Through<select id="tl-through">${ends}</select></label>
    <label>Include<select id="tl-scope"><option value="story">Story</option>
    <option value="both">Story and Experiments</option></select></label></div>
    <p class="hint">Previewing uses no model calls. This never reruns an experiment.</p>`}) || !current()) return;
  const first = $("#tl-from").value, last = $("#tl-through").value, mode = $("#tl-scope").value;
  const r = await post("/api/plain", {repo, op:"preview_history", first, last, mode});
  if (!current()) return;
  if (!r.ok) return tell("Couldn’t preview this range", esc(r.msg));
  const n = r.counts;
  const scope = `<p>${eventTitle(byRef.get(first))} through ${eventTitle(byRef.get(last))} · ${r.events} entries</p>
    <p>${n.story || 0} Story batches and ${n.experiment || 0} experiment groups to update.</p>
    <p>${n.missing||0} missing · ${n.changed||0} changed · ${n.failed||0} failed · ${n.current||0} current</p>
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
