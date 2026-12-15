// Hoshiko admin dashboard. Plain DOM, no dependencies. Every value from the
// server is inserted as text (never as HTML), because logs, SQL results and
// application names are data written by the applications themselves.
"use strict";

const TOKEN_KEY = "hoshiko.token";
const root = document.getElementById("app");
let session = null;
let status = null;
let stopStream = null; // aborts the log or deploy stream of the current view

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

function modal(title, text, confirmLabel, danger) {
  return new Promise((resolve) => {
    const close = (v) => { back.remove(); resolve(v); };
    const back = h("div", { class: "modal-back", onclick: (e) => { if (e.target === back) close(false); } },
      h("div", { class: "modal", role: "dialog", "aria-modal": "true" },
        h("h2", {}, title),
        h("p", {}, text),
        h("div", { class: "actions" },
          h("button", { class: `btn ${danger ? "danger" : "primary"}`, onclick: () => close(true) }, confirmLabel),
          h("button", { class: "btn", onclick: () => close(false) }, "Cancel"))));
    document.body.append(back);
    back.querySelector("button").focus();
  });
}

// ------------------------------------------------------------------ API

class ApiError extends Error {
  constructor(message, status) { super(message); this.status = status; }
}

function token() { return sessionStorage.getItem(TOKEN_KEY) || ""; }

async function api(method, path, { query, json, body, signal } = {}) {
  const url = new URL(path, location.origin);
  for (const [k, v] of Object.entries(query || {})) if (v !== undefined && v !== null && v !== "") url.searchParams.set(k, v);
  const headers = { authorization: `Bearer ${token()}` };
  if (json !== undefined) { headers["content-type"] = "application/json"; body = JSON.stringify(json); }
  const res = await fetch(url, { method, headers, body, signal });
  if (res.status === 401) { signOut("Your token was not accepted. It may have been revoked."); throw new ApiError("unauthorised", 401); }
  if (!res.ok) {
    let msg = res.statusText;
    try { msg = (await res.json()).error || msg; } catch (_) { /* not JSON */ }
    throw new ApiError(msg, res.status);
  }
  return res;
}

async function apiJson(method, path, opts) { return (await api(method, path, opts)).json(); }

async function* ndjson(res) {
  const reader = res.body.getReader();
  const dec = new TextDecoder();
  let buf = "";
  for (;;) {
    const { value, done } = await reader.read();
    if (done) break;
    buf += dec.decode(value, { stream: true });
    let i;
    while ((i = buf.indexOf("\n")) >= 0) {
      const line = buf.slice(0, i).trim();
      buf = buf.slice(i + 1);
      if (line) yield JSON.parse(line);
    }
  }
}

// ------------------------------------------------------------------ sign-in

function signOut(message) {
  sessionStorage.removeItem(TOKEN_KEY);
  session = null;
  renderLogin(message);
}

function renderLogin(message) {
  if (stopStream) { stopStream(); stopStream = null; }
  const input = h("input", { type: "password", id: "token", autocomplete: "off", placeholder: "hsk_…", spellcheck: "false" });
  const err = h("div", { class: "error", hidden: !message }, message || "");
  const form = h("form", {
    onsubmit: async (e) => {
      e.preventDefault();
      sessionStorage.setItem(TOKEN_KEY, input.value.trim());
      try { await start(); } catch (ex) { if (ex.status !== 401) { err.hidden = false; err.textContent = ex.message; } }
    },
  },
    h("div", { class: "brand" }, h("img", { src: "/favicon.svg", alt: "" }), "Hoshiko"),
    h("p", { class: "hint" }, "Sign in with an access token. Create one on the server with ",
      h("code", {}, "hoshiko token create NAME"), "."),
    h("label", { for: "token" }, "Access token"), input,
    h("div", { class: "actions" }, h("button", { class: "btn primary", type: "submit" }, "Sign in")),
    err);
  root.replaceChildren(h("div", { class: "login" }, h("div", { class: "panel" }, form)));
  input.focus();
}

// ------------------------------------------------------------------ shell

async function refresh() { status = await apiJson("GET", "/api/status"); return status; }

function apps() { return status ? status.apps : []; }

