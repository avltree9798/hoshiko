"use strict";

const resourceTypes = {database:["Databases","Database","▤"],bucket:["Buckets","Bucket","▱"],store:["KV stores","KV store","{ }"],queue:["Queues","Queue","≋"]};
function resourceCall(feature,payload={}) { return apiJson("POST",`/platform/${feature}`,{json:{payload}}); }
function resourceCrumb(label,name) { return h("div",{class:"workspace-bar"},h("a",{href:"#/resources"},"Resources"),h("span",{},`/ ${label}${name ? ` / ${name}` : ""}`)); }
function resourceError(node,error) { node.replaceChildren(errorBox(error)); }
function resourceLoading(node) { node.replaceChildren(h("div",{class:"explorer-loading",role:"status"},"Loading resource data…")); }

async function viewResources(kind="",id="",tab="data") {
  if(id) return viewResource(id,tab);
  if(kind && !resourceTypes[kind]) kind="";
  const content=h("div"),feedback=h("div",{role:"status"}),count=h("span",{class:"hint",role:"status"});
  let items=[],cursor=null,canCreate=false;
  const more=h("button",{class:"btn",hidden:true,onclick:()=>load(true)},"Load more");
  const search=h("input",{type:"search",placeholder:"Search resources by name or ID…","aria-label":"Search resources"});
  const create=h("button",{class:"btn primary",hidden:true,onclick:createResource},"+ Create resource");
  const nav=h("div",{class:"resource-filters","aria-label":"Resource types"},
    [["","All resources"],...Object.entries(resourceTypes).map(([key,value])=>[key,value[0]])].map(([key,label])=>h("a",{class:`resource-filter${kind===key?" on":""}`,href:`#/resources/${key}`},label)));
  shell("resources",[resourceCrumb("Workspace"),header(kind?resourceTypes[kind][0]:"Resources","Persistent data, shared intentionally across your applications.",create),nav,
    h("div",{class:"explorer-toolbar"},search,count,h("button",{class:"btn",onclick:()=>load()},"Refresh")),feedback,content,more]);
  let timer;search.oninput=()=>{clearTimeout(timer);timer=setTimeout(()=>load(),200);};
  async function load(append=false) {
    feedback.replaceChildren();if(!append)resourceLoading(content);
    try { const page=await resourceCall("catalog",{kind:kind||undefined,search:search.value,limit:50,cursor:append?cursor:null});
      items=append?[...items,...page.items]:page.items;cursor=page.cursor;canCreate=page.can_create;create.hidden=!canCreate;more.hidden=!page.has_more;
      count.textContent=`${items.length}${page.has_more?"+":""} resources`;
      content.replaceChildren(items.length?platformRows(["Resource","Type","Applications","Access"],items.map(r=>h("tr",{},
        h("td",{},h("div",{class:"resource-title-cell"},h("span",{class:"resource-glyph","aria-hidden":"true"},resourceTypes[r.kind][2]),h("div",{},h("a",{class:"resource-name",href:`#/resources/${r.kind}/${r.id}`},r.name),h("div",{class:"hint mono"},r.id)))),
        h("td",{},resourceTypes[r.kind][1]),h("td",{},r.bindings.length?h("div",{class:"binding-chips"},[...new Set(r.bindings.map(b=>b.app))].map(app=>h("a",{class:"binding-chip",href:`#/app/${app}/resources`},app))):h("span",{class:"hint"},"Unbound")),
        h("td",{},badge(r.can_write?"Read & write":"Read only",r.can_write?"active":"ready"))))) : platformEmpty("No resources found",canCreate?"Create a resource, then attach it to one or more applications. Existing data is registered automatically.":"Resources appear here when an administrator grants you access."));
    } catch(ex){resourceError(content,ex);}
  }
  function createResource() {
    const name=configurationField("Name","",{placeholder:"customer-records",maxlength:128});
    const type=configurationField("Resource type",kind||"database",{choices:Object.keys(resourceTypes)});
    configurationDialog("Create resource","Resources exist independently of deployments. Attach applications after creating one.",h("div",{},type.node,name.node),"Create resource",async()=>{
      const created=await resourceCall("catalog",{action:"create",kind:type.input.value,name:name.input.value});location.hash=`#/resources/${created.kind}/${created.id}`;
    });
  }
  await load();
}

