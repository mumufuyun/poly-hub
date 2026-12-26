import {createHash} from "node:crypto";
/** Integration check against the actual Codex launcher and a separate Antigravity server. */
import {Client} from "@modelcontextprotocol/sdk/client/index.js";
import {StdioClientTransport,getDefaultEnvironment} from "@modelcontextprotocol/sdk/client/stdio.js";
import {mkdtemp,rm,readFile,writeFile} from "node:fs/promises";
import {tmpdir} from "node:os";
import {resolve,join} from "node:path";
import assert from "node:assert/strict";
import {windowArguments} from "../server/window.mjs";
const bundle="/tmp/Poly Hub.app";
assert.deepEqual(windowArguments(bundle,{}),[bundle]);
assert.deepEqual(windowArguments(bundle,{tab:"records",project_id:"团队-5",engine:"kimi"}),
  ["-n",bundle,"--args","--hub-project_id=团队-5","--hub-engine=kimi","--hub-tab=records"]);
for(const invalid of [{tab:"execute"},{engine:"invalid"},{engine:"workbuddy"},{engine:"doubaowork"},{engine:"qwenwork"},{project_id:"/tmp/a"},{project_id:"a\n--execute"},{prompt:"not navigation"}]){
  assert.throws(()=>windowArguments(bundle,invalid));
}
const base=resolve(process.argv[2]), ant=resolve(process.argv[3]||".");
const installed=process.argv.includes("--live-read");
const dir=installed?join(process.env.HOME,".gemini/antigravity/plugin_data/agent-hub"):await mkdtemp(join(tmpdir(),"hub-pair-"));
const clients=[];
async function connect(command,args,cwd,env={}){
  const c=new Client({name:"agent-hub-pair",version:"1.1.0"},{capabilities:{}});
  await c.connect(new StdioClientTransport({command,args,cwd,env:{...getDefaultEnvironment(),...env},stderr:"pipe"}));
  clients.push(c);
  return c;
}
async function call(c,name,args={}){
  const r=await c.callTool({name,arguments:args});
  assert.ok(!r.isError && r.structuredContent?.ok!==false,name+" "+r.structuredContent?.error);
  return r.structuredContent;
}
try{
  const config=JSON.parse(await readFile(join(base,".mcp.json"),"utf8")).mcpServers["agent-hub"];
  const a=await connect(resolve(base,config.command),config.args,resolve(base,config.cwd),installed?{}:{AGENT_HUB_DATA_DIR:dir});
  const b=await connect(process.execPath,[join(ant,"server/index.mjs"),"--data-dir="+dir],ant);
  const expected=await readFile(join(ant,"ui/dist/app.html"),"utf8");
const appUri=`ui://agent-hub/app-2.12.0-${createHash("sha256").update(expected).digest("hex").slice(0,12)}.html`;
  for(const c of clients){
    const api=await c.listTools();
    assert.deepEqual(api.tools.find(t=>t.name==="app_session_library")?._meta.ui.visibility,["app"]);
    assert.ok(Array.isArray((await call(c,"app_session_library",{action:"list"})).items));
    const retry=api.tools.find(t=>t.name==="app_mention_retry");
    assert.deepEqual(retry?._meta.ui.visibility,["app"]);
    const bad=await c.callTool({name:retry.name,arguments:{root:"codex:test",project_id:"unassigned",version:0,
        lead:"missing",expected_job_id:"missing",step:3,downstream:true}});
    assert.ok(bad.isError || bad.structuredContent?.ok===false);
    const studio=api.tools.find(t=>t.name==="app_studio");
    assert.ok(studio?._meta.ui.visibility.includes("app"));
    for(const action of ["branch","flow","parallel","save","retire","combine","report"])
      assert.ok(studio.inputSchema.properties.action.enum.includes(action));
    const entries=api.tools.filter(t=>t._meta?.["openai/ui"]?.entrypoints);
    assert.equal(entries.length,1);
    const [entry]=entries;
    assert.equal(entry.name,"open_hub");
    assert.equal(entry.title,"Poly Hub");
    assert.deepEqual(entry._meta["openai/ui"].entrypoints,[{type:"global"},{type:"thread"}]);
    assert.deepEqual(entry._meta["com.google.antigravity/ui"].entrypoints.map(x=>x.type),["global","aux_pane"]);
    assert.equal(entry._meta.ui.resourceUri,appUri);
    assert.deepEqual(entry.inputSchema.required||[],[]);
    for(const t of api.tools){
      assert.ok(!("require_review" in (t.inputSchema?.properties||{})));
      assert.ok(!t.inputSchema?.properties?.status?.enum?.includes("review"));
      assert.ok(!["app_desktop_import","app_desktop_replies","app_desktop_return","app_doubao_titles","app_open_desktop"].includes(t.name));
    }
    const recordsTool=api.tools.find(t=>t.name==="app_task_records");
    assert.ok(recordsTool?.inputSchema?.properties?.status?.enum?.includes("waiting"));
    const server=c.getServerVersion();
    assert.equal(server.title,"Poly Hub");
    const logo=await readFile(join(ant,"assets/logo.svg"),"base64");
    assert.equal(server.icons?.[0]?.src==="data:image/svg+xml;base64,"+logo,true);
    const initial=await call(c,entry.name,{});
    assert.equal(initial.initial_tab,"sessions");
    assert.equal(initial.initial_engine,"all");
    assert.equal(initial.version,server.version);
    console.log("PASS Poly Hub global sidebar + thread entrypoints, local logo, no arguments, all assistants");
    const native=api.tools.find(t=>t.name==="open_hub_window");
    if(c===a && native)assert.deepEqual(Object.keys(native.inputSchema.properties).sort(),["engine","project_id","tab"]);
    else assert.equal(native,undefined);
    const res=await c.readResource({uri:appUri});
    assert.equal(res.contents[0].text===expected,true);
    const resource=api.tools.find(t=>t.name==="app_sidebar_bundle");
    const dash=await call(c,"app_get_dashboard",{project_id:"all",limit:1});
    if(c===a){
      const sha256=createHash("sha256").update(expected).digest("hex");
      assert.deepEqual(resource._meta.ui.visibility,["app"]);
      assert.deepEqual(dash.sidebarRelease,{version:server.version,format:1,sha256});
      assert.ok((await call(c,resource.name,{sha256})).page===expected);
      assert.ok((await c.callTool({name:resource.name,arguments:{sha256:"0".repeat(64)}})).isError);
      console.log("PASS Codex sidebar update identity and app-only bundle verification");
    }else{
      assert.equal(resource,undefined);
      assert.equal(dash.sidebarRelease,undefined);
    }
    const health=await call(c,"hub_health");
    assert.equal(health.engines.length,4);
    assert.ok(!health.engines.some(e=>e.read_error));
    const {running_tasks,ended_today}=initial.counts;
    for(const count of [running_tasks,ended_today])assert.ok(Number.isInteger(count)&&count>=0);
    if(installed)console.log("Sidebar totals",running_tasks,ended_today);
    const ui=await call(c,"open_hub",{tab:"workflow"});
    assert.equal(ui.initial_tab,"workflow");
    console.log(c===a?"Codex":"Antigravity",health.version,api.tools.length,"tools",health.engines.length,"assistants, identical UI",Buffer.byteLength(expected));
  }
  if(!installed){
    const initialImport=await call(a,'app_first_run',{action:'preview',revision:0,engines:['codex']});
    assert.equal(initialImport.projects.length,1);
    await call(b,'app_first_run',{action:'finish',revision:0,engines:['codex'],projects:[initialImport.projects[0].id]});
    assert.equal((await call(a,'app_get_dashboard',{project_id:'all'})).setup.revision,1);
    const invoke=(c,name,args)=>c.callTool({name,arguments:args});
    const success=r=>!r.isError&&r.structuredContent?.ok===true;
    const prefs=await call(a,"app_mention_preferences",{action:"get"});
    assert.equal(prefs.revision,0);
    await writeFile(join(dir,"agy-models.json"),JSON.stringify({time:Date.now()/1000,models:[
      {id:"sample",name:"Sample",levels:["high"],variants:{high:"sample-high"},default:"high"}]}));
    const catalog=await call(b,"app_list_models",{engine:"agy"});
    const sample=catalog.models.find(m=>m.variants?.high);
    const agent={engine:"agy",model:sample.variants.high,reasoning_effort:"high"};
    const configured=await call(b,"app_mention_preferences",{action:"save",agents:[agent],revision:0});
    assert.deepEqual(await call(a,"app_mention_preferences",{action:"get"}),configured);
    assert.equal(configured.agents.agy.model,agent.model);
    assert.ok(!success(await invoke(a,"app_mention_preferences",{action:"save",agents:[{engine:"agy"}],revision:0})));
    assert.equal((await call(a,"app_mention_preferences",{action:"save",agents:[{engine:"agy"}],revision:1})).revision,2);
    assert.deepEqual((await call(b,"app_mention_preferences",{action:"get"})).agents,{});
    console.log("PASS shared mention defaults, stale save rejection and reset in temporary store");
    const flow=await call(a,"app_workflow",{project_id:"unassigned",cwd:dir,prompt:"双端验证",
      steps:[{engine:"kimi",role:"execute",instruction:"保留原序"},{engine:"deepseek",role:"summary",instruction:"旧汇总指令"}],run_immediately:false});
    const task_id=flow.task.id;
    const detail=await call(b,"app_task_detail",{task_id});
    assert.equal(detail.task.status,"todo");
    assert.equal(detail.jobs.length,0);
    const preview=await call(b,"app_workflow_template",{task_id});
    assert.deepEqual(preview.notes,["保留原序","旧汇总指令"]);
    assert.deepEqual(preview.steps,[{engine:"kimi",role:"execute",resume:-1},{engine:"deepseek",role:"summary",resume:-1}]);
    const copy=await call(a,"app_workflow_template",{task_id,expected_revision:preview.revision,include_instructions:[0]});
    assert.deepEqual(Object.keys(copy).sort(),["ok","revision","steps"]);
    assert.deepEqual(copy.steps,[{...preview.steps[0],instruction:"保留原序"},preview.steps[1]]);
    const saved=await call(b,"app_workflow",{project_id:"unassigned",cwd:dir,prompt:"另一个任务",steps:copy.steps,run_immediately:false});
    const draft=await call(a,"app_task_detail",{task_id:saved.task.id});
    assert.notEqual(draft.task.id,task_id);
    assert.equal(draft.task.status,"todo");
    assert.equal(draft.jobs.length,0);
    assert.equal(draft.task.session_id,"");
    assert.equal(draft.task.steps[1].instruction,"");
    const page1=await call(b,"app_task_records",{limit:1,engine:"deepseek"});
    const page2=await call(a,"app_task_records",{limit:1,engine:"deepseek",before:page1.next});
    assert.deepEqual([page1.tasks[0].id,page2.tasks[0].id].sort(),[task_id,saved.task.id].sort());
    assert.equal(page2.next,null);
    console.log("PASS shared DB, cross-host workflow reuse, only selected notes and record cursors");
    const dash=await call(a,"app_get_dashboard",{project_id:"all",limit:20});
    assert.ok(!("live_sessions" in dash) && !("recent_sessions" in dash));
    assert.ok(dash.sessions.every(s=>!("rollout_path" in s || "cache_path" in s || "preview" in s)));
    let ref=null, short=null;
    for(const s of dash.sessions){
      const d=await call(a,"app_get_session_detail",{engine:s.engine,session_id:s.id,turns:1});
      if(d.turn_page?.more && d.turns?.length){ref={engine:s.engine,session_id:s.id};short=d;break;}
    }
    assert.ok(ref && short,"need at least one multi-turn session for read-only paging check");
    assert.ok(!("rollout_path" in short.session || "cache_path" in short.session));
    const wider=await call(b,"app_get_session_detail",{...ref,turns:16,known_revision:short.revision});
    assert.ok(wider.turns.length>short.turns.length);
    await call(a,"app_assign_session",{...ref,project_id:"unassigned"});
    await call(a,"app_session_preference",{...ref,pinned:true,alias:"双端共同关注"});
    const same=await call(b,"app_get_session_detail",{...ref,turns:16,known_revision:wider.revision});
    assert.equal(same.unchanged,true);
    assert.equal(same.turns,undefined);
    assert.equal(same.session.title,"双端共同关注");
    console.log("PASS cross-host older messages and unchanged transcript with fresh metadata");
    const query={project_id:"all",query:ref.engine+" 双端共同关注",pinned_only:true};
    const snap=await call(b,"app_get_dashboard",query);
    assert.deepEqual(snap.sessions.map(s=>s.id),[ref.session_id]);
    const found=await call(a,"hub_overview",query);
    assert.deepEqual(found.sessions.map(s=>s.id),[ref.session_id]);
    assert.deepEqual(found.projects,[]);
    assert.deepEqual(found.tasks,[]);
    assert.deepEqual(found.jobs,[]);
    await call(b,"app_session_preference",{...ref,pinned:false});
    assert.equal((await call(a,"hub_overview",query)).session_page.matched,0);
    console.log("PASS dual-host alias, project search and unpin");
    const source={root:ref.engine+":"+ref.session_id,project_id:"unassigned",timeline:false};
    const record=await call(a,"app_studio",{...source,action:"save",category:"决定",content:"离线跨端确认"});
    const note=record.notes[0];
    const liveNotes=await call(b,"app_studio",{...source,action:"notes",query:"跨端"});
    assert.equal(liveNotes.notes[0].id,note.id);
    await call(b,"app_studio",{...source,action:"retire",note:note.id});
    assert.equal((await call(a,"app_studio",{...source,action:"notes"})).notes[0].active,0);
    console.log("PASS native session decisions saved, searched and retired across both hosts in disposable storage");
    const ctx=await call(a,"app_handoff_context",{source_engine:ref.engine,source_session_id:ref.session_id,project_id:"unassigned"});
    assert.ok(ctx.history.length>0);
    const forwarded=await call(b,"app_handoff",{source_engine:ref.engine,source_session_id:ref.session_id,project_id:"unassigned",
      target_engine:"codex",prompt:"跨端核对",context:ctx.history,run_immediately:false});
    const out=await call(a,"app_get_session_detail",ref);
    assert.ok(out.task_links.some(link=>link.id===forwarded.task.id&&link.direction==="outbound"));
    assert.ok(!success(await invoke(a,"app_update_task",{id:forwarded.task.id,status:"done",expected_job_id:"stale"})));
    await call(a,"app_update_task",{id:forwarded.task.id,status:"done",expected_job_id:""});
    assert.equal((await call(b,"app_task_detail",{task_id:forwarded.task.id})).task.status,"done");
    const summary=await call(a,"app_get_dashboard",{project_id:"all",query:"unmatched"});
    assert.equal(summary.counts.ended_today,1);
    assert.equal(summary.counts.running_tasks,0);
    console.log("PASS dual-host handoff link, optimistic guard and counts");
  }
} finally{
  await Promise.all(clients.map(c=>c.close()));
  if(!installed)await rm(dir,{recursive:true,force:true});
}
