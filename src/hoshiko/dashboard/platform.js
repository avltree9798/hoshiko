"use strict";

async function platformCall(feature, app, payload = {}) {
  return apiJson("POST", `/platform/${feature}`, {json:{payload:{app:app.name,...payload}}});
}
function binaryBase64(bytes) {
  let value=""; for (const byte of bytes) value+=String.fromCharCode(byte); return btoa(value);
}
function textBase64(value) { return binaryBase64(new TextEncoder().encode(value)); }
function base64Bytes(value) { return Uint8Array.from(atob(value || ""), c=>c.charCodeAt(0)); }
function base64Text(value) { try { return new TextDecoder("utf-8",{fatal:true}).decode(base64Bytes(value)); } catch { return null; } }
function downloadBytes(name, value, type="application/octet-stream") {
  const url=URL.createObjectURL(new Blob([base64Bytes(value)],{type}));
  const link=h("a",{href:url,download:name});document.body.append(link);link.click();link.remove();setTimeout(()=>URL.revokeObjectURL(url),1000);
}
function platformFeedback(node, error) { node.replaceChildren(errorBox(error)); }
function platformEmpty(title, text) { return h("div",{class:"platform-empty"},h("span",{class:"empty-symbol","aria-hidden":true},"◇"),h("h3",{},title),h("p",{class:"hint"},text)); }
function platformRows(headers, rows) {
  return h("div",{class:"scroll platform-table"},h("table",{},h("thead",{},h("tr",{},headers.map(label=>h("th",{},label)))),h("tbody",{},rows)));
}

async function tabStorage(app, body) {
  const choices=[...Object.keys(app.bindings.stores).map(binding=>({kind:"store",binding})),...Object.keys(app.bindings.buckets).map(binding=>({kind:"bucket",binding}))];
  if(!choices.length){body.append(platformEmpty("No storage bindings","Add a store or bucket in Settings to browse its contents."));return;}
  const select=h("select",{"aria-label":"Storage binding",onchange:()=>load()},choices.map((v,i)=>h("option",{value:i},`${v.kind==="store"?"Store":"Bucket"} · ${v.binding}`)));
  const prefix=h("input",{type:"search",placeholder:"Filter by key prefix…","aria-label":"Key prefix"});
  const content=h("div");const feedback=h("div",{role:"status"});let cursor=null;let rows=[];
  const next=h("button",{class:"btn small",hidden:true,onclick:()=>load(cursor,true)},"Load more");
  const selected=()=>choices[Number(select.value)];
  async function request(action,args={},extra={}){return platformCall("resources",app,{...selected(),action,args,...extra});}
  async function load(after=null,append=false){
    feedback.replaceChildren();content.setAttribute("aria-busy","true");
    try{const result=await request("list",{prefix:prefix.value,limit:50,cursor:after});rows=append?[...rows,...result.items]:result.items;cursor=result.cursor;next.hidden=!result.has_more;
      content.replaceChildren(rows.length?platformRows(["Key","Details",""],rows.map(item=>h("tr",{},h("td",{class:"mono"},h("button",{class:"text-button",onclick:()=>inspect(item)},item.name||item.key)),
        h("td",{class:"hint"},selected().kind==="store"?(item.expiration?`Expires ${new Date(item.expiration*1000).toLocaleString()}`:"No expiry"):`${item.size.toLocaleString()} bytes`),
        h("td",{},h("div",{class:"table-actions"},h("button",{class:"btn small",onclick:()=>inspect(item)},"Open"),h("button",{class:"btn small danger",disabled:!canApp(app,"storage"),onclick:()=>remove(item.name||item.key)},"Delete")))))):platformEmpty("No matching items","Add a key or upload a file to this binding."));
    }catch(ex){platformFeedback(feedback,ex);}finally{content.removeAttribute("aria-busy");}}
  function remove(key){configurationDialog(`Delete ${key}?`,"This removes the item from the live storage binding.",h("p",{},"Application code will no longer find this key."),"Delete",async()=>{await request("delete",{key});await load();});}
  async function inspect(item){try{const key=item.name||item.key;const result=await request("get",{key});const text=base64Text(result.body_base64);
    configurationDialog(key,selected().kind==="bucket"?"Object details":"Stored value",h("div",{},
      h("pre",{class:"value-preview"},text===null?"Binary content · download to inspect":text),
      result.metadata?h("dl",{class:"kv"},Object.entries(result.metadata).flatMap(([k,v])=>[h("dt",{},k),h("dd",{},String(v))])):null,
      h("div",{class:"actions"},h("button",{type:"button",class:"btn",onclick:()=>downloadBytes(key,result.body_base64)},"Download"),
      h("button",{type:"button",class:"btn",disabled:!canApp(app,"storage"),onclick:()=>{document.querySelector("dialog[open]")?.close();edit(key,result.body_base64,result);}},"Edit value"))),"Done",async()=>{});
  }catch(ex){platformFeedback(feedback,ex);}}
  function edit(key="",existing="",details={}){
    const object=selected().kind==="bucket";const keyField=configurationField("Key",key,{readonly:!!key});
    const value=configurationField("Value",base64Text(existing)||"",{multiline:true,optional:true});
    const ttl=configurationField("Expiry in seconds (optional)",details.expiration?Math.max(60,Math.ceil(details.expiration-Date.now()/1000)):"",{type:"number",min:60,optional:true});
    const metadata=configurationField("Metadata (JSON)",JSON.stringify(details.metadata||details.object?.custom_metadata||{},null,2),{multiline:true});
    const mime=configurationField("Content type",details.object?.http_metadata?.content_type||"application/octet-stream",{optional:true});
    const file=h("input",{type:"file","aria-label":"Upload file",onchange:()=>{if(file.files[0]&&!keyField.input.value)keyField.input.value=file.files[0].name;}});
    configurationDialog(key?"Edit stored item":object?"Upload object":"Add key",object?"Upload a file or enter text content.":"Values can be text or binary. Existing values are replaced.",
      h("div",{},keyField.node,value.node,h("label",{class:"setting-field"},"File (optional)",file),object?mime.node:ttl.node,metadata.node),"Save item",async()=>{
        const bytes=file.files[0]?binaryBase64(new Uint8Array(await file.files[0].arrayBuffer())):base64Text(existing)===null&&!value.input.value?existing:textBase64(value.input.value);
        const args={key:keyField.input.value,...(object?{custom_metadata:JSON.parse(metadata.input.value),http_metadata:{content_type:mime.input.value||"application/octet-stream"}}:{metadata:JSON.parse(metadata.input.value),...(ttl.input.value?{expiration_ttl:Number(ttl.input.value)}:{})})};
        await request("put",args,{body_base64:bytes});await load();
      });
  }
  body.append(h("div",{class:"platform-toolbar"},h("div",{class:"actions"},select,prefix,h("button",{class:"btn",onclick:()=>load()},"Search")),h("button",{class:"btn primary",disabled:!canApp(app,"storage"),onclick:()=>edit()},"+ Add item")),content,next,feedback);
  await load();
}