async function viewResource(id,tab="data") {
  tab=tab.split("?")[0];
  const resource=await resourceCall("catalog",{action:"get",id});const type=resourceTypes[resource.kind];
  const body=h("div"),feedback=h("div",{role:"status"});let selected=["data","bindings","settings",...(["database","bucket"].includes(resource.kind)?["snapshots"]:[])].includes(tab)?tab:"data";
  const nav=h("div",{class:"tabs"},[["data","Explorer"],["bindings","Bindings"],...(["database","bucket"].includes(resource.kind)?[["snapshots","Snapshots"]]:[]),["settings","Settings & access"]].map(([key,label])=>h("button",{class:`tab${key===selected?" on":""}`,onclick:()=>{location.hash=`#/resources/${resource.kind}/${resource.id}/${key}`;}},label)));
  shell("resources",[resourceCrumb(type[0],resource.name),header(resource.name,h("span",{class:"mono"},resource.id),badge(type[1],"ready"),badge(resource.can_write?"Read & write":"Read only",resource.can_write?"active":"ready")),nav,feedback,body]);
  async function render(){body.replaceChildren();feedback.replaceChildren();
    try {if(selected==="snapshots")await resourceSnapshots(resource,body);
      else if(selected==="bindings")await resourceBindings(resource,body);
      else if(selected==="settings")resourceSettings(resource,body);
      else if(resource.kind==="database")await databaseExplorer(resource,body);
      else if(resource.kind==="queue")await queueExplorer(resource,body);
      else await objectExplorer(resource,body);
    }catch(ex){resourceError(feedback,ex);}
  }
  await render();
}

async function databaseExplorer(resource,body) {
  const tables=h("div",{class:"database-tables"}),data=h("div",{class:"database-content"}),feedback=h("div",{role:"status"});
  const title=h("h2",{},"Tables"),sql=h("textarea",{class:"sql-editor",spellcheck:false,rows:5,"aria-label":"SQL query"},"SELECT 1 AS ready;");
  const readOnly=h("input",{type:"checkbox",checked:true,disabled:!resource.can_write});
  const output=h("div"),more=h("button",{class:"btn",hidden:true},"Load more rows");let table=null,cursor=null,rows=[],columns=[],schema=[];
  const call=fields=>resourceCall("explorer",{id:resource.id,...fields});
  const run=h("button",{class:"btn primary",onclick:runQuery},"Run query");
  body.append(h("div",{class:"database-workspace"},h("aside",{class:"database-sidebar","aria-label":"Database tables"},h("div",{class:"section-head"},title,h("button",{class:"btn small","aria-label":"Refresh tables",onclick:loadSchema},"↻")),tables),data));
  const browse=h("section",{class:"explorer-panel"},h("div",{class:"explorer-section-head"},h("h2",{},"Data browser"),h("div",{class:"actions"},h("span",{class:"hint"},"50 rows per page"),h("button",{class:"btn small",onclick:()=>{const selected=schema.find(item=>item.name===table);if(selected)configurationDialog(table,"Table definition",h("pre",{class:"value-preview"},selected.sql||"No definition available"),"Done",async()=>{});}},"Schema"))),output,more);
  const query=h("section",{class:"explorer-panel"},h("div",{class:"explorer-section-head"},h("h2",{},"SQL console"),h("label",{class:"inline-choice"},readOnly,"Read-only query")),sql,h("div",{class:"explorer-toolbar"},run,h("span",{class:"hint"},"⌘ / Ctrl + Enter · one statement per query")),feedback);
  data.append(browse,query);
  async function loadSchema(){try{const page=await call({action:"schema"});schema=page.items;title.textContent=`Tables · ${page.items.length}`;
    tables.replaceChildren(...page.items.map(item=>h("button",{class:`database-table${table===item.name?" on":""}`,onclick:async()=>{table=item.name;sql.value=`SELECT * FROM "${table.replaceAll('"','""')}" LIMIT 50;`;for(const b of tables.children)b.classList.toggle("on",b.textContent===item.name);await loadRows();}},item.name)));
    if(!page.items.length){tables.append(h("p",{class:"hint"},"No tables yet"));output.replaceChildren(platformEmpty("Your database is ready","Create tables with SQL or deploy migrations from the application that owns this database's schema."));}
    else if(!table){table=page.items[0].name;tables.firstChild.click();}
  }catch(ex){resourceError(feedback,ex);}}
  async function loadRows(append=false){if(!table)return;resourceLoading(output);try{const page=await call({action:"rows",table,limit:50,cursor:append?cursor:null});rows=append?[...rows,...page.items]:page.items;columns=page.columns;cursor=page.cursor;more.hidden=!page.has_more;
    browse.querySelector("h2").textContent=table;output.replaceChildren(resultTable({columns,rows}));
  }catch(ex){resourceError(output,ex);}}
  more.onclick=()=>loadRows(true);
  async function runQuery(){
    if(!readOnly.checked && !await modal("Run a write query?","This query can permanently change the shared database for every attached application.","Run query",true))return;
    run.disabled=true;feedback.replaceChildren();try{const result=await call({action:"query",sql:sql.value,read_only:readOnly.checked});output.replaceChildren(...result.results.map(resultTable));more.hidden=true;browse.querySelector("h2").textContent="Query result";if(!readOnly.checked)await loadSchema();}catch(ex){resourceError(feedback,ex);}finally{run.disabled=false;}
  }
  sql.onkeydown=e=>{if(e.key==="Enter"&&(e.metaKey||e.ctrlKey)){e.preventDefault();runQuery();}};
  await loadSchema();
}

