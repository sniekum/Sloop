// Renders what the agents write (Markdown) for the page: math (KaTeX), diagrams (Mermaid), tables, callouts, images.
//   md(text, {repo, base}) -> HTML to put in an element (mdInline: without a paragraph around it);
//   renderContent(el, text, opts) does that for you.
// Agent text is untrusted. marked turns it into HTML, DOMPurify strips anything active (scripts, handlers, frames, forms,
// buttons, style sheets and inline styles) and prefixes ids so they can't clash with the page's own; only then do KaTeX
// and Mermaid draw math and diagrams, from plain text, with their safe settings. Images load from the project folder
// through /api/file (sandboxed); images from the web aren't loaded.

const MD = new marked.Marked({gfm: true, breaks: true});

// ── math: $…$ and \(…\) inline; $$…$$ and \[…\] as a block ──
// $…$ follows pandoc's rule, so prices stay text: no space just inside the dollars, and no digit right after the closing one.
const INLINE_MATH = [/^\$\$([^$]+?)\$\$/, /^\\\(([\s\S]+?)\\\)/, /^\$(?![\s$])((?:\\.|[^\\\n$])*?(?:\\.|[^\\\s$]))\$(?![0-9])/];
MD.use({extensions: [
  {name: "mathBlock", level: "block",
   start(src) { const m = src.match(/(^|\n)[ \t]*(\$\$|\\\[)/); return m ? m.index + m[1].length : undefined; },
   tokenizer(src) {
     const m = src.match(/^[ \t]*\$\$([\s\S]+?)\$\$[ \t]*(?:\n|$)/) || src.match(/^[ \t]*\\\[([\s\S]+?)\\\][ \t]*(?:\n|$)/);
     if (m) return {type: "mathBlock", raw: m[0], text: m[1].trim()};
   },
   renderer(t) { return `<div class="math display">${esc(t.text)}</div>\n`; }},
  {name: "mathInline", level: "inline",
   start(src) { const m = src.match(/\$|\\\(/); return m ? m.index : undefined; },
   tokenizer(src) {
     for (const [i, re] of INLINE_MATH.entries()) {
       const m = src.match(re);
       if (m) return {type: "mathInline", raw: m[0], text: m[1].trim(), display: i === 0};
     }
   },
   renderer(t) { return `<span class="math${t.display ? " display" : ""}">${esc(t.text)}</span>`; }},
]});

// ── sanitizing ──
const PURIFY = {
  USE_PROFILES: {html: true},   // no SVG or MathML from agents: KaTeX and Mermaid make their own
  FORBID_TAGS: ["style", "form", "input", "button", "textarea", "select", "option", "iframe", "frame", "frameset",
                "object", "embed", "dialog", "template", "link", "meta", "base", "audio", "video", "source", "track"],
  FORBID_ATTR: ["style", "tabindex", "accesskey", "autofocus", "srcset", "formaction", "ping"],
  ALLOW_DATA_ATTR: false, SANITIZE_NAMED_PROPS: true,   // id="x" becomes id="user-content-x"
};
const KEEP_CLASS = /^(math|display|language-[\w-]+)$/;   // the renderer's own markers; other classes are dropped
let DECK_SANITIZING = false;   // while a slide deck is sanitized, deck.js decides (its kit's classes and styles)
DOMPurify.addHook("uponSanitizeAttribute", (node, data) => {
  if (DECK_SANITIZING) return deckAttr(data);
  if (data.attrName === "class") data.attrValue = data.attrValue.split(/\s+/).filter(c => KEEP_CLASS.test(c)).join(" ");
});

// ── paths and links ──
function joinPath(base, rel) {   // a path inside the project, or null if it would leave it
  const out = [];
  for (const part of ((rel.startsWith("/") ? "" : base || "") + "/" + rel).split("/")) {
    if (!part || part === ".") continue;
    if (part === "..") { if (!out.length) return null; out.pop(); } else out.push(part);
  }
  return out.join("/");
}
const fileUrl = (repo, path) => SNAP ? snapFile(path) : withT("/api/file?repo=" + encodeURIComponent(repo) + "&path=" + encodeURIComponent(path));
const SCHEME = /^[a-z][a-z0-9+.-]*:/i;

function fixLinks(root, repo, base) {
  for (const img of root.querySelectorAll("img")) {
    const src = img.getAttribute("src") || "";
    const path = !SCHEME.test(src) && !src.startsWith("//") ? joinPath(base, src.split(/[?#]/)[0]) : null;
    if (path && repo) { img.setAttribute("src", fileUrl(repo, path)); img.setAttribute("loading", "lazy"); continue; }
    if (/^data:image\/(png|jpe?g|gif|webp);/i.test(src)) continue;
    const note = root.ownerDocument.createElement("span");   // from the web, or outside the project: not loaded
    note.className = "img-off"; note.textContent = `[image not shown: ${img.getAttribute("alt") || src}]`;
    img.replaceWith(note);
  }
  for (const a of root.querySelectorAll("a[href]")) {
    const href = a.getAttribute("href");
    if (/^(https?|mailto):/i.test(href)) { a.setAttribute("target", "_blank"); a.setAttribute("rel", "noopener noreferrer"); continue; }
    a.removeAttribute("href");   // a file in the project (shown as its path) or an anchor: not a navigation away from the app
    if (/^#feed-[0-9a-f]{24}(-\d+)?$/.test(href)) {
      a.dataset.feedRef = href.slice(6);
      a.className = "xlink"; a.title = "Open in Research Feed";
      a.setAttribute("role", "link"); a.tabIndex = 0;
      continue;
    }
    const x = /^#(?:(M\d+)|claim-([\w.-]+)|hyp-([\w.-]+)(?::([\w.:-]+))?|exp-([\w.:-]+)|knowledge-([\w.-]+)|q-([\w.-]+))$/.exec(href);
    if (x) {
      if (x[1]) a.dataset.xms = x[1];
      if (x[2]) a.dataset.xclaim = x[2];
      if (x[3]) a.dataset.xhyp = x[3];
      if (x[4]) a.dataset.revision = x[4];
      if (x[5]) a.dataset.xexp = x[5];
      if (x[6]) a.dataset.xknowledge = x[6];
      if (x[7]) a.dataset.xquestion = x[7];
      a.className = "xlink"; a.title = "Open in Research Record";
      a.setAttribute("role", "link"); a.tabIndex = 0;
      continue;
    }
    const [rawPath, frag] = href.split("#");
    const path = !SCHEME.test(href) && !href.startsWith("#") ? joinPath(base, rawPath) : null;
    if (path) {
      a.dataset.path = path; a.className = "file"; a.title = path;
      if (frag && /^L?\d+(?:[-–]L?\d+)?$/i.test(frag)) a.dataset.lines = frag;
    }
  }
}

document.addEventListener("keydown", event => {
  if (event.key === "Enter" && event.target.matches?.("a.xlink[role=link]")) {
    event.preventDefault(); event.target.click();
  }
});

// ── callouts: > [!NOTE] / [!TIP] / [!IMPORTANT] / [!WARNING] / [!CAUTION] ──
const CALLOUT = {note: "Note", tip: "Tip", important: "Important", warning: "Warning", caution: "Caution"};
function callouts(root) {
  for (const bq of root.querySelectorAll("blockquote")) {
    const p = bq.firstElementChild, first = p && p.firstChild;
    const m = first && first.nodeType === 3 && first.textContent.match(/^\s*\[!(\w+)\]\s*/);
    if (!m || !CALLOUT[m[1].toLowerCase()]) continue;
    const kind = m[1].toLowerCase();
    first.textContent = first.textContent.slice(m[0].length);
    if (!first.textContent && first.nextSibling && first.nextSibling.nodeName === "BR") first.nextSibling.remove();
    if (!p.textContent.trim() && !p.querySelector("img,.math")) p.remove();
    bq.classList.add("callout", kind);
    const title = root.ownerDocument.createElement("div");
    title.className = "callout-title"; title.textContent = CALLOUT[kind];
    bq.prepend(title);
  }
}

// ── math ──
const TEX = new Map();
function texHtml(tex, display) {
  const key = (display ? "D" : "I") + tex;
  if (!TEX.has(key)) {
    if (TEX.size > 2000) TEX.clear();
    TEX.set(key, katex.renderToString(tex, {displayMode: display, throwOnError: false, trust: false, strict: "ignore",
                                            maxExpand: 500, output: "htmlAndMathml"}));
  }
  return TEX.get(key);
}

// ── diagrams (Mermaid loads only when a page first has one) ──
const MMD = new Map();   // source -> SVG, or {error}
let mermaidLoad = null, mmdSeq = 0;
function loadMermaid() {
  if (!mermaidLoad) mermaidLoad = new Promise((res, rej) => {
    const s = document.createElement("script");
    s.onload = () => {
      const dark = matchMedia("(prefers-color-scheme: dark)").matches;
      mermaid.initialize({startOnLoad: false, securityLevel: "strict", theme: dark ? "dark" : "neutral",
                          htmlLabels: false, flowchart: {htmlLabels: false},   // labels as SVG text, never HTML
                          fontFamily: getComputedStyle(document.body).fontFamily});
      res();
    };
    s.onerror = () => { mermaidLoad = null; rej(new Error("couldn't load the diagram library")); };
    if (SNAP) return snapLib("mermaid").then(code => {   // the snapshot's copy: inline, so it runs at once
      s.textContent = code; document.head.appendChild(s); window.mermaid ? s.onload() : s.onerror(); }, () => s.onerror());
    s.src = "/vendor/mermaid.tiny.js";
    document.head.appendChild(s);
  });
  return mermaidLoad;
}
function showDiagram(el, src) {
  const r = MMD.get(src);
  if (typeof r === "string") { el.innerHTML = r; el.removeAttribute("data-pending"); return true; }
  if (r && r.error) {
    el.innerHTML = `<div class="mmd-err">This diagram couldn't be drawn (${esc(r.error)}). Its source:</div><pre><code></code></pre>`;
    el.querySelector("code").textContent = src; el.removeAttribute("data-pending"); return true;
  }
  return false;
}
// Mermaid already sanitizes (strict); this also keeps a diagram from fetching anything or styling the rest of the page:
// no images, links or outside url(), and only style rules scoped to the diagram's own id.
const OUTSIDE_URL = /url\(\s*(?!['"]?#)|@import|expression\(/i;
function scopedCss(text, id) {
  const sheet = new CSSStyleSheet();
  try { sheet.replaceSync(text); } catch (e) { return ""; }
  return [...sheet.cssRules].filter(r => !OUTSIDE_URL.test(r.cssText) && (r instanceof CSSKeyframesRule ||
    (r instanceof CSSStyleRule && r.selectorText.split(",").every(x => x.trim().startsWith("#" + id))))).map(r => r.cssText).join("\n");
}
function cleanSvg(svg, id) {
  const tpl = document.createElement("template");   // inert while it's cleaned: nothing in it loads
  tpl.innerHTML = svg;
  const box = tpl.content;
  for (const e of box.querySelectorAll("img,image,foreignObject,script,iframe,use:not([href^='#'])")) e.remove();
  for (const a of box.querySelectorAll("a")) a.replaceWith(...a.childNodes);
  for (const e of box.querySelectorAll("*")) for (const at of [...e.attributes]) {
    const n = at.name.toLowerCase();
    if (n.startsWith("on") || (/(^|:)href$/.test(n) && !at.value.startsWith("#")) || OUTSIDE_URL.test(at.value)) e.removeAttribute(at.name);
  }
  for (const st of box.querySelectorAll("style")) st.textContent = scopedCss(st.textContent, id);
  return tpl.innerHTML;
}

let drawing = false;
async function drawDiagrams() {
  if (drawing) return; drawing = true;
  try {
    let pending;
    while ((pending = [...document.querySelectorAll(".mmd[data-pending]")]).length) {
      await loadMermaid();
      for (const el of pending) {
        const src = el.dataset.src || el.textContent;
        if (!MMD.has(src)) {
          const id = "mmd" + (++mmdSeq);
          try { MMD.set(src, cleanSvg((await mermaid.render(id, src)).svg, id)); }
          catch (e) { MMD.set(src, {error: String((e && e.message) || e).split("\n")[0].slice(0, 160)}); }
          for (const stray of document.querySelectorAll(`body > [id^="dmmd"]`)) stray.remove();   // Mermaid's scratch space
        }
        for (const same of document.querySelectorAll(".mmd[data-pending]")) if ((same.dataset.src || same.textContent) === src) showDiagram(same, src);
        if (el.hasAttribute("data-pending")) showDiagram(el, src);
      }
    }
  } catch (e) {
    for (const el of document.querySelectorAll(".mmd[data-pending]")) { el.removeAttribute("data-pending"); el.classList.add("mmd-off"); }
  } finally { drawing = false; }
}

// ── the renderer ──
function md(text, opts = {}) { return finish(MD.parse(String(text ?? ""), opts.soft ? {breaks: false} : undefined), opts); }   // soft: a hand-wrapped file
function mdInline(text, opts = {}) { return finish(MD.parseInline(String(text ?? "")), opts); }   // no paragraph around it
// Only change readable text, never HTML attributes, link targets, code, or math.
function displayTeamNames(root) {
  if (!/\bteam[ \t\u00a0]+t\d/i.test(root.textContent)) return;
  const walk = document.createTreeWalker(root, NodeFilter.SHOW_TEXT);
  for (let n = walk.nextNode(); n; n = walk.nextNode()) {
    const label = teamText(n.data);
    if (label !== n.data && !n.parentElement?.closest("code,pre,kbd,samp,svg,.math,a.file")) n.data = label;
  }
}
function finish(html, opts) {
  const repo = opts.repo || (typeof SEL !== "undefined" ? SEL : null), base = opts.base || "";
  // A <template>'s contents are inert: nothing in them loads (an <img> in an ordinary element would fetch at once).
  const tpl = document.createElement("template");
  tpl.innerHTML = DOMPurify.sanitize(html, PURIFY);
  const root = tpl.content, doc = root.ownerDocument;
  fixLinks(root, repo, base);
  if (!opts.verbatim) displayTeamNames(root);
  callouts(root);
  for (const el of root.querySelectorAll(".math")) {
    const display = el.classList.contains("display");
    const box = doc.createElement(display ? "div" : "span");
    box.className = display ? "math-block" : "math-inline";
    box.innerHTML = texHtml(el.textContent, display);
    el.replaceWith(box);
  }
  for (const code of root.querySelectorAll("pre > code.language-mermaid")) {
    const src = code.textContent.trim(), box = doc.createElement("div");
    box.className = "mmd";
    if (MMD.has(src) && showDiagram(box, src)) { code.parentElement.replaceWith(box); continue; }
    box.dataset.pending = "1"; box.dataset.src = src; box.textContent = "Drawing the diagram…";
    code.parentElement.replaceWith(box);
    setTimeout(drawDiagrams, 0);   // once the caller has put the HTML in the page
  }
  return tpl.innerHTML;
}
function renderContent(el, text, opts) { el.innerHTML = md(text, opts); }
