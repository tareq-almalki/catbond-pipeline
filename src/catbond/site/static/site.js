/* Cat bond directory: search, the browse table's filters and the compare page. No libraries. */
var CB = (function () {
  "use strict";
  var root = document.body.getAttribute("data-root") || "";
  function get(name) {
    return fetch(root + name).then(function (r) { if (!r.ok) throw new Error(name); return r.json(); });
  }
  function inline() {  // data embedded in the page (browse, compare), so they work from a local folder too
    var el = document.getElementById("data");
    return Promise.resolve(el ? JSON.parse(el.textContent) : null);
  }
  function esc(s) {
    return String(s == null ? "" : s).replace(/[&<>"']/g, function (c) {
      return {"&": "&amp;", "<": "&lt;", ">": "&gt;", '"': "&quot;", "'": "&#39;"}[c];
    });
  }
  function setUrl(query) {  // keep the view in the address; some previews (data: URLs) refuse it
    try { history.replaceState(null, "", query ? "?" + query : location.pathname); } catch (e) { /* view still renders */ }
  }
  function usd(v) { return v == null ? "—" : "$" + (v / 1e6).toLocaleString("en-US", {maximumFractionDigits: 1, minimumFractionDigits: 1}) + "m"; }

  // ---- search (every page)
  var box = document.getElementById("q"), list = document.getElementById("q-results"), index = null;
  function showResults() {
    var q = box.value.trim().toLowerCase();
    if (q.length < 2 || !index) { list.hidden = true; list.innerHTML = ""; return; }
    var words = q.split(/\s+/), hits = [];
    for (var i = 0; i < index.length && hits.length < 12; i++) {
      var it = index[i], hay = (it.n + " " + it.k + " " + it.s).toLowerCase();
      if (words.every(function (w) { return hay.indexOf(w) >= 0; })) hits.push(it);
    }
    list.innerHTML = hits.length ? hits.map(function (it) {
      var href = root + (it.t === "bond" ? "bonds/" : "funds/") + encodeURIComponent(it.k) + ".html";
      return '<li><a href="' + href + '">' + esc(it.n) + '<span class="t">' + it.t + "</span></a></li>";
    }).join("") : '<li class="note" style="padding:6px 10px">No match</li>';
    list.hidden = false;
  }
  if (box) {
    box.addEventListener("focus", function () {
      if (!index) get("search.json").then(function (d) { index = d; showResults(); }, function () {
        list.innerHTML = '<li class="note" style="padding:6px 10px">Search needs the site served over http (python -m http.server)</li>';
        list.hidden = false;
      });
    });
    box.addEventListener("input", showResults);
    box.addEventListener("keydown", function (e) {
      if (e.key === "Enter") { var a = list.querySelector("a"); if (a) location.href = a.href; }
      if (e.key === "Escape") { list.hidden = true; }
    });
    document.addEventListener("click", function (e) { if (!e.target.closest || !e.target.closest(".search")) list.hidden = true; });
  }

  // ---- browse
  function browse() {
    var form = document.getElementById("filters"), body = document.querySelector("#bonds tbody");
    var count = document.getElementById("count"), rows = [], sort = {k: "v", dir: -1};
    var params = new URLSearchParams(location.search);
    ["region", "peril", "q", "maturity", "minfunds"].forEach(function (n) { if (params.get(n)) form.elements[n].value = params.get(n); });
    if (params.get("current")) form.elements.current.checked = true;
    if (params.get("sort")) sort = {k: params.get("sort"), dir: params.get("dir") === "asc" ? 1 : -1};
    function state() {
      var p = new URLSearchParams();
      ["region", "peril", "q", "maturity", "minfunds"].forEach(function (n) { var v = form.elements[n].value.trim(); if (v) p.set(n, v); });
      if (form.elements.current.checked) p.set("current", "1");
      if (!(sort.k === "v" && sort.dir === -1)) { p.set("sort", sort.k); p.set("dir", sort.dir === 1 ? "asc" : "desc"); }
      var s = p.toString();
      setUrl(s);
      return p;
    }
    function render() {
      var p = state(), q = (p.get("q") || "").toLowerCase(), min = +(p.get("minfunds") || 0);
      var out = rows.filter(function (r) {
        return (!p.get("region") || r.r === p.get("region")) && (!p.get("peril") || r.p === p.get("peril")) &&
          (!p.get("maturity") || r.m === p.get("maturity")) && r.f >= min && (!p.get("current") || r.fn > 0) &&
          (!q || (r.n + " " + r.i + " " + r.k).toLowerCase().indexOf(q) >= 0);
      });
      out.sort(function (a, b) {
        var x = a[sort.k], y = b[sort.k];
        if (typeof x === "string") return sort.dir * x.localeCompare(y);
        return sort.dir * ((x || 0) - (y || 0));
      });
      document.querySelectorAll("#bonds th").forEach(function (th) {
        var b = th.querySelector("button");
        th.setAttribute("aria-sort", b && b.dataset.sort === sort.k ? (sort.dir === 1 ? "ascending" : "descending") : "none");
      });
      count.textContent = out.length + " of " + rows.length + " bonds";
      body.innerHTML = out.map(function (r) {
        return '<tr><td><a href="bonds/' + encodeURIComponent(r.k) + '.html">' + esc(r.n) + "</a></td><td>" + esc(r.r) +
          "</td><td>" + esc(r.p) + "</td><td>" + esc(r.m || "—") + '</td><td class="r">' + (r.c == null ? "—" : r.c.toFixed(1) + "%") + '</td><td class="r">' + r.f + '</td><td class="r">' +
          r.fn + '</td><td class="r">' + (r.v ? usd(r.v) : "—") + "</td><td>" + esc(r.a) + "</td></tr>";
      }).join("");
    }
    form.addEventListener("input", render);
    form.addEventListener("change", render);
    form.addEventListener("reset", function () { setTimeout(render, 0); });
    form.addEventListener("submit", function (e) { e.preventDefault(); });
    document.querySelectorAll("#bonds th button").forEach(function (b) {
      b.addEventListener("click", function () {
        sort = {k: b.dataset.sort, dir: sort.k === b.dataset.sort ? -sort.dir : (b.dataset.sort === "n" ? 1 : -1)};
        render();
      });
    });
    inline().then(function (d) { rows = d || []; render(); });
  }

  // ---- compare
  var COLORS = ["#2563a6", "#d97706", "#0f766e", "#9333ea"];
  // The same chart as charts.line_chart's multi-series form: year ticks, a legend, hover readout, data table.
  function lines(periods, series, title, fmt) {
    var all = [];
    series.forEach(function (s) { s.v.forEach(function (v) { if (v != null) all.push(v); }); });
    if (!all.length) return "";
    var rowsL = Math.ceil(series.length / 3), W = 720, H = 280, L = 60, R = 24, T = 14 + 20 * rowsL, B = 30, w = W - L - R, h = H - T - B;
    var max = Math.max.apply(null, all) || 1, lo = 0, raw = max / 4, mag = Math.pow(10, Math.floor(Math.log10(raw)));
    var stepv = [1, 2, 2.5, 5, 10].map(function (m) { return m * mag; }).filter(function (s) { return s >= raw; })[0];
    var hi = Math.ceil(max / stepv - 1e-9) * stepv, nt = Math.round(hi / stepv);
    function px(i) { return L + (periods.length > 1 ? w * i / (periods.length - 1) : w / 2); }
    function py(v) { return T + h - (v - lo) / (hi - lo) * h; }
    function f1(v) { return v.toFixed(1); }
    var out = ['<svg class="chart trend" viewBox="0 0 ' + W + " " + H + '" role="img" aria-label="' + esc(title) + '" data-hover="1"><title>' + esc(title) + "</title>"];
    for (var t = 0; t <= nt; t++) {
      var v = t * stepv, y = f1(py(v));
      out.push('<line x1="' + L + '" x2="' + (L + w) + '" y1="' + y + '" y2="' + y + '" class="' + (t ? "grid" : "base") + '"/>');
      out.push('<text x="' + (L - 8) + '" y="' + f1(+y + 4) + '" class="ytick">' + esc(fmt(v)) + "</text>");
    }
    var yt = [];
    periods.forEach(function (p, i) { if (!i || p.slice(0, 4) !== periods[i - 1].slice(0, 4)) yt.push([i, p.slice(0, 4)]); });
    if (yt.length > 1 && px(yt[1][0]) - px(yt[0][0]) < 50) yt[0][1] = null;
    if (yt.length > 9) yt.forEach(function (tk, k) { if ((yt.length - 1 - k) % 2) tk[1] = null; });  // label back from the latest year
    yt.forEach(function (tk) {
      var x = f1(px(tk[0]));
      out.push('<line x1="' + x + '" x2="' + x + '" y1="' + (T + h) + '" y2="' + (T + h + 4) + '" class="tick"/>');
      if (tk[1]) out.push('<text x="' + x + '" y="' + (H - 8) + '" class="xtick">' + tk[1] + "</text>");
    });
    series.forEach(function (s, k) {
      var seg = [];
      function flush() {
        if (seg.length > 1) out.push('<polyline fill="none" stroke-width="2" stroke-linejoin="round" stroke-linecap="round" stroke="' + COLORS[k] + '" points="' + seg.join(" ") + '"/>');
        else if (seg.length) { var c = seg[0].split(","); out.push('<circle cx="' + c[0] + '" cy="' + c[1] + '" r="2.5" fill="' + COLORS[k] + '"/>'); }
        seg = [];
      }
      s.v.forEach(function (v, i) { if (v == null) flush(); else seg.push(f1(px(i)) + "," + f1(py(v))); });
      flush();
      var lx = L + (k % 3) * 214, ly = 4 + 20 * Math.floor(k / 3);
      out.push('<line x1="' + lx + '" x2="' + (lx + 16) + '" y1="' + (ly + 6) + '" y2="' + (ly + 6) + '" stroke="' + COLORS[k] + '" stroke-width="3" stroke-linecap="round"/>' +
        '<text x="' + (lx + 22) + '" y="' + (ly + 10) + '" class="legend">' + esc(s.n.length > 30 ? s.n.slice(0, 29) + "…" : s.n) + "</text>");
    });
    var stepx = w / Math.max(periods.length - 1, 1), names = series.map(function (s) { return s.n; });
    out.push('<g class="hits" data-top="' + T + '" data-bottom="' + (T + h) + '" data-colors="' + COLORS.slice(0, series.length).join(",") + '" data-names="' + esc(names.join("|")) + '">');
    var table = [];
    periods.forEach(function (p, i) {
      var cells = series.map(function (s) { return s.v[i]; });
      var shown = cells.map(function (v) { return v == null ? "—" : fmt(v); });
      out.push('<rect x="' + f1(px(i) - stepx / 2) + '" y="' + T + '" width="' + f1(stepx) + '" height="' + h + '" data-x="' + f1(px(i)) +
        '" data-y="' + cells.map(function (v) { return v == null ? -1 : f1(py(v)); }).join(",") + '" data-label="' + esc(p) + '" data-value="' + esc(shown.join("|")) + '"></rect>');
      if (cells.some(function (v) { return v != null; }))
        table.unshift("<tr><td>" + esc(p) + "</td>" + shown.map(function (x) { return '<td class="r">' + esc(x) + "</td>"; }).join("") + "</tr>");
    });
    out.push("</g></svg>");
    out.push('<details class="chart-data"><summary>Show the data</summary><div class="scroll"><table class="tbl"><thead><tr><th>Period</th>' +
      names.map(function (n) { return '<th class="r">' + esc(n) + "</th>"; }).join("") + "</tr></thead><tbody>" + table.join("") + "</tbody></table></div></details>");
    return out.join("");
  }
  function compare() {
    var form = document.getElementById("cmp"), out = document.getElementById("cmp-out"), data = null;
    var selects = form.querySelectorAll("select");
    new URLSearchParams(location.search).getAll("f").slice(0, 4).forEach(function (k, i) { selects[i].value = k; });
    function render() {
      var keys = [];
      selects.forEach(function (s) { if (s.value && keys.indexOf(s.value) < 0) keys.push(s.value); });
      var p = new URLSearchParams(); keys.forEach(function (k) { p.append("f", k); });
      setUrl(keys.length ? p.toString() : "");
      if (!data) return;
      if (keys.length < 2) { out.innerHTML = '<p class="note">Choose at least two funds.</p>'; return; }
      var funds = keys.map(function (k) { return data.funds.filter(function (f) { return f.k === k; })[0]; }).filter(Boolean);
      var perils = {};
      funds.forEach(function (f) { Object.keys(f.mix).forEach(function (k) { perils[k] = 1; }); });
      var shared = funds[0].bonds.filter(function (b) { return funds.every(function (f) { return f.bonds.indexOf(b) >= 0; }); });
      var last = function (arr) { for (var i = arr.length - 1; i >= 0; i--) if (arr[i] != null) return arr[i]; return null; };
      var head = "<tr><th></th>" + funds.map(function (f, i) {
        return '<th><span style="color:' + COLORS[i] + '">■</span> <a href="funds/' + f.k + '.html">' + esc(f.n) + "</a></th>";
      }).join("") + "</tr>";
      function row(label, fn) { return "<tr><td>" + label + "</td>" + funds.map(function (f) { return '<td class="r">' + fn(f) + "</td>"; }).join("") + "</tr>"; }
      var rows = [
        row("Latest period", function (f) { return esc(f.lp); }),
        row("Cat bonds, latest", function (f) { return usd(last(f.usd)); }),
        row("% of net assets", function (f) { var v = last(f.nav); return v == null ? "—" : v.toFixed(2) + "%"; }),
        row("Bonds, latest", function (f) { var v = last(f.nb); return v == null ? "—" : v; })
      ];
      Object.keys(perils).sort().forEach(function (k) {
        rows.push(row(esc(k) + " (% of book)", function (f) { return f.mix[k] == null ? "—" : f.mix[k].toFixed(1); }));
      });
      out.innerHTML = '<div class="scroll"><table class="tbl"><thead>' + head + "</thead><tbody>" + rows.join("") + "</tbody></table></div>" +
        '<p class="note">Peril mix at each fund\'s latest report; region and peril come from Stone Ridge\'s schedules, else Unclassified. ' +
        shared.length + " bonds are held by all of these funds at their latest reports.</p>" +
        lines(data.periods, funds.map(function (f) { return {n: f.n, v: f.usd.map(function (v) { return v == null ? null : v / 1e6; })}; }), "Cat bonds held, $m", function (v) { return "$" + v.toLocaleString("en-US", {maximumFractionDigits: 1}) + "m"; }) +
        lines(data.periods, funds.map(function (f) { return {n: f.n, v: f.nav}; }), "Cat bonds as % of net assets", function (v) { return +v.toFixed(2) + "%"; });
      if (window.CBHover) CBHover.scan(out);
    }
    form.addEventListener("change", render);
    inline().then(function (d) {
      data = d;
      if (!new URLSearchParams(location.search).getAll("f").length) {  // start with the two largest funds
        selects[0].value = d.funds[0].k; selects[1].value = d.funds[1].k;
      }
      render();
    });
  }
  return {browse: browse, compare: compare, setIndex: function (d) { index = d; }};
})();

