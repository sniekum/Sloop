// Renders the reporter's HTML decks (rules/slides-kit.html shows the format). Each <section class="slide"> becomes a
// 1280×720 page (web/deck.css), scaled to fit its stage, with a title bar and a footer.
// Agent HTML is untrusted. DOMPurify keeps HTML and SVG but drops anything active (scripts, handlers, frames, forms,
// external SVG references), every class that isn't the kit's (the kit's get a "k-" prefix), and every inline style but the kit's --v and --t; ids
// get a prefix so they can't clash with the page's. Then KaTeX draws $…$ math from plain text, and links and images
// go through fixLinks (render.js), as in Markdown.

const DECK_CLASSES = new Set(("slide cover divider band kicker sub lead small muted center mono cols top middle w2-1 w1-2 w3-2 " +
  "w2-3 stack row card box fill pill solid callout note flow down tight steps now done stats stat meter chip supported " +
  "proposed contested refuted retracted active planned blocked dropped navy teal sage amber crimson plum slate c-navy " +
  "c-teal c-sage c-amber c-crimson c-plum c-slate num hl poe surprise traj").split(" "));
const DECK_STYLE = /^\s*--[vt]\s*:\s*-?\d+(\.\d+)?%\s*$/;
const DECK_PURIFY = {
  USE_PROFILES: {html: true, svg: true},
  FORBID_TAGS: [...PURIFY.FORBID_TAGS, "foreignObject", "use", "image", "feImage", "animate", "animateMotion",
                "animateTransform", "set", "script"],
  FORBID_ATTR: ["tabindex", "accesskey", "autofocus", "srcset", "formaction", "ping", "xlink:href"],
  ADD_ATTR: ["data-section", "data-slide-id"],
  ALLOW_DATA_ATTR: false, SANITIZE_NAMED_PROPS: true, RETURN_DOM_FRAGMENT: true,
};
const SLIDE_SECTIONS = {
  system:         {key: "system",         label: "Conceptual System",          color: "teal"},
  implementation: {key: "implementation", label: "Implementation & Milestones", color: "sage"},
  status:         {key: "status",         label: "System Status",              color: "amber"},
  main:           {key: "main",           label: "Main Story",                 color: "navy"},
  method:         {key: "method",         label: "Technical Explanations",     color: "teal"},
  progress:       {key: "progress",       label: "Progress & Experiments",     color: "sage"},
  upcoming:       {key: "upcoming",       label: "Upcoming Work",              color: "amber"},
  appendix:       {key: "appendix",       label: "Appendix",                   color: "slate"},
};
const SLIDE_SECTION_ALIAS = {
  architecture: "system", concept: "system", conceptual: "system",
  milestones: "implementation", chronological: "implementation", impl: "implementation",
  "status-board": "status", board: "status", scorecard: "status",
  story: "main", overview: "main", intro: "main", summary: "main",
  technical: "method", tech: "method", approach: "method", background: "method",
  experiments: "progress", results: "progress", evidence: "progress", findings: "progress",
  future: "upcoming", roadmap: "upcoming", next: "upcoming", plan: "upcoming",
  extra: "appendix", backup: "appendix",
};
const GOAL_SECTIONS = {system: "Goal & Setup", implementation: "Experiments & Findings", status: "Best Result & Next"};
function parseSlideSection(raw, simple = false) {
  const s = String(raw || "").trim();
  if (!s) return null;
  const colon = s.indexOf(":");
  const head = (colon >= 0 ? s.slice(0, colon) : s).trim();
  const customLabel = colon >= 0 ? s.slice(colon + 1).trim() : "";
  const slug = head.toLowerCase().replace(/[^a-z0-9]+/g, "-").replace(/^-|-$/g, "");
  const canon = SLIDE_SECTIONS[slug] || SLIDE_SECTIONS[SLIDE_SECTION_ALIAS[slug]];
  if (simple && canon && GOAL_SECTIONS[canon.key]) return {...canon, label: GOAL_SECTIONS[canon.key]};
  if (canon) return customLabel ? {...canon, label: customLabel} : canon;
  return {key: slug || "other", label: customLabel || head, color: "plum"};
}
function deckAttr(data) {   // called from render.js's attribute hook while a deck is sanitized
  if (data.attrName === "class")   // "k-" keeps the kit's classes apart from the app's own
    data.attrValue = data.attrValue.split(/\s+/).filter(c => DECK_CLASSES.has(c)).map(c => "k-" + c).join(" ");
  else if (data.attrName === "style") data.attrValue = data.attrValue.split(";").filter(d => DECK_STYLE.test(d)).join(";");
  else if (data.attrName === "data-section") data.attrValue = String(data.attrValue || "").replace(/[^\w\s:&/-]/g, "").trim().slice(0, 60);
  else if (data.attrName === "data-slide-id") data.attrValue = String(data.attrValue || "").toLowerCase().replace(/[^a-z0-9_-]/g, "").slice(0, 64);
  else if (/url\(\s*#/.test(data.attrValue)) data.attrValue = data.attrValue.replace(/url\(\s*#([\w-]+)\s*\)/g, "url(#user-content-$1)");
}

let deckCache = {html: null, slides: []};
function deckSlides(html, simple = false) {   // [{title, sec, section, divider}]: the deck's slides, sanitized; titles as split_slides() gives them
  if (deckCache.html === html && deckCache.simple === simple) return deckCache.slides;
  DECK_SANITIZING = true;
  let frag;
  try { frag = DOMPurify.sanitize(String(html || ""), DECK_PURIFY); } finally { DECK_SANITIZING = false; }
  displayTeamNames(frag);
  const slides = [...frag.querySelectorAll("section")].filter(s => !s.parentElement || !s.parentElement.closest("section"))
    .map((sec, i) => {
      const h = sec.querySelector("h1, h2");
      return {
        id: sec.getAttribute("data-slide-id") || "",
        title: (h && h.textContent.replace(/\s+/g, " ").trim()) || `Slide ${i + 1}`,
        sec,
        section: parseSlideSection(sec.getAttribute("data-section"), simple),
        divider: sec.classList.contains("k-divider"),
      };
    });
  deckCache = {html, slides, simple};
  return slides;
}

const DECK_MATH = /\$\$([\s\S]+?)\$\$|\\\[([\s\S]+?)\\\]|\\\(([\s\S]+?)\\\)|\$(?![\s$])((?:\\.|[^\\\n$])*?(?:\\.|[^\\\s$]))\$(?![0-9])/g;
function deckMath(root) {
  const walk = document.createTreeWalker(root, NodeFilter.SHOW_TEXT);
  const found = [];
  while (walk.nextNode()) {
    const t = walk.currentNode;
    if (/\$|\\\(|\\\[/.test(t.nodeValue) && !(t.parentElement && t.parentElement.closest("svg,code,pre"))) found.push(t);
  }
  for (const t of found) {
    const s = t.nodeValue, frag = document.createDocumentFragment();
    let last = 0, m;
    DECK_MATH.lastIndex = 0;
    while ((m = DECK_MATH.exec(s))) {
      const display = m[1] !== undefined || m[2] !== undefined;
      const el = document.createElement(display ? "div" : "span");
      el.className = "math" + (display ? " display" : "");
      el.innerHTML = texHtml((m[1] ?? m[2] ?? m[3] ?? m[4]).trim(), display);   // KaTeX's own output, from text
      frag.append(s.slice(last, m.index), el);
      last = m.index + m[0].length;
    }
    if (!last) continue;
    frag.append(s.slice(last));
    t.replaceWith(frag);
  }
}

// One slide as a page: {title, sec, section, divider} -> a .dstage holding the .dpage. foot: the footer's text.
function deckStage(slide, {repo, n, total, foot}) {
  const sec = slide.sec.cloneNode(true);
  const cover = sec.classList.contains("k-cover"), divider = sec.classList.contains("k-divider");
  const divColor = ["navy", "teal", "sage", "amber", "crimson", "plum", "slate"].find(c => sec.classList.contains("k-" + c))
    || (slide.section && slide.section.color) || "navy";
  fixLinks(sec, repo, "");   // while it's still in DOMPurify's inert document: an image loads as soon as the page adopts it
  const page = document.createElement("div"), head = document.createElement("div"), body = document.createElement("div");
  page.className = "dpage" + (cover ? " cover" : divider ? ` divider div-${divColor}` : "");
  head.className = "dhead" + (slide.section ? ` sec-${slide.section.color}` : "");
  body.className = "dbody";
  const h = !cover && !divider && [...sec.children].find(e => e.tagName === "H2" || e.tagName === "H1");
  if (h) {
    const row = document.createElement("div");
    row.className = "dhead-row";
    const title = document.createElement("h2"), sub = h.nextElementSibling;
    title.append(...h.childNodes); h.remove(); row.append(title);
    if (slide.section) {
      const tag = document.createElement("span");
      tag.className = `dsec-tag sec-${slide.section.color}`;
      tag.textContent = slide.section.label;
      row.append(tag);
    }
    head.append(row);
    if (sub && sub.classList.contains("k-sub")) head.append(sub);
  }
  body.append(...sec.childNodes);
  const f = document.createElement("div");
  f.className = "dfoot";
  f.innerHTML = `<span class="grow">${esc(foot || "")}</span><b>${n} / ${total}</b>`;
  page.append(head, body, f);
  deckMath(page);
  const stage = document.createElement("div");
  stage.className = "dstage deck";
  stage.append(page);
  for (const im of page.querySelectorAll("img")) im.addEventListener("load", () => deckFit(stage));
  return stage;
}

// Once a stage is in the page: scale it to its width, and shrink a too-full slide's text (down to 74%), marking it
// if even that isn't enough. Returns {fit, overflow} and calls optional stage._onFit hook.
function deckFit(stage) {
  const page = stage.firstElementChild, body = page && page.querySelector(".dbody");
  if (!body) return {fit: 1, overflow: false};
  stage.style.setProperty("--k", String(stage.clientWidth / 1280 || 1));
  let fit = 1;
  body.style.setProperty("--fit", "1");
  page.classList.remove("overflow");
  while (body.scrollHeight > body.clientHeight + 1 && fit > 0.75) {
    fit -= 0.04;
    body.style.setProperty("--fit", fit.toFixed(2));
  }
  const overflow = body.scrollHeight > body.clientHeight + 1;
  if (overflow) page.classList.add("overflow");
  const res = {fit: +fit.toFixed(2), overflow};
  if (typeof stage._onFit === "function") stage._onFit(res);
  return res;
}
const deckResize = new ResizeObserver(es => { for (const e of es) e.target.style.setProperty("--k", String(e.target.clientWidth / 1280 || 1)); });
function deckShow(stage) { const res = deckFit(stage); deckResize.observe(stage); return res; }

function deckFooter(slides, project, t) {   // the cover's title (or the project's name) and the version's date
  const cover = slides.find(s => s.sec.classList.contains("k-cover"));
  const date = t ? new Date(t * 1000).toLocaleDateString([], {year: "numeric", month: "long", day: "numeric"}) : "";
  return [cover ? cover.title : project, date].filter(Boolean).join("  ·  ");
}