async function tabQueues(app, body) {
  const queues=[...new Set([...(app.queues||[]),...Object.values(app.bindings.queues),...(app.dead_letter_queues||[])])];
  if(!queues.length){body.append(platformEmpty("No queues configured","Add a queue producer or consumer in Settings."));return;}
  const select=h("select",{"aria-label":"Queue",onchange:()=>load()},queues.map(name=>h("option",{value:name},name)));
  const content=h("div"),feedback=h("div");let cursor=null,items=[];
  const next=h("button",{class:"btn small",hidden:true,onclick:()=>load(cursor,true)},"Load more");
  const request=(action,extra={})=>platformCall("queues",app,{queue:select.value,action,...extra});
  async function load(after=null,append=false){try{const result=await request("list",{limit:50,cursor:after});items=append?[...items,...result.items]:result.items;cursor=result.cursor;next.hidden=!result.has_more;
    content.replaceChildren(items.length?platformRows(["Message","Attempts","State",""],items.map(item=>h("tr",{},
      h("td",{},h("div",{class:"mono"},item.id),h("pre",{class:"message-preview"},base64Text(item.body_base64)??"Binary message")),
      h("td",{},item.attempts),h("td",{},badge(item.in_flight?"In flight":item.visible_at*1000>Date.now()?"Delayed":"Ready",item.in_flight?"building":"active")),
      h("td",{},h("div",{class:"table-actions"},(app.dead_letter_queues||[]).includes(select.value)?h("button",{class:"btn small",disabled:item.in_flight||!canApp(app,"queues"),onclick:()=>mutate("replay",item.id)},"Replay"):null,
        h("button",{class:"btn small danger",disabled:item.in_flight||!canApp(app,"queues"),onclick:()=>mutate("delete",item.id)},"Delete")))))):platformEmpty("This queue is empty","Published messages appear here until a consumer handles them."));
  }catch(ex){platformFeedback(feedback,ex);}}
  function mutate(action,id){configurationDialog(`${action==="replay"?"Replay":"Delete"} message?`,action==="replay"?"Move this message back to its consumer queue.":"Remove this message permanently.",h("code",{},id),action==="replay"?"Replay":"Delete",async()=>{await request(action,{id});await load();});}
  function publish(){const content=configurationField("Message body","{}",{multiline:true});const type=configurationField("Content type","json",{choices:["json","text","bytes"]});const delay=configurationField("Delay in seconds",0,{type:"number",min:0,max:43200});
    configurationDialog("Publish message",`Send a message to ${select.value}. Consumers may process it immediately.`,h("div",{},content.node,type.node,delay.node),"Publish",async()=>{await request("publish",{body_base64:textBase64(content.input.value),content_type:type.input.value,delay_seconds:Number(delay.input.value)});await load();});}
  body.append(h("div",{class:"platform-toolbar"},h("div",{class:"actions"},select,h("button",{class:"btn",onclick:()=>load()},"↻ Refresh")),h("button",{class:"btn primary",disabled:!canApp(app,"queues"),onclick:publish},"+ Publish message")),content,next,feedback);await load();
}