async function objectExplorer(resource,body) {
  const bucket=resource.kind==="bucket",content=h("div"),feedback=h("div",{role:"status"});
  const query=new URLSearchParams(location.hash.split("?")[1]||"");
  let folder=bucket?(query.get("prefix")||""):"",flat=bucket&&query.get("view")==="flat";
  if(folder&&!folder.endsWith("/"))folder+="/";
  let cursor=null,items=[],folders=[],requestVersion=0;
  const prefix=h("input",{type:"search",placeholder:bucket?"Filter names in this folder…":"Filter by key prefix…","aria-label":"Key prefix"});
  const count=h("span",{class:"hint",role:"status"});const more=h("button",{class:"btn",hidden:true,onclick:()=>load(true)},"Load more");
  const call=fields=>resourceCall("explorer",{id:resource.id,...fields});
  const path=h("nav",{class:"bucket-breadcrumbs","aria-label":"Bucket path"});
  const folderView=h("button",{class:"btn small",onclick:()=>setView(false)},"Folders");
  const flatView=h("button",{class:"btn small",onclick:()=>setView(true)},"Flat list");
  const views=bucket?h("div",{class:"bucket-view-switch",role:"group","aria-label":"Bucket view"},folderView,flatView):null;
  body.append(bucket?h("div",{class:"bucket-location"},path,views):null,
    h("div",{class:"explorer-toolbar"},prefix,count,h("button",{class:"btn",onclick:()=>load()},"Refresh"),resource.can_write?h("button",{class:"btn primary",onclick:()=>edit()},bucket?"+ Upload object":"+ Add entry"):null),feedback,content,more);
  let timer;prefix.oninput=()=>{clearTimeout(timer);timer=setTimeout(()=>load(),200);};
  function syncPath(){
    if(!bucket)return;
    path.replaceChildren(h("button",{class:"text-button",onclick:()=>navigate(""),"aria-current":!folder?"page":null},"All objects"));
    let target="";
    for(const part of folder.split("/").slice(0,-1)){
      target+=part+"/";const destination=target;
      path.append(h("span",{class:"hint","aria-hidden":"true"},"/"),h("button",{class:"text-button",onclick:()=>navigate(destination),"aria-current":destination===folder?"page":null},part||"(empty name)"));
    }
    folderView.setAttribute("aria-pressed",String(!flat));flatView.setAttribute("aria-pressed",String(flat));
    folderView.classList.toggle("primary",!flat);flatView.classList.toggle("primary",flat);
    prefix.placeholder=flat?"Filter by key prefix…":"Filter names in this folder…";
  }
  function navigate(destination){
    folder=destination;prefix.value="";const params=new URLSearchParams();if(folder)params.set("prefix",folder);if(flat)params.set("view","flat");
    history.pushState(null,"",`#/resources/${resource.kind}/${resource.id}/data${params.size?"?"+params.toString():""}`);
    syncPath();load();
  }
  function setView(value){flat=value;navigate(folder);}
  async function load(append=false){
    const version=++requestVersion;feedback.replaceChildren();if(!append)resourceLoading(content);
    try{
      const page=await call({action:"list",prefix:folder+prefix.value,...(bucket?{delimiter:flat?"":"/"}:{}),limit:50,cursor:append?cursor:null});
      if(version!==requestVersion)return;
      items=append?[...items,...page.items]:page.items;
      folders=bucket?[...new Set(append?[...folders,...page.folders]:page.folders||[])]:[];
      cursor=page.cursor;more.hidden=!page.has_more;
      count.textContent=bucket?[folders.length?`${folders.length} folder${folders.length===1?"":"s"}`:"",items.length?`${items.length} file${items.length===1?"":"s"}`:""].filter(Boolean).join(" · ")||"0 items":`${items.length} entries`;
      if(page.has_more)count.textContent+=" +";
      const rows=folders.sort().map(directory=>h("tr",{class:"directory-row"},h("td",{},h("button",{class:"text-button directory-entry","aria-label":`Open folder ${directory.slice(folder.length)}`,onclick:()=>navigate(directory)},h("span",{class:"directory-icon","aria-hidden":"true"}),directory.slice(folder.length))),h("td",{class:"hint"},"Folder"),h("td",{class:"hint"},"—"),h("td",{})));
      rows.push(...items.map(item=>h("tr",{},
        h("td",{class:"mono"},h("button",{class:"text-button",onclick:()=>inspect(item.key||item.name)},bucket?item.key.slice(folder.length)||"(folder marker)":item.name)),
        h("td",{},bucket?`${item.size.toLocaleString()} B`:item.expiration?new Date(item.expiration*1000).toLocaleString():"Never"),
        h("td",{class:"hint"},bucket?new Date(item.uploaded*1000).toLocaleString():JSON.stringify(item.metadata||{})),
        h("td",{},resource.can_write?h("button",{class:"btn small danger",onclick:()=>remove(item.key||item.name)},"Delete"):null))));
      content.replaceChildren(rows.length?platformRows([bucket?"Name":"Key",bucket?"Size":"Expiration",bucket?"Uploaded":"Metadata",""],rows):platformEmpty(prefix.value?"No matching items":bucket?"This folder is empty":"No entries yet",bucket?"Upload an object here, or use the breadcrumbs to browse another folder.":"Store configuration, lookup values, and metadata with optional expiration."));
    }catch(ex){if(version===requestVersion)resourceError(content,ex);}
  }
  syncPath();
  async function remove(key){if(!await modal(`Delete ${bucket?"object":"entry"}?`,key,"Delete",true))return;try{await call({action:"delete",args:{key}});await load();}catch(ex){resourceError(feedback,ex);}}
  async function inspect(key){try{const result=await call({action:"get",args:{key}});if(bucket&&!result.object)throw new Error("This object no longer exists.");const text=base64Text(result.body_base64);
    const metadata=bucket?result.object:result.metadata;const value=h("div",{},h("pre",{class:"value-preview"},text===null?"Binary content · download to inspect":text),h("h3",{},"Metadata"),h("pre",{class:"value-preview"},JSON.stringify(metadata||{},null,2)),h("div",{class:"actions"},h("button",{type:"button",class:"btn",onclick:()=>downloadBytes(key.split("/").at(-1)||"object",result.body_base64)},"Download")));
    configurationDialog(key,bucket?`${result.object.size.toLocaleString()} bytes · ${result.object.etag}`:"KV entry",value,resource.can_write&&text!==null?"Edit value":"Done",async()=>{if(resource.can_write&&text!==null)setTimeout(()=>edit(key,text,metadata),0);});
  }catch(ex){resourceError(feedback,ex);}}
  function edit(existing="",text="",metadata={}){
    const key=configurationField("Key",existing||(bucket?folder:""),{placeholder:bucket?"evidence/report.json":"indicator:example",maxlength:1024});
    const value=configurationField("Value",text,{multiline:true,optional:true});const file=h("input",{type:"file","aria-label":"Choose object file",onchange:()=>{if(!existing&&(!key.input.value||key.input.value===folder)&&file.files[0])key.input.value=folder+file.files[0].name;}});
    const meta=configurationField("Metadata (JSON)",JSON.stringify(bucket?(metadata?.custom_metadata||{}):metadata||{},null,2),{multiline:true});
    const ttl=configurationField("Expires after (seconds)","",{type:"number",min:60,optional:true});
    const fields=h("div",{},key.node,bucket&&!existing?h("label",{class:"setting-field"},"File (up to 1 MiB)",file):value.node,meta.node,!bucket?ttl.node:null);
    configurationDialog(existing?"Edit value":bucket?"Upload object":"Add entry","Changes are immediately visible to every attached application.",fields,existing?"Save changes":bucket?"Upload":"Save entry",async()=>{
      const args={key:key.input.value};let body=textBase64(value.input.value);
      if(bucket&&!existing){const selected=file.files[0];if(!selected)throw new Error("Choose a file to upload.");if(selected.size>1024*1024)throw new Error("Files must be 1 MiB or smaller in the console.");body=binaryBase64(new Uint8Array(await selected.arrayBuffer()));args.http_metadata={content_type:selected.type||"application/octet-stream"};}
      if(bucket){args.custom_metadata=JSON.parse(meta.input.value);if(existing&&metadata?.http_metadata)args.http_metadata=metadata.http_metadata;}
      else{args.metadata=JSON.parse(meta.input.value);if(ttl.input.value)args.expiration_ttl=Number(ttl.input.value);}
      await call({action:"put",args,body_base64:body});await load();
    });
  }
  await load();
}

