// Reading state belongs to a source event. Rewording or regrouping it keeps the reader's place.
let tlMode = "story", tlData = null, tlRef = "", tlRequest = 0;
let tlJump = null, tlOrigin = null;
const inTimelineExperiments = () => VIEW === "timeline" && tlMode === "experiments";
function resetTimeline() {
  tlJump = tlOrigin = null;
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
  if (ref !== undefined) { tlRef = ref; tlOrigin = tlJump = null; }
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
    if (tlJump) {
      const target = timelineChapters().flatMap(c => c.events).find(e => e.results.includes(tlJump.result));
      const jump = tlJump; tlJump = null;
      if (!target) {
        toast("The comparison has no published chapter here. Opening its experiment.");
        return openExperiment(jump.result);
      }
      tlOrigin = jump;
      tlRef = target.ref;
    }
    renderTimeline();
  } catch (error) {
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
  return `<button class="link" data-feed-ref="${esc(e.ref)}">${eventTitle(e)}</button>`;
}
function tlConcern(e) {
  const note = [];
  if (e.objections.length) note.push("Reviewers raised concerns");
  if (e.changed) note.push("Some results have changed or need review");
  if (e.partial) note.push("Review incomplete");
  return note.length ? `<p class="tl-concern">${eventLink(e)} · ${note.join(". ")}.</p>` : "";
}
function eventPassage(e, heading) {
  const runs = e.results.length;
  const comparison = runs ? `<button class="link" data-xexp="${esc(e.results[0])}">${runs > 1 ? "Compare runs" : "Inspect result"}</button>` : "";
  const text = e.summary.trim() === heading ? "" : md(e.summary || "Open the report for details.");
  return `<section class="tl-event${tlOrigin && tlRef === e.ref ? " target" : ""}">
    <div class="tl-meta">${eventLink(e)}${e.team ? " · " + esc(teamName(e.team)) : ""} · ${esc(fdWhen(e.t))}</div>
    <div class="prose">${text}</div>${comparison}
    ${e.launch_ref ? `<button class="link" data-chapter="${esc(e.launch_ref)}">See launch</button>` : ""}
    ${e.result_ref ? `<button class="link" data-chapter="${esc(e.result_ref)}">See follow-up</button>` : ""}</section>`;
}
function chapterBody(c, arc, chapters) {
  const i = chapters.indexOf(c), before = chapters[i-1], after = chapters[i+1];
  const narrative = c.paragraphs.map(p => `<p>${esc(p)}</p>`).join("");
  const sources = c.events.map(e => eventPassage(e, c.events.length === 1 ? c.title : "")).join("");
  const part = tlOrigin && XP?.capabilities?.find(c => c.id === tlOrigin.part);
  const latest = !SNAP && !after && !narrative && c.events.some(e => e.summary);
  const update = tlData.writing ? '<span class="hint">Writing recent chapters…</span> <button class="link" data-plain="stop">Cancel generation</button>'
    : tlData.canWrite ? '<button class="link" data-plain="refresh" data-plain-ms="timeline">Summarize recent activity</button>' : "";
  const warnings = c.events.map(tlConcern).join("");
  const firstUnread = !SNAP && unreadEvent();
  const mark = firstUnread && c.events.some(e => e.ref === firstUnread.ref);
  const mode = [...new Set(c.events.map(e => e.mode).filter(Boolean))];
  return `${part ? `<button class="link" data-xpart="${esc(part.id)}">← ${esc(part.name)}</button>` : ""}
    <div class="tl-meta">${tlRange(c.events)}${mode.length === 1 ? " · " + esc(mode[0]) : ""}</div>
    ${arc.title ? `<div class="tl-arc-title">${esc(arc.title)}</div>` : ""}
    <h2>${esc(c.title)}</h2>
    ${arc.overview ? `<p class="hint">${esc(arc.overview)}</p>` : ""}${warnings}
    ${narrative ? narrative + `<details class="tl-evidence"><summary>Read ${plural(c.events.length, "source report")}</summary>${sources}</details>` : sources}
    ${[...new Set(c.events.flatMap(e => e.capabilities || []))].map(id => {
      const cap = XP?.capabilities?.find(c => c.id === id && c.status !== "dropped");
      return cap ? `<p><button class="link" data-xpart="${esc(id)}">${esc(cap.name)} in Research →</button></p>` : "";
    }).join("")}
    ${latest ? update : ""}
    ${!SNAP && tlData.backlog && tlData.canWrite ? `<details class="tl-history-cost"><summary>Summarize older reports</summary>
      <p>${plural(tlData.backlog, "batch")} remaining. The next ${plural(Math.min(2, tlData.backlog), "batch")} includes about ${Math.ceil(tlData.batch_bytes/1024)} KB of source material. Uses the writer and reviewer, including possible retries.</p>
      <button class="tool" data-plain="refresh" data-plain-ms="timeline:older">Write up to 20 older reports</button></details>` : ""}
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
  if ((expanded || tlOrigin) && $(".tl-evidence")) $(".tl-evidence").open = true;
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
  reader.scrollTop = top;
  updateCatchUp();
}
function chooseChapter(ref) {
  tlJump = tlOrigin = null;
  tlRef = ref;
  renderTimeline();
}
$("#tl-catch").onclick = () => chooseChapter(unreadEvent()?.ref || "");
$("#tl-latest").onclick = () => chooseChapter("");
document.addEventListener("click", e => {
  const button = e.target.closest("button");
  if (!button) return;
  const d = button.dataset;
  if (d.storyResult) {
    tlJump = {result:d.storyResult, part:d.fromPart};
    return showTimeline("story");
  }
  if (d.tlMode && tlMode === "story" && tlRef && tlRef !== "history") {
    const c = chapterFor(tlRef);
    if (c && d.tlMode === "steps") return openFeedEvent(tlRef);
    if (c && d.tlMode === "experiments") {
      const rid = c.events.find(e => e.ref === tlRef)?.results[0] || c.events.find(e => e.results.length)?.results[0];
      if (rid) return openExperiment(rid);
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