function tabPlayground(app, body) {
  const method=h("select",{"aria-label":"HTTP method"},["GET","POST","PUT","PATCH","DELETE","HEAD","OPTIONS"].map(v=>h("option",{value:v},v)));
  const path=h("input",{type:"text",value:"/",required:true,"aria-label":"Request path"});
  const headers=configurationField("Headers (one Name: value per line)","",{multiline:true,optional:true});
  const requestBody=configurationField("Request body","",{multiline:true,optional:true});
  const result=h("div",{"aria-live":"polite"});
  const send=h("button",{class:"btn primary",type:"submit"},"Send request →");
  const form=h("form",{onsubmit:async event=>{event.preventDefault();send.disabled=true;try{
    const pairs=headers.input.value.split("\n").filter(v=>v.trim()).map(line=>{const colon=line.indexOf(":");if(colon<1)throw new Error("Headers must use Name: value.");return[line.slice(0,colon).trim(),line.slice(colon+1).trim()];});
    const response=await platformCall("playground",app,{method:method.value,path:path.value,headers:pairs,body_base64:textBase64(requestBody.input.value)});
    result.replaceChildren(h("div",{class:"response-summary"},badge(String(response.status),response.status<400?"active":"failed"),h("span",{class:"hint"},`${response.duration_ms} ms`),h("code",{},response.request_id)),
      h("details",{},h("summary",{},"Response headers"),h("pre",{class:"value-preview"},response.headers.map(([k,v])=>`${k}: ${v}`).join("\n"))),
      h("pre",{class:"value-preview response-body"},base64Text(response.body_base64)??"Binary response"));
  }catch(ex){platformFeedback(result,ex);}finally{send.disabled=false;}}},
    h("div",{class:"request-bar"},method,path,send),h("p",{class:"hint"},"Runs against this application's active deployment. Requests can change live data. Your dashboard credentials are never forwarded."),headers.node,requestBody.node);
  body.append(h("div",{class:"playground-layout"},h("section",{class:"panel"},h("h2",{},"Request"),form),h("section",{class:"panel"},h("h2",{},"Response"),result)));
}