async function queueExplorer(resource,body) {
  const content=h("div"),feedback=h("div",{role:"status"}),count=h("span",{class:"hint",role:"status"});let cursor=null,items=[];
  const more=h("button",{class:"btn",hidden:true,onclick:()=>load(true)},"Load more");const call=fields=>resourceCall("explorer",{id:resource.id,...fields});
  body.append(h("div",{class:"explorer-toolbar"},count,h("button",{class:"btn",onclick:()=>load()},"Refresh"),resource.can_write?h("button",{class:"btn primary",onclick:publish},"+ Publish message"):null),feedback,content,more);
  async function load(append=false){if(!append)resourceLoading(content);try{const page=await call({action:"list",limit:50,cursor:append?cursor:null});items=append?[...items,...page.items]:page.items;cursor=page.cursor;more.hidden=!page.has_more;count.textContent=`${items.length}${page.has_more?"+":""} messages`;
    content.replaceChildren(items.length?platformRows(["Message","State","Attempts","Created",""],items.map(item=>h("tr",{},h("td",{class:"mono"},h("button",{class:"text-button",onclick:()=>inspect(item)},item.id)),h("td",{},badge(item.in_flight?"In flight":item.visible_at>Date.now()/1000?"Delayed":"Ready",item.in_flight?"building":"ready")),h("td",{},item.attempts),h("td",{},new Date(item.created_at*1000).toLocaleString()),h("td",{},resource.can_write?h("button",{class:"btn small danger",disabled:item.in_flight,onclick:()=>remove(item.id)},"Delete"):null)))):platformEmpty("The queue is empty","Messages will appear here when a producer publishes work. One consumer application owns delivery."));
  }catch(ex){resourceError(content,ex);}}
  async function remove(id){if(!await modal("Delete message?","This permanently removes the message without delivering it.","Delete",true))return;try{await call({action:"delete",id:resource.id,message_id:id});await load();}catch(ex){resourceError(feedback,ex);}}
  function inspect(item){const content=h("div",{},h("pre",{class:"value-preview"},base64Text(item.body_base64)??"Binary message"),h("div",{class:"hint"},`Content type: ${item.content_type}`));
    configurationDialog("Queue message",item.id,content,resource.can_write&&!item.in_flight&&item.origin_queue?"Replay dead letter":"Done",async()=>{if(resource.can_write&&!item.in_flight&&item.origin_queue){await call({action:"replay",message_id:item.id});await load();}});
  }
  function publish(){const type=configurationField("Content type","json",{choices:["json","text"]});const value=configurationField("Message","{}",{multiline:true});const delay=configurationField("Delay (seconds)","0",{type:"number",min:0,max:43200});
    configurationDialog("Publish message","Delivery is at least once. Consumers should handle duplicate messages safely.",h("div",{},type.node,value.node,delay.node),"Publish",async()=>{if(type.input.value==="json")JSON.parse(value.input.value);await call({action:"publish",content_type:type.input.value,body_base64:textBase64(value.input.value),delay_seconds:Number(delay.input.value)});await load();});
  }
  await load();
}

