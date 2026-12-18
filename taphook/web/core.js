"use strict";
const API = "/_taphook/api";
const $ = id => document.getElementById(id);
const state = {items: [], selected: null, detail: null, tab: "body", method: "ALL",
  live: true, compare: null, diff: null, view: "requests", window: "all", stats: null, info: null, loaded: false, routed: null, baseline: null, read: new Set(), raw: false, ticket: 0};
const rows = new Map();
const seen = new Set();
const groups = new Map();

// Per-viewer theme; storage can be unavailable, so failures are ignored.
function showTheme(name) {
  document.documentElement.dataset.theme = name;
  $("theme").setAttribute("aria-checked", String(name === "dark"));
}
function setTheme(name) {
  showTheme(name);
  try { localStorage.setItem("taphook-theme", name); } catch (error) {}
}
let saved;
try { saved = localStorage.getItem("taphook-theme"); } catch (error) {}
showTheme(saved || (matchMedia("(prefers-color-scheme: light)").matches ? "light" : "dark"));

// Captured data is untrusted: it only ever reaches the DOM as text nodes.
function el(tag, attrs, ...children) {
  const node = document.createElement(tag);
  for (const [key, value] of Object.entries(attrs || {})) {
    if (key.startsWith("on")) node.addEventListener(key.slice(2), value);
    else node.setAttribute(key, value);
  }
  node.append(...children.filter(c => c !== null && c !== undefined));
  return node;
}

async function api(path, options) {
  const response = await fetch(API + path, options);
  const data = await response.json().catch(() => ({}));
  if (!response.ok && !data.request) throw new Error(data.error || "HTTP " + response.status);
  return data;
}

let toastTimer;
function toast(message) {
  const box = $("toast");
  box.textContent = message;
  box.classList.add("show");
  clearTimeout(toastTimer);
  toastTimer = setTimeout(() => box.classList.remove("show"), 2600);
}

function ago(iso) {
  const s = Math.max(0, (Date.now() - Date.parse(iso)) / 1000);
  if (s < 5) return "just now";
  if (s < 60) return Math.floor(s) + "s ago";
  if (s < 3600) return Math.floor(s / 60) + "m ago";
  if (s < 86400) return Math.floor(s / 3600) + "h ago";
  return Math.floor(s / 86400) + "d ago";
}
const size = n => n < 1024 ? n + " B" : n < 1048576 ? (n / 1024).toFixed(1) + " KB" : (n / 1048576).toFixed(1) + " MB";
const fullPath = r => r.path + (r.query_string ? "?" + r.query_string : "");
const REASONS = {101: "Switching Protocols", 200: "OK", 201: "Created", 202: "Accepted", 204: "No Content", 301: "Moved", 302: "Found",
  304: "Not Modified", 400: "Bad Request", 401: "Unauthorized", 403: "Forbidden", 404: "Not Found",
  409: "Conflict", 422: "Unprocessable", 429: "Too Many Requests", 500: "Server Error",
  502: "Bad Gateway", 503: "Unavailable", 504: "Timeout"};
const statusText = code => code + (REASONS[code] ? " " + REASONS[code] : "");
const codeClass = code => "code s" + String(code)[0];
const ms = n => (n < 10 ? Math.round(n * 10) / 10 : Math.round(n)) + " ms";

function icon(d) {
  const ns = "http://www.w3.org/2000/svg";
  const svg = document.createElementNS(ns, "svg");
  svg.setAttribute("viewBox", "0 0 24 24");
  svg.setAttribute("aria-hidden", "true");
  const path = document.createElementNS(ns, "path");
  path.setAttribute("d", d);
  svg.append(path);
  return svg;
}
const REPLAY_ICON = "M4 12a8 8 0 1 0 2.5-5.8M4 4v5h5";
const EDIT_ICON = "M4 20h4L19 9l-4-4L4 16zM13 7l4 4";
const COPY_ICON = "M9 9h11v11H9zM5 15H4V4h11v1";
const SEND_ICON = "M5 12h14M13 6l6 6-6 6";

function groupName(iso) {
  const age = Date.now() - Date.parse(iso);
  if (age < 5 * 60000) return "Just in";
  return new Date(iso).toDateString() === new Date().toDateString() ? "Today" : "Earlier";
}
