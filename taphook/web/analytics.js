// ---- analytics --------------------------------------------------------
const WINDOWS = [["900", "15 min"], ["3600", "1 hour"], ["86400", "24 hours"], ["all", "All"]];
let statsShown = "", statsTicket = 0, statsTable = false;

async function loadStats(entering) {
  const ticket = ++statsTicket;
  let stats;
  try {
    stats = await api("/stats?window=" + state.window);
  } catch (error) {
    if (entering) toast("Could not load analytics: " + error.message);
    return;
  }
  if (ticket !== statsTicket || state.view !== "analytics") return;
  // Ignore bucket start times so an idle server never causes a redraw.
  const key = JSON.stringify([state.window, stats, statsTable], (k, v) => k === "start" ? undefined : v);
  if (!entering && key === statsShown) return;
  statsShown = key;
  state.stats = stats;
  renderStats(entering);
}

function countUp(node, value, format, animate) {
  if (!animate || reducedMotion() || value === null) {
    node.textContent = format(value);
    return;
  }
  const began = performance.now();
  const tick = now => {
    const t = Math.min(1, (now - began) / 700);
    node.textContent = format(t === 1 ? value : value * (1 - Math.pow(1 - t, 3)));
    if (t < 1) requestAnimationFrame(tick);
  };
  tick(began);
}

function tile(label, value, format, extra, animate) {
  const number = el("div", {class: "value"});
  countUp(number, value, format, animate);
  return el("div", {class: "tile"}, el("div", {class: "label"}, label), number, el("div", {class: "extra"}, extra));
}

function showTip(event, text) {
  const tip = $("tip");
  tip.textContent = text;
  tip.hidden = false;
  const at = event.currentTarget.getBoundingClientRect();
  tip.style.left = Math.max(8, Math.min(innerWidth - tip.offsetWidth - 8, at.left + at.width / 2 - tip.offsetWidth / 2)) + "px";
  tip.style.top = Math.max(8, at.top - tip.offsetHeight - 8) + "px";
}

function timeLabel(iso, seconds) {
  const date = new Date(iso);
  if (seconds >= 86400) return date.toLocaleDateString([], {month: "short", day: "numeric"});
  return date.toLocaleTimeString([], {hour: "numeric", minute: "2-digit", second: seconds < 60 ? "2-digit" : undefined});
}

function timeline(stats) {
  const peak = Math.max(1, ...stats.buckets.map(b => b.ok + b.failed));
  const legend = el("span", {class: "legend"},
    el("span", {}, el("i", {class: "swatch"}), "Succeeded"),
    el("span", {}, el("i", {class: "swatch bad"}), "Failed"));
  const toggle = el("button", {class: "btn ghost", onclick: () => {
    statsTable = !statsTable; renderStats(false);
  }}, statsTable ? "Show chart" : "Show table");
  let content;
  if (statsTable) {
    const used = stats.buckets.filter(b => b.ok + b.failed);
    content = el("table", {class: "paths"},
      el("thead", {}, el("tr", {}, el("th", {}, "Starting"), el("th", {}, "Succeeded"), el("th", {}, "Failed"))),
      el("tbody", {}, ...used.map(b => el("tr", {}, el("td", {}, timeLabel(b.start, stats.bucket_seconds)),
        el("td", {}, String(b.ok)), el("td", {}, String(b.failed))))));
  } else {
    const columns = stats.buckets.map((bucket, index) => {
      const total = bucket.ok + bucket.failed;
      const text = timeLabel(bucket.start, stats.bucket_seconds) + "\n" + bucket.ok + " succeeded\n" + bucket.failed + " failed";
      const column = el("div", {class: "column", role: "img", "aria-label": text.replace(/\n/g, ", ")});
      for (const [count, cls] of [[bucket.failed, "bad"], [bucket.ok, ""]]) {
        if (!count) continue;
        const part = el("i", {class: cls});
        part.style.height = (count / peak * 96) + "%";
        part.style.animationDelay = (index * 12) + "ms";
        column.append(part);
      }
      if (total) column.tabIndex = 0;
      for (const type of ["mouseenter", "focus"]) column.addEventListener(type, e => showTip(e, text));
      for (const type of ["mouseleave", "blur"]) column.addEventListener(type, () => { $("tip").hidden = true; });
      return column;
    });
    content = el("div", {class: "plot"},
      el("div", {class: "scale"}, "Peak " + peak + " per " + span(stats.bucket_seconds)),
      el("div", {class: "columns"}, ...columns),
      el("div", {class: "axis"}, el("span", {}, timeLabel(stats.buckets[0].start, stats.bucket_seconds)),
        el("span", {}, "now")));
  }
  return card("Requests over time", [legend, toggle], content);
}

