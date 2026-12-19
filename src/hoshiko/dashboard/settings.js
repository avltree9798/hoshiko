"use strict";

// Structured configuration is shared by Settings and Variables & secrets.
async function getConfiguration(app) {
  return apiJson("GET", "/configuration", { query: { app: app.name } });
}

async function deployConfiguration(app, snapshot, configuration, output) {
  const { job } = await apiJson("POST", "/configuration", {
    json: { app: app.name, version: snapshot.version, configuration },
  });
  const result = await followJob(job, (message) => {
    if (output) output.textContent = message;
  }, () => false);
  if (!result.ok) throw new Error(result.error || "Settings deployment failed; the previous version is still active.");
  await refresh();
  if (root.querySelector("h1")?.textContent === app.name) {
    const current = apps().find((entry) => entry.name === app.name);
    if (current) root.querySelector(".head .sub").textContent = `Version ${current.version} active`;
  }
  return getConfiguration(app);
}

async function downloadConfiguration(app) {
  const snapshot = await getConfiguration(app);
  const url = URL.createObjectURL(new Blob([snapshot.toml], { type: "application/toml;charset=utf-8" }));
  const link = h("a", { href: url, download: "hoshi.toml" });
  document.body.append(link); link.click(); link.remove();
  setTimeout(() => URL.revokeObjectURL(url), 1000);
}

let configurationFieldId = 0;

function configurationField(label, value = "", options = {}) {
  const attrs = { required: !options.optional, autocomplete: "off", spellcheck: "false", ...options };
  delete attrs.optional; delete attrs.choices;
  let input;
  if (options.choices) input = h("select", attrs, options.choices.map((choice) =>
    h("option", { value: choice, selected: String(value) === String(choice) }, choice)));
  else if (options.multiline) { delete attrs.multiline; input = h("textarea", { ...attrs, rows: 3 }, value); }
  else input = h("input", { type: "text", ...attrs, value });
  const id = `configuration-field-${++configurationFieldId}`;
  input.id = id;
  return { node: h("div", { class: "setting-field" }, h("label", { for: id }, label), input), input };
}

// Native dialogs provide focus trapping, Escape handling, and focus restoration.
function configurationDialog(title, subtitle, content, submitLabel, save, secretInputs = []) {
  const previous = document.activeElement;
  const message = h("div", { role: "status", "aria-live": "polite" });
  const progress = h("p", { class: "hint", role: "status" });
  const saveButton = h("button", { type: "submit", class: "btn primary" }, submitLabel);
  const cancelButton = h("button", { type: "button", class: "btn", onclick: () => dialog.close() }, "Cancel");
  let busy = false;
  const dialog = h("dialog", { class: "config-dialog", "aria-labelledby": "config-dialog-title" },
    h("form", { onsubmit: async (event) => {
      event.preventDefault(); if (busy) return;
      busy = true; saveButton.disabled = true; cancelButton.disabled = true;
      message.replaceChildren();
      try { await save(progress); dialog.close(); }
      catch (ex) { message.replaceChildren(errorBox(ex)); }
      finally { busy = false; saveButton.disabled = false; cancelButton.disabled = false; progress.textContent = ""; }
    } }, h("div", { class: "dialog-heading" }, h("h2", { id: "config-dialog-title" }, title),
      h("p", { class: "hint" }, subtitle)), h("div", { class: "dialog-fields" }, content), message, progress,
      h("div", { class: "dialog-actions" }, cancelButton, saveButton)));
  dialog.addEventListener("cancel", (event) => { if (busy) event.preventDefault(); });
  const closeOnNavigation = () => dialog.close();
  window.addEventListener("hashchange", closeOnNavigation);
  dialog.addEventListener("close", () => {
    window.removeEventListener("hashchange", closeOnNavigation);
    for (const input of secretInputs) input.value = "";
    dialog.remove(); if (previous?.isConnected) previous.focus();
  });
  document.body.append(dialog); dialog.showModal();
  return dialog;
}