function shell(active, content) {
  const link = (href, label, key, extra) =>
    h("a", { class: `nav${active === key ? " on" : ""}`, href }, extra, label);
  const side = h("nav", { class: "side" },
    h("div", { class: "brand" }, h("img", { src: "/favicon.svg", alt: "" }), "Hoshiko"),
    link("#/", "Overview", "overview"),
    link("#/deploy", "Deploy", "deploy"),
    link("#/logs", "Live logs", "logs"),
    h("h4", {}, "Hoshi"),
    apps().length ? apps().map((a) => link(`#/app/${encodeURIComponent(a.name)}`, a.name, `app:${a.name}`, h("span", { class: "dot" })))
      : h("div", { class: "who" }, "Nothing deployed yet"),
    h("div", { class: "spacer" }),
    h("div", { class: "who" }, `Signed in with token “${session.token}”`, h("br"),
      h("button", { class: "btn small", onclick: () => signOut() }, "Sign out")));
  root.replaceChildren(h("div", { class: "shell" }, side, h("main", {}, content)));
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
  const failed = deps.filter((d) => d.status === "failed").length;
  const cards = apps().map((a) => {
    const last = deps.filter((d) => d.app === a.name).at(-1);
    return h("a", { class: "card", href: `#/app/${encodeURIComponent(a.name)}` },
      h("div", { class: "name" }, a.name, badge(`v${a.version}`, "active")),
      h("dl", { class: "kv" },
        h("dt", {}, "Workers"), h("dd", {}, `${a.http_workers.length} HTTP, ${a.executors.length} kura`),
        h("dt", {}, "In flight"), h("dd", {}, a.inflight_http),
        h("dt", {}, "Routes"), h("dd", {}, a.routes.length ? a.routes.join(", ") : "default"),
        h("dt", {}, "Latest build"), h("dd", {}, last ? `v${last.version} ${last.status}` : "—")));
  });
  shell("overview", [
    header("Overview", s.url ? `Serving on ${s.url}` : "",
      h("a", { class: "btn primary", href: "#/deploy" }, "Deploy a hoshi")),
    h("div", { class: "stats" },
      stat("Server", s.ready ? "Ready" : "Not ready"),
      stat("Hoshi", apps().length),
      stat("Versions built", deps.length),
      stat("Failed builds", failed),
      stat("Target", s.target)),
    h("h2", {}, "Hoshi"),
    cards.length ? h("div", { class: "grid" }, cards)
      : h("div", { class: "panel empty" }, "No hoshi is active. Deploy one from the Deploy page or with ",
        h("code", {}, "hoshiko deploy --remote"), "."),
  ]);
}

function stat(k, v) { return h("div", { class: "stat" }, h("div", { class: "k" }, k), h("div", { class: "v" }, v)); }

// ------------------------------------------------------------------ application

