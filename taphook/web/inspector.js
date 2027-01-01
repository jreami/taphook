// ---- inspector --------------------------------------------------------
const tabs = d => [["body", "Request Body"], ["headers", "Headers"],
  ["upstream", d.upstream?.websocket ? "Messages" : "Upstream Response"], ["export", "Export"]];

const node = (name, detail, extra) => el("div", {class: "node " + (extra || "")},
  el("b", {}, name), el("span", {title: detail}, detail));
const wire = (label, cls, tone) => el("div", {class: "wire " + cls},
  label ? el("em", {class: tone || ""}, label) : null, el("i"));

// Where this request travelled: sender, taphook, then your app.
function route(d) {
  const agent = d.headers.find(([n]) => n.toLowerCase() === "user-agent");
  const sender = d.is_replay ? "Replay" : d.imported ? "Import" : "Sender";
  const from = d.is_replay ? "from taphook" : d.imported ? "from a file"
    : (agent ? agent[1].split(" ")[0] : "unknown client");
  const u = d.upstream;
  let second = wire("", "off"), end = node("Your app", "not forwarded", "end");
  if (u) {
    let host = u.url;
    try { host = new URL(u.url).host; } catch (error) {}
    second = u.status === null ? wire("failed", "fail", "s5")
      : wire(u.status + " in " + ms(d.duration_ms), "", "s" + String(u.status)[0]);
    end = node("Your app", host, "end");
  }
  const fresh = state.routed !== d.id;
  state.routed = d.id;
  return el("div", {class: "route" + (fresh ? " go" : "")}, node(sender, from), wire(size(d.body.size), ""),
    node("taphook", "captured", "hub"), second, end);
}

const WINDOWS_OS = /^Win/.test(navigator.platform);
const SHELL = WINDOWS_OS ? "PowerShell" : "a terminal";

function sampleCommand() {
  if (WINDOWS_OS) {
    return "Invoke-RestMethod -Method Post -Uri " + location.origin + "/hello `\n  -ContentType 'application/json' `\n  -Body '{\"hi\": \"taphook\"}'";
  }
  return "curl -X POST " + location.origin + "/hello \\\n  -H 'Content-Type: application/json' \\\n  -d '{\"hi\": \"taphook\"}'";
}

async function sendTest() {
  try {
    await fetch("/webhooks/test", {method: "POST", headers: {"Content-Type": "application/json"},
      body: JSON.stringify({event: "test.ping", source: "taphook dashboard", ok: true})});
    await refresh();
    if (state.items.length) await select(state.items[0].id);
  } catch (error) {
    toast("Could not send: " + error.message);
  }
}

function hero() {
  const command = sampleCommand();
  const beacon = el("div", {class: "beacon"}, el("img", {src: "__MARK__", alt: "", width: 54, height: 54}));
  return el("div", {class: "hero shown"}, beacon,
    el("h1", {}, "Point a webhook here"),
    el("p", {}, "Every request sent to " + location.origin + " shows up on the left, ready to inspect and replay."),
    card("Try it from " + SHELL, [copyButton(command, "Copied command")], codeView(command, false)),
    el("div", {class: "actions"},
      el("button", {class: "btn primary", id: "test", onclick: sendTest}, "Send a test request", icon(SEND_ICON)),
      el("button", {class: "btn", onclick: () => showView("help")}, "How it works")));
}