async function tabEnvironment(app, body) {
  const loading = h("p", { class: "hint", role: "status" }, "Loading variables and secrets…");
  body.append(loading);
  let snapshot, secretNames;
  const tableBody = h("tbody");
  const empty = h("div", { class: "environment-empty" }, h("span", { class: "empty-symbol", "aria-hidden": "true" }, "{ }"),
    h("h3", {}, "Your application's environment starts here"),
    h("p", { class: "hint" }, "Use variables for configuration and secrets for credentials. Both are available to your application through env."));
  const count = h("span", { class: "hint", role: "status" });
  const search = h("input", { type: "search", placeholder: "Search by name…", "aria-label": "Search variables and secrets", oninput: render });
  const table = h("div", { class: "scroll environment-table" }, h("table", {},
    h("thead", {}, h("tr", {}, ["Type", "Name", "Value", "Actions"].map((name) => h("th", {}, name)))), tableBody));
  const feedback = h("div", { role: "status" });
  async function load() {
    [snapshot, { secrets: secretNames }] = await Promise.all([
      getConfiguration(app), apiJson("GET", "/secrets", { query: { app: app.name } }),
    ]);
    render();
  }
  function render() {
    if (!snapshot) return;
    const entries = [
      ...Object.entries(snapshot.configuration.vars).map(([name, value]) => ({ name, value, type: "Variable" })),
      ...secretNames.map((name) => ({ name, type: "Secret" })),
    ].sort((a, b) => a.name.localeCompare(b.name));
    const filtered = entries.filter((entry) => entry.name.toLowerCase().includes(search.value.trim().toLowerCase()));
    count.textContent = `${entries.length} configured`;
    table.hidden = !filtered.length; empty.hidden = !!entries.length;
    feedback.replaceChildren(entries.length && !filtered.length ? h("p", { class: "hint" }, "No matching names. Try a different search.") : "");
    tableBody.replaceChildren(...filtered.map((entry) => h("tr", {},
      h("td", {}, h("span", { class: `environment-type ${entry.type.toLowerCase()}` }, entry.type === "Secret" ? "◈ Secret" : "{ } Variable")),
      h("td", { class: "mono" }, entry.name),
      h("td", {}, entry.type === "Secret" ? h("span", { class: "secret-hidden" }, "••••••••", h("span", { class: "hint" }, " Value hidden"))
        : h("span", { class: "variable-preview", title: entry.value }, entry.value || "(empty)")),
      h("td", {}, h("div", { class: "table-actions" },
        h("button", { class: "btn small", "aria-label": `${entry.type === "Secret" ? "Replace" : "Edit"} ${entry.name}`, onclick: () => edit(entry.type, entry) }, entry.type === "Secret" ? "Replace" : "Edit"),
        h("button", { class: "btn small danger", "aria-label": `Delete ${entry.name}`, onclick: () => remove(entry) }, "Delete"))))));
  }
  function edit(type, entry) {
    const secret = type === "Secret";
    const name = configurationField("Name", entry?.name || "", { readonly: !!entry, placeholder: secret ? "API_KEY" : "APP_ORIGIN", pattern: "[A-Za-z][A-Za-z0-9_]*" });
    const value = configurationField(secret ? "New secret value" : "Value", secret ? "" : entry?.value || "", {
      type: secret ? "password" : "text", multiline: !secret, optional: !secret,
      autocomplete: secret ? "new-password" : "off", autocapitalize: "off",
    });
    const fields = h("div", {}, name.node, value.node);
    const multiline = h("textarea", { rows: 4, autocomplete: "off", spellcheck: "false", hidden: true, "aria-label": "Multiline secret value" });
    const secretInputs = secret ? [value.input, multiline] : [];
    let useMultiline = false;
    if (secret) {
      const reveal = h("input", { type: "checkbox", onchange: (event) => { value.input.type = event.target.checked ? "text" : "password"; } });
      const multilineToggle = h("input", { type: "checkbox", onchange: (event) => {
        useMultiline = event.target.checked;
        if (useMultiline) { multiline.value = value.input.value; value.input.value = ""; }
        else { value.input.value = multiline.value; multiline.value = ""; }
        value.input.hidden = useMultiline; value.input.required = !useMultiline;
        multiline.hidden = !useMultiline; multiline.required = useMultiline; reveal.disabled = useMultiline;
      } });
      fields.append(multiline, h("div", { class: "secret-options" }, h("label", { class: "check" }, reveal, "Show entered value"),
        h("label", { class: "check" }, multilineToggle, "Use a visible multiline value")),
        h("p", { class: "hint" }, "The current value is never returned. Saving replaces it and restarts this application."));
    } else fields.append(h("p", { class: "hint" }, "Variables are plain text and included in configuration downloads. Saving deploys a new version."));
    configurationDialog(entry ? `${secret ? "Replace secret" : "Edit variable"}: ${entry.name}` : `Add ${secret ? "secret" : "variable"}`,
      secret ? "Keep credentials separate from your application's source." : "Configure your application without editing a manifest.",
      fields, secret ? "Save secret" : "Save and deploy", async (progress) => {
        const key = name.input.value.trim();
        if (!entry && (key in snapshot.configuration.vars || secretNames.includes(key))) throw new Error("This name is already in use. Edit or replace the existing entry.");
        if (secret) {
          const content = useMultiline ? multiline.value : value.input.value;
          await apiJson("PUT", "/secrets", { json: { app: app.name, name: key, value: content } });
          for (const input of secretInputs) input.value = "";
        } else {
          const config = structuredClone(snapshot.configuration); config.vars[key] = value.input.value;
          await deployConfiguration(app, snapshot, config, progress);
        }
        await load();
      }, secretInputs);
  }
  function remove(entry) {
    configurationDialog(`Delete ${entry.name}?`, entry.type === "Secret"
      ? "The application will restart without this secret." : "A new version will be deployed without this variable.",
    h("p", {}, "Application code that uses this name will no longer receive a value."), "Delete", async (progress) => {
      if (entry.type === "Secret") await apiJson("DELETE", "/secrets", { query: { app: app.name, name: entry.name } });
      else { const config = structuredClone(snapshot.configuration); delete config.vars[entry.name]; await deployConfiguration(app, snapshot, config, progress); }
      await load();
    });
  }
  try {
    await load();
    loading.remove();
    body.append(h("section", { class: "panel environment-panel" },
      h("div", { class: "section-head environment-heading" }, h("div", {}, h("h2", {}, "Variables & secrets"),
        h("p", { class: "hint" }, "Runtime configuration, available through env.")),
      h("div", { class: "actions" }, h("button", { class: "btn", onclick: () => edit("Variable") }, "+ Add variable"),
        h("button", { class: "btn primary", onclick: () => edit("Secret") }, "+ Add secret"))),
      h("div", { class: "environment-toolbar" }, search, count), table, empty, feedback,
      h("p", { class: "hint environment-note" }, "Secret values are write-only and excluded from configuration downloads.")));
  } catch (ex) { loading.replaceWith(errorBox(ex)); }
}