const span = s => s < 60 ? s + " s" : s < 3600 ? s / 60 + " min" : s < 86400 ? s / 3600 + " h" : s / 86400 + " d";

function barList(title, entries, tone, empty) {
  const peak = Math.max(0, ...entries.map(e => e[1]));
  if (!peak) return card(title, [], el("div", {class: "note"}, empty));
  return card(title, [], el("div", {class: "bars"}, ...entries.map(([name, count], index) => {
    const fill = el("span", {class: "fill " + tone(name)});
    fill.style.width = count ? Math.max(2, count / peak * 100) + "%" : "0";
    fill.style.animationDelay = (index * 50) + "ms";
    return el("div", {class: "bar-row"}, el("span", {}, name), el("span", {class: "track"}, fill),
      el("span", {class: "count"}, String(count)));
  })));
}

function pathTable(paths) {
  const open = path => {
    $("search").value = path;
    state.method = "ALL";
    for (const pill of $("pills").children) pill.classList.toggle("on", pill.textContent === "ALL");
    state.selected = state.detail = null;
    showView("requests");
    refresh().then(() => { renderInspector(); if (state.items.length) select(state.items[0].id); });
  };
  return card("Busiest paths", [], el("table", {class: "paths"},
    el("thead", {}, el("tr", {}, el("th", {}, "Path"), el("th", {}, "Requests"), el("th", {}, "Failed"), el("th", {}, "Median"))),
    el("tbody", {}, ...paths.map(p => el("tr", {},
      el("td", {}, el("button", {class: "link", title: "Show these requests", onclick: () => open(p.path)}, p.path)),
      el("td", {}, String(p.count)), el("td", {class: p.failed ? "s5" : ""}, String(p.failed)),
      el("td", {}, p.p50 === null ? "n/a" : ms(p.p50)))))));
}

function renderStats(animate) {
  const box = $("analytics"), stats = state.stats;
  $("tip").hidden = true;
  const picker = el("div", {class: "seg", role: "group", "aria-label": "Time range"}, ...WINDOWS.map(([value, label]) =>
    el("button", {class: value === state.window ? "on" : "", "aria-pressed": String(value === state.window),
      onclick: () => { state.window = value; loadStats(true); }}, label)));
  const head = el("div", {class: "page-head"}, el("h1", {}, "Analytics"), picker);
  const intro = el("p", {class: "page-intro"},
    "Covers the requests taphook still has stored. Failed means a status of 400 or higher.");
  if (!stats.total) {
    box.replaceChildren(backButton(), head, intro, el("div", {class: "card"},
      el("div", {class: "note"}, "No requests in this time range. Send one, or pick a longer range.")));
  } else {
    const whole = v => String(Math.round(v));
    const latency = stats.latency;
    const charts = el("div", {class: animate ? "grow" : ""},
      timeline(stats),
      el("div", {class: "pair"},
        barList("Response codes", stats.status_classes, n => n >= "4" ? "bad" : "", "No responses"),
        barList("Methods", stats.methods, () => "", "No requests")),
      el("div", {class: "pair"},
        barList("Upstream latency", stats.latency_bands, () => "", "No upstream responses yet. Start with --forward."),
        pathTable(stats.paths)));
    box.replaceChildren(backButton(), head, intro,
      el("div", {class: "tiles"},
        tile("Requests", stats.total, whole, size(stats.bytes) + " received", animate),
        tile("Success rate", stats.success_rate, v => (Math.round(v * 10) / 10) + "%", stats.failed + " failed", animate),
        tile("Median latency", latency.p50, v => v === null ? "n/a" : ms(v),
          latency.p95 === null ? "needs --forward" : "95th percentile " + ms(latency.p95), animate),
        tile("Replays", stats.replays, whole, "of " + stats.total + " requests", animate)),
      charts);
  }
  if (animate) animateIn(box);
}
