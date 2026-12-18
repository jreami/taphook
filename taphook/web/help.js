// ---- help -------------------------------------------------------------
const snippet = (label, command) => card(label, [copyButton(command, "Copied command")], codeView(command, false));
const step = (title, text, ...extra) => el("li", {}, el("h3", {}, title), el("p", {}, text), ...extra);
const faq = (question, answer) => el("details", {}, el("summary", {}, question), el("p", {}, answer));

async function renderHelp() {
  if (!state.info) {
    try { state.info = await api("/info"); } catch (error) { toast("Could not load server details: " + error.message); }
  }
  const info = state.info || {};
  const origin = location.origin, port = location.port || "80";
  const local = "http://localhost:" + port;
  const keys = [["1  2  3", "Requests, Analytics, Help"], ["/", "Search"], ["J  K", "Next or previous request"],
    ["R", "Replay the selected request"], ["E", "Edit and replay"], ["C", "Compare with another request"], ["T", "Switch light or dark"], ["Esc", "Back to the list"]];
  $("help").replaceChildren(backButton(),
    el("div", {class: "page-head"}, el("h1", {}, "How to use taphook")),
    el("p", {class: "page-intro"}, "taphook records each request sent to it, so you can read it and send it again without triggering the event twice."),
    el("ol", {class: "steps"},
      step("Send a request to taphook", "Use this address as the webhook URL. Any path and method works, except paths under /_taphook.",
        snippet("From " + SHELL, sampleCommand())),
      step("Forward it to your app", info.forward
        ? "Forwarding is on. Requests go to " + info.forward + " and your app's response goes back to the sender."
        : "Forwarding is off, so requests are only recorded. Restart with --forward to pass them to your app.",
        info.forward ? null : snippet("Restart with forwarding", "python -m taphook --port " + port + " --forward http://localhost:3000")),
      step("Inspect it", "Pick a request on the left. The diagram shows where it went, and the tabs hold the body, headers and your app's response."),
      step("Fix your code, then replay", "Replay sends the same bytes again. Edit & Replay lets you change the method, URL, headers or body first.")),
    el("h2", {}, "Connect a service"),
    faq("Receive real webhooks from the internet", "Services like Stripe or GitHub cannot reach your computer directly. Start any tunnel tool, point it at port " + port + ", and use the public address it gives you as the webhook URL."),
    el("h2", {}, "More tools"),
    faq("Test how a sender handles errors", "Without --forward, press Replies to choose the status, body and delay that senders receive."),
    faq("Find what changed between two requests", "Open one request, press Compare, then pick the other."),
    faq("Share a failing webhook", "Export saves requests to a file and removes passwords and tokens from headers. Import loads the file on another computer. Check bodies for private data before sharing."),
    faq("Streaming responses and WebSockets", "With --forward, server-sent events and other streams reach the sender as they arrive, and WebSocket connections are passed through. Open the request to watch the messages. WebSocket connections cannot be replayed."),
    el("h2", {}, "Troubleshooting"),
    faq("I get 502 Bad Gateway", "taphook saved the request but could not reach your app. Check that your app is running on the forward address, then press Replay."),
    faq("The signature check fails on replay", "A plain replay keeps the old signature, which fails if the timestamp is old or you edited the body. In Edit & Replay, choose Re-sign and paste your webhook secret. It is used once and never saved. To make the Replay button sign by itself for localhost apps, set the matching variable before starting taphook: " + (info.providers || []).map(p => p.env_name).join(", ") + "."),
    faq("The dashboard says 403 through my tunnel", "That is on purpose: captured requests can hold secrets. Open the dashboard at " + local + "/_taphook. Webhooks still arrive through the tunnel."),
    faq("Old requests disappeared", "Only the newest " + (info.max_requests || 500) + " are kept. Raise the limit with --max-requests."),
    el("h2", {}, "Keyboard shortcuts"),
    el("div", {class: "card"}, el("table", {class: "keys"}, el("tbody", {}, ...keys.map(([k, what]) =>
      el("tr", {}, el("td", {}, k), el("td", {}, what)))))),
    el("h2", {}, "This server"),
    el("div", {class: "card"}, el("table", {}, el("tbody", {}, ...[
      ["Version", info.version], ["Capture address", origin + "/"], ["Forwarding to", info.forward || "off"],
      ["Upstream timeout", info.timeout ? info.timeout + " s" : ""], ["Storage", info.storage],
      ["Requests kept", info.max_requests], ["Signing secrets set", (info.signing || []).join(", ") || "none"]].map(([k, v]) => el("tr", {}, el("td", {}, k), el("td", {}, String(v ?? "unknown"))))))));
}