async function tabSettings(app, body) {
  const loading=h('p',{class:'hint',role:'status'},'Loading settings…');body.append(loading);
  try {
    let snapshot=await getConfiguration(app), draft=structuredClone(snapshot.configuration), dirty=false;
    const page=h('div',{class:'settings-workspace'}), sections=h('div',{class:'settings-stack'}), feedback=h('div',{role:'status'}), progress=h('p',{class:'hint',role:'status'});
    const save=h('button',{class:'btn primary',onclick:async()=>{
      save.disabled=true;feedback.replaceChildren();
      try{snapshot=await deployConfiguration(app,snapshot,draft,progress);draft=structuredClone(snapshot.configuration);dirty=false;render();feedback.replaceChildren(h('div',{class:'okmsg'},`Version ${snapshot.version} deployed. Download the configuration to sync your project.`));}
      catch(ex){feedback.replaceChildren(errorBox(ex));}finally{save.disabled=false;progress.textContent='';}
    }},'Save and deploy');
    const bar=h('div',{class:'settings-draftbar',hidden:true},h('div',{},h('strong',{},'Unsaved changes'),h('p',{class:'hint'},'Deploy these settings when you’re ready.')),h('div',{class:'actions'},h('button',{class:'btn',onclick:()=>{draft=structuredClone(snapshot.configuration);dirty=false;render();}},'Discard'),save));
    function changed(){dirty=true;render();}
    function panel(title,description,action,...children){return h('section',{class:'panel settings-card'},h('div',{class:'section-head'},h('div',{},h('h2',{},title),h('p',{class:'hint'},description)),action),children);}
    function row(label,value,action){return h('div',{class:'setting-summary'},h('span',{class:'hint'},label),h('code',{},value),action||null);}
    function editRuntime(){const entry=configurationField('Entry point',draft.entrypoint);const api=configurationField('Interface',draft.interface,{choices:['fetch','asgi']});
      configurationDialog('Runtime settings','Choose how Hoshiko loads and calls your application.',h('div',{},entry.node,api.node,h('p',{class:'hint'},'Python 3.13 · Application name is fixed to preserve its stored data.')),'Apply changes',async()=>{draft.entrypoint=entry.input.value.trim();draft.interface=api.input.value;changed();});}
    function editAssets(){const enabled=h('input',{type:'checkbox',checked:!!draft.assets?.directory});const directory=configurationField('Public directory',draft.assets?.directory||'public');const binding=configurationField('Binding name (optional)',draft.assets?.binding||'',{optional:true});const mode=configurationField('Routing',draft.assets?.worker_first?'Worker first':'Assets first',{choices:['Assets first','Worker first']});const fallback=configurationField('Missing file',draft.assets?.not_found_handling||'404',{choices:['404','spa']});
      configurationDialog('Static assets','Serve versioned files from your deployed project.',h('div',{},h('label',{class:'check'},enabled,'Enable static assets'),directory.node,binding.node,mode.node,fallback.node),'Apply changes',async()=>{draft.assets=enabled.checked?{directory:directory.input.value.trim(),...(binding.input.value.trim()?{binding:binding.input.value.trim()}:{}),worker_first:mode.input.value==='Worker first',not_found_handling:fallback.input.value}:{};changed();});}
    function editRoutes(){const routes=configurationField('Hostnames (one per line)',draft.routes.join('\n'),{multiline:true,optional:true,placeholder:'shop.example.com'});
      configurationDialog('Domains & routes','Leave empty to use the default application URL.',routes.node,'Apply changes',async()=>{draft.routes=routes.input.value.split('\n').map(v=>v.trim()).filter(Boolean);changed();});}
    const optional={optional:true};const bindingField=['binding','Binding name',{placeholder:'MY_BINDING'}];
    const definitions={
      'Kura':{key:'durable_objects',keyed:true,fields:[bindingField,['class','Python class',{placeholder:'app:Counter'}],['namespace_id','Namespace ID']]},
      'Database':{key:'databases',keyed:true,fields:[bindingField,['database_id','Database ID'],['migrations','Migrations directory',optional]]},
      'Store':{key:'kv_namespaces',fields:[bindingField,['id','Store ID']]},
      'Bucket':{key:'r2_buckets',fields:[bindingField,['bucket_name','Bucket name']]},
      'Service link':{key:'services',fields:[bindingField,['service','Application name']]},
      'Queue producer':{key:'producers',queue:true,fields:[bindingField,['queue','Queue name']]},
      'Queue consumer':{key:'consumers',queue:true,fields:[['queue','Queue name'],['handler','Handler (optional)',optional],['max_batch_size','Batch size',{type:'number',min:1,max:100,value:10}],['max_batch_timeout','Batch timeout (seconds)',{type:'number',min:0,max:60,step:'any',value:5}],['max_retries','Max retries',{type:'number',min:0,max:100,value:3}],['retry_delay','Retry delay (seconds)',{type:'number',min:0,max:43200,step:'any',value:0}],['dead_letter_queue','Dead-letter queue (optional)',optional]]},
      'Rate limiter':{key:'ratelimits',fields:[bindingField,['namespace_id','Namespace ID'],['limit','Requests per window',{type:'number',min:1,max:1000000000,value:100}],['period','Window (seconds)',{choices:[10,60],type:'number',value:60}]]},
      'Workflow':{key:'workflows',keyed:true,fields:[bindingField,['class','Python class',{placeholder:'app:OrderWorkflow'}]]},
    };
    function entries(type){const def=definitions[type],value=def.queue?draft.queues[def.key]:draft[def.key]||{};return def.keyed?Object.entries(value).map(([binding,spec])=>({binding,...spec})):value;}
    function write(type,values){const def=definitions[type];if(def.keyed){const mapped={};for(const {binding,...spec} of values){if(Object.hasOwn(mapped,binding))throw new Error(`Binding ${binding} is already configured.`);Object.defineProperty(mapped,binding,{value:spec,enumerable:true});}draft[def.key]=mapped;}else if(def.queue)draft.queues[def.key]=values;else draft[def.key]=values;}
    function editBinding(type,original,index){
      const selector=configurationField('Resource type',type||'Store',{choices:Object.keys(definitions),disabled:!!original});let controls=[];const fields=h('div');
      function show(){const def=definitions[selector.input.value];const source=original?.simple?{...original,...original.simple}:original||{};controls=def.fields.map(([key,label,options={}])=>({key,options,...configurationField(label,source[key]??options.value??'',Object.fromEntries(Object.entries(options).filter(([k])=>k!=='value')))}));fields.replaceChildren(...controls.map(v=>v.node));}
      selector.input.onchange=show;show();
      configurationDialog(original?'Edit binding':'Add binding','Connect application code to a resource through env.',h('div',{},selector.node,fields),'Apply changes',async()=>{
        const selected=selector.input.value;const value=Object.fromEntries(controls.flatMap(({key,input,options})=>{const val=input.value.trim();return val===''&&options.optional?[]:[[key,options.type==='number'?Number(val):val]];}));
        if(selected==='Rate limiter'){value.simple={limit:value.limit,period:value.period};delete value.limit;delete value.period;}
        const current=entries(selected).slice();if(original)current[index]=value;else current.push(value);write(selected,current);changed();
      });
    }
    function removeBinding(type,item,index){configurationDialog(`Remove ${item.binding||item.queue}?`,'The binding is removed on the next settings deployment. Stored data is retained.',h('p',{},`${type} · ${item.binding||item.queue}`),'Remove binding',async()=>{const current=entries(type).slice();current.splice(index,1);write(type,current);changed();});}
    function editSchedules(){const crons=configurationField('Cron expressions (one per line)',draft.triggers.crons.join('\n'),{optional:true,multiline:true,placeholder:'*/5 * * * *'});const handler=configurationField('Handler (optional)',draft.triggers.handler||'',optional);
      configurationDialog('Scheduled triggers','Cron expressions run in UTC.',h('div',{},crons.node,handler.node),'Apply changes',async()=>{draft.triggers={crons:crons.input.value.split('\n').map(v=>v.trim()).filter(Boolean),...(handler.input.value.trim()?{handler:handler.input.value.trim()}:{} )};changed();});}
    function render(){bar.hidden=!dirty;
      const bindingRows=Object.keys(definitions).flatMap(type=>entries(type).map((item,index)=>h('div',{class:'binding-summary'},h('span',{class:'binding-symbol','aria-hidden':'true'},type==='Kura'?'◈':type==='Bucket'?'▱':type==='Workflow'?'↳':'◇'),h('div',{class:'binding-identity'},h('strong',{class:'mono'},item.binding||item.queue),h('span',{class:'hint'},type)),h('code',{class:'binding-target'},item.class||item.database_id||item.id||item.bucket_name||item.service||item.queue||item.namespace_id),h('div',{class:'table-actions'},h('button',{class:'btn small',onclick:()=>editBinding(type,item,index)},'Edit'),h('button',{class:'icon-button danger','aria-label':`Remove ${item.binding||item.queue}`,onclick:()=>removeBinding(type,item,index)},'×')))));
      const routes=draft.routes.length?draft.routes:[app.default_route||'Default application URL'];
      sections.replaceChildren(
        panel('Runtime','How your application runs.',h('button',{class:'btn small',onclick:editRuntime},'Edit'),row('Entry point',draft.entrypoint),row('Interface',draft.interface),row('Python','3.13')),
        panel('Domains & routes','Where your application is available.',h('button',{class:'btn small',onclick:editRoutes},'Edit'),h('div',{class:'route-chips'},routes.map(route=>h('code',{},route)))),
        panel('Bindings',`${bindingRows.length} configured · Databases, storage, queues, and application services.`,h('button',{class:'btn small',onclick:()=>editBinding()},'+ Add binding'),bindingRows.length?h('div',{class:'binding-list'},bindingRows):h('div',{class:'compact-empty'},h('span',{'aria-hidden':'true'},'◇'),h('div',{},h('strong',{},'Connect your first resource'),h('p',{class:'hint'},'Choose a resource type and give it a binding name.')))),
        panel('Static assets','Versioned files, served alongside your application.',h('button',{class:'btn small',onclick:editAssets},'Configure'),row('Public directory',draft.assets?.directory||'Disabled'),draft.assets?.directory?row('Routing',draft.assets.worker_first?'Worker first':'Assets first'):null),
        panel('Schedules','Run background work on a timer.',h('button',{class:'btn small',onclick:editSchedules},'Edit'),draft.triggers.crons.length?h('div',{class:'route-chips'},draft.triggers.crons.map(cron=>h('code',{},cron))):h('p',{class:'hint compact-note'},'No scheduled triggers.')),
        h('div',{class:'settings-environment-link'},h('div',{},h('strong',{},'Variables & secrets'),h('p',{class:'hint'},'Manage runtime values and credentials.')),h('a',{class:'btn small',href:`#/app/${encodeURIComponent(app.name)}/secrets`},'Manage →'))
      );
    }
    page.append(h('div',{class:'settings-page-heading'},h('div',{},h('h2',{},'Application settings'),h('p',{class:'hint'},'Configure resources and runtime behavior.')),h('button',{class:'btn',onclick:async()=>{try{await downloadConfiguration(app);}catch(ex){feedback.replaceChildren(errorBox(ex));}}},'Download hoshi.toml')),feedback,sections,progress,bar);
    render();loading.remove();body.append(page);
  }catch(ex){loading.replaceWith(errorBox(ex));}
}
