// Shared scroll probe, also used inside the sandboxed frame in an isolated world.
function delay(ms) { return new Promise(resolve => setTimeout(resolve, ms)); }
async function checkScroll(el) {
  const max = el.scrollHeight - el.clientHeight;
  if (max <= 4) return "fits";
  el.scrollTo({top: max, behavior: "instant"});
  await delay(650);
  return el.scrollTop >= Math.min(30, max / 2) ? "held" : "reset";
}

// Run inside the sandboxed Visualization frame in Chrome's isolated world.
function inspectFigure() {
  const root = document.getElementById("viz-root") || document.getElementById("viz-plot");
  const empty = !root || (!root.innerText.trim() &&
    !root.querySelector("svg,canvas,img,video,iframe") && !root.getBoundingClientRect().height);
  return {empty, missingPlot: root?.id === "viz-plot" && !root.querySelector(".main-svg"),
    wide: document.documentElement.scrollWidth > innerWidth + 4,
    broken: [...document.images].some(im => im.complete && !im.naturalWidth)};
}
async function tryControl() {
  const root = document.getElementById("viz-root");
  const control = [...root?.querySelectorAll('input[type="range"],input[type="checkbox"],select,button') || []]
    .find(el => !el.disabled && el.getClientRects().length && !el.closest("a,form,.modebar"));
  if (!control) return "";
  if (control.type === "range" || control.tagName === "SELECT") {
    if (control.type === "range") control.value = control.value === (control.max || "100") ? (control.min || "0") : (control.max || "100");
    else control.selectedIndex = (control.selectedIndex + 1) % control.options.length;
    for (const name of ["input", "change"]) control.dispatchEvent(new Event(name, {bubbles: true}));
  } else control.click();
  await delay(300);
  return control.type || control.tagName;
}
