/* vtbench report page: reads data/manifest.js and data/<run>.js (scripts assigning to globals, so that the page
   works from the disk without a server), draws with uPlot (vendored). While the lot runs, the manifest is loaded
   again every few seconds.
   Self-contained file (report.html, window.VTBENCH_EMBEDDED): the manifest and every run's data are inline
   scripts; the page loads nothing and never reloads (a snapshot: reopen the file to see newer runs). */
(function () {
  "use strict";

  var RELOAD_MS = 10000;
  var EMBEDDED = !!window.VTBENCH_EMBEDDED;
  var LIVE_STATES = { "not started": true, "running": true, "running or interrupted": true };
  var S = {
    manifest: null, stamp: null, loading: {}, failedData: {},
    groupCell: null, groupAll: false, runCell: null, runSeed: null, runArms: null,
    charts: [], chartKey: null, syncing: false, timer: null
  };

  // -- helpers -------------------------------------------------------------------------------------------------
  function $(id) { return document.getElementById(id); }
  function esc(text) {
    return String(text == null ? "" : text).replace(/[&<>"']/g, function (c) {
      return { "&": "&amp;", "<": "&lt;", ">": "&gt;", '"': "&quot;", "'": "&#39;" }[c];
    });
  }
  function fmt(v, digits) {
    if (v === null || v === undefined || (typeof v === "number" && !isFinite(v))) return "–";
    if (typeof v !== "number") return esc(v);
    if (v === 0) return "0";
    var a = Math.abs(v);
    if (a >= 1000) return v.toFixed(0);
    var s = v.toPrecision(digits || 4);
    if (s.indexOf("e") < 0 && s.indexOf(".") >= 0) s = s.replace(/0+$/, "").replace(/\.$/, "");
    return s;
  }
  function duration(seconds) {
    if (seconds === null || seconds === undefined || !isFinite(seconds)) return "–";
    seconds = Math.max(0, Math.round(seconds));
    var h = Math.floor(seconds / 3600), m = Math.floor((seconds % 3600) / 60), s = seconds % 60;
    if (h) return h + " h " + String(m).padStart(2, "0") + " min";
    if (m) return m + " min " + String(s).padStart(2, "0") + " s";
    return s + " s";
  }
  function cssVar(name) {
    return getComputedStyle(document.body).getPropertyValue(name).trim();
  }
  function loadScript(src, done, fail) {
    var el = document.createElement("script");
    el.src = src + "?t=" + Date.now();
    el.onload = function () { el.remove(); if (done) done(); };
    el.onerror = function () { el.remove(); if (fail) fail(); };
    document.head.appendChild(el);
  }
  function arms() { return S.manifest.bench.arms; }
  function armSlot(name) {
    // Colour follows the arm: the reference first, then the arms in the order of the description.
    var order = arms().filter(function (a) { return a.reference; }).concat(arms().filter(function (a) {
      return !a.reference;
    }));
    for (var i = 0; i < order.length; i++) if (order[i].name === name) return i;
    return 99;
  }
  function armColor(name) {
    var slot = armSlot(name);
    return slot < 8 ? cssVar("--series-" + (slot + 1)) : cssVar("--text-secondary");
  }
  function swatch(name) { return '<span class="swatch" style="background:' + armColor(name) + '"></span>'; }
  function badge(text, kind) { return '<span class="badge ' + kind + '">' + esc(text) + "</span>"; }
  function statusKind(status) {
    var s = String(status || "");
    if (/^(ADOPT|PASS|REACHED|GAIN|done|finished)/.test(s)) return "good";
    if (/^(REJECTED|FAIL|INVALID|VIOLATION|failed|stopped)/.test(s)) return "critical";
    if (/^(NOT REACHED|interrupted)/.test(s)) return "serious";
    if (/^(UNDETERMINED|NO VERDICT|running)/.test(s)) return "warning";
    return "neutral";
  }
  function runsOf(filter) { return S.manifest.runs.filter(filter); }
  function valueOf(run, value) {
    var dot = value.indexOf(".");
    var inst = (run.metrics || {})[value.slice(0, dot)];
    var v = inst ? inst[value.slice(dot + 1)] : undefined;
    return typeof v === "number" && isFinite(v) ? v : null;
  }

  // -- manifest ------------------------------------------------------------------------------------------------
  function reload() {
    if (EMBEDDED) {
      S.manifest = window.VTBENCH_MANIFEST || null;
      if (S.manifest) renderAll();
      else $("progress-body").innerHTML = '<span class="empty">This file holds no report data.</span>';
      return;
    }
    loadScript("data/manifest.js", function () {
      var m = window.VTBENCH_MANIFEST;
      if (!m) return;
      if (m.generated_at !== S.stamp) {
        S.stamp = m.generated_at;
        S.manifest = m;
        renderAll();
      }
      schedule();
    }, function () {
      $("progress-body").innerHTML = '<span class="empty">data/manifest.js could not be read: run ' +
        "<code>vtbench report &lt;bench&gt;</code>, or wait for the lot to start.</span>";
      schedule();
    });
  }
  function schedule() {
    clearTimeout(S.timer);
    if (EMBEDDED) return;
    var live = !S.manifest || LIVE_STATES[S.manifest.progress.state];
    if (live) S.timer = setTimeout(reload, RELOAD_MS);
  }

  function renderAll() {
    var m = S.manifest;
    document.title = m.bench.name + " - vtbench " + (m.source === "pilot" ? "pilot" : "report");
    $("title").textContent = m.bench.name;
    $("subtitle").textContent = (m.source === "pilot" ? "Pilot (not frozen)" :
      m.source === "lot" ? "Lot, freeze " + m.freeze_id + " (evaluation " + m.evaluation_id + ")" :
        "Runs of " + m.runs_dir);
    renderProgress();
    renderSetup();
    renderVerdict();
    renderGroups();
    renderRunControls();
    renderRunTable();
  }

  // -- progress ------------------------------------------------------------------------------------------------
  function renderProgress() {
    var p = S.manifest.progress, c = p.counts, total = p.total || 1;
    // a snapshot (self-contained file) is shown as it was when written
    var now = EMBEDDED && S.manifest.generated_at ? Date.parse(S.manifest.generated_at) : Date.now();
    var started = p.started_at ? Date.parse(p.started_at) : null;
    var updated = p.updated_at ? Date.parse(p.updated_at) : null;
    var elapsed = p.wall_s != null && !LIVE_STATES[p.state] ? p.wall_s : started ? (now - started) / 1000 : null;
    var left = p.estimate_remaining_s != null && updated ?
      Math.max(0, p.estimate_remaining_s - (now - updated) / 1000) : null;
    var waiting = c.pending + (c.interrupted || 0);
    var seg = function (cls, n) { return n ? '<span class="' + cls + '" style="width:' + (100 * n / total) + '%"></span>' : ""; };
    var html = '<div class="progress">' + badge(p.state, statusKind(p.state)) +
      '<div class="bar" role="img" aria-label="' + c.done + ' done, ' + c.failed + ' failed, ' + c.running +
      ' running, ' + waiting + ' waiting">' + seg("done", c.done) + seg("failed", c.failed) +
      seg("running", c.running) + "</div>" +
      "<span><b>" + c.done + "</b> done, <b>" + c.failed + "</b> failed, <b>" + c.running + "</b> running, <b>" +
      waiting + "</b> waiting, of " + p.total + (p.skipped ? " (" + p.skipped + " already done before this session)" : "") +
      "</span></div>";
    html += '<p class="muted">Elapsed ' + duration(elapsed) +
      (left != null && LIVE_STATES[p.state] ? ", about " + duration(left) + " left (estimate)" : "") +
      (p.mean_run_s != null ? "; mean run " + duration(p.mean_run_s) : "") +
      (p.jobs ? "; " + p.jobs + " workers" : "") +
      (p.started_at ? "; started " + esc(p.started_at.replace("T", " ")) : "") +
      (p.finished_at ? ", ended " + esc(p.finished_at.replace("T", " ")) : "") +
      (LIVE_STATES[p.state] ? (EMBEDDED ? "; snapshot written " + esc(S.manifest.generated_at.replace("T", " ")) +
        ": reopen this file to see newer runs" : "; this page reloads its data every " + RELOAD_MS / 1000 + " s") :
        "") + "</p>";
    if (p.stopped) html += '<p>' + badge("stopped", "critical") + " " + esc(p.stopped) + "</p>";
    var running = runsOf(function (r) { return r.status === "running"; });
    if (running.length) {
      html += '<p class="muted">Running: ' + running.map(function (r) {
        var since = r.since ? (now - Date.parse(r.since)) / 1000 : null;
        return swatch(r.arm) + esc(r.id) + (since != null ? " (" + duration(since) + ")" : "");
      }).join(", ") + "</p>";
    }
    $("progress-body").innerHTML = html;
  }

  // -- setup ---------------------------------------------------------------------------------------------------
  function renderSetup() {
    var b = S.manifest.bench;
    var html = '<p class="question">' + esc(b.question) + "</p>";
    html += '<p class="muted">Algorithm ' + esc(b.algorithm) + ", handler " + esc(b.handler) + "; " +
      b.seeds.length + " seeds (" + b.seeds.join(", ") + "); " + fmt(b.duration_h) + " h per run; " +
      S.manifest.runs.length + " runs.</p>";
    html += "<h3>Arms</h3><table><tr><th>Arm</th><th>Source</th><th>Options</th><th>Note</th></tr>";
    arms().forEach(function (a) {
      html += "<tr><td class=\"name\">" + swatch(a.name) + "<b>" + esc(a.name) + "</b>" + (a.reference ? " (reference)" : "") +
        "</td><td><code>" + esc(String(a.ref).slice(0, 10)) + "</code>" + (a.patch ? " + " + esc(a.patch) : "") +
        "</td><td><code>" + (a.options ? esc(JSON.stringify(a.options)) : "") + "</code></td><td>" + esc(a.note) +
        "</td></tr>";
    });
    html += "</table><h3>Cells</h3><table><tr><th>Cell</th><th>Room and equipment</th><th>Outdoor</th>" +
      "<th>Setpoint (daily)</th><th>Events and options</th><th>Note</th></tr>";
    b.cells.forEach(function (c) {
      html += "<tr><td><b>" + esc(c.name) + "</b><br><span class=\"muted\">" + esc(c.mode) +
        (c.judged ? ", judged" : ", reported only") + "</span></td><td>" + esc(c.plant) + "<br>" + esc(c.emitter) +
        "<br>" + esc(c.sensor) + "<br>" + esc(c.actuator) + "</td><td>" + esc(c.outdoor) + "</td><td>" +
        esc(c.setpoint) + "</td><td>" + c.events.map(esc).join("<br>") +
        (c.options ? "<br><code>" + esc(JSON.stringify(c.options)) + "</code>" : "") + "</td><td>" + esc(c.note) +
        "</td></tr>";
    });
    html += "</table>";
    $("setup-body").innerHTML = html;
  }

  // -- verdict -------------------------------------------------------------------------------------------------
  function ruleDetail(res) {
    if (res.kind === "gain") return res.gains + "/" + res.judged + " groups gain (needed " + fmt(res.needed) + ")";
    if (res.kind === "all_of") {
      return Object.keys(res.rules).map(function (k) { return esc(k) + " " + esc(res.rules[k]); }).join(", ");
    }
    var t = res.violations.length + " violations of " + res.judged + " groups (allowed " + fmt(res.max_violations) + ")";
    if (res.gross && res.gross.length) t += ", gross: " + esc(res.gross.join(", "));
    if (res.undetermined && res.undetermined.length) t += ", undetermined: " + esc(res.undetermined.join(", "));
    return t;
  }
  function ruleRows(res) {
    if (!res.rows || !res.rows.length) return "";
    var html = "<details><summary>groups</summary><table><tr><th>Group</th><th class=\"num\">Reference</th>" +
      "<th class=\"num\">Variant</th><th class=\"num\">Limit or target</th><th class=\"num\">Noise floor</th>" +
      "<th>Status</th></tr>";
    res.rows.forEach(function (r) {
      var lim = r.limit !== undefined ? r.limit : r.target;
      html += "<tr><td>" + esc(r.group) + "</td><td class=\"num\">" + fmt(r.reference) + "</td><td class=\"num\">" +
        fmt(r.variant) + "</td><td class=\"num\">" + fmt(lim) + "</td><td class=\"num\">" + fmt(r.floor) +
        "</td><td>" + badge(r.status, statusKind(r.status)) + "</td></tr>";
    });
    return html + "</table></details>";
  }
  function rulesTable(variant, results) {
    var notes = {};
    S.manifest.bench.rules.forEach(function (r) { notes[r.name] = r.note; });
    var html = "<h3>" + swatch(variant) + esc(variant) + " against " + esc(S.manifest.bench.reference_arm) +
      "</h3><table><tr><th>Rule</th><th>Kind</th><th>Role</th><th>Status</th><th>Detail</th></tr>";
    Object.keys(results).forEach(function (name) {
      var res = results[name];
      html += "<tr><td><b>" + esc(name) + "</b>" + (notes[name] ? '<br><span class="muted">' + esc(notes[name]) +
        "</span>" : "") + "</td><td>" + esc(res.kind) + "</td><td>" + esc(res.role) + "</td><td>" +
        badge(res.status, statusKind(res.status)) + "</td><td>" + ruleDetail(res) + ruleRows(res) + "</td></tr>";
    });
    return html + "</table>";
  }
  function renderVerdict() {
    var m = S.manifest, ev = m.evaluation, html = "";
    if (ev && !ev.stale) {
      html += '<p class="muted">From results/eval.json (' + esc(ev.modified) + "), evaluation " +
        esc(ev.evaluation_id) + ", freeze checked: " + (ev.freeze_checked ? "yes" : "NO (draft)") + ".</p>";
      html += "<table><tr><th>Variant</th><th>Verdict</th></tr>";
      Object.keys(ev.verdicts || {}).forEach(function (v) {
        html += "<tr><td>" + swatch(v) + esc(v) + "</td><td>" + badge(ev.verdicts[v], statusKind(ev.verdicts[v])) +
          "</td></tr>";
      });
      html += "</table><p>Validity " + badge(ev.validity.status, statusKind(ev.validity.status)) +
        (ev.validity.issues && ev.validity.issues.length ? " " + esc(ev.validity.issues.join("; ")) : "") +
        " &nbsp; Precondition " + badge(ev.precondition.status || "none", statusKind(ev.precondition.status)) + "</p>";
      (ev.precondition.items || []).forEach(function (i) {
        html += '<p class="muted">' + badge(i.ok ? "PASS" : "FAIL", i.ok ? "good" : "critical") + " " +
          esc(i.note || i.value || i.table) + "</p>";
      });
      Object.keys(ev.rules || {}).forEach(function (v) { html += rulesTable(v, ev.rules[v]); });
      html += '<p class="muted">Adoption stays the owner\'s decision.</p>';
    } else {
      if (ev && ev.stale) {
        html += '<p class="muted">results/eval.json belongs to another freeze (' + esc(ev.freeze_id) +
          "): run <code>vtbench eval</code> after the lot.</p>";
      }
      var prov = m.provisional_rules || {};
      var done = runsOf(function (r) { return r.status === "done"; }).length;
      if (Object.keys(prov).length) {
        html += '<div class="provisional"><b>Provisional</b>: rule statuses from the metric values of the ' + done +
          " runs done so far" + (m.source === "pilot" ? " (pilot: few seeds, no noise floor)" : "") +
          ". No verdict: validity, precondition and the bench tables are checked by <code>vtbench eval</code>" +
          " on the whole lot.</div>";
        Object.keys(prov).forEach(function (v) { html += rulesTable(v, prov[v]); });
      } else {
        html += '<p class="empty">No rule results yet (they need finished runs of the reference and of a variant' +
          (m.bench.rules.length ? "" : "; the description declares no rules") + ").</p>";
      }
    }
    $("verdict-body").innerHTML = html;
  }

  // -- groups --------------------------------------------------------------------------------------------------
  function groupValues() {
    var b = S.manifest.bench, out = [];
    if (!S.groupAll) {
      b.rules.forEach(function (r) {
        r.values.forEach(function (v) { if (out.indexOf(v) < 0) out.push(v); });
      });
      if (out.length) return out;
    }
    b.metrics.forEach(function (m) {
      S.manifest.runs.forEach(function (r) {
        Object.keys((r.metrics || {})[m.name] || {}).forEach(function (k) {
          var v = m.name + "." + k;
          if (out.indexOf(v) < 0) out.push(v);
        });
      });
    });
    return out;
  }
  function stripSvg(cell, value) {
    var rows = arms().map(function (a) {
      var pts = runsOf(function (r) { return r.status === "done" && r.cell === cell && r.arm === a.name; })
        .map(function (r) { return { seed: r.seed, v: valueOf(r, value) }; })
        .filter(function (p) { return p.v !== null; });
      var mean = pts.length ? pts.reduce(function (s, p) { return s + p.v; }, 0) / pts.length : null;
      return { arm: a, pts: pts, mean: mean };
    });
    var all = [];
    rows.forEach(function (r) { r.pts.forEach(function (p) { all.push(p.v); }); });
    if (!all.length) {
      var anyDone = runsOf(function (r) { return r.status === "done" && r.cell === cell; }).length;
      return '<p class="empty">' + (anyDone ? "no value recorded (the metric gives none for these runs)" :
        "no finished run yet") + "</p>";
    }
    var lo = Math.min.apply(null, all), hi = Math.max.apply(null, all);
    var pad = hi > lo ? (hi - lo) * 0.08 : (Math.abs(lo) * 0.05 || 1e-6);
    lo -= pad; hi += pad;
    var W = 460, L = 150, R = 70, H = 22, top = 6, n = rows.length, plotW = W - L - R;
    var X = function (v) { return L + (v - lo) / (hi - lo) * plotW; };
    var height = top + n * H + 20;
    var svg = '<svg viewBox="0 0 ' + W + " " + height + '" role="img" aria-label="' + esc(value) + " in " +
      esc(cell) + '">';
    var ref = rows.filter(function (r) { return r.arm.reference; })[0];
    if (ref && ref.pts.length) {
      var rv = ref.pts.map(function (p) { return p.v; });
      var rmin = Math.min.apply(null, rv), rmax = Math.max.apply(null, rv);
      svg += '<rect x="' + X(rmin) + '" y="' + top + '" width="' + Math.max(1, X(rmax) - X(rmin)) + '" height="' +
        n * H + '" fill="' + cssVar("--band") + '"><title>noise floor: range of the reference over the seeds, ' +
        fmt(rmin) + " to " + fmt(rmax) + "</title></rect>";
      svg += '<line x1="' + X(ref.mean) + '" x2="' + X(ref.mean) + '" y1="' + top + '" y2="' + (top + n * H) +
        '" stroke="' + cssVar("--text-secondary") + '" stroke-dasharray="3 3" stroke-width="1"/>';
    }
    rows.forEach(function (r, i) {
      var y = top + i * H + H / 2, color = armColor(r.arm.name);
      svg += '<line x1="' + L + '" x2="' + (L + plotW) + '" y1="' + y + '" y2="' + y + '" stroke="' +
        cssVar("--grid") + '" stroke-width="1"/>';
      svg += '<text x="' + (L - 8) + '" y="' + (y + 4) + '" text-anchor="end">' + esc(r.arm.name) + "</text>";
      if (r.mean !== null) {
        svg += '<line x1="' + X(r.mean) + '" x2="' + X(r.mean) + '" y1="' + (y - 8) + '" y2="' + (y + 8) +
          '" stroke="' + color + '" stroke-width="2"><title>' + esc(r.arm.name) + " mean " + fmt(r.mean) +
          "</title></line>";
        svg += '<text class="val" x="' + (W - 4) + '" y="' + (y + 4) + '" text-anchor="end">' + fmt(r.mean) + "</text>";
      }
      r.pts.forEach(function (p) {
        svg += '<circle cx="' + X(p.v) + '" cy="' + y + '" r="4" fill="' + color + '" stroke="' +
          cssVar("--surface-1") + '" stroke-width="1.5"><title>' + esc(r.arm.name) + ", seed " + p.seed + ": " +
          fmt(p.v, 6) + "</title></circle>";
      });
    });
    var yAxis = top + n * H + 14;
    svg += '<text x="' + L + '" y="' + yAxis + '" text-anchor="start">' + fmt(lo) + "</text>";
    svg += '<text x="' + (L + plotW) + '" y="' + yAxis + '" text-anchor="end">' + fmt(hi) + "</text>";
    return svg + "</svg>";
  }
  function renderGroups() {
    var b = S.manifest.bench;
    var cells = b.cells.map(function (c) { return c.name; });
    if (cells.indexOf(S.groupCell) < 0) S.groupCell = cells[0];
    var html = '<div class="controls"><span class="muted">Cell</span>' + b.cells.map(function (c) {
      return '<button type="button" data-cell="' + esc(c.name) + '" class="' + (c.name === S.groupCell ? "on" : "") +
        '">' + esc(c.name) + (c.judged ? "" : " (reported)") + "</button>";
    }).join("") + '<span class="muted">Values</span><button type="button" data-all="0" class="' +
      (S.groupAll ? "" : "on") + '">named by rules</button><button type="button" data-all="1" class="' +
      (S.groupAll ? "on" : "") + '">every metric value</button></div>';
    html += '<p class="muted">One dot per seed, a tick at the mean (value at the right); grey band: the range of ' +
      "the reference arm over the seeds (the noise floor), dashed line: its mean.</p>";
    var usedBy = {};
    b.rules.forEach(function (r) {
      r.values.forEach(function (v) { (usedBy[v] = usedBy[v] || []).push(r.name + (r.kind === "no_worse" ?
        (r.direction === "higher_is_better" ? " (higher is better)" : " (lower is better)") : "")); });
    });
    var units = S.manifest.value_units || {};
    html += '<div class="strips">' + groupValues().map(function (v) {
      return '<div class="strip"><h4>' + esc(v) + (units[v] ? ' <span class="muted">(' + esc(units[v]) + ")</span>" : "") +
        '</h4><div class="sub">' + esc((usedBy[v] || []).join(", ")) + "</div>" + stripSvg(S.groupCell, v) + "</div>";
    }).join("") + "</div>";
    var body = $("groups-body");
    body.innerHTML = html;
    body.querySelectorAll("button[data-cell]").forEach(function (el) {
      el.onclick = function () { S.groupCell = el.getAttribute("data-cell"); renderGroups(); };
    });
    body.querySelectorAll("button[data-all]").forEach(function (el) {
      el.onclick = function () { S.groupAll = el.getAttribute("data-all") === "1"; renderGroups(); };
    });
  }

  // -- runs: controls and charts -------------------------------------------------------------------------------
  function renderRunControls() {
    var b = S.manifest.bench;
    var cells = b.cells.map(function (c) { return c.name; });
    if (cells.indexOf(S.runCell) < 0) S.runCell = cells[0];
    if (b.seeds.indexOf(S.runSeed) < 0) S.runSeed = b.seeds[0];
    if (!S.runArms) S.runArms = arms().map(function (a) { return a.name; });
    var html = '<div class="controls"><label>Cell <select id="run-cell">' + cells.map(function (c) {
      return '<option value="' + esc(c) + '"' + (c === S.runCell ? " selected" : "") + ">" + esc(c) + "</option>";
    }).join("") + '</select></label><label>Seed <select id="run-seed">' + b.seeds.map(function (s) {
      return '<option value="' + s + '"' + (s === S.runSeed ? " selected" : "") + ">" + s + "</option>";
    }).join("") + "</select></label>" + arms().map(function (a) {
      return '<label><input type="checkbox" data-arm="' + esc(a.name) + '"' +
        (S.runArms.indexOf(a.name) >= 0 ? " checked" : "") + ">" + swatch(a.name) + esc(a.name) + "</label>";
    }).join("") + '</div><div id="run-info"></div><p class="muted">Drag across a chart to zoom (every chart ' +
      "follows), double-click to zoom out. Each point summarises a time bucket: the lowest and highest value for " +
      "temperatures and learned values, the mean for the heater.</p><div id=\"run-charts\"></div>";
    var body = $("run-body");
    var keep = $("run-charts");
    body.innerHTML = html;
    if (keep && S.charts.length) $("run-charts").replaceWith(keep);    // keep the drawn charts (and their zoom)
    $("run-cell").onchange = function (e) { S.runCell = e.target.value; drawRuns(); };
    $("run-seed").onchange = function (e) { S.runSeed = Number(e.target.value); drawRuns(); };
    body.querySelectorAll("input[data-arm]").forEach(function (el) {
      el.onchange = function () {
        S.runArms = Array.prototype.map.call(body.querySelectorAll("input[data-arm]:checked"), function (x) {
          return x.getAttribute("data-arm");
        });
        drawRuns();
      };
    });
    drawRuns();
  }
  function selectedRuns() {
    return runsOf(function (r) {
      return r.cell === S.runCell && r.seed === S.runSeed && S.runArms.indexOf(r.arm) >= 0;
    }).sort(function (a, b) { return armSlot(a.arm) - armSlot(b.arm); });
  }
  function drawRuns() {
    var runs = selectedRuns();
    var store = window.VTBENCH_RUN_DATA || {};
    var missing = runs.filter(function (r) { return r.data && !store[r.id] && !S.failedData[r.id]; });
    missing.forEach(function (r) {
      if (EMBEDDED) { S.failedData[r.id] = true; return; }     // every run's data is inline: none to load
      if (S.loading[r.id]) return;
      S.loading[r.id] = true;
      loadScript("data/" + r.data, function () { delete S.loading[r.id]; drawRuns(); },
        function () { delete S.loading[r.id]; S.failedData[r.id] = true; drawRuns(); });
    });
    $("run-info").innerHTML = '<table><tr><th>Run</th><th>Status</th><th class="num">Simulation time</th>' +
      '<th class="num">Calculations</th><th class="num">Worker peak memory</th></tr>' + runs.map(function (r) {
        return "<tr><td>" + swatch(r.arm) + esc(r.id) + "</td><td>" + badge(r.status, statusKind(r.status)) +
          (r.error ? " " + esc(r.error) : "") + (S.failedData[r.id] ? " (chart data missing)" : "") +
          '</td><td class="num">' + duration(r.sim_wall_s) + '</td><td class="num">' + fmt(r.n_calc) +
          '</td><td class="num">' + (r.peak_rss_mb != null ? fmt(r.peak_rss_mb) + " MB" : "–") + "</td></tr>";
      }).join("") + "</table>";
    var ready = runs.filter(function (r) { return store[r.id]; });
    var key = JSON.stringify([S.runCell, S.runSeed, ready.map(function (r) { return r.id; }),
      document.documentElement.getAttribute("data-theme") || "auto"]);
    if (key === S.chartKey && S.charts.length) return;
    S.chartKey = key;
    buildCharts(ready.map(function (r) { return { run: r, data: store[r.id] }; }));
  }
  function tickFormat(u, splits) { return splits.map(function (v) { return v == null ? "" : fmt(v, 3); }); }
  function buildCharts(items) {
    S.charts.forEach(function (c) { c.destroy(); });
    S.charts = [];
    var box = $("run-charts");
    box.innerHTML = "";
    if (!items.length) {
      box.innerHTML = '<p class="empty">No finished run for this cell, seed and arms yet.</p>';
      return;
    }
    var first = items[0].data;
    items = items.filter(function (it) {
      return it.data.buckets === first.buckets && it.data.duration_h === first.duration_h;
    });
    var n = 2 * first.buckets, w = first.duration_h / first.buckets, x = new Array(n);
    for (var i = 0; i < n; i++) x[i] = (Math.floor(i / 2) + (i % 2 ? 0.75 : 0.25)) * w;
    var secondary = cssVar("--text-secondary"), grid = cssVar("--grid"), axis = cssVar("--axis");
    var width = Math.max(320, box.clientWidth - 4);
    S.manifest.charts.forEach(function (chart) {
      var series = [{ label: "time", value: function (u, v) { return v == null ? "–" : v.toFixed(2) + " h"; } }];
      var data = [x];
      chart.series.forEach(function (s) {
        var targets = s.per_arm ? items : [items[0]];
        targets.forEach(function (it) {
          var values = it.data.series[s.source];
          if (!values) return;
          series.push({
            label: (s.per_arm ? it.run.arm + ": " : "") + s.label,
            stroke: s.per_arm ? armColor(it.run.arm) : secondary,
            width: s.per_arm ? 2 : 1.5,
            dash: s.dash ? [6, 4] : (s.per_arm ? undefined : [2, 3]),
            value: function (u, v) { return v == null ? "–" : fmt(v, 5); }
          });
          data.push(values);
        });
      });
      (chart.references || []).forEach(function (ref) {
        var v = first.references[ref.path];
        if (v == null) return;
        series.push({ label: ref.label, stroke: secondary, width: 1.5, dash: ref.dash || [8, 4],
          value: function () { return fmt(v, 5); } });
        data.push(x.map(function () { return v; }));
      });
      if (data.length < 2) return;
      var el = document.createElement("div");
      el.className = "chart";
      el.innerHTML = "<h4>" + esc(chart.title) + ' <span class="muted">(' + esc(chart.unit) + ")</span></h4>";
      box.appendChild(el);
      var opts = {
        width: width, height: 230,
        cursor: { sync: { key: "vtbench-runs" }, drag: { x: true, y: false } },
        scales: { x: { time: false } },
        axes: [
          { label: "hours from the start", stroke: secondary, grid: { stroke: grid, width: 1 },
            ticks: { stroke: axis, width: 1 } },
          { label: chart.unit, stroke: secondary, grid: { stroke: grid, width: 1 }, ticks: { stroke: axis, width: 1 },
            size: 70, values: tickFormat }
        ],
        series: series,
        hooks: { setScale: [function (u, scaleKey) {
          if (scaleKey !== "x" || S.syncing) return;
          var min = u.scales.x.min, max = u.scales.x.max;
          S.syncing = true;
          S.charts.forEach(function (other) {
            if (other !== u && (other.scales.x.min !== min || other.scales.x.max !== max)) {
              other.setScale("x", { min: min, max: max });
            }
          });
          S.syncing = false;
        }] }
      };
      S.charts.push(new uPlot(opts, data, el));
    });
  }

  // -- run table -----------------------------------------------------------------------------------------------
  function renderRunTable() {
    var html = '<table><tr><th>Run</th><th>Status</th><th class="num">Simulation time</th>' +
      '<th class="num">With metrics</th><th class="num">Calculations</th><th class="num">Worker peak memory</th>' +
      "<th>Error</th></tr>";
    S.manifest.runs.forEach(function (r) {
      html += '<tr class="clickable" data-run="' + esc(r.id) + '"><td class="name">' + swatch(r.arm) + esc(r.id) + "</td><td>" +
        badge(r.status, statusKind(r.status)) + '</td><td class="num">' + duration(r.sim_wall_s) +
        '</td><td class="num">' + duration(r.total_s) + '</td><td class="num">' + fmt(r.n_calc) +
        '</td><td class="num">' + (r.peak_rss_mb != null ? fmt(r.peak_rss_mb) + " MB" : "–") + "</td><td>" +
        esc(r.error || "") + "</td></tr>";
    });
    var body = $("run-table-body");
    body.innerHTML = html + "</table>";
    body.querySelectorAll("tr[data-run]").forEach(function (el) {
      el.onclick = function () {
        var r = S.manifest.runs.filter(function (x) { return x.id === el.getAttribute("data-run"); })[0];
        S.runCell = r.cell; S.runSeed = r.seed;
        if (S.runArms.indexOf(r.arm) < 0) S.runArms.push(r.arm);
        renderRunControls();
        $("run").scrollIntoView();
      };
    });
  }

  // -- theme, resize, clock --------------------------------------------------------------------------------------
  var THEMES = ["auto", "light", "dark"];
  function applyTheme(name) {
    if (name === "auto") document.documentElement.removeAttribute("data-theme");
    else document.documentElement.setAttribute("data-theme", name);
    $("theme").textContent = "Theme: " + name;
    try { localStorage.setItem("vtbench-theme", name); } catch (e) { /* file:// may refuse storage */ }
    if (S.manifest) { S.chartKey = null; renderAll(); }
  }
  $("theme").onclick = function () {
    var cur = document.documentElement.getAttribute("data-theme") || "auto";
    applyTheme(THEMES[(THEMES.indexOf(cur) + 1) % THEMES.length]);
  };
  try { var saved = localStorage.getItem("vtbench-theme"); if (saved && saved !== "auto") applyTheme(saved); }
  catch (e) { /* ignore */ }
  if (window.matchMedia) {
    window.matchMedia("(prefers-color-scheme: dark)").addEventListener("change", function () {
      if (S.manifest) { S.chartKey = null; renderAll(); }
    });
  }
  var resizeTimer = null;
  window.addEventListener("resize", function () {
    clearTimeout(resizeTimer);
    resizeTimer = setTimeout(function () {
      var box = $("run-charts");
      if (!box) return;
      var width = Math.max(320, box.clientWidth - 4);
      S.charts.forEach(function (c) { c.setSize({ width: width, height: 230 }); });
    }, 150);
  });
  setInterval(function () {
    if (S.manifest && !EMBEDDED && LIVE_STATES[S.manifest.progress.state]) renderProgress();
  }, 1000);

  reload();
})();
