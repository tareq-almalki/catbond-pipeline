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
          "</td><td>" + esc(r.p) + "</td><td>" + esc(r.m || "—") + '</td><td class="r">' + r.f + '</td><td class="r">' +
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
  function lines(periods, series, title, fmt) {
    var W = 720, H = 240, L = 64, R = 32, T = 34, B = 34, w = W - L - R, h = H - T - B, all = [];
    series.forEach(function (s) { s.v.forEach(function (v) { if (v != null) all.push(v); }); });
    if (!all.length) return "";
    var max = Math.max.apply(null, all) || 1, lo = 0, raw = max / 4, mag = Math.pow(10, Math.floor(Math.log10(raw)));
    var stepv = [1, 2, 2.5, 5, 10].map(function (m) { return m * mag; }).filter(function (s) { return s >= raw; })[0];
    var hi = Math.ceil(max / stepv - 1e-9) * stepv, nt = Math.round(hi / stepv);
    function px(i) { return L + w * i / Math.max(1, periods.length - 1); }
    function py(v) { return T + h - (v - lo) / (hi - lo) * h; }
    var out = ['<svg class="chart" viewBox="0 0 ' + W + " " + H + '" role="img" aria-label="' + esc(title) + '"><title>' + esc(title) + "</title>"];
    for (var t = 0; t <= nt; t++) {
      var v = t * stepv, y = py(v);
      out.push('<line x1="' + L + '" x2="' + (L + w) + '" y1="' + y + '" y2="' + y + '" class="grid"/>');
      out.push('<text x="' + (L - 6) + '" y="' + (y + 4) + '" class="ytick">' + esc(fmt(v)) + "</text>");
    }
    var step = Math.ceil(periods.length / 8);
    for (var i = 0; i < periods.length; i += step) out.push('<text x="' + px(i) + '" y="' + (H - 12) + '" class="xtick">' + periods[i] + "</text>");
    series.forEach(function (s, k) {
      var seg = [];
      function flush() { if (seg.length) out.push('<polyline fill="none" stroke-width="2" stroke="' + COLORS[k] + '" points="' + seg.join(" ") + '"/>'); seg = []; }
      s.v.forEach(function (v, i) { if (v == null) flush(); else seg.push(px(i).toFixed(1) + "," + py(v).toFixed(1)); });
      flush();
      var lx = L + k * 170;
      out.push('<rect x="' + lx + '" y="4" width="10" height="10" fill="' + COLORS[k] + '"/><text x="' + (lx + 14) + '" y="13" class="legend">' + esc(s.n.length > 24 ? s.n.slice(0, 23) + "…" : s.n) + "</text>");
    });
    out.push("</svg>");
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
        lines(data.periods, funds.map(function (f) { return {n: f.n, v: f.usd.map(function (v) { return v == null ? null : v / 1e6; })}; }), "Cat bonds held, $m", function (v) { return "$" + v.toLocaleString("en-US") + "m"; }) +
        lines(data.periods, funds.map(function (f) { return {n: f.n, v: f.nav}; }), "Cat bonds as % of net assets", function (v) { return +v.toFixed(2) + "%"; });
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

/* Trend charts: a crosshair and value readout that follow the pointer (charts.trend_chart). */
(function () {
  "use strict";
  var NS = "http://www.w3.org/2000/svg";
  function el(name, attrs, parent) {
    var e = document.createElementNS(NS, name);
    for (var k in attrs) e.setAttribute(k, attrs[k]);
    if (parent) parent.appendChild(e);
    return e;
  }
  Array.prototype.forEach.call(document.querySelectorAll("svg.trend[data-hover]"), function (svg) {
    var hits = svg.querySelector(".hits"), top = +hits.getAttribute("data-top"), bot = +hits.getAttribute("data-bottom");
    var vb = svg.viewBox.baseVal, g = el("g", {"class": "hover", visibility: "hidden", "pointer-events": "none"}, svg);
    var line = el("line", {"class": "hx", y1: top, y2: bot}, g);
    var dot = el("circle", {r: 4.5, fill: hits.getAttribute("data-color"), stroke: "#fff", "stroke-width": 2}, g);
    var tip = el("g", {"class": "tip"}, g), box = el("rect", {rx: 4, height: 38}, tip);
    var t1 = el("text", {"class": "tv"}, tip), t2 = el("text", {}, tip);
    function show(r) {
      var x = +r.getAttribute("data-x"), y = +r.getAttribute("data-y");
      line.setAttribute("x1", x); line.setAttribute("x2", x);
      dot.setAttribute("visibility", y < 0 ? "hidden" : "visible");
      dot.setAttribute("cx", x); dot.setAttribute("cy", y);
      t1.textContent = r.getAttribute("data-value"); t2.textContent = r.getAttribute("data-label");
      var bw = Math.max(t1.getComputedTextLength(), t2.getComputedTextLength()) + 16;
      var bx = x + 10 + bw > vb.width - 4 ? x - 10 - bw : x + 10, by = Math.max(top, Math.min((y < 0 ? top : y) - 44, bot - 38));
      box.setAttribute("x", bx); box.setAttribute("y", by); box.setAttribute("width", bw);
      t1.setAttribute("x", bx + 8); t1.setAttribute("y", by + 16);
      t2.setAttribute("x", bx + 8); t2.setAttribute("y", by + 31);
      g.setAttribute("visibility", "visible");
    }
    Array.prototype.forEach.call(hits.querySelectorAll("rect"), function (r) {
      r.addEventListener("pointerenter", function () { show(r); });
      r.removeChild(r.querySelector("title"));  // the readout replaces the native tooltip
    });
    svg.addEventListener("pointerleave", function () { g.setAttribute("visibility", "hidden"); });
  });
})();
