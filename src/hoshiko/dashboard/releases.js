"use strict";

const releaseBusy=new Set(["building","checking","promoting","rolling_back"]);
const releaseLabels={draft:"Draft",building:"Building",ready:"Ready for checks",checking:"Checking",verified:"Verified",promoting:"Promoting",healthy:"Healthy",unhealthy:"Needs attention",failed:"Failed",rolling_back:"Rolling back",rolled_back:"Rolled back"};
function releaseBadge(state){return badge(releaseLabels[state]||state,["healthy","verified"].includes(state)?"active":["failed","unhealthy"].includes(state)?"failed":releaseBusy.has(state)?"building":"ready");}

async function tabReleases(app,body){
  const top=h("div"),content=h("div"),feedback=h("div",{role:"status"});let selected=new URLSearchParams(location.hash.split("?")[1]||"").get("release");
  let items=[],cursor=null,stopped=false,timer=null;
  stopStream=()=>{stopped=true;clearTimeout(timer);};
  const call=payload=>platformCall("releases",app,payload);
  const more=h("button",{class:"btn",hidden:true,onclick:()=>load(true)},"Load more releases");
  const count=h("span",{class:"hint",role:"status"});
  const search=h("input",{type:"search",placeholder:"Search releases, notes, or commits…","aria-label":"Search releases",oninput:renderList});
  const versions=h("button",{class:"btn",onclick:showVersions},"Version history");
  body.append(top,feedback,content);
  function display(...nodes){content.replaceChildren(...nodes.filter(node=>node!=null&&node!==false));}
  function heading(){top.replaceChildren(h("div",{class:"explorer-section-head release-heading"},h("div",{},h("h2",{},"Releases"),h("p",{class:"hint"},"Build once. Review the frozen version. Promote when checks pass.")),h("div",{class:"actions"},versions,h("button",{class:"btn",onclick:()=>selected?detail(selected):load()},"Refresh"),canApp(app,"deploy")?h("button",{class:"btn primary",onclick:create},"+ Create release"):null)));}
  async function refreshApp(){await refresh();app=apps().find(a=>a.name===app.name)||app;const sub=root.querySelector(".head .sub");if(sub)sub.textContent=`Version ${app.version} active`;}
  async function load(append=false){
    selected=null;clearTimeout(timer);feedback.replaceChildren();heading();
    try{const page=await call({action:"list",limit:30,cursor:append?cursor:null});if(stopped)return;items=append?[...items,...page.items]:page.items;cursor=page.cursor;more.hidden=!page.has_more;
      display(h("div",{class:"explorer-toolbar"},search,count),h("div",{class:"release-list"}),more);renderList();
      if(items.some(r=>releaseBusy.has(r.status)))timer=setTimeout(()=>load(),2000);
    }catch(ex){resourceError(feedback,ex);}
  }
  function renderList(){const list=content.querySelector(".release-list");if(!list)return;const query=search.value.toLowerCase();const matching=items.filter(r=>`${r.name} ${r.notes} ${r.commit}`.toLowerCase().includes(query));count.textContent=`${matching.length} release${matching.length===1?"":"s"}`;
    list.replaceChildren(matching.length?platformRows(["Release","Version","Status","Created",""],matching.map(r=>h("tr",{},
      h("td",{},h("button",{class:"text-button release-name",onclick:()=>detail(r.id)},r.name),h("div",{class:"hint release-note-preview"},r.notes||r.commit&&`Commit ${r.commit.slice(0,8)}`||"No release notes")),
      h("td",{},r.version?`v${r.version}`:"Not built",r.is_active?h("span",{class:"release-active"}," · Active"):null),h("td",{},releaseBadge(r.status)),h("td",{class:"hint"},when(r.created_at)),h("td",{},h("button",{class:"btn small",onclick:()=>detail(r.id)},"Inspect")))))
      :platformEmpty(items.length?"No matching releases":"Your next release starts here","Save your code changes, create a named release, then build and verify it before switching live traffic."));
  }
  function create(){
    const name=configurationField("Release name","",{placeholder:"v1.4.0",maxlength:80});
    const notes=configurationField("Release notes","",{multiline:true,optional:true,maxlength:4000});
    const commit=configurationField("Git commit (optional)","",{optional:true,placeholder:"abc1234",maxlength:64});
    const path=configurationField("Readiness path","/health",{placeholder:"/health"});const status=configurationField("Expected HTTP status","200",{type:"number",min:200,max:499});
    const requestKey=crypto.randomUUID();
    configurationDialog("Create release","A draft does not deploy anything. Build captures the saved files in Code; unsaved editor buffers are excluded.",h("div",{},name.node,notes.node,commit.node,h("div",{class:"release-check-fields"},path.node,status.node)),"Create draft",async()=>{
      const r=await call({action:"create",name:name.input.value,notes:notes.input.value,commit:commit.input.value,checks:[{path:path.input.value,status:Number(status.input.value)}],request_key:requestKey});setTimeout(()=>detail(r.id),0);
    });
  }
  function pipeline(r){
    const phases=[['Draft',true],['Build',!!r.version],['Verify',!!r.verified_version],['Promote',!!r.promoted_at],['Health',r.status==='healthy']];
    const running={building:1,checking:2,promoting:3,rolling_back:3}[r.status];
    return h("ol",{class:"release-pipeline","aria-label":"Release progress"},phases.map(([label,complete],index)=>h("li",{class:`${complete?"complete":""}${running===index?" running":""}`},h("span",{class:"pipeline-mark","aria-hidden":"true"},running===index?"…":complete?"✓":String(index+1)),label)));
  }
  async function detail(id){
    selected=id;clearTimeout(timer);feedback.replaceChildren();heading();
    history.replaceState(null,"",`#/app/${encodeURIComponent(app.name)}/versions?release=${encodeURIComponent(id)}`);
    try{const r=await call({action:"get",id});if(stopped||selected!==id)return;
      const actions=h("div",{class:"actions"});const operate=action=>perform(r,action);
      if(canApp(app,"deploy")&&!releaseBusy.has(r.status)){
        if(!r.version&&['draft','failed'].includes(r.status))actions.append(h("button",{class:"btn primary",onclick:()=>operate("build")},r.status==='failed'?"Retry build":"Build candidate"));
        if(r.version&&['ready','verified','failed','healthy','unhealthy'].includes(r.status))actions.append(h("button",{class:`btn${r.status==='ready'?" primary":""}`,disabled:!canApp(app,"invoke"),onclick:()=>operate("verify")},r.is_active?"Run health checks":"Verify candidate"));
        if(r.status==='verified'&&!r.is_active)actions.append(h("button",{class:"btn primary",disabled:!canApp(app,"invoke"),onclick:()=>operate("promote")},"Promote release"));
        if(r.can_rollback)actions.append(h("button",{class:"btn danger",disabled:!canApp(app,"invoke"),onclick:()=>operate("rollback")},`Roll back to v${r.previous_version}`));
      }
      const changes=r.changes||{files:[],configuration:[],migrations:[]};
      display(h("button",{class:"text-button release-back",onclick:()=>{history.replaceState(null,"",`#/app/${encodeURIComponent(app.name)}/versions`);load();}},"← All releases"),
        h("div",{class:"release-title"},h("div",{},h("div",{class:"actions"},h("h2",{},r.name),releaseBadge(r.status),r.is_active?badge("Active version","active"):null),h("p",{class:"hint"},`${r.version?`Artifact v${r.version}`:"Draft"} · Based on v${r.base_version} · ${r.commit?`Commit ${r.commit.slice(0,12)} · `:""}${when(r.created_at)}`)),actions),
        pipeline(r),r.error?h("div",{class:"error",role:"status"},r.error):null,
        !canApp(app,"invoke")&&canApp(app,"deploy")?h("p",{class:"hint"},"Readiness checks and promotion require Invoke access."):null,
        r.notes?h("section",{class:"release-notes"},h("h3",{},"Release notes"),h("p",{},r.notes)):null,
        h("div",{class:"release-detail-columns"},h("div",{},
          h("section",{class:"explorer-panel"},h("div",{class:"explorer-section-head"},h("h3",{},"Readiness checks")),
            platformRows(["GET path","Expected","Result"],r.checks.map(check=>{const result=(r.check_results||[]).find(c=>c.path===check.path);return h("tr",{},h("td",{class:"mono"},check.path),h("td",{},check.status),h("td",{},result?`${result.status??"No response"} · ${result.duration_ms} ms`:"Not run"));})),
            h("p",{class:"hint release-panel-note"},"Checks run with this application's bindings. Use a side-effect-free health endpoint that works before pending migrations.")),
          h("section",{class:"explorer-panel"},h("div",{class:"explorer-section-head"},h("h3",{},"Change review"),h("span",{class:"hint"},`${changes.files.length} files`)),
            changes.configuration.length?h("p",{class:"release-panel-note"},"Configuration: ",changes.configuration.join(", ")):null,
            changes.migrations.length?h("div",{class:"notice release-panel-note"},"Pending migration files: ",changes.migrations.map(m=>`${m.binding}/${m.name}`).join(", ")):null,
            changes.files.length?h("div",{class:"release-diffs"},changes.files.map(file=>h("details",{class:"release-file-diff"},h("summary",{},h("span",{class:"badge ready"},file.change),h("code",{},file.path)),h("pre",{class:"value-preview"},file.diff||(file.binary?"Binary content changed":"Diff preview is limited; inspect the saved artifact before promotion.")))))
              :h("p",{class:"hint release-panel-note"},r.version?"No source changes against the comparison version.":"Build to freeze the artifact and review its changes.")),
          (r.rollback_blockers||[]).length?h("section",{class:"explorer-panel"},h("div",{class:"explorer-section-head"},h("h3",{},"Rollback compatibility")),h("div",{class:"release-panel-note"},r.rollback_blockers.map(reason=>h("p",{class:"hint"},reason)))):null),
          h("aside",{class:"explorer-panel"},h("div",{class:"explorer-section-head"},h("h3",{},"Release activity")),h("ol",{class:"release-events"},(r.events||[]).map(e=>h("li",{},h("strong",{},releaseLabels[e.state]||e.state),h("p",{class:"hint"},e.message),h("span",{class:"hint"},`${when(e.at)} · ${e.actor||"operator"}`)))))));
      if(releaseBusy.has(r.status))timer=setTimeout(()=>detail(id),2000);
    }catch(ex){resourceError(feedback,ex);}
  }
  function perform(r,action){
    const title={build:"Build candidate",verify:"Verify candidate",promote:"Promote release",rollback:"Roll back release"}[action];
    const text={build:"Capture saved source and assets as an immutable version. Live traffic stays on its current version.",verify:"Run GET checks against the candidate with this application's bindings. Checks may affect data if your endpoint has side effects.",promote:"Activate this verified artifact, apply pending migrations, then run health checks. Schema changes can block automatic rollback.",rollback:"Restore the previous code version. Database rows, objects, files and workflow state are retained; their data is not rewound."}[action];
    configurationDialog(title,text,h("div",{},h("strong",{},`${r.name}${r.version?` · v${r.version}`:""}`),h("p",{class:"hint"},`Currently active: v${app.version}`)),title,async progress=>{
      const result=await call({action,id:r.id,...(['promote','rollback'].includes(action)?{expected_version:app.version}:{})});
      const job=await followJob(result.job,line=>{progress.textContent=line;},()=>!progress.isConnected);
      if(!job)return;await refreshApp();await detail(r.id);if(!job.ok)throw new Error(job.error||"Release operation failed");
    });
  }
  function showVersions(){selected=null;clearTimeout(timer);heading();const rows=(status.deployments||[]).filter(d=>d.app===app.name).reverse();display(h("button",{class:"text-button release-back",onclick:()=>load()},"← Named releases"),
    h("p",{class:"hint"},"All built versions, including CLI deployments and release candidates. Named releases add verification and a promotion record."),platformRows(["Version","Status","Kind","Built","Details"],rows.map(d=>h("tr",{},h("td",{},`v${d.version}`),h("td",{},badge(d.status)),h("td",{},d.kind),h("td",{},when(d.created_at)),h("td",{class:"hint"},d.error||"")))));}
  heading();if(selected)await detail(selected);else await load();
}
