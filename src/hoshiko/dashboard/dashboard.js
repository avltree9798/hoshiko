// Hoshiko admin dashboard. Plain DOM, no dependencies. Every value from the
// server is inserted as text (never as HTML), because logs, SQL results and
// application names are data written by the applications themselves.
"use strict";

const root = document.getElementById("app");
const csrf = document.querySelector('meta[name="csrf-token"]').content;
const session = { monaco: "/monaco/vs" };
let status = null;
let stopStream = null; // stops the polling or editor of the current view

// ------------------------------------------------------------------ DOM

function h(tag, attrs, ...children) {
  const el = document.createElement(tag);
  for (const [k, v] of Object.entries(attrs || {})) {
    if (v === null || v === undefined || v === false) continue;
    if (k.startsWith("on")) el.addEventListener(k.slice(2), v);
    else if (k === "class") el.className = v;
    else el.setAttribute(k, v === true ? "" : v);
  }
  for (const c of children.flat()) {
    if (c === null || c === undefined || c === false) continue;
    el.append(c instanceof Node ? c : document.createTextNode(String(c)));
  }
  return el;
}

function badge(text, kind) {
  return h("span", { class: `badge ${kind || text}` }, text);
}

function when(ts) {
  if (!ts) return "never";
  const d = new Date(ts * 1000);
  const secs = (Date.now() - d.getTime()) / 1000;
  if (secs < 60) return "just now";
  if (secs < 3600) return `${Math.floor(secs / 60)} min ago`;
  if (secs < 86400) return `${Math.floor(secs / 3600)} h ago`;
  return d.toLocaleString();
}

let confirmationDialogId=0;
function modal(title, text, confirmLabel, danger) {
  return new Promise(resolve=>{
    const id=`confirmation-dialog-${++confirmationDialogId}`;
    const dialog=h("dialog",{class:"config-dialog","aria-labelledby":id},
      h("div",{class:"dialog-heading"},h("h2",{id},title),h("p",{class:"hint"},text)),
      h("div",{class:"dialog-actions"},
        h("button",{class:"btn",onclick:()=>dialog.close("cancel")},"Cancel"),
        h("button",{class:`btn ${danger?"danger":"primary"}`,onclick:()=>dialog.close("confirm")},confirmLabel)));
    const navigation=()=>dialog.close("cancel");
    window.addEventListener("hashchange",navigation);
    dialog.addEventListener("close",()=>{window.removeEventListener("hashchange",navigation);const accepted=dialog.returnValue==="confirm";dialog.remove();resolve(accepted);},{once:true});
    document.body.append(dialog);dialog.showModal();dialog.querySelector("button").focus();
  });
}

// ------------------------------------------------------------------ API

class ApiError extends Error {
  constructor(message, status) { super(message); this.status = status; }
}

async function api(method, path, { query, json, body, signal, raw } = {}) {
  const url = new URL(raw ? path : `/console/api${path}`, location.origin);
  for (const [k, v] of Object.entries(query || {})) if (v !== undefined && v !== null && v !== "") url.searchParams.set(k, v);
  const headers = { "x-csrf-token": csrf, accept: "application/json" };
  if (json !== undefined) { headers["content-type"] = "application/json"; body = JSON.stringify(json); }
  const res = await fetch(url, { method, headers, body, signal, credentials: "same-origin" });
  if (res.status === 401 || res.status === 419) { location.href = "/login"; throw new ApiError("signed out", res.status); }
  if (!res.ok) {
    let msg = res.statusText;
    try { const j = await res.json(); msg = j.error || j.message || msg; } catch (_) { /* not JSON */ }
    throw new ApiError(msg, res.status);
  }
  return res;
}

async function apiJson(method, path, opts) { return (await api(method, path, opts)).json(); }

// Follow a background job (a deploy) until it finishes, calling line() for each message.
async function followJob(jobId, line, isStopped) {
  let seen = 0;
  for (;;) {
    if (isStopped()) return null;
    const j = await apiJson("GET", `/jobs/${encodeURIComponent(jobId)}`, { query: { after: seen } });
    for (const m of j.messages) line(m);
    seen = j.count;
    if (j.done) return j;
    await new Promise((r) => setTimeout(r, 800));
  }
}

// ------------------------------------------------------------------ shell

async function refresh() { status = await apiJson("GET", "/status"); renderNav(); return status; }

function apps() { return status ? status.apps : []; }

