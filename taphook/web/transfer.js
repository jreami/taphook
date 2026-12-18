// ---- replies, import, export -----------------------------------------
async function markReplies() {
  try {
    const data = await api("/reply");
    $("replies").classList.toggle("active", Boolean(data.reply) && !data.forwarding);
    return data;
  } catch (error) {
    return null;
  }
}

async function openReplies() {
  const data = await markReplies();
  if (!data) { toast("Could not load reply settings"); return; }
  const reply = data.reply || {status: 200, body: "", content_type: "application/json", delay: 0};
  $("rStatus").value = reply.status;
  $("rDelay").value = reply.delay;
  $("rType").value = reply.content_type;
  $("rBody").value = reply.body;
  $("rError").textContent = "";
  $("rSave").disabled = data.forwarding;
  $("rNote").textContent = data.forwarding
    ? "Forwarding is on, so senders get your app's response. Restart without --forward to use this."
    : data.reply ? "Senders currently get your custom reply. It resets when taphook restarts."
      : "Senders currently get the default 200 reply. Change it to see how they handle errors or slowness.";
  $("reply").showModal();
}

async function saveReplies(remove) {
  const options = remove ? {method: "DELETE"} : {method: "PUT", body: JSON.stringify({
    status: Number($("rStatus").value), delay: Number($("rDelay").value),
    content_type: $("rType").value, body: $("rBody").value})};
  try {
    await api("/reply", options);
    $("reply").close();
    toast(remove ? "Using the default reply" : "Reply saved");
    await markReplies();
  } catch (error) {
    $("rError").textContent = error.message;
  }
}

function openExport() {
  if (!state.items.length) { toast("Nothing to export yet"); return; }
  const selected = state.detail;
  $("xScope").replaceChildren(el("option", {value: ""}, "All stored requests"),
    ...(selected ? [el("option", {value: selected.id}, "Only " + selected.method + " " + selected.path)] : []));
  $("xRedact").checked = true;
  $("exporter").showModal();
}

async function saveExport() {
  const params = new URLSearchParams({redact: $("xRedact").checked ? "1" : "0"});
  if ($("xScope").value) params.set("id", $("xScope").value);
  try {
    const response = await fetch(API + "/export?" + params);
    if (!response.ok) throw new Error("HTTP " + response.status);
    const url = URL.createObjectURL(await response.blob());
    el("a", {href: url, download: "taphook-requests.json"}).click();
    setTimeout(() => URL.revokeObjectURL(url), 1000);
    $("exporter").close();
    toast("File downloaded");
  } catch (error) {
    toast("Export failed: " + error.message);
  }
}

async function loadFile() {
  const file = $("file").files[0];
  $("file").value = "";
  if (!file) return;
  if (file.size > 20 * 1024 * 1024) { toast("That file is larger than 20 MB"); return; }
  try {
    const result = await api("/import", {method: "POST", headers: {"Content-Type": "application/json"}, body: file});
    toast("Imported " + result.imported + (result.imported === 1 ? " request" : " requests"));
    await refresh();
    if (state.view === "analytics") await loadStats(true);
  } catch (error) {
    toast(error.message);
  }
}
