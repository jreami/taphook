// ---- list -------------------------------------------------------------
async function refresh() {
  const ticket = ++state.ticket;
  const params = new URLSearchParams({q: $("search").value, method: state.method});
  let data;
  try {
    data = await api("/requests?" + params);
  } catch (error) {
    $("live").classList.add("err");
    $("liveText").textContent = "Disconnected";
    return;
  }
  if (ticket !== state.ticket) return; // a newer search superseded this one
  $("live").classList.remove("err");
  $("liveText").textContent = "Live: " + (state.live ? "ON" : "OFF");
  const wasEmpty = !state.items.length;
  state.items = data.requests;
  if (state.baseline === null) state.baseline = state.items.length ? state.items[0].seq : 0;
  renderList();
  state.loaded = true;
  // Cleared from another tab or by the API: drop the stale inspector.
  const unfiltered = !$("search").value && state.method === "ALL";
  const gone = unfiltered && !state.items.length && state.detail;
  if (gone) state.selected = state.detail = null;
  if (gone || (!state.detail && wasEmpty !== !state.items.length)) renderInspector();
}

function isUnread(item) {
  return item.seq > state.baseline && !state.read.has(item.id);
}

function renderList() {
  const list = $("list");
  const wanted = new Set(state.items.map(i => i.id));
  for (const [id, row] of rows) if (!wanted.has(id)) { row.remove(); rows.delete(id); }
  list.querySelector(".none")?.remove();
  const nodes = [];
  let previous = null;
  for (const item of state.items) {
    const name = groupName(item.timestamp);
    if (name !== previous) {
      if (!groups.has(name)) groups.set(name, el("div", {class: "group"}, name));
      nodes.push(groups.get(name));
      previous = name;
    }
    let row = rows.get(item.id);
    if (!row) {
      let replayTag = null;
      if (item.is_replay) replayTag = el("span", {class: "tag"}, icon(REPLAY_ICON), "REPLAY");
      if (item.imported) replayTag = el("span", {class: "tag"}, "IMPORTED");
      row = el("button", {class: "row", onclick: () => select(item.id)},
        el("span", {class: "line1"}, el("span", {class: "verb m-" + item.method}, item.method),
          el("span", {class: "path", title: fullPath(item)}, fullPath(item))),
        el("span", {class: "line2"}, el("span", {class: codeClass(item.status)}, String(item.status)),
          el("span", {}, ms(item.duration_ms)), el("span", {}, size(item.size)), replayTag,
          el("span", {class: "when"})));
      rows.set(item.id, row);
      if (state.loaded && item.seq > state.baseline && !seen.has(item.id)) {
        row.classList.add("enter");
        const added = row;
        setTimeout(() => added.classList.remove("enter"), 1700);
      }
      seen.add(item.id);
    }
    row.querySelector(".when").textContent = ago(item.timestamp);
    row.classList.toggle("sel", item.id === state.selected);
    row.classList.toggle("unread", isUnread(item));
    nodes.push(row);
  }
  for (const header of groups.values()) if (!nodes.includes(header)) header.remove();
  // Only move nodes that are out of place, so clicks are never interrupted.
  nodes.forEach((node, index) => {
    if (list.children[index] !== node) list.insertBefore(node, list.children[index] || null);
  });
  const filtered = $("search").value || state.method !== "ALL";
  if (!state.items.length) {
    list.append(el("div", {class: "none"}, filtered ? "No requests match. Clear the search or pick ALL."
      : "Nothing captured yet."));
  }
  const unread = state.items.filter(isUnread).length;
  $("unread").hidden = !unread;
  $("unread").textContent = unread + " new";
  document.title = unread ? "(" + unread + ") taphook" : "taphook";
}

async function select(id) {
  if (state.compare) { finishCompare(id); return; }
  state.diff = null;
  showView("requests");
  state.selected = id;
  state.read.add(id);
  renderList();
  try {
    const detail = await api("/requests/" + encodeURIComponent(id));
    if (state.selected !== id) return;
    state.detail = detail;
    renderInspector();
  } catch (error) {
    toast(error.message);
  }
}

// Keeps an open stream or WebSocket up to date while it is being viewed.
async function refreshOpen() {
  const shown = state.detail;
  if (!shown?.live || state.diff || state.view !== "requests") return;
  let detail;
  try { detail = await api("/requests/" + encodeURIComponent(shown.id)); }
  catch (error) { return; }  // Deleted meanwhile; the list refresh handles it.
  if (state.detail !== shown) return;
  if (JSON.stringify(detail) === JSON.stringify(shown)) return;
  state.detail = detail;
  if (detail.live !== shown.live) renderInspector();
  else if (state.tab === "upstream") renderContent();
}