function renderInspector() {
  const box = $("inspector");
  const d = state.detail;
  $("app").classList.toggle("viewing", Boolean(d || state.diff));
  $("app").classList.toggle("blank", !d && !state.diff && !state.items.length);
  if (state.diff) { box.replaceChildren(...diffView(...state.diff)); return; }
  if (!d) {
    const filtered = $("search").value || state.method !== "ALL";
    state.routed = null;
    box.replaceChildren(state.items.length || filtered
      ? el("div", {class: "hero"}, el("h1", {}, state.items.length ? "Pick a request" : "Nothing matches"),
          el("p", {}, state.items.length ? "Choose one from the list, or press J and K to move through them."
            : "Clear the search or pick ALL to see every request."))
      : hero());
    return;
  }
  box.replaceChildren(
    el("button", {class: "btn ghost back", onclick: () => {
      state.selected = state.detail = null; renderList(); renderInspector();
    }}, icon("M19 12H5M11 6l-6 6 6 6"), "Back to requests"),
    el("div", {class: "head"},
      el("div", {class: "grow"},
        el("h1", {class: "title"}, el("span", {class: "verb m-" + d.method}, d.method), fullPath(d)),
        el("div", {class: "sub"}, el("span", {class: codeClass(d.status)}, statusText(d.status)),
          (d.is_replay ? " replayed " : d.imported ? " imported, originally received " : " received ") + new Date(d.timestamp).toLocaleString(),
          d.live ? el("span", {class: "streaming"}, d.websocket ? "Connected" : "Streaming") : null)),
      el("div", {class: "actions"},
        el("button", {class: "btn ghost", id: "compare", onclick: startCompare}, "Compare"),
        ...(d.websocket ? [] : [
          el("button", {class: "btn", id: "edit", onclick: openEditor}, icon(EDIT_ICON), "Edit & Replay"),
          el("button", {class: "btn primary", id: "replay", onclick: quickReplay}, icon(REPLAY_ICON), "Replay")]))),
    route(d),
    el("div", {class: "tabs", role: "tablist"}, ...tabs(d).map(([key, label]) =>
      el("button", {role: "tab", "data-tab": key, class: key === state.tab ? "on" : "",
        "aria-selected": String(key === state.tab),
        onclick: () => { state.tab = key; renderInspector(); }}, label))),
    el("div", {id: "content"}));
  renderContent();
}

function renderContent() {
  const d = state.detail, box = $("content");
  if (state.tab === "body") box.replaceChildren(bodyBlock(d.body, "Request body"));
  else if (state.tab === "headers") box.replaceChildren(headerTable(d.headers, "Request headers"));
  else if (state.tab === "export") {
    const command = toCurl(d);
    box.replaceChildren(
      card("cURL, includes every captured header, secrets too",
        [el("button", {class: "btn primary", id: "copy", onclick: () => copy(command, "Copied cURL command")},
          icon(COPY_ICON), "Copy as cURL")],
        el("pre", {id: "curl"}, command.length > LARGE
          ? command.slice(0, PREVIEW) + "\n… (Copy as cURL copies the whole command)" : command)),
      el("p", {class: "hint"}, "For bash or zsh: macOS, Linux, WSL or Git Bash."));
  } else if (!d.upstream) {
    box.replaceChildren(el("div", {class: "note"},
      "This request was not forwarded. Start taphook with --forward to send requests on to your app."));
  } else {
    const u = d.upstream;
    if (u.error) box.replaceChildren(el("div", {class: "alert error"}, u.error));
    else {
      box.replaceChildren(u.websocket ? messageList(u.websocket) : bodyBlock(u.body, "Response body"),
        headerTable(u.headers, "Response headers"));
    }
  }
}

function messageList(log) {
  const items = log.messages.map(m => el("li", {class: m.from},
    el("b", {}, m.from === "client" ? "Sender" : "Your app"),
    el("span", {}, (m.type === "binary" ? "[binary, base64] " : m.type === "close" ? "[closed] " : "")
      + m.data + (m.truncated ? " …" : "")),
    el("small", {}, size(m.size) + " at " + (m.at_ms / 1000).toFixed(1) + " s")));
  const extra = log.dropped ? el("p", {class: "hint"}, log.dropped + " later messages were not stored.") : null;
  return el("div", {}, card("Messages (" + log.messages.length + ")", [],
    items.length ? el("ol", {class: "messages"}, ...items) : el("p", {class: "hint messages"}, "No messages yet.")), extra);
}