async function resourceBindings(resource,body) {
  const feedback=h("div",{role:"status"});
  body.append(h("div",{class:"explorer-section-head"},h("div",{},h("h2",{},"Application bindings"),h("p",{class:"hint"},"A local binding name connects an application to this shared resource.")),resource.can_admin?h("button",{class:"btn primary",onclick:attach},"+ Attach application"):null),feedback,
    resource.bindings.length?platformRows(["Application","Binding","Runtime access",""],resource.bindings.map(b=>h("tr",{},h("td",{},h("a",{href:`#/app/${b.app}/resources`},b.app)),h("td",{class:"mono"},b.alias),h("td",{},b.mode==="read"?"Read only":"Read & write"),h("td",{},!b.alias.startsWith("@")&&resource.can_admin?h("button",{class:"btn small danger",onclick:()=>detach(b)},"Detach"):null)))):platformEmpty("No applications attached","This resource retains its data even when no application uses it."));
  async function follow(result,progress){const job=await followJob(result.job,line=>{progress.textContent=line;},()=>!progress.isConnected);if(!job?.ok)throw new Error(job?.error||"Deployment failed");await refresh();}
  function attach(){const choices=apps().filter(a=>canApp(a,"settings")).map(a=>a.name);if(!choices.length){resourceError(feedback,new Error("Deploy an application before adding a binding."));return;}
    const app=configurationField("Application",choices[0],{choices});const alias=configurationField("Binding name","",{placeholder:resource.kind==="database"?"DB":resource.kind==="bucket"?"FILES":resource.kind==="queue"?"JOBS":"KV"});const mode=configurationField("Application access","write",{choices:["write","read"]});
    configurationDialog("Attach application","This deploys a new application version. Other applications keep their existing bindings.",h("div",{},app.node,alias.node,mode.node),"Attach and deploy",async progress=>{const selected=apps().find(a=>a.name===app.input.value);const result=await resourceCall("catalog",{action:"bind",id:resource.id,app:selected.name,version:selected.version,binding:alias.input.value,mode:mode.input.value});await follow(result,progress);setTimeout(()=>viewResource(resource.id,"bindings"),0);});
  }
  async function detach(binding){configurationDialog("Detach application",`${binding.app} will no longer have env.${binding.alias}. Resource data will be retained.`,h("p",{},"Update application code before removing a binding it uses."),"Detach and deploy",async progress=>{const app=apps().find(a=>a.name===binding.app);const result=await resourceCall("catalog",{action:"detach",id:resource.id,app:app.name,version:app.version,binding:binding.alias});await follow(result,progress);setTimeout(()=>viewResource(resource.id,"bindings"),0);});}
}

