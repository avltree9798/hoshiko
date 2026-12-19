"use strict";

function metricsChart(timeline, end) {
  const ns = "http://www.w3.org/2000/svg";
  function svgNode(tag, attributes, text) {
    const node = document.createElementNS(ns, tag);
    for (const [name, value] of Object.entries(attributes || {})) node.setAttribute(name, value);
    if (text) node.textContent = text;
    return node;
  }
  const total = timeline.reduce((n, point) => n + point.requests, 0);
  if (!total) return h("div", { class: "metrics-empty" }, h("h3", {}, "No requests in this period"),
    h("p", { class: "hint" }, "Send traffic to your application, then refresh to see its metrics."));
  const width = 900, height = 240, left = 48, top = 16, bottom = 208;
  const maximum = Math.max(4, Math.ceil(Math.max(...timeline.map((point) => point.requests)) / 4) * 4);
  const chart = svgNode("svg", { viewBox: `0 0 ${width} ${height}`, role: "img", "aria-label": `${total} HTTP requests over the selected period`, class: "metrics-chart" });
  for (let i = 0; i <= 4; i++) {
    const y = top + (bottom - top) * i / 4;
    chart.append(svgNode("line", { x1:left, x2:width-12, y1:y, y2:y, class:"chart-grid" }),
      svgNode("text", { x:left-12, y:y+4, "text-anchor":"end", class:"chart-label" }, String(Math.round(maximum * (1-i/4)))));
  }
  for (const [field, className] of [["requests", "chart-requests"], ["errors", "chart-errors"]]) {
    const points = timeline.map((point, i) => `${left + i / Math.max(1,timeline.length-1) * (width-left-12)},${bottom - point[field]/maximum*(bottom-top)}`).join(" ");
    chart.append(svgNode("polyline", { points, class:className, fill:"none", "stroke-width":2 }));
  }
  for (const index of [0, Math.floor((timeline.length-1)/2), timeline.length-1]) {
    chart.append(svgNode("text", { x:left+index/Math.max(1,timeline.length-1)*(width-left-12), y:height-8, "text-anchor":index===0?"start":index===timeline.length-1?"end":"middle", class:"chart-label" },
      new Date((index === timeline.length-1 ? end : timeline[index].time)*1000).toLocaleString([], {month:"short",day:"numeric",hour:"2-digit",minute:"2-digit"})));
  }
  return chart;
}

async function tabMetrics(app, body) {
  let stopped = false;
  stopStream = () => { stopped = true; };
  const version = h("select", { "aria-label":"Deployment version", onchange:load }, h("option", {value:""}, "All deployed versions"));
  const range = h("select", { "aria-label":"Metrics time range", onchange:load },
    h("option", {value:"1h"}, "Last hour"), h("option", {value:"6h"}, "Last 6 hours"), h("option", {value:"24h",selected:true}, "Last 24 hours"));
  const refreshButton = h("button", {class:"btn",onclick:load}, "↻ Refresh");
  const content = h("div", {"aria-live":"polite"});
  let generation = 0;
  async function load() {
    const current = ++generation;
    refreshButton.disabled = true; content.setAttribute("aria-busy", "true");
    try {
      const result = await apiJson("GET", "/metrics", {query:{app:app.name,window:range.value,version:version.value || undefined}});
      if (stopped || current !== generation) return;
      const selected = version.value;
      version.replaceChildren(h("option", {value:""}, "All deployed versions"),
        [...new Set([...result.versions, ...(selected ? [Number(selected)] : [])])].sort((a,b)=>b-a).map((v) => h("option", {value:v,selected:String(v)===selected}, `Version ${v}`)));
      const ms = (value) => value === null ? "—" : `${value.toLocaleString(undefined,{maximumFractionDigits:1})} ms`;
      const breakdown = (title, values, prefix="") => h("section", {class:"panel"}, h("h2", {}, title),
        Object.keys(values).length ? h("div", {class:"metrics-breakdown"}, Object.entries(values).map(([key,count]) =>
          h("div", {class:"breakdown-row"}, h("span", {class:"mono"}, `${prefix}${key}`),
            h("progress", {max:Math.max(1,result.requests),value:count,"aria-label":`${prefix}${key}: ${count} requests`}), h("strong", {}, count.toLocaleString()))))
          : h("p", {class:"hint"}, "No request data in this period."));
      content.replaceChildren(
        h("h2", {}, "Key metrics"),
        h("div", {class:"stats metric-stats"}, stat("HTTP requests", result.requests.toLocaleString()),
          stat("Server error rate (5xx)", result.error_rate === null ? "—" : `${result.error_rate.toFixed(2)}%`),
          stat("Request duration P99 ≈", ms(result.p99_ms)), stat("Mean duration", ms(result.mean_ms))),
        h("section", {class:"panel metrics-traffic"}, h("div", {class:"section-head"}, h("h2", {}, "HTTP traffic"),
          h("span", {class:"hint"}, "Blue: requests · Red: server errors")), metricsChart(result.timeline, result.end),
          h("details", {class:"metrics-data"}, h("summary", {}, "View chart data"), h("div", {class:"scroll"}, h("table", {},
            h("thead", {}, h("tr", {}, ["Time", "Requests", "Server errors"].map((label)=>h("th",{},label)))),
            h("tbody", {}, result.timeline.map((point)=>h("tr",{},h("td",{},new Date(point.time*1000).toLocaleTimeString()),h("td",{},point.requests),h("td",{},point.errors)))))))),
        h("div", {class:"metrics-columns"}, breakdown("Responses by status code",result.statuses), breakdown("Requests by version",result.by_version,"v")),
        h("p", {class:"hint metrics-footnote"}, "24-hour retention. HTTP requests only; WebSockets and internal service calls are excluded. Duration includes response streaming. P99 is a histogram estimate; CPU and startup timings are not collected."));
    } catch (ex) { if (!stopped && current === generation) content.replaceChildren(errorBox(ex)); }
    finally { if (current === generation) {refreshButton.disabled=false; content.removeAttribute("aria-busy");} }
  }
  body.append(h("div", {class:"metrics-toolbar"}, h("div", {class:"actions"}, version, range), refreshButton),content);
  await load();
}