function tabResources(app,body) {
  const content=h('div');
  const choices=[['Bindings',tabBoundResources],['Response cache',tabCache],...(canApp(app,'invoke')?[['Kura RPC',tabRpc]]:[])];
  const nav=h('div',{class:'resource-navigation','aria-label':'Resource views'});
  for(const [label,render] of choices) {
    const button=h('button',{class:'btn',onclick:()=>{for(const child of nav.children)child.classList.remove('primary');button.classList.add('primary');content.replaceChildren();render(app,content);}},label);
    nav.append(button);
  }
  body.append(nav,content);nav.firstChild.click();
}
async function tabCache(app,body) {
  const name=configurationField('Cache name','default');const list=h('div');const feedback=h('div');let cursor=null;
  const more=h('button',{class:'btn small',onclick:()=>load(true)},'Load more');
  async function load(append=false){try{const page=await platformCall('cache',app,{name:name.input.value,action:'list',...(append?{cursor}:{} )});if(!append)list.replaceChildren();
    for(const item of page.items)list.append(h('div',{class:'resource-record'},h('div',{},h('code',{},item.url),h('p',{class:'hint'},`${item.size.toLocaleString()} bytes · expires ${new Date(item.expires*1000).toLocaleString()}`)),h('button',{class:'btn small danger',disabled:!canApp(app,'storage'),onclick:()=>remove(item.url)},'Delete')));
    if(!page.items.length&&!append)list.append(platformEmpty('No cached responses','Cache public GET responses with env.caches.default.put().'));
    cursor=page.cursor;more.hidden=!page.has_more;
  }catch(ex){platformFeedback(feedback,ex);}}
  function remove(url){configurationDialog(url?'Delete cached response?':'Purge this cache?', 'Future requests will need to recreate these cached responses.',h('p',{},url||name.input.value),'Delete',async()=>{await platformCall('cache',app,{name:name.input.value,action:url?'delete':'purge',url});await load();});}
  body.append(h('section',{class:'panel'},h('div',{class:'section-head'},h('div',{},h('h2',{},'Response cache'),h('p',{class:'hint'},'Public responses, scoped to this application.')),h('button',{class:'btn danger',disabled:!canApp(app,'storage'),onclick:()=>remove()},'Purge cache')),h('form',{class:'platform-toolbar',onsubmit:e=>{e.preventDefault();load();}},name.node,h('button',{class:'btn',type:'submit'},'Inspect cache')),feedback,list,more));await load();
}
async function tabRpc(app,body) {
  const bindings=Object.keys(app.bindings?.kura||{});
  if(!bindings.length){body.append(platformEmpty('No Kura bindings','Add a Kura binding in Settings to inspect its public RPC methods.'));return;}
  const binding=configurationField('Binding',bindings[0],{choices:bindings});const name=configurationField('Object name','default');const result=h('div');
  async function inspect(){try{const response=await platformCall('rpc',app,{binding:binding.input.value,name:name.input.value,method:'__describe__'});
    const methods=Array.isArray(response.result)?response.result:(response.result.methods||[]);
    result.replaceChildren(...methods.map(method=>h('div',{class:'resource-record'},h('code',{},method),h('button',{class:'btn small',onclick:()=>invoke(method)},'Invoke'))));
    if(!methods.length)result.append(platformEmpty('No public methods','Decorate a method with @rpc to expose it.'));
  }catch(ex){platformFeedback(result,ex);}}
  function invoke(method){const args=configurationField('Positional arguments (JSON array)','[]',{multiline:true});const kwargs=configurationField('Named arguments (JSON object)','{}',{multiline:true});const output=h('pre',{class:'value-preview'});
    configurationDialog(`Invoke ${method}`,'Calls this live object. Successful changes commit; failed calls roll back.',h('div',{},args.node,kwargs.node),'Invoke',async()=>{const response=await platformCall('rpc',app,{binding:binding.input.value,name:name.input.value,method,args:JSON.parse(args.input.value),kwargs:JSON.parse(kwargs.input.value)});result.prepend(h('pre',{class:'value-preview'},JSON.stringify({method,result:response.result},null,2)));});}
  body.append(h('section',{class:'panel'},h('h2',{},'Kura RPC'),h('p',{class:'hint'},'Inspect explicitly exposed methods on a named stateful object.'),h('form',{class:'platform-toolbar',onsubmit:e=>{e.preventDefault();inspect();}},binding.node,name.node,h('button',{class:'btn primary',type:'submit'},'Inspect object')),result));
}
async function tabPreviews(app,body) {
  const list=h('div');const feedback=h('div');
  async function load(){try{const page=await platformCall('previews',app,{action:'list'});list.replaceChildren(...page.items.map(item=>h('div',{class:'resource-record'},h('div',{},h('strong',{},item.name),h('p',{class:'hint'},`${item.app} · ${item.status}${item.version?' · v'+item.version:''}`)),h('div',{class:'actions'},item.url?h('a',{class:'btn small',href:item.url,target:'_blank',rel:'noopener'},'Visit ↗'):null,h('a',{class:'btn small',href:`#/app/${encodeURIComponent(item.app)}/config`},'Settings'),h('button',{class:'btn small danger',onclick:()=>remove(item)},'Remove')))));
    if(!page.items.length)list.append(platformEmpty('A space to try your next change','Preview deployments receive separate storage and queues. Production secrets and service links are excluded.'));
  }catch(ex){platformFeedback(feedback,ex);}}
  function create(){const name=configurationField('Preview name','',{placeholder:'new-checkout',pattern:String.raw`[a-z0-9][a-z0-9\-]{0,31}`});
    configurationDialog('Create preview','Deploy a copy of the active source with isolated resource namespaces.',name.node,'Create preview',async progress=>{const snapshot=await getConfiguration(app);const {job}=await platformCall('previews',app,{action:'create',name:name.input.value,version:snapshot.version});const result=await followJob(job,message=>progress.textContent=message,()=>false);if(!result.ok)throw new Error(result.error||'Preview deployment failed');await refresh();await load();});}
  function remove(item){configurationDialog(`Remove ${item.name}?`,'Stops the preview deployment. Stored data is retained on this server.',h('p',{},item.app),'Remove preview',async()=>{await platformCall('previews',app,{action:'delete',name:item.name});await refresh();await load();});}
  body.append(h('section',{class:'panel'},h('div',{class:'section-head'},h('div',{},h('h2',{},'Preview environments'),h('p',{class:'hint'},'Independent URLs and configuration for experiments.')),h('button',{class:'btn primary',onclick:create},'+ Create preview')),feedback,list));await load();
}
async function tabWorkflows(app,body) {
  const snapshot=await getConfiguration(app);const names=Object.keys(snapshot.configuration.workflows||{});
  if(!names.length){body.append(platformEmpty('Build work that survives a restart','Add a workflow class in Settings. Named steps persist their results, retries, and sleep deadlines.'));return;}
  const binding=configurationField('Workflow',names[0],{choices:names});const list=h('div');const feedback=h('div');let cursor=null;
  const more=h('button',{class:'btn small',onclick:()=>load(true)},'Load more');
  const call=payload=>platformCall('workflows',app,{binding:binding.input.value,...payload});
  async function load(append=false){try{const page=await call({action:'list',...(append?{cursor}:{} )});if(!append)list.replaceChildren();
    for(const run of page.items)list.append(h('div',{class:'resource-record'},h('div',{},h('code',{},run.id),h('p',{class:'hint'},`Attempt ${run.attempt} · ${new Date(run.updated_at*1000).toLocaleString()}`)),h('div',{class:'actions'},badge(run.status,run.status==='completed'?'active':run.status==='failed'?'failed':'building'),h('button',{class:'btn small',onclick:()=>inspect(run.id)},'Inspect'))));
    if(!page.items.length&&!append)list.append(platformEmpty('No runs yet','Start a run here or call env.YOUR_WORKFLOW.create(id, params) from application code.'));cursor=page.cursor;more.hidden=!page.has_more;
  }catch(ex){platformFeedback(feedback,ex);}}
  async function inspect(id){try{const detail=await call({action:'get',id});const run=detail.run;const output=h('div',{},h('p',{},`Status: ${run.status} · version ${run.version}`),run.error?h('div',{class:'error'},run.error):null,h('h3',{},'Steps'),...detail.steps.map(step=>h('div',{class:'workflow-step'},h('strong',{},step.name),h('span',{class:'hint'},`${step.kind} · ${step.status} · ${step.attempts} attempts`),step.result!==null?h('pre',{class:'value-preview'},JSON.stringify(step.result,null,2)):null)),h('h3',{},'Parameters'),h('pre',{class:'value-preview'},JSON.stringify(run.params,null,2)),h('h3',{},'Result'),h('pre',{class:'value-preview'},JSON.stringify(run.result,null,2)));
    const retry=['failed','blocked'].includes(run.status);configurationDialog(`Run ${id}`,'Completed steps are reused. A resumed run can repeat external side effects in an unfinished step.',output,retry?'Resume run':['completed','cancelled'].includes(run.status)?'Done':'Cancel run',async()=>{if(retry||!['completed','cancelled'].includes(run.status))await call({action:retry?'retry':'cancel',id});await load();});
  }catch(ex){platformFeedback(feedback,ex);}}
  function create(){const id=configurationField('Run ID','',{placeholder:'order-123'});const params=configurationField('Parameters (JSON)','{}',{multiline:true});configurationDialog('Start workflow','Run IDs make creation idempotent. Reusing an ID requires identical parameters.',h('div',{},id.node,params.node),'Start run',async()=>{await call({action:'create',id:id.input.value,params:JSON.parse(params.input.value)});await load();});}
  binding.input.onchange=()=>load();body.append(h('section',{class:'panel'},h('div',{class:'section-head'},h('div',{},h('h2',{},'Workflows'),h('p',{class:'hint'},'Durable execution with a visible history for every step.')),h('div',{class:'actions'},h('button',{class:'btn',onclick:()=>load()},'Refresh'),h('button',{class:'btn primary',onclick:create},'+ Start run'))),binding.node,feedback,list,more));await load();
}