function resourceSettings(resource,body) {
  const feedback=h("div",{role:"status"});body.append(feedback,h("section",{class:"explorer-panel"},h("div",{class:"explorer-section-head"},h("h2",{},"Resource details"),resource.can_admin?h("div",{class:"actions"},resource.kind==="database"?h("button",{class:"btn small",onclick:transfer},"Transfer migrations"):null,h("button",{class:"btn small",onclick:rename},"Rename")):null),h("dl",{class:"kv"},h("dt",{},"Name"),h("dd",{},resource.name),h("dt",{},"ID"),h("dd",{class:"mono"},resource.id),h("dt",{},"Created"),h("dd",{},new Date(resource.created_at*1000).toLocaleString()),resource.kind==="database"?h("dt",{},"Migration owner"):null,resource.kind==="database"?h("dd",{},resource.migration_owner||"Not assigned"):null)));
  if(!resource.can_admin){body.append(h("p",{class:"hint"},"An administrator manages access to this resource."));return;}
  body.append(h("section",{class:"explorer-panel"},h("div",{class:"explorer-section-head"},h("h2",{},"Access grants"),h("button",{class:"btn small",onclick:grant},"+ Add grant")),platformRows(["Principal","Access",""],(resource.grants||[]).map(g=>h("tr",{},h("td",{class:"mono"},g.principal),h("td",{},g.mode),h("td",{},h("button",{class:"btn small danger",onclick:()=>revoke(g)},"Revoke")))))),
    h("section",{class:"explorer-panel"},h("div",{class:"explorer-section-head"},h("div",{},h("h2",{},"Retire resource"),h("p",{class:"hint"},"Detach every application first. Stored data is retained for recovery; the retired identity cannot be attached again.")),h("button",{class:"btn danger",disabled:resource.bindings.length>0,onclick:retire},"Retire resource"))));
  function transfer(){const choices=(resource.grants||[]).filter(g=>g.principal.startsWith("app:")&&["write","admin"].includes(g.mode)).map(g=>g.principal.slice(4));if(!choices.length){resourceError(feedback,new Error("Grant an application write access before transferring migrations."));return;}
    const app=configurationField("New migration owner",resource.migration_owner||choices[0],{choices});configurationDialog("Transfer migration authority","Remove the previous application's migrations directory from its deployed configuration first. Other bindings keep their runtime access.",app.node,"Transfer authority",async()=>{await resourceCall("catalog",{action:"migration_owner",id:resource.id,app:app.input.value});setTimeout(()=>viewResource(resource.id,"settings"),0);});
  }
  function rename(){const name=configurationField("Name",resource.name,{maxlength:128});configurationDialog("Rename resource","The immutable ID and application bindings stay the same.",name.node,"Save name",async()=>{await resourceCall("catalog",{action:"rename",id:resource.id,name:name.input.value});setTimeout(()=>viewResource(resource.id,"settings"),0);});}
  function grant(){const principal=configurationField("Principal","",{placeholder:"app:reporting or user:42"});const mode=configurationField("Access","read",{choices:["read","write","attach","admin"]});configurationDialog("Grant resource access","Application grants control runtime access. User grants control explorers and attaching new bindings.",h("div",{},principal.node,mode.node),"Save grant",async()=>{await resourceCall("catalog",{action:"grant",id:resource.id,principal:principal.input.value,mode:mode.input.value});setTimeout(()=>viewResource(resource.id,"settings"),0);});}
  async function revoke(grant){if(!await modal("Revoke access?",`${grant.principal} will lose ${grant.mode} access.`,"Revoke",true))return;try{await resourceCall("catalog",{action:"grant",id:resource.id,principal:grant.principal,mode:null});await viewResource(resource.id,"settings");}catch(ex){resourceError(feedback,ex);}}
  async function retire(){if(!await modal("Retire resource?","Stored data will be retained, but this resource identity will leave the active catalog.","Retire",true))return;try{await resourceCall("catalog",{action:"retire",id:resource.id});location.hash=`#/resources/${resource.kind}`;}catch(ex){resourceError(feedback,ex);}}
}


