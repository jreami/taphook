// ---- replay -----------------------------------------------------------
async function replay(id, options, note) {
  const result = await api("/replay/" + encodeURIComponent(id), {
    method: "POST", headers: {"Content-Type": "application/json"}, body: JSON.stringify(options)});
  toast(result.ok ? "Replayed" + (note || "") + ": " + result.status : "Replay failed: " + result.error);
  state.selected = result.id;
  state.read.add(result.id);
  state.detail = result.request;
  state.tab = "upstream";
  renderInspector();
  await refresh();
}

async function quickReplay() {
  if ($("replay").disabled) return;
  if (!state.detail.replay_url) { openEditor(); return; }
  const button = $("replay");
  button.disabled = true;
  button.classList.add("spinning");
  const signer = state.detail.signer;
  const sign = signer && signer.auto;
  try {
    await replay(state.detail.id, sign ? {sign: true} : {},
      sign ? " with a fresh " + signer.provider + " signature" : "");
  }
  catch (error) { toast(error.message); }
  finally { button.disabled = false; button.classList.remove("spinning"); }
}

let initial = {};
function openEditor() {
  const d = state.detail;
  $("eMethod").value = d.method;
  $("eUrl").value = d.replay_url || "";
  $("eHeaders").value = d.headers.filter(([n]) => !SKIP.has(n.toLowerCase()))
    .map(([n, v]) => n + ": " + v).join("\n");
  const view = d.body.decoded ? {...d.body, ...d.body.decoded, is_binary: false} : d.body;
  const locked = view.is_binary || view.size > LARGE;
  $("eBody").disabled = locked;
  $("eBody").value = locked ? "(" + (view.is_binary ? "binary" : "large") + " body: sent unchanged)"
    : (prettyJson(view.text) ?? view.text);
  const signer = d.signer;
  $("eSign").value = signer && signer.auto ? signer.provider : "";
  $("eSecret").value = "";
  $("eSecret").placeholder = signer && signer.has_env ? "Using " + signer.env_name
    : "Paste the webhook secret";
  $("eHint").textContent = "Unchanged fields are replayed byte for byte. If you edit the body, re-sign it so your app accepts it.";
  $("eError").textContent = "";
  initial = {id: d.id, method: $("eMethod").value, url: $("eUrl").value,
    headers: $("eHeaders").value, body: $("eBody").value};
  $("editor").showModal();
}

async function sendEdited() {
  const options = {};
  if ($("eMethod").value !== initial.method) options.method = $("eMethod").value.trim();
  if ($("eUrl").value !== initial.url || !initial.url) options.target_url = $("eUrl").value.trim();
  if ($("eHeaders").value !== initial.headers) {
    const headers = [];
    for (const line of $("eHeaders").value.split("\n").filter(l => l.trim())) {
      const at = line.indexOf(":");
      if (at < 1) { $("eError").textContent = "Invalid header line: " + line; return; }
      headers.push([line.slice(0, at).trim(), line.slice(at + 1).trim()]);
    }
    options.headers = headers;
  }
  if ($("eBody").value !== initial.body) options.body = $("eBody").value;
  if ($("eSign").value) {
    options.sign = {provider: $("eSign").value};
    if ($("eSecret").value) options.sign.secret = $("eSecret").value;
  }
  $("eSend").disabled = true;
  try {
    await replay(initial.id, options);
    $("eSecret").value = "";
    $("editor").close();
  } catch (error) {
    $("eError").textContent = error.message;
  } finally {
    $("eSend").disabled = false;
  }
}