/* Line charts (charts.line_chart, and the compare page's): a crosshair and a readout of every series that
   follow the pointer. Runs on page load and again whenever the compare page draws new charts. */
var CBHover = (function () {
  "use strict";
  var NS = "http://www.w3.org/2000/svg";
  function el(name, attrs, parent) {
    var e = document.createElementNS(NS, name);
    for (var k in attrs) e.setAttribute(k, attrs[k]);
    if (parent) parent.appendChild(e);
    return e;
  }
  function attach(svg) {
    if (svg.getAttribute("data-hover") !== "1") return;
    svg.setAttribute("data-hover", "2");
    var hits = svg.querySelector(".hits"), top = +hits.getAttribute("data-top"), bot = +hits.getAttribute("data-bottom");
    var colors = hits.getAttribute("data-colors").split(","), names = hits.getAttribute("data-names").split("|");
    var single = colors.length === 1, vb = svg.viewBox.baseVal;
    var g = el("g", {"class": "hover", visibility: "hidden", "pointer-events": "none"}, svg);
    var line = el("line", {"class": "hx", y1: top, y2: bot}, g);
    var dots = colors.map(function (c) { return el("circle", {r: 4.5, fill: c, stroke: "#fff", "stroke-width": 2}, g); });
    var tip = el("g", {"class": "tip"}, g), box = el("rect", {rx: 4}, tip), texts = [], swatches = [];
    function show(r) {
      var x = +r.getAttribute("data-x"), ys = r.getAttribute("data-y").split(",").map(Number);
      var vals = r.getAttribute("data-value").split("|"), label = r.getAttribute("data-label");
      line.setAttribute("x1", x); line.setAttribute("x2", x);
      dots.forEach(function (d, k) {
        d.setAttribute("visibility", ys[k] < 0 ? "hidden" : "visible");
        d.setAttribute("cx", x); d.setAttribute("cy", ys[k]);
      });
      var rows = single ? [[vals[0], "tv", null], [label, "", null]]
        : [[label, "tv", null]].concat(vals.map(function (v, k) {
            var n = names[k].length > 28 ? names[k].slice(0, 27) + "…" : names[k];
            return ys[k] < 0 ? null : [n + ": " + v, "", colors[k]];  // only the series with a value here
          }).filter(Boolean));
      while (texts.length < rows.length) { texts.push(el("text", {}, tip)); swatches.push(el("rect", {width: 8, height: 8, rx: 2}, tip)); }
      var bw = 0;
      texts.forEach(function (t, k) {
        var on = k < rows.length;
        t.setAttribute("visibility", on ? "visible" : "hidden");
        swatches[k].setAttribute("visibility", on && rows[k][2] ? "visible" : "hidden");
        if (!on) return;
        t.textContent = rows[k][0]; t.setAttribute("class", rows[k][1]);
        bw = Math.max(bw, t.getComputedTextLength() + (rows[k][2] ? 14 : 0));
      });
      bw += 16;
      var bh = 12 + 15 * rows.length, valid = ys.filter(function (y) { return y >= 0; });
      var anchor = valid.length ? Math.min.apply(null, valid) : top;
      var bx = x + 12 + bw > vb.width - 4 ? x - 12 - bw : x + 12;
      var by = Math.max(top, Math.min(anchor - bh - 6, bot - bh));
      box.setAttribute("x", bx); box.setAttribute("y", by); box.setAttribute("width", bw); box.setAttribute("height", bh);
      rows.forEach(function (row, k) {
        var tx = bx + 8 + (row[2] ? 14 : 0), ty = by + 18 + 15 * k;
        texts[k].setAttribute("x", tx); texts[k].setAttribute("y", ty);
        if (row[2]) { swatches[k].setAttribute("x", bx + 8); swatches[k].setAttribute("y", ty - 8); swatches[k].style.fill = row[2]; }
      });
      g.setAttribute("visibility", "visible");
    }
    Array.prototype.forEach.call(hits.querySelectorAll("rect"), function (r) {
      r.addEventListener("pointerenter", function () { show(r); });
      var t = r.querySelector("title");
      if (t) r.removeChild(t);  // the readout replaces the native tooltip
    });
    svg.addEventListener("pointerleave", function () { g.setAttribute("visibility", "hidden"); });
  }
  function scan(root) { Array.prototype.forEach.call((root || document).querySelectorAll("svg.trend[data-hover]"), attach); }
  scan();
  return {scan: scan};
})();