async function tabBoundResources(app,body) {
  const content=h("div"),feedback=h("div",{role:"status"});let items=[],cursor=null;
  const more=h("button",{class:"btn",hidden:true,onclick:()=>load(true)},"Load more");
  body.append(h("div",{class:"explorer-section-head"},h("div",{},h("h2",{},"Resource bindings"),h("p",{class:"hint"},"Each binding points to a resource that can be shared with other applications.")),h("a",{class:"btn",href:"#/resources"},"Browse workspace resources →")),feedback,content,more);
  async function load(append=false){try{const page=await resourceCall("catalog",{app:app.name,limit:50,cursor:append?cursor:null});items=append?[...items,...page.items]:page.items;cursor=page.cursor;more.hidden=!page.has_more;
    const rows=items.flatMap(r=>r.bindings.filter(b=>b.app===app.name).map(b=>h("tr",{},h("td",{class:"mono"},b.alias),h("td",{},resourceTypes[r.kind][1]),h("td",{},h("a",{href:`#/resources/${r.kind}/${r.id}`},r.name)),h("td",{},h("a",{class:"btn small",href:`#/resources/${r.kind}/${r.id}/bindings`},"Manage binding")))));
    content.replaceChildren(rows.length?platformRows(["Binding","Type","Resource",""],rows):platformEmpty("No resource bindings","Create a workspace resource, then attach this application from its Bindings tab."));
  }catch(ex){resourceError(feedback,ex);}}
  await load();
}
