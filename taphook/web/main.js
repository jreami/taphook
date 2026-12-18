// ---- wiring -----------------------------------------------------------
for (const method of ["ALL", "POST", "GET", "PUT", "PATCH", "DELETE"]) {
  $("pills").append(el("button", {class: method === "ALL" ? "on" : "", onclick: event => {
    state.method = method;
    for (const pill of $("pills").children) pill.classList.toggle("on", pill === event.currentTarget);
    refresh();
  }}, method));
}
$("search").addEventListener("input", refresh);
function toggleTheme() {
  const next = document.documentElement.dataset.theme === "dark" ? "light" : "dark";
  if (document.startViewTransition && !reducedMotion()) document.startViewTransition(() => setTheme(next));
  else setTheme(next);
}
$("theme").addEventListener("click", toggleTheme);
for (const button of $("nav").children) button.addEventListener("click", () => showView(button.dataset.view));
$("live").addEventListener("click", () => {
  state.live = !state.live;
  $("live").classList.toggle("on", state.live);
  $("live").setAttribute("aria-pressed", String(state.live));
  $("liveText").textContent = "Live: " + (state.live ? "ON" : "OFF");
  if (state.live) refresh();
});
$("clear").addEventListener("click", async () => {
  if (!confirm("Delete all captured requests?")) return;
  try {
    await api("/requests", {method: "DELETE"});
    state.selected = state.detail = null;
    stopCompare();
    state.read.clear();
    renderInspector();
    await refresh();
    if (state.view === "analytics") await loadStats(true);
  } catch (error) { toast(error.message); }
});
$("eCancel").addEventListener("click", () => $("editor").close());
$("eSend").addEventListener("click", sendEdited);
$("editor").addEventListener("close", () => { $("eSecret").value = ""; });
$("compareCancel").addEventListener("click", () => { stopCompare(); renderInspector(); });
$("replies").addEventListener("click", openReplies);
$("rCancel").addEventListener("click", () => $("reply").close());
$("rSave").addEventListener("click", () => saveReplies(false));
$("rDefault").addEventListener("click", () => saveReplies(true));
$("export").addEventListener("click", openExport);
$("xCancel").addEventListener("click", () => $("exporter").close());
$("xSave").addEventListener("click", saveExport);
$("import").addEventListener("click", () => $("file").click());
$("file").addEventListener("change", loadFile);
document.addEventListener("keydown", event => {
  if (document.querySelector("dialog[open]") || event.metaKey || event.ctrlKey || event.altKey) return;
  if (/^(INPUT|TEXTAREA)$/.test(event.target.tagName)) {
    if (event.key === "Escape") event.target.blur();
    return;
  }
  const key = event.key.toLowerCase();
  if (key === "/") { event.preventDefault(); showView("requests"); $("search").focus(); return; }
  if (key === "?") { showView("help"); return; }
  if (VIEWS[Number(key) - 1]) { showView(VIEWS[Number(key) - 1]); return; }
  if (key === "t") { toggleTheme(); return; }
  if (key === "escape") {
    if (state.view !== "requests") showView("requests");
    else if (state.compare || state.diff) { stopCompare(); renderList(); renderInspector(); }
    else if (state.detail) { state.selected = state.detail = null; renderList(); renderInspector(); }
    return;
  }
  if (state.view === "requests" && state.detail && !event.repeat) {
    if (key === "r" && !state.detail.websocket) { quickReplay(); return; }
    if (key === "e" && !state.detail.websocket) { event.preventDefault(); openEditor(); return; }
    if (key === "c") { startCompare(); return; }
  }
  const move = {j: 1, k: -1}[key];
  if (!move || !state.items.length) return;
  const at = state.items.findIndex(i => i.id === state.selected);
  const next = state.items[Math.max(0, Math.min(state.items.length - 1, at + move))];
  select(next.id);
  rows.get(next.id)?.scrollIntoView({block: "nearest"});
});

async function loadInfo() {
  try {
    state.info = await api("/info");
  } catch (error) { return; }  // Retried when Help is opened.
  for (const {id, label} of state.info.providers) {
    $("eSign").append(el("option", {value: id}, "Re-sign for " + label));
  }
}

// Chained timeouts: a slow response never causes overlapping polls.
async function poll() {
  if (state.live) {
    await refresh();
    await refreshOpen();
    if (state.view === "analytics") await loadStats(false);
  }
  setTimeout(poll, 1500);
}
renderInspector();
refresh().finally(() => setTimeout(poll, 1500));
markReplies();
loadInfo();
