// ---- JSON formatting --------------------------------------------------
// Re-indents the original text instead of re-serialising it, so large
// integers and number formats are shown exactly as received.
const JSON_TOKEN = /"(?:\\.|[^"\\])*"|[{}\[\],:]|[^\s{}\[\],:"]+/g;
function prettyJson(text) {
  try { JSON.parse(text); } catch (error) { return null; }
  const tokens = text.match(JSON_TOKEN) || [];
  let out = "", depth = 0;
  const newline = () => "\n" + "  ".repeat(Math.min(depth, 40));
  tokens.forEach((t, i) => {
    if (t === "{" || t === "[") {
      depth++;
      out += t + (tokens[i + 1] === "}" || tokens[i + 1] === "]" ? "" : newline());
    } else if (t === "}" || t === "]") {
      depth--;
      out += (tokens[i - 1] === "{" || tokens[i - 1] === "[" ? "" : newline()) + t;
    } else if (t === ",") out += t + newline();
    else if (t === ":") out += ": ";
    else out += t;
  });
  return out;
}

function paint(target, text) {
  const pattern = /("(?:\\.|[^"\\])*")(\s*:)?|\b(true|false|null)\b|(-?\d+(?:\.\d+)?(?:[eE][+-]?\d+)?)/g;
  let last = 0, match;
  while ((match = pattern.exec(text))) {
    target.append(text.slice(last, match.index));
    const cls = match[1] ? (match[2] ? "jk" : "js") : match[3] ? "jl" : "jn";
    target.append(el("span", {class: cls}, match[1] || match[0]));
    if (match[2]) target.append(match[2]);
    last = pattern.lastIndex;
  }
  target.append(text.slice(last));
}

// Numbered, highlighted lines; very large bodies stay plain to keep the page fast.
function codeView(text, json) {
  const lines = text.split("\n");
  if (text.length > 200000 || lines.length > 4000) return el("pre", {}, text);
  return el("pre", {class: "lines"}, ...lines.map(line => {
    const row = el("div");
    if (json) paint(row, line); else row.append(line);
    return row;
  }));
}

function card(label, actions, content) {
  return el("div", {class: "card"},
    el("div", {class: "card-head"}, el("span", {}, label), el("span", {class: "spread"}, ...actions)), content);
}

const copyButton = (text, message) => el("button", {class: "btn ghost", onclick: () => copy(text, message)},
  icon(COPY_ICON), "Copy");

// Beyond this size, formatting or editing text makes the page unresponsive.
const LARGE = 200000;
const PREVIEW = 20000;

function download(body) {
  const bytes = Uint8Array.from(atob(body.base64), c => c.charCodeAt(0));
  const url = URL.createObjectURL(new Blob([bytes], {type: "application/octet-stream"}));
  el("a", {href: url, download: "taphook-body.bin"}).click();
  setTimeout(() => URL.revokeObjectURL(url), 1000);
}

function bodyBlock(body, title) {
  if (body.decoded) {
    return bodyBlock({...body, ...body.decoded, is_binary: false, decoded: null},
      title + " (unzipped from " + body.decoded.encoding + ")");
  }
  if (!body.size) return card(title, [], el("div", {class: "note"}, "Empty body"));
  if (body.size > LARGE) {
    const full = body.is_binary ? body.base64 : body.text;
    return card(title + ", " + size(body.size) + ", showing the beginning",
      [el("button", {class: "btn ghost", onclick: () => download(body)}, "Download"),
        copyButton(full, "Copied the full body")],
      el("pre", {}, full.slice(0, PREVIEW) + "\n…"));
  }
  if (body.is_binary) {
    return card(title + ", binary, " + size(body.size) + ", shown as base64",
      [copyButton(body.base64, "Copied base64")], el("pre", {}, body.base64));
  }
  const pretty = prettyJson(body.text);
  const actions = [];
  if (pretty !== null) {
    actions.push(el("button", {class: "btn ghost", onclick: () => { state.raw = !state.raw; renderContent(); }},
      state.raw ? "Pretty" : "Raw"));
  }
  actions.push(copyButton(body.text, "Copied body"));
  const formatted = pretty !== null && !state.raw;
  return card(title + (pretty !== null ? ", JSON, " : ", ") + size(body.size), actions,
    codeView(formatted ? pretty : body.text, formatted));
}

const headerTable = (headers, title) => card(title + " (" + headers.length + ")",
  [copyButton(headers.map(([k, v]) => k + ": " + v).join("\n"), "Copied headers")],
  el("table", {}, el("tbody", {}, ...headers.map(([k, v]) => el("tr", {}, el("td", {}, k), el("td", {}, v))))));

// ---- cURL export ------------------------------------------------------
const quote = s => "'" + String(s).replace(/'/g, "'\\''") + "'";
const SKIP = new Set(["host", "content-length", "connection", "keep-alive", "transfer-encoding",
  "te", "trailer", "upgrade", "proxy-authorization", "proxy-connection", "expect"]);

function toCurl(d) {
  const url = d.upstream ? d.upstream.url : location.origin + fullPath(d);
  const parts = ["curl -sS -i --globoff " + (d.method === "HEAD" ? "--head" : "-X " + quote(d.method)) + " " + quote(url)];
  for (const [name, value] of d.headers) {
    // "Name;" is how curl sends a header with an empty value.
    if (!SKIP.has(name.toLowerCase())) parts.push("-H " + quote(value === "" ? name + ";" : name + ": " + value));
  }
  let prefix = "";
  if (d.body.size) {
    if (!d.headers.some(([n]) => n.toLowerCase() === "content-type")) parts.push("-H 'Content-Type:'");
    // Shell arguments cannot hold NUL bytes, so binary is piped through base64.
    if (d.body.is_binary) {
      prefix = "printf %s " + quote(d.body.base64) + " | base64 --decode | ";
      parts.push("--data-binary @-");
    } else {
      // --data-binary would treat a leading "@" as a file name.
      const flag = d.body.text.startsWith("@") ? "--data-raw " : "--data-binary ";
      parts.push(flag + quote(d.body.text));
    }
  }
  return prefix + parts.join(" \\\n  ");
}

async function copy(text, message) {
  try {
    await navigator.clipboard.writeText(text);
  } catch (error) {
    const area = el("textarea", {});
    area.value = text;
    document.body.append(area);
    area.select();
    const ok = document.execCommand("copy");
    area.remove();
    if (!ok) { toast("Copy failed: select the text manually"); return; }
  }
  toast(message);
}