function viewApp(name, tab) {
  const app = apps().find((a) => a.name === name);
  if (!app) {
    shell("", [header(name), h("div", { class: "panel empty" }, "This hoshi is not active.")]);
    return;
  }
  const tabs = [["versions", "Versions"], ["code", "Code"], ["secrets", "Secrets"], ["database", "Database"],
    ["schedules", "Schedules"], ["config", "Configuration"]];
  tab = tabs.some(([k]) => k === tab) ? tab : "versions";
  const body = h("div");
  shell(`app:${name}`, [
    header(name, `Version ${app.version} active`,
      h("a", { class: "btn", href: `#/logs/${encodeURIComponent(name)}` }, "Live logs")),
    h("div", { class: "tabs" }, tabs.map(([k, label]) =>
      h("button", { class: `tab${k === tab ? " on" : ""}`, onclick: () => { location.hash = `#/app/${encodeURIComponent(name)}/${k}`; } }, label))),
    body,
  ]);
  ({ versions: tabVersions, code: tabCode, secrets: tabSecrets, database: tabDatabase, schedules: tabSchedules, config: tabConfig })[tab](app, body);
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
    script.onerror = () => { clearTimeout(timer); reject(new Error("could not load the editor")); };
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

// A small editor interface over Monaco, with a plain text area when Monaco cannot load (offline).
async function makeEditor(host, onChange, onSave) {
  const dark = matchMedia("(prefers-color-scheme: dark)").matches;
  try {
    const monaco = await loadMonaco();
    const ed = monaco.editor.create(host, {
      automaticLayout: true, theme: dark ? "vs-dark" : "vs", fontSize: 13, minimap: { enabled: false },
      scrollBeyondLastLine: false, tabSize: 4, insertSpaces: true, renderWhitespace: "selection",
    });
    const models = new Map();
    ed.addCommand(monaco.KeyMod.CtrlCmd | monaco.KeyCode.KeyS, onSave);
    ed.onDidChangeModelContent(() => onChange(ed.getValue()));
    return {
      kind: "monaco",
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
  } catch (_) {
    const area = h("textarea", { class: "plain-editor", spellcheck: "false", wrap: "off" });
    area.addEventListener("input", () => onChange(area.value));
    area.addEventListener("keydown", (e) => {
      if ((e.metaKey || e.ctrlKey) && e.key === "s") { e.preventDefault(); onSave(); }
      if (e.key === "Tab") { e.preventDefault(); area.setRangeText("    ", area.selectionStart, area.selectionEnd, "end"); onChange(area.value); }
    });
    host.replaceChildren(area);
    const buffers = new Map();
    let current = null;
    return {
      kind: "plain",
      open(path, content) {
        if (current !== null) buffers.set(current, area.value);
        current = path;
        area.value = buffers.has(path) ? buffers.get(path) : content;
        area.focus();
      },
      drop(path) { buffers.delete(path); if (current === path) { current = null; area.value = ""; } },
      value: () => area.value,
      dispose() {},
    };
  }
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
  let current = null;
  let ws = null;

  const saveBtn = h("button", { class: "btn small", disabled: true, onclick: () => save() }, "Save");
  const delBtn = h("button", { class: "btn small danger", disabled: true, onclick: () => remove() }, "Delete");
  const deployBtn = h("button", { class: "btn primary", onclick: () => deploy() }, "Save all and deploy");
  const editor = await makeEditor(host,
    (value) => {
      if (current === null) return;
      if (value === saved.get(current)) dirty.delete(current); else dirty.add(current);
      renderFiles();
      saveBtn.disabled = !dirty.has(current);
    },
    () => save());
  if (editor.kind === "plain") {
    msg.replaceChildren(h("div", { class: "hint" }, "The VS Code editor could not load (no internet access from this browser?), so this is a plain text editor. ",
      "Bundle it on the server with ", h("code", {}, "python scripts/vendor_monaco.py"), " to work offline."));
  }

  function renderFiles() {
    if (!ws) return;
    files.replaceChildren(
      h("div", { class: "files-head" }, h("span", {}, "Files"),
        h("button", { class: "btn small", onclick: () => newFile(), title: "New file" }, "+ New")),
      ...ws.files.map((f) => h("button", {
        class: `file${f.path === current ? " on" : ""}`,
        title: f.path,
        onclick: () => open(f.path),
      }, f.path, dirty.has(f.path) ? h("span", { class: "dirty" }, "●") : null)));
  }

  async function load() {
    try {
      ws = await apiJson("GET", "/api/workspace", { query: { app: app.name } });
      banner.replaceChildren(ws.base_version !== ws.active_version ? h("div", { class: "notice" },
        `This editor holds the source of version ${ws.base_version}, but version ${ws.active_version} is active (deployed from elsewhere). `,
        h("button", { class: "btn small", onclick: () => reset() }, `Load version ${ws.active_version}`)) : "");
      renderFiles();
      if (current === null) {
        const first = ws.files.find((f) => /^(hoshi|worker)\.toml$/.test(f.path)) || ws.files[0];
        if (first) open(first.path);
      }
    } catch (ex) { msg.replaceChildren(errorBox(ex)); }
  }

  async function open(path) {
    try {
      if (!saved.has(path)) {
        const r = await apiJson("GET", "/api/workspace/file", { query: { app: app.name, path } });
        saved.set(path, r.content);
      }
      current = path;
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
      await apiJson("PUT", "/api/workspace/file", { json: { app: app.name, path, content } });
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
    try {
      await apiJson("PUT", "/api/workspace/file", { json: { app: app.name, path, content: "" } });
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
      await apiJson("DELETE", "/api/workspace/file", { query: { app: app.name, path } });
      editor.drop(path); saved.delete(path); dirty.delete(path);
      current = null; title.textContent = ""; delBtn.disabled = true; saveBtn.disabled = true;
      await load();
    } catch (ex) { msg.replaceChildren(errorBox(ex)); }
  }

  async function reset() {
    if (dirty.size && !await modal("Discard unsaved changes?", `${dirty.size} file(s) have unsaved changes.`, "Discard", true)) return;
    if (!await modal(`Load version ${ws.active_version}?`, "The editor's copy is replaced by the source of the active version. Saved but undeployed edits are lost.", "Replace", true)) return;
    try {
      await apiJson("POST", "/api/workspace/reset", { json: { app: app.name } });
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
    const ctl = new AbortController();
    const prev = stopStream;
    stopStream = () => { ctl.abort(); if (prev) prev(); };
    try {
      const res = await api("POST", "/api/workspace/deploy", { json: { app: app.name }, signal: ctl.signal });
      for await (const item of ndjson(res)) {
        if (item.t === "progress") line(item.msg);
        else if (item.t === "result" && item.ok) {
          line(`${item.result.name} version ${item.result.version} is live`, "done");
          await refresh();
          await load();
        } else if (item.t === "result") line(item.error, "fail");
      }
    } catch (ex) { if (ex.name !== "AbortError") line(ex.message, "fail"); }
    if (stopStream && !ctl.signal.aborted) stopStream = prev;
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

function tabVersions(app, body) {
  const deps = (status.deployments || []).filter((d) => d.app === app.name).reverse();
  const msg = h("div");
  const rows = deps.map((d) => {
    const canRoll = d.kind === "build" && d.status === "ready";
    return h("tr", {},
      h("td", {}, h("strong", {}, `v${d.version}`)),
      h("td", {}, badge(d.status)),
      h("td", {}, d.kind),
      h("td", {}, when(d.created_at)),
      h("td", { class: "hint" }, d.error || ""),
      h("td", {}, canRoll ? h("button", {
        class: "btn small",
        onclick: async (e) => {
          const ok = await modal(`Activate version ${d.version}?`,
            `${app.name} switches from version ${app.version} to version ${d.version} without downtime. ` +
            "You can switch back at any time.", "Activate");
          if (!ok) return;
          e.target.disabled = true;
          try {
            await apiJson("POST", "/api/rollback", { json: { app: app.name, version: d.version } });
            await refresh();
            route();
          } catch (ex) { msg.replaceChildren(errorBox(ex)); e.target.disabled = false; }
        },
      }, "Activate") : null));
  });
  body.append(h("div", { class: "panel" }, h("h2", {}, "Versions"),
    h("p", { class: "hint" }, "Every deploy builds a new version with its own virtual environment. Activating an earlier version is a rollback."),
    h("table", {}, h("thead", {}, h("tr", {}, ["Version", "Status", "Kind", "Built", "Error", ""].map((t) => h("th", {}, t)))),
      h("tbody", {}, rows)), msg));
}

async function tabSecrets(app, body) {
  const list = h("div", {}, h("p", { class: "hint" }, "Loading…"));
  const msg = h("div");
  const name = h("input", { type: "text", placeholder: "API_KEY", autocomplete: "off", spellcheck: "false" });
  const value = h("textarea", { placeholder: "value", autocomplete: "off", spellcheck: "false", rows: 3 });
  async function load() {
    try {
      const r = await apiJson("GET", "/api/secrets", { query: { app: app.name } });
      list.replaceChildren(r.secrets.length ? h("table", {}, h("tbody", {}, r.secrets.map((s) =>
        h("tr", {}, h("td", { class: "mono" }, s), h("td", { style: null }, h("button", {
          class: "btn small danger",
          onclick: async () => {
            if (!await modal(`Delete secret ${s}?`, `${app.name} restarts without it.`, "Delete", true)) return;
            try { await apiJson("DELETE", "/api/secrets", { query: { app: app.name, name: s } }); load(); }
            catch (ex) { msg.replaceChildren(errorBox(ex)); }
          },
        }, "Delete")))))) : h("p", { class: "empty" }, "No secrets yet."));
    } catch (ex) { list.replaceChildren(errorBox(ex)); }
  }
  const form = h("form", {
    onsubmit: async (e) => {
      e.preventDefault();
      const btn = form.querySelector("button");
      btn.disabled = true;
      try {
        await apiJson("PUT", "/api/secrets", { json: { app: app.name, name: name.value.trim(), value: value.value } });
        msg.replaceChildren(h("div", { class: "okmsg" }, `Saved ${name.value.trim()}. ${app.name} restarted with the new value.`));
        name.value = ""; value.value = "";
        load();
      } catch (ex) { msg.replaceChildren(errorBox(ex)); }
      btn.disabled = false;
    },
  }, h("label", {}, "Name"), name, h("label", {}, "Value"), value,
  h("div", { class: "actions" }, h("button", { class: "btn primary", type: "submit" }, "Save secret"),
    h("span", { class: "hint" }, "Values are never shown again after saving.")));
  body.append(h("div", { class: "panel" }, h("h2", {}, "Secrets"), list),
    h("div", { class: "panel" }, h("h2", {}, "Add or replace a secret"), form, msg));
  load();
}

function tabDatabase(app, body) {
  const dbs = Object.entries(app.bindings.databases);
  if (!dbs.length) { body.append(h("div", { class: "panel empty" }, `${app.name} has no database bindings.`)); return; }
  const select = h("select", {}, dbs.map(([b, id]) => h("option", { value: b }, `${b} (${id})`)));
  const sql = h("textarea", { spellcheck: "false" }, "SELECT name FROM sqlite_schema WHERE type = 'table';");
  const out = h("div");
  const run = async () => {
    out.replaceChildren(h("p", { class: "hint" }, "Running…"));
    try {
      const r = await apiJson("POST", "/api/d1", { json: { app: app.name, database: select.value, sql: sql.value } });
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
        await apiJson("POST", "/api/trigger", { json: { app: app.name, cron: c } });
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

function tabConfig(app, body) {
  const chips = (items) => items.length ? h("div", { class: "chips" }, items.map((i) => h("span", { class: "chip" }, i)))
    : h("span", { class: "hint" }, "none");
  const map = (o) => chips(Object.entries(o).map(([k, v]) => `${k} → ${v}`));
  const b = app.bindings;
  body.append(h("div", { class: "panel" }, h("h2", {}, "Configuration"),
    h("dl", { class: "kv" },
      h("dt", {}, "Routes"), h("dd", {}, chips(app.routes)),
      h("dt", {}, "Variables"), h("dd", {}, chips(app.vars)),
      h("dt", {}, "Secrets"), h("dd", {}, chips(app.secrets)),
      h("dt", {}, "Databases"), h("dd", {}, map(b.databases)),
      h("dt", {}, "Kura"), h("dd", {}, map(b.kura)),
      h("dt", {}, "Stores"), h("dd", {}, map(b.stores)),
      h("dt", {}, "Buckets"), h("dd", {}, map(b.buckets)),
      h("dt", {}, "Queues"), h("dd", {}, map(b.queues)),
      h("dt", {}, "Links"), h("dd", {}, map(b.links)),
      h("dt", {}, "Processes"), h("dd", { class: "mono" }, `HTTP ${app.http_workers.join(", ") || "—"} · kura ${app.executors.join(", ") || "—"}`))));
}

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
    const ctl = new AbortController();
    stopStream = () => ctl.abort();
    try {
      const res = await api("POST", "/api/deploy", { body: f, query: { index_url: indexUrl.value.trim() }, signal: ctl.signal });
      for await (const item of ndjson(res)) {
        if (item.t === "progress") line(item.msg);
        else if (item.t === "result" && item.ok) { line(`${item.result.name} version ${item.result.version} is live`, "done"); await refresh(); }
        else if (item.t === "result") line(item.error, "fail");
      }
    } catch (ex) { if (ex.name !== "AbortError") line(ex.message, "fail"); }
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
      h("pre", { class: "snippet" }, `export HOSHIKO_TOKEN=hsk_…\nhoshiko deploy --remote ${origin}`)),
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
  const ctl = new AbortController();
  stopStream = () => ctl.abort();
  (async () => {
    try {
      const res = await api("GET", "/api/logs", { query: { app: appName }, signal: ctl.signal });
      for await (const item of ndjson(res)) {
        if (item.t === "ready") state.textContent = "Connected. New entries appear below.";
        if (item.t !== "log" || paused) continue;
        const e = item.entry;
        const text = formatEntry(e);
        const q = search.value.trim().toLowerCase();
        if (q && !text.toLowerCase().includes(q)) continue;
        const atBottom = out.scrollHeight - out.scrollTop - out.clientHeight < 40;
        out.append(h("div", { class: `line lv-${e.level || "info"}` },
          h("span", { class: "t" }, e.ts ? new Date(e.ts * 1000).toLocaleTimeString() : ""), text));
        while (out.childElementCount > 2000) out.firstChild.remove();
        if (atBottom) out.scrollTop = out.scrollHeight;
      }
      state.textContent = "Disconnected.";
    } catch (ex) { if (ex.name !== "AbortError") state.textContent = `Disconnected: ${ex.message}`; }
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
    else if (parts[0] === "deploy") viewDeploy();
    else if (parts[0] === "logs") viewLogs(parts[1] || "");
    else viewOverview();
  } catch (ex) {
    if (ex.status !== 401) shell("", [header("Something went wrong"), errorBox(ex)]);
  }
}

async function start() {
  session = await apiJson("GET", "/api/session");
  await refresh();
  route();
}

window.addEventListener("hashchange", () => { if (session) route(); });
if (token()) start().catch((ex) => { if (ex.status !== 401) renderLogin(ex.message); });
else renderLogin();