function renderNav() {
  const nav = document.getElementById("hoshi-nav");
  if (!nav) return;
  const here = decodeURIComponent(location.hash);
  nav.replaceChildren(...(apps().length ? apps().map((a) => h("a", {
    class: `nav${here.startsWith(`#/app/${a.name}`) ? " on" : ""}`, href: `#/app/${encodeURIComponent(a.name)}` },
  h("span", { class: "dot" }), a.name)) : [h("div", { class: "who" }, "Nothing deployed yet")]));
  for (const a of document.querySelectorAll("[data-view]")) {
    const v = a.getAttribute("data-view");
    a.classList.toggle("on", (v === "overview" && (here === "" || here === "#/")) || (v !== "overview" && here.startsWith(`#/${v}`)));
  }
}

function shell(_active, content) {
  root.replaceChildren(...[content].flat());
  renderNav();
}

function header(title, sub, ...actions) {
  return h("div", { class: "head" }, h("div", {}, h("h1", {}, title), sub ? h("div", { class: "sub" }, sub) : null),
    h("div", { class: "actions" }, actions));
}

function errorBox(ex) { return h("div", { class: "error" }, ex.message || String(ex)); }

// ------------------------------------------------------------------ overview

function viewOverview() {
  const s = status;
  const deps = s.deployments || [];
  const recent = [...deps].sort((a, b) => (b.created_at || 0) - (a.created_at || 0)).slice(0, 5);
  const list = h("div", { class: "application-list" });
  const count = h("span", { class: "hint", role: "status" });
  const search = h("input", { type: "search", placeholder: "Search applications…", "aria-label": "Search applications", oninput: renderList });
  const filter = h("select", { "aria-label": "Filter applications", onchange: renderList },
    h("option", { value: "all" }, "All applications"), h("option", { value: "custom" }, "Custom routes"),
    h("option", { value: "default" }, "Default URLs"));
  const sort = h("select", { "aria-label": "Sort applications", onchange: renderList },
    h("option", { value: "recent" }, "Last deployed"), h("option", { value: "name" }, "Name"));
  function latest(app) { return deps.filter((d) => d.app === app.name).at(-1); }
  function renderList() {
    const query = search.value.trim().toLowerCase();
    const matching = apps().filter((a) => `${a.name} ${a.routes.join(" ")} ${a.default_route || ""}`.toLowerCase().includes(query)
      && (filter.value === "all" || (filter.value === "custom" ? a.routes.length > 0 : !a.routes.length)));
    matching.sort((a, b) => sort.value === "name" ? a.name.localeCompare(b.name)
      : (latest(b)?.created_at || 0) - (latest(a)?.created_at || 0) || a.name.localeCompare(b.name));
    count.textContent = `${matching.length} application${matching.length === 1 ? "" : "s"}`;
    list.replaceChildren(...matching.map((a) => {
      const last = latest(a);
      const base = `#/app/${encodeURIComponent(a.name)}`;
      return h("article", { class: "application-row" },
        h("div", { class: "application-main" },
          h("span", { class: "app-mark", "aria-hidden": "true" }, "◇"),
          h("div", { class: "application-identity" }, h("a", { class: "application-name", href: base }, a.name),
            h("div", { class: "app-route" }, a.routes.length ? a.routes.join(", ") :
              (a.default_url ? h("a", { href: a.default_url, target: "_blank", rel: "noopener noreferrer" }, a.default_url)
                : a.default_route || "No route configured"))),
          h("div", { class: "application-state" }, badge(`v${a.version} active`, "active"),
            h("span", { class: "hint" }, last ? when(last.created_at) : "No build history"))),
        h("div", { class: "application-footer" }, h("a", { href: `${base}/versions` }, "View deployments ↗"),
          h("span", {}, `${a.http_workers.length} HTTP · ${a.executors.length} kura · ${a.inflight_http} in flight`)));
    }));
    if (!matching.length) list.append(h("div", { class: "panel quiet-state" },
      h("h2", {}, "No applications match"), h("p", { class: "hint" }, "Try a different name, domain, or route filter.")));
  }
  const activity = recent.length ? h("div", { class: "activity-list" }, recent.map((d) =>
    h("div", { class: "activity-item" },
      h("span", { class: "activity-symbol", "aria-hidden": "true" }, "↗"),
      h("div", { class: "activity-detail" }, h("a", { href: `#/app/${encodeURIComponent(d.app)}/versions` }, d.app),
        h("div", { class: "hint" }, `Version ${d.version} · ${when(d.created_at)}`)), badge(d.status))))
    : h("p", { class: "hint" }, "Deployment history will appear here after your first build.");
  shell("overview", [
    h("div", { class: "workspace-bar" }, h("span", {}, "Workspace / Applications"),
      badge(s.ready ? "Server ready" : "Server not ready", s.ready ? "active" : "failed")),
    header("Applications", "Build and deploy Python applications with persistent state.",
      h("a", { class: "btn primary", href: "#/deploy" }, "+ Create application")),
    h("div", { class: "overview-columns" },
      h("section", { "aria-label": "Applications" },
        apps().length ? h("div", { class: "application-toolbar" }, search, filter, sort,
          h("button", { class: "btn", "aria-label": "Refresh applications", onclick: route }, "↻")) : null,
        apps().length ? count : null,
        apps().length ? list : h("div", { class: "panel welcome" },
          h("div", { class: "welcome-star", "aria-hidden": "true" }, "◇"),
          h("h2", {}, "Deploy your first application"),
          h("p", { class: "hint" }, "Upload a Python project to get a running hoshi with its own URL. Add databases, storage, and background jobs through bindings."),
          h("a", { class: "btn primary", href: "#/deploy" }, "Create application"),
          h("p", { class: "hint" }, "Or deploy from your terminal:"),
          h("pre", { class: "snippet" }, "hoshiko deploy --remote <server-url>"))),
      h("aside", { class: "overview-aside", "aria-label": "Workspace details" },
        h("section", { class: "panel runtime-panel" }, h("h2", {}, "Workspace details"),
          h("dl", { class: "kv" }, h("dt", {}, "Base domain"), h("dd", { class: "mono" }, s.base_domain || "Not configured"),
            h("dt", {}, "Platform"), h("dd", { class: "mono" }, s.target || "Unknown"),
            h("dt", {}, "Applications"), h("dd", {}, apps().length),
            h("dt", {}, "Processes"), h("dd", {}, apps().reduce((n, a) => n + a.http_workers.length + a.executors.length, 0))),
          h("p", { class: "hint runtime-note" }, "Default application URLs use the base domain configured on your server.")),
        h("section", { class: "panel" }, h("h2", {}, "Recent deployments"), activity)))
  ]);
  renderList();
}

function stat(k, v) { return h("div", { class: "stat" }, h("div", { class: "k" }, k), h("div", { class: "v" }, v)); }

function canApp(app, capability) { return status?.is_admin || !status?.capabilities || (status.capabilities[app.name] || []).includes(capability); }

// ------------------------------------------------------------------ application

function viewApp(name, tab) {
  tab=tab?.split("?")[0];
  const app = apps().find((a) => a.name === name);
  if (!app) {
    shell("", [header(name), h("div", { class: "panel empty" }, "This hoshi is not active.")]);
    return;
  }
  let tabs = [["overview", "Overview"], ["metrics", "Metrics"], ["versions", "Releases"], ["code", "Code"], ["secrets", "Variables & secrets"], ["resources", "Resources"], ["queues", "Queues"], ["playground", "Playground"],
    ["schedules", "Schedules"], ["previews", "Previews"], ["workflows", "Workflows"], ["developer", "Developer"], ["config", "Settings"]];
  const required = {code:"deploy",secrets:"secrets",playground:"invoke",schedules:"invoke",previews:"preview",workflows:"workflow",config:"settings"};
  tabs = tabs.filter(([key]) => !required[key] || canApp(app,required[key]));
  if (["storage", "database", "cache", "rpc"].includes(tab)) tab = "resources";
  tab = tabs.some(([k]) => k === tab) ? tab : "overview";
  const body = h("div");
  shell(`app:${name}`, [
    h("div", { class: "workspace-bar" }, h("a", { href: "#/" }, "Applications"), h("span", {}, `/ ${name}`)),
    header(name, `Version ${app.version} active`,
      app.default_url ? h("a", { class: "btn primary", href: app.default_url, target: "_blank", rel: "noopener noreferrer" }, "Visit ↗") : null,
      h("a", { class: "btn", href: `#/logs/${encodeURIComponent(name)}` }, "Live logs")),
    h("div", { class: "tabs" }, tabs.map(([k, label]) =>
      h("button", { class: `tab${k === tab ? " on" : ""}`, onclick: () => { location.hash = `#/app/${encodeURIComponent(name)}/${k}`; } }, label))),
    body,
  ]);
  ({ developer: tabDeveloper, overview: tabOverview, metrics: tabMetrics, versions: tabVersions, code: tabCode, secrets: tabSecrets, database: tabDatabase, resources: tabResources, previews: tabPreviews, workflows: tabWorkflows, storage: tabStorage, queues: tabQueues, playground: tabPlayground, schedules: tabSchedules, config: tabConfig })[tab](app, body);
}

function tabOverview(app, body) {
  const bindings = Object.entries(app.bindings || {}).flatMap(([kind, values]) =>
    Object.entries(values).map(([name, target]) => ({ kind, name, target })));
  const bindingLabels = { databases: "Database", kura: "Kura", stores: "Store", buckets: "Bucket", queues: "Queue", links: "Service link", ratelimits: "Rate limiter" };
  const routeNames = app.routes.length ? app.routes : [app.default_route || "No route configured"];
  body.append(
    h("section", { class: "panel topology", "aria-label": "Application routes and bindings" },
      h("div", { class: "topology-node" }, h("h2", {}, "Domains & routes"),
        routeNames.map((name) => h("div", { class: "topology-item mono" }, name))),
      h("div", { class: "topology-node topology-app" }, h("h2", {}, "◇ ", app.name), badge("Active", "active"),
        h("p", { class: "hint" }, `Version ${app.version}`),
        h("a", { href: `#/logs/${encodeURIComponent(app.name)}` }, "View live logs →")),
      h("div", { class: "topology-node" }, h("h2", {}, "Bindings ", h("span", { class: "hint" }, bindings.length)),
        bindings.length ? bindings.map(({kind, name, target}) => h("div", { class: "topology-item" },
          h("span", { class: "hint" }, bindingLabels[kind] || kind), h("div", { class: "mono" }, name),
          h("div", { class: "hint binding-target" }, typeof target === "string" ? target : `${target.simple.limit} / ${target.simple.period}s`)))
          : h("p", { class: "hint" }, "No bindings configured. Add resources to hoshi.toml and deploy."))),
    h("div", { class: "stats" }, stat("HTTP workers", app.http_workers.length), stat("Kura executors", app.executors.length),
      stat("Requests in flight", app.inflight_http), stat("Resource bindings", bindings.length)),
    h("div", { class: "panel" }, h("div", { class: "section-head" }, h("h2", {}, "Configuration"),
      h("a", { href: `#/app/${encodeURIComponent(app.name)}/config` }, "View settings →")),
      h("p", { class: "hint" }, `${app.vars.length} variable${app.vars.length === 1 ? "" : "s"} · ${app.secrets.length} secret${app.secrets.length === 1 ? "" : "s"} · ${app.crons.length} cron trigger${app.crons.length === 1 ? "" : "s"}`)));
}

// ------------------------------------------------------------------ code editor

let monacoPromise = null;

function loadMonaco() {
  if (monacoPromise) return monacoPromise;
  const base = new URL(session.monaco, location.origin).href.replace(/\/$/, "");
  monacoPromise = new Promise((resolve, reject) => {
    const timer = setTimeout(() => reject(new Error("timed out")), 15000);
    const script = document.createElement("script");
    script.src = `${base}/loader.js`;
    script.onerror = () => { clearTimeout(timer); reject(new Error("its files are missing from this server")); };
    script.onload = () => {
      window.MonacoEnvironment = {
        getWorkerUrl: () => URL.createObjectURL(new Blob(
          [`self.MonacoEnvironment={baseUrl:${JSON.stringify(base + "/../")}};importScripts(${JSON.stringify(base + "/base/worker/workerMain.js")});`],
          { type: "text/javascript" })),
      };
      window.require.config({ paths: { vs: base } });
      window.require(["vs/editor/editor.main"], () => { clearTimeout(timer); resolve(window.monaco); },
        (err) => { clearTimeout(timer); reject(err); });
    };
    document.head.append(script);
  });
  monacoPromise.catch(() => { monacoPromise = null; });
  return monacoPromise;
}

const LANGS = { py: "python", toml: "ini", sql: "sql", json: "json", html: "html", htm: "html", css: "css",
  js: "javascript", mjs: "javascript", ts: "typescript", md: "markdown", yaml: "yaml", yml: "yaml",
  sh: "shell", xml: "xml", jinja: "html", j2: "html" };

function language(path) { return LANGS[path.split(".").pop().toLowerCase()] || "plaintext"; }

async function makeEditor(host, onChange, onSave) {
  const dark = matchMedia("(prefers-color-scheme: dark)").matches;
  const monaco = await loadMonaco();
  host.replaceChildren();
  const ed = monaco.editor.create(host, {
    automaticLayout: true, theme: dark ? "vs-dark" : "vs", fontSize: 13, minimap: { enabled: false },
    scrollBeyondLastLine: false, tabSize: 4, insertSpaces: true, renderWhitespace: "selection",
  });
  const models = new Map();
  ed.addCommand(monaco.KeyMod.CtrlCmd | monaco.KeyCode.KeyS, onSave);
  ed.onDidChangeModelContent(() => onChange(ed.getValue()));
  return {
    open(path, content) {
      let m = models.get(path);
      if (!m) { m = monaco.editor.createModel(content, language(path), monaco.Uri.file(path)); models.set(path, m); }
      ed.setModel(m);
      ed.focus();
    },
    drop(path) { const m = models.get(path); if (m) { m.dispose(); models.delete(path); } },
    value: () => ed.getValue(),
    dispose() { for (const m of models.values()) m.dispose(); ed.dispose(); },
  };
}

function codeExplorerIcon(kind,expanded=false) {
  const ns="http://www.w3.org/2000/svg",svg=document.createElementNS(ns,"svg");
  for(const [key,value] of Object.entries({viewBox:"0 0 20 20",width:16,height:16,fill:"none","aria-hidden":"true",class:`code-icon code-icon-${kind}`}))svg.setAttribute(key,value);
  const paths={folder:expanded?"M2.5 6V4.5h5L9 6h8.5v2M2.5 8h15l-2 8h-13l-1-6Z":"M2 6V4h5l2 2h9v10H2Z",chevron:expanded?"m6 8 4 4 4-4":"m8 6 4 4-4 4",new:"M5 2h7l4 4v4M12 2v5h4M9 17H5V2M14 12v6m-3-3h6",collapse:"M7 3h10v10M3 7h10v10H3ZM6 12h4",lock:"M6 9V6a4 4 0 0 1 8 0v3M4 9h12v9H4ZM10 12v3",file:"M5 2h7l4 4v12H5ZM12 2v5h4"};
  const path=document.createElementNS(ns,"path");path.setAttribute("d",paths[kind]||paths.file);path.setAttribute("stroke","currentColor");path.setAttribute("stroke-width","1.3");path.setAttribute("stroke-linejoin","round");path.setAttribute("stroke-linecap","round");svg.append(path);return svg;
}
function codeFileIcon(path) {
  const extension=path.split(".").pop().toLowerCase();
  const types={py:["python","py"],js:["javascript","JS"],ts:["typescript","TS"],html:["html","‹›"],css:["css","#"],sql:["sql","≡"],md:["markdown","M↓"],json:["json","{}"],lock:["lock","⌑"],toml:["config","⚙"]};
  if(extension==="lock")return codeExplorerIcon("lock");
  const type=types[extension];return type?h("span",{class:`code-type-icon code-type-${type[0]}`,"aria-hidden":"true"},type[1]):codeExplorerIcon("file");
}

async function tabCode(app, body) {
  const files = h("div", { class: "files" });
  const host = h("div", { class: "editor-host" }, h("p", { class: "hint pad" }, "Loading the editor…"));
  const title = h("span", { class: "mono" }, "");
  const banner = h("div");
  const msg = h("div");
  const out = h("div", { class: "console", hidden: true });
  const saved = new Map(); // path -> last saved content
  const dirty = new Set();
  const expandedFolders = new Set();
  let current = null;
  let ws = null;

  const saveBtn = h("button", { class: "btn small", disabled: true, onclick: () => save() }, "Save");
  const delBtn = h("button", { class: "btn small danger", disabled: true, onclick: () => remove() }, "Delete");
  const deployBtn = h("button", { class: "btn primary", onclick: () => deploy() }, "Save all and deploy");
  let editor;
  try {
    editor = await makeEditor(host,
      (value) => {
        if (current === null) return;
        if (value === saved.get(current)) dirty.delete(current); else dirty.add(current);
        renderFiles();
        saveBtn.disabled = !dirty.has(current);
      },
      () => save());
  } catch (ex) {
    body.append(errorBox(new Error(`The code editor could not load: ${ex.message || ex}. ` +
      "Reinstall Hoshiko from a release or a full clone, which include the editor files.")));
    return;
  }

  function renderFiles() {
    if (!ws) return;
    const tree={children:new Map()};
    for(const file of ws.files.filter(f=>!/^(hoshi|worker)\.toml$/.test(f.path))){
      const parts=file.path.split("/");let parent=tree;
      parts.forEach((name,index)=>{
        if(!parent.children.has(name))parent.children.set(name,{name,path:parts.slice(0,index+1).join("/"),folder:index<parts.length-1,children:new Map()});
        parent=parent.children.get(name);
      });
    }
    function renderNodes(parent,depth){
      return [...parent.children.values()].sort((a,b)=>Number(b.folder)-Number(a.folder)||a.name.localeCompare(b.name)).map(node=>{
        if(!node.folder)return h("button",{class:`file${node.path===current?" on":""}`,title:node.path,style:`--tree-depth:${depth}`,onclick:()=>open(node.path)},
          h("span",{class:"tree-chevron tree-chevron-spacer","aria-hidden":"true"}),codeFileIcon(node.path),h("span",{class:"file-label"},node.name),dirty.has(node.path)?h("span",{class:"dirty","aria-label":"Unsaved changes"},"●"):null);
        const expanded=expandedFolders.has(node.path);
        const dirtyChildren=[...dirty].some(path=>path.startsWith(node.path+"/"));
        const button=h("button",{class:"file code-folder",title:node.path,style:`--tree-depth:${depth}`,"aria-expanded":String(expanded),onclick:()=>{
          if(expandedFolders.has(node.path))expandedFolders.delete(node.path);else expandedFolders.add(node.path);
          renderFiles();[...files.querySelectorAll("button[aria-expanded]")].find(el=>el.title===node.path)?.focus();
        }},h("span",{class:"tree-chevron","aria-hidden":"true"},codeExplorerIcon("chevron",expanded)),codeExplorerIcon("folder",expanded),h("span",{class:"file-label"},node.name),dirtyChildren?h("span",{class:"dirty","aria-label":"Contains unsaved changes"},"●"):null);
        return h("div",{class:"code-tree-group"},button,expanded?h("div",{role:"group","aria-label":node.path,class:"code-tree-children",style:`--guide-depth:${depth}`},renderNodes(node,depth+1)):null);
      });
    }
    files.replaceChildren(h("div",{class:"files-head"},h("span",{class:"explorer-caption"},"Explorer"),
      h("div",{class:"code-tree-tools"},h("button",{class:"code-tool",onclick:()=>newFile(),title:"New file","aria-label":"New file"},codeExplorerIcon("new")),h("button",{class:"code-tool",title:"Collapse folders","aria-label":"Collapse all folders",onclick:()=>{expandedFolders.clear();renderFiles();}},codeExplorerIcon("collapse")))),
      h("div",{class:"code-tree-project"},h("span",{},app.name),h("span",{class:"code-tree-count"},String(ws.files.filter(f=>!/^(hoshi|worker)\.toml$/.test(f.path)).length))),
      h("div",{class:"code-tree","aria-label":"Source files"},renderNodes(tree,0)));
  }

  async function load() {
    try {
      ws = await apiJson("GET", "/workspace", { query: { app: app.name } });
      banner.replaceChildren(ws.base_version !== ws.active_version ? h("div", { class: "notice" },
        `This editor holds the source of version ${ws.base_version}, but version ${ws.active_version} is active (deployed from elsewhere). `,
        h("button", { class: "btn small", onclick: () => reset() }, `Load version ${ws.active_version}`)) : "");
      renderFiles();
      if (current === null) {
        const first = ws.files.find((f) => /\.py$/.test(f.path)) || ws.files.find((f) => !/^(hoshi|worker)\.toml$/.test(f.path));
        if (first) open(first.path);
      }
    } catch (ex) { msg.replaceChildren(errorBox(ex)); }
  }

  async function open(path) {
    try {
      if (!saved.has(path)) {
        const r = await apiJson("GET", "/workspace/file", { query: { app: app.name, path } });
        saved.set(path, r.content);
      }
      current = path;
      const parents=path.split("/");for(let i=1;i<parents.length;i++)expandedFolders.add(parents.slice(0,i).join("/"));
      title.textContent = path;
      editor.open(path, saved.get(path));
      saveBtn.disabled = !dirty.has(path);
      delBtn.disabled = false;
      renderFiles();
    } catch (ex) { msg.replaceChildren(errorBox(ex)); }
  }

  async function save(path = current, quiet = false) {
    if (path === null) return true;
    const content = path === current ? editor.value() : null;
    if (content === null || (!dirty.has(path) && saved.has(path))) return true;
    try {
      await apiJson("PUT", "/workspace/file", { json: { app: app.name, path, content } });
      saved.set(path, content);
      dirty.delete(path);
      if (path === current) saveBtn.disabled = true;
      if (!quiet) msg.replaceChildren(h("div", { class: "okmsg" }, `Saved ${path}. Deploy to put it live.`));
      renderFiles();
      return true;
    } catch (ex) { msg.replaceChildren(errorBox(ex)); return false; }
  }

  async function newFile() {
    const path = await prompt("New file", "Path inside the project, for example app/routes.py");
    if (!path) return;
    if (/^(hoshi|worker)\.toml$/.test(path)) { msg.replaceChildren(errorBox(new Error("Manage application configuration in Settings."))); return; }
    try {
      await apiJson("PUT", "/workspace/file", { json: { app: app.name, path, content: "" } });
      saved.set(path, "");
      await load();
      open(path);
    } catch (ex) { msg.replaceChildren(errorBox(ex)); }
  }

  async function remove() {
    if (current === null) return;
    const path = current;
    if (!await modal(`Delete ${path}?`, "It is removed from the editor's copy. The running version keeps it until you deploy.", "Delete", true)) return;
    try {
      await apiJson("DELETE", "/workspace/file", { query: { app: app.name, path } });
      editor.drop(path); saved.delete(path); dirty.delete(path);
      current = null; title.textContent = ""; delBtn.disabled = true; saveBtn.disabled = true;
      await load();
    } catch (ex) { msg.replaceChildren(errorBox(ex)); }
  }

  async function reset() {
    if (dirty.size && !await modal("Discard unsaved changes?", `${dirty.size} file(s) have unsaved changes.`, "Discard", true)) return;
    if (!await modal(`Load version ${ws.active_version}?`, "The editor's copy is replaced by the source of the active version. Saved but undeployed edits are lost.", "Replace", true)) return;
    try {
      await apiJson("POST", "/workspace/reset", { json: { app: app.name } });
      for (const p of saved.keys()) editor.drop(p);
      saved.clear(); dirty.clear(); current = null; title.textContent = "";
      await load();
    } catch (ex) { msg.replaceChildren(errorBox(ex)); }
  }

  async function deploy() {
    if (current !== null && dirty.has(current) && !await save(current, true)) return;
    if (dirty.size) {
      msg.replaceChildren(errorBox(new Error(`Save or discard the other edited files first: ${[...dirty].join(", ")}`)));
      return;
    }
    deployBtn.disabled = true;
    out.hidden = false;
    out.replaceChildren();
    const line = (text, cls) => { out.append(h("div", { class: `line ${cls || ""}` }, h("span", { class: "t" }, new Date().toLocaleTimeString()), text)); out.scrollTop = out.scrollHeight; };
    let stopped = false;
    const prev = stopStream;
    stopStream = () => { stopped = true; if (prev) prev(); };
    try {
      const { job } = await apiJson("POST", "/workspace/deploy", { json: { app: app.name } });
      const j = await followJob(job, (m) => line(m), () => stopped);
      if (j && j.ok) {
        line(`${j.result.name} version ${j.result.version} is live`, "done");
        await refresh();
        await load();
      } else if (j) line(j.error || "deploy failed", "fail");
    } catch (ex) { line(ex.message, "fail"); }
    if (!stopped) stopStream = prev;
    deployBtn.disabled = false;
  }

  window.onbeforeunload = () => (dirty.size ? true : undefined);
  const prevStop = stopStream;
  stopStream = () => { window.onbeforeunload = null; editor.dispose(); if (prevStop) prevStop(); };

  body.append(
    banner,
    h("div", { class: "code" }, files,
      h("div", { class: "code-main" },
        h("div", { class: "code-bar" }, title, h("span", { class: "spacer" }), saveBtn, delBtn, deployBtn),
        host)),
    msg, out);
  load();
}

function prompt(title, hint) {
  return new Promise((resolve) => {
    const input = h("input", { type: "text", spellcheck: "false", autocomplete: "off" });
    const close = (v) => { back.remove(); resolve(v); };
    const back = h("div", { class: "modal-back" },
      h("form", { class: "modal", onsubmit: (e) => { e.preventDefault(); close(input.value.trim()); } },
        h("h2", {}, title), h("p", {}, hint), input,
        h("div", { class: "actions" }, h("button", { class: "btn primary", type: "submit" }, "Create"),
          h("button", { class: "btn", type: "button", onclick: () => close(null) }, "Cancel"))));
    document.body.append(back);
    input.focus();
  });
}

function tabVersions(app,body) { return tabReleases(app,body); }

function tabSecrets(app,body) { return tabEnvironment(app,body); }

function tabDatabase(app, body) {
  const dbs = Object.entries(app.bindings.databases);
  if (!dbs.length) { body.append(h("div", { class: "panel empty" }, `${app.name} has no database bindings.`)); return; }
  const select = h("select", {}, dbs.map(([b, id]) => h("option", { value: b }, `${b} (${id})`)));
  const sql = h("textarea", { spellcheck: "false" }, "SELECT name FROM sqlite_schema WHERE type = 'table';");
  const out = h("div");
  const run = async () => {
    out.replaceChildren(h("p", { class: "hint" }, "Running…"));
    try {
      const r = await apiJson("POST", "/d1", { json: { app: app.name, database: select.value, sql: sql.value } });
      out.replaceChildren(...r.results.map(resultTable));
    } catch (ex) { out.replaceChildren(errorBox(ex)); }
  };
  sql.addEventListener("keydown", (e) => { if (e.key === "Enter" && (e.metaKey || e.ctrlKey)) { e.preventDefault(); run(); } });
  body.append(h("div", { class: "panel" }, h("h2", {}, "SQL console"),
    h("p", { class: "hint" }, "Statements run in one transaction against the live database. Changes are permanent."),
    h("label", {}, "Database"), select, h("label", {}, "SQL"), sql,
    h("div", { class: "actions" }, h("button", { class: "btn primary", onclick: run }, "Run"),
      h("span", { class: "hint" }, "Ctrl/⌘ + Enter")), out));
}

function cell(v) {
  if (v === null) return h("span", { class: "hint" }, "NULL");
  return typeof v === "object" ? JSON.stringify(v) : String(v);
}

function resultTable(res) {
  if (!res.columns || !res.columns.length) return h("div", { class: "okmsg" }, `${res.changes} row(s) changed`);
  return h("div", { style: null },
    h("p", { class: "hint" }, `${res.rows.length} row(s)`),
    h("div", { class: "scroll" }, h("table", {},
      h("thead", {}, h("tr", {}, res.columns.map((c) => h("th", {}, c)))),
      h("tbody", {}, res.rows.map((r) => h("tr", {}, res.columns.map((c) => h("td", { class: "mono" }, cell(r[c])))))))));
}

function tabSchedules(app, body) {
  const msg = h("div");
  const rows = app.crons.map((c) => h("tr", {}, h("td", { class: "mono" }, c), h("td", {}, h("button", {
    class: "btn small",
    onclick: async (e) => {
      e.target.disabled = true;
      try {
        await apiJson("POST", "/trigger", { json: { app: app.name, cron: c } });
        msg.replaceChildren(h("div", { class: "okmsg" }, `Ran the scheduled handler for ${c}.`));
      } catch (ex) { msg.replaceChildren(errorBox(ex)); }
      e.target.disabled = false;
    },
  }, "Run now"))));
  const queues = app.queues.map((q) => h("tr", {}, h("td", { class: "mono" }, q),
    h("td", {}, String((status.queues || {})[q] ?? 0))));
  body.append(
    h("div", { class: "panel" }, h("h2", {}, "Cron triggers"),
      rows.length ? h("table", {}, h("tbody", {}, rows)) : h("p", { class: "empty" }, "No cron triggers in hoshi.toml."), msg),
    h("div", { class: "panel" }, h("h2", {}, "Queues consumed"),
      queues.length ? h("table", {}, h("thead", {}, h("tr", {}, h("th", {}, "Queue"), h("th", {}, "Waiting"))), h("tbody", {}, queues))
        : h("p", { class: "empty" }, "This hoshi consumes no queues.")));
}

function tabConfig(app, body) { return tabSettings(app, body); }

// ------------------------------------------------------------------ deploy

function viewDeploy() {
  const out = h("div", { class: "console", hidden: true });
  const indexUrl = h("input", { type: "url", placeholder: "https://pypi.org/simple (server default)" });
  const file = h("input", { type: "file", accept: ".tar.gz,.tgz,.zip,application/gzip,application/zip", hidden: true });
  const drop = h("div", { class: "drop", tabindex: "0", onclick: () => file.click(),
    onkeydown: (e) => { if (e.key === "Enter" || e.key === " ") file.click(); } },
  h("strong", {}, "Drop a project archive here"), h("br"), "or click to choose a .tar.gz or .zip with hoshi.toml at its top level");
  const line = (text, cls) => { out.append(h("div", { class: `line ${cls || ""}` }, h("span", { class: "t" }, new Date().toLocaleTimeString()), text)); out.scrollTop = out.scrollHeight; };
  async function send(f) {
    out.hidden = false;
    out.replaceChildren();
    line(`uploading ${f.name} (${Math.round(f.size / 1024)} KiB)`);
    let stopped = false;
    stopStream = () => { stopped = true; };
    try {
      const { url } = await apiJson("POST", "/upload-ticket", { json: { index_url: indexUrl.value.trim() } });
      const { job } = await apiJson("POST", url, { body: f, raw: true });
      line("uploaded; building");
      const j = await followJob(job, (m) => line(m), () => stopped);
      if (j && j.ok) { line(`${j.result.name} version ${j.result.version} is live`, "done"); await refresh(); }
      else if (j) line(j.error || "deploy failed", "fail");
    } catch (ex) { line(ex.message, "fail"); }
  }
  file.addEventListener("change", () => { if (file.files[0]) send(file.files[0]); file.value = ""; });
  drop.addEventListener("dragover", (e) => { e.preventDefault(); drop.classList.add("over"); });
  drop.addEventListener("dragleave", () => drop.classList.remove("over"));
  drop.addEventListener("drop", (e) => { e.preventDefault(); drop.classList.remove("over"); if (e.dataTransfer.files[0]) send(e.dataTransfer.files[0]); });
  const origin = location.origin;
  shell("deploy", [
    header("Deploy", "Build, validate and activate a hoshi on this server with zero downtime."),
    h("div", { class: "panel" }, h("h2", {}, "From your terminal (recommended)"),
      h("p", { class: "hint" }, "Run this in the project folder. It packs the project (leaving out .git, virtual environments and .dev.vars), uploads it, and streams the build here and in your terminal."),
      h("pre", { class: "snippet" }, `# create a token on the Tokens page first\nexport HOSHIKO_TOKEN=hsk_…\nhoshiko deploy --remote ${origin}`)),
    h("div", { class: "panel" }, h("h2", {}, "Upload an archive"), drop, file,
      h("label", {}, "Package index (optional)"), indexUrl,
      h("div", { style: null }, h("label", {}, "Build output"), out)),
  ]);
}

// ------------------------------------------------------------------ logs

function viewLogs(appName) {
  const out = h("div", { class: "console" });
  const filter = h("select", {}, h("option", { value: "" }, "All hoshi"), apps().map((a) => h("option", { value: a.name, selected: a.name === appName }, a.name)));
  const search = h("input", { type: "text", placeholder: "Filter text", spellcheck: "false" });
  const state = h("span", { class: "hint" }, "connecting…");
  let paused = false;
  const pause = h("button", { class: "btn", onclick: () => { paused = !paused; pause.textContent = paused ? "Resume" : "Pause"; } }, "Pause");
  const clear = h("button", { class: "btn", onclick: () => out.replaceChildren() }, "Clear");
  filter.addEventListener("change", () => { location.hash = filter.value ? `#/logs/${encodeURIComponent(filter.value)}` : "#/logs"; });
  shell("logs", [
    header("Live logs", "Requests, application output and server events as they happen.", pause, clear),
    h("div", { class: "panel" }, h("div", { class: "row" }, filter, search), h("div", { class: "actions" }, state)),
    out,
  ]);
  let stopped = false;
  stopStream = () => { stopped = true; };
  (async () => {
    let after = 0;
    while (!stopped) {
      try {
        const r = await apiJson("GET", "/logs", { query: { after, app: appName } });
        after = r.last;
        state.textContent = "Connected. New entries appear below.";
        if (!paused) {
          const q = search.value.trim().toLowerCase();
          const atBottom = out.scrollHeight - out.scrollTop - out.clientHeight < 40;
          for (const e of r.entries) {
            const text = formatEntry(e);
            if (q && !text.toLowerCase().includes(q)) continue;
            out.append(h("div", { class: `line lv-${e.level || "info"}` },
              h("span", { class: "t" }, e.ts ? new Date(e.ts * 1000).toLocaleTimeString() : ""), text));
          }
          while (out.childElementCount > 2000) out.firstChild.remove();
          if (atBottom) out.scrollTop = out.scrollHeight;
        }
      } catch (ex) {
        if (ex.status === 401 || ex.status === 419) return;
        state.textContent = `Reconnecting: ${ex.message}`;
      }
      await new Promise((res) => setTimeout(res, 1500));
    }
  })();
}

function formatEntry(e) {
  const skip = new Set(["ts", "level", "logger", "msg", "traceback"]);
  const extra = Object.entries(e).filter(([k]) => !skip.has(k)).map(([k, v]) => `${k}=${typeof v === "object" ? JSON.stringify(v) : v}`).join(" ");
  return `${(e.level || "").toUpperCase().padEnd(5)} ${e.msg || ""}${extra ? "  " + extra : ""}${e.traceback ? "\n" + e.traceback : ""}`;
}

// ------------------------------------------------------------------ router

async function route() {
  if (stopStream) { stopStream(); stopStream = null; }
  const parts = location.hash.replace(/^#\/?/, "").split("/").map(decodeURIComponent);
  try {
    if (parts[0] !== "logs" && parts[0] !== "deploy") await refresh();
    if (parts[0] === "app" && parts[1]) viewApp(parts[1], parts[2]);
    else if (parts[0] === "resources") await viewResources(parts[1] || "",parts[2] || "",parts[3] || "data");
    else if (parts[0] === "deploy") viewDeploy();
    else if (parts[0] === "logs") viewLogs(parts[1] || "");
    else viewOverview();
  } catch (ex) {
    if (ex.status !== 401) shell("", [header("Something went wrong"), errorBox(ex)]);
  }
}

window.addEventListener("hashchange", route);
route();
