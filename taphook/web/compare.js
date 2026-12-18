// ---- compare ----------------------------------------------------------
function startCompare() {
  state.compare = state.detail;
  state.selected = state.detail = null;
  $("compareText").textContent = "Pick a request to compare with " + state.compare.method + " " + state.compare.path;
  $("comparing").hidden = false;
  renderList();
  renderInspector();
}

function stopCompare() {
  state.compare = state.diff = null;
  $("comparing").hidden = true;
}

async function finishCompare(id) {
  const first = state.compare;
  if (id === first.id) { toast("Pick a different request"); return; }
  try {
    const second = await api("/requests/" + encodeURIComponent(id));
    stopCompare();
    state.diff = [first, second];
    state.selected = id;
    state.read.add(id);
    showView("requests");
    renderList();
    renderInspector();
  } catch (error) {
    toast(error.message);
  }
}

function diffLines(d) {
  const body = d.body.decoded ? d.body.decoded.text : d.body.is_binary ? d.body.base64 : d.body.text;
  const shown = body.length > LARGE ? body.slice(0, PREVIEW) + "\n(only the beginning is compared)" : body;
  const headers = d.headers.map(([k, v]) => k.toLowerCase() + ": " + v).sort();
  return [d.method + " " + fullPath(d), "status " + d.status, "", ...headers, "",
    ...(prettyJson(shown) ?? shown).split("\n")];
}

// Longest common subsequence over the lines that differ.
function diffOps(a, b) {
  let start = 0, endA = a.length, endB = b.length;
  while (start < endA && start < endB && a[start] === b[start]) start++;
  while (endA > start && endB > start && a[endA - 1] === b[endB - 1]) { endA--; endB--; }
  const x = a.slice(start, endA), y = b.slice(start, endB);
  if (x.length * y.length > 4e6) return null;
  const table = Array.from({length: x.length + 1}, () => new Uint16Array(y.length + 1));
  for (let i = x.length - 1; i >= 0; i--)
    for (let j = y.length - 1; j >= 0; j--)
      table[i][j] = x[i] === y[j] ? table[i + 1][j + 1] + 1 : Math.max(table[i + 1][j], table[i][j + 1]);
  const ops = a.slice(0, start).map(line => ["", line]);
  let i = 0, j = 0;
  while (i < x.length || j < y.length) {
    if (i < x.length && j < y.length && x[i] === y[j]) { ops.push(["", x[i]]); i++; j++; }
    else if (i < x.length && (j >= y.length || table[i + 1][j] >= table[i][j + 1])) ops.push(["del", x[i++]]);
    else ops.push(["add", y[j++]]);
  }
  return ops.concat(a.slice(endA).map(line => ["", line]));
}

function diffView(first, second) {
  const ops = diffOps(diffLines(first), diffLines(second));
  const close = el("button", {class: "btn", id: "closeDiff", onclick: () => {
    stopCompare(); state.selected = null; renderList(); renderInspector();
  }}, "Close comparison");
  const head = el("div", {class: "head"}, el("div", {class: "grow"}, el("h1", {class: "title"}, "Comparison"),
    el("div", {class: "sub"}, "Lines marked - are only in the first request, lines marked + only in the second.")), close);
  if (!ops) return [head, el("div", {class: "note"}, "These requests are too different in size to compare here.")];
  const removed = ops.filter(o => o[0] === "del").length, added = ops.filter(o => o[0] === "add").length;
  const name = d => d.method + " " + d.path + " at " + new Date(d.timestamp).toLocaleTimeString();
  return [head, el("p", {class: "page-intro"}, "First: " + name(first), el("br"), "Second: " + name(second)),
    card(removed || added ? removed + " lines only in first, " + added + " only in second" : "No differences", [],
      el("pre", {class: "diff"}, ...ops.map(([kind, line]) => el("div", {class: kind}, line))))];
}
