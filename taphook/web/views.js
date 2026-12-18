// ---- views ------------------------------------------------------------
const VIEWS = ["requests", "analytics", "help"];
const reducedMotion = () => matchMedia("(prefers-reduced-motion: reduce)").matches;
const PANELS = {requests: "inspector", analytics: "analytics", help: "help"};

function animateIn(node) {
  node.classList.remove("shown");
  void node.offsetWidth; // restart the animation
  node.classList.add("shown");
  clearTimeout(node.timer);
  node.timer = setTimeout(() => node.classList.remove("shown"), 900);
}

function showView(name) {
  const changed = state.view !== name;
  state.view = name;
  $("tip").hidden = true;
  $("nav").dataset.at = VIEWS.indexOf(name);
  for (const button of $("nav").children) {
    button.classList.toggle("on", button.dataset.view === name);
    button.setAttribute("aria-selected", String(button.dataset.view === name));
  }
  for (const view of VIEWS) $(PANELS[view]).hidden = view !== name;
  $("app").classList.toggle("paged", name !== "requests");
  if (!changed) return;
  document.querySelector("main").scrollTop = 0;
  if (name === "analytics") loadStats(true);
  if (name === "help") renderHelp();
  if (name === "requests") renderInspector();
  if (name !== "analytics") animateIn($(PANELS[name]));
}

const backButton = () => el("button", {class: "btn ghost back", onclick: () => showView("requests")},
  icon("M19 12H5M11 6l-6 6 6 6"), "Back to requests");
