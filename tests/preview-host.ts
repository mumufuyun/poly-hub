// Only bundled into the standalone preview and browser tests. All records are synthetic.
export const applyDocumentTheme = (theme: string) => { document.documentElement.dataset.theme = theme; };
export const applyHostStyleVariables = () => {};
const now = new Date().toISOString();
const root = "group-workspace", first = "inbox", other = "demo-team";
const dirs = ["/项目/研究资料", "/项目/数据分析"];
const project = (id: string, name: string, parent_id = "") => ({
  id, name, parent_id, kind: parent_id ? "project" : "group", cwds: parent_id ? dirs : [],
  keywords: [], agy_projects: [], color: id === first ? "#7582d9" : "#489e92"
});
const projects = [project(root, "我的项目"), project(first, "默认项目", root), project(other, "示例团队", root),
  project("group-personal", "个人空间"), project("personal-notes", "读书笔记", "group-personal")];
const session = (engine:string, title:string, model:string) => ({
  library_scope:engine==="deepseek"?"":engine, id:engine, key:engine + ":" + engine, short_id:engine, engine, title, model, project_id:first, pinned:false, is_active:true, updated:now,
  live_state:"idle", cwd:dirs[0], kind_badge:"", reasoning_effort:engine==="codex" ? "high" : undefined
});
const sessions = [session("codex","梳理访谈反馈","demo-codex-a"),session("agy","整理科研场景","demo-agy-a-high"),session("kimi","核对资料清单","demo-kimi"),
  session("deepseek","回访记录交叉验证","")];
const tasks:any[] = [], jobs:any[] = [];
const library=new Map<string,any>();
let seq = 0;
function create(a:any, status:string) {
  const id = String(++seq);
  const handoff_from_session=a.source_session_id?a.source_engine+":"+a.source_session_id:"";
  const task = {...a, id, handoff_from_session, engine:a.engine || a.target_engine, prompt:a.prompt, title:a.title || a.prompt.slice(0,48), status, updated_at:now};
  tasks.unshift(task);
  let job;
  if(status!=="todo") job = start(task,status);
  return {task,run:job ? {job} : null};
}
function start(task:any,status="done"){
  task.status=status;
  const running = status === "running";
  const job = {...task, id:"job-" + (++seq), task_id:task.id, status:running ? "running" : status==="failed" ? "failed" : "done",
    output:running?"":"**示例结果**\n\n已整理资料，等待你确认。", created_at:now,started_at:now,finished_at:running?"":now,
    log_tail:"本页没有启动真实任务。",resolved_session_id:task.engine};
  task.job_id=job.id;
  task.result_summary=job.output.replaceAll("**","");
  jobs.unshift(job);
  return job;
}
create({project_id:first,engine:"codex",prompt:"核对访谈记录中的数据日期"},"todo");
create({project_id:first,engine:"agy",prompt:"整理桌面端高频使用场景"},"done");
create({project_id:other,engine:"kimi",prompt:"对照两份资料，梳理差异"},"running");
function execute(t:any,from:number){
  for(let i=from;i<t.steps.length;i++){
    const s=t.steps[i];
    if((window as any).failNextVerify && s.role==="verify"){
      (window as any).failNextVerify=false;
      const job=start(t,"failed");
      Object.assign(job,{engine:s.engine,step_index:i,resolved_session_id:s.engine+"-"+(s.resume>=0?s.resume:i),output:"无法核对原文"});
      t.active_step=i;
      t.result_summary=job.output;
      return job;
    }
    const job=start(t);
    Object.assign(job,{engine:s.engine,step_index:i,resolved_session_id:s.engine+"-"+(s.resume>=0?s.resume:i)});
    t.active_step=i;
    job.output={plan:"完成规划，将同类反馈合并并逐条核对原文。",execute:"从 3 条示例记录提取了 2 个高频问题。",verify:"已独立核对 3 条记录，数量吻合。\nHUB_CHECK: PASS",summary:"**建议先改进目录选择。** 两位用户提到了重复查找目录的问题。"}[s.role];
    t.result_summary=job.output;
  }
  return jobs.find(j=>j.id===t.job_id);
}
const turns = [
  {role:"user",text:"把访谈里的主要问题整理出来，保留用户原话。"},
  {role:"assistant",phase:"commentary",text:"正在核对 3 份访谈记录。"},
  {role:"assistant",phase:"commentary",text:"已合并同一位用户重复提到的问题。"},
  {role:"assistant",text:"三位用户中，两位在电脑上找不到上次用过的目录。\n\n| 场景 | 用户原话 |\n| --- | --- |\n| 选择目录 | 每次都得再找一次。 |\n| 继续任务 | 我想知道昨天那次跑完了没有。 |"},
  {role:"user",text:"先给我一条最值得改的建议。"},
  {role:"assistant",text:"**优先支持从项目里直接选文件夹。**\n\n把上次用过的目录放在选择器旁边。需要对照多份资料时，可以一次选中多个文件夹，再指定主目录。"}
];
// Standalone, offline demonstration. No live harness is connected to this host.
const demo=(window as any).demoRoute;
const children:any[]=[];
const transcript:Record<string,any[]>={};
function sampleBranch(job:any){
  const id="fork-example", key="codex:"+id;
  const child={...session("codex","核对访谈日期","demo-codex-a"),id,key,short_id:id,fork_parent:"codex:codex",source_fork_job:job.id};
  sessions.push(child);
  job.resolved_session_id=id;
  (window as any).testConflict.fork_status=job.status;
  transcript[key]=[...turns,{role:"user",text:job.prompt},{role:"assistant",text:"已核对三份访谈的日期，原始记录和汇总表一致。"}];
}
if((window as any).demoFork){
  const prompt="帮我再核对一下三份访谈的日期。";
  const job=start({id:"",engine:"codex",prompt,project_id:first});
  (window as any).testConflict={id:"conflict",engine:"codex",session_id:"codex",project_id:first,
    prompt,status:"failed",writer_conflict:true,fork_job_id:job.id,created_at:now};
  sampleBranch(job);
}
if(demo){
  const main=sessions.find(s=>s.engine==="agy")!;
  main.title="访谈反馈归纳与复核";
  main.live_state="running";
  for(const job of jobs)if(job.engine==="agy")job.resolved_session_id="old-session";
  const execution=sessions.splice(sessions.findIndex(s=>s.engine==="codex"),1)[0];
  children.push({...execution,derived_from:main.key},
    {...execution,id:"check",key:"codex:check",short_id:"check",title:"独立验证访谈原文",derived_from:main.key,live_state:"running"});
  const goal="整理这次访谈里最值得改进的问题。请让 Codex 归纳反馈，再用独立会话核对原文，最后给我一条建议。";
  transcript[main.key]=[{role:"user",text:goal},{role:"assistant",text:"我会按受访者去重，保留原话，再让另一个 Codex 会话独立核对人数和引用。"},
    {role:"assistant",text:"**初步结果**\n\n3 位受访者中，有 2 位提到每次继续工作都得重新找目录。Codex 正在核对这两条反馈是否来自不同的人。"}];
  transcript[execution.key]=turns.slice(0,4);
  transcript["codex:check"]=[{role:"user",text:"独立核对访谈原文、受访者编号和引用。"},
    {role:"assistant",text:"正在逐条核对 3 份访谈。第一条引用与原文一致，接下来检查第二条是否来自另一位受访者。"}];
  const steps=[{role:"plan",engine:"agy",resume:-1},{role:"execute",engine:"codex",resume:-1},
    {role:"verify",engine:"codex",resume:-1},{role:"summary",engine:"agy",resume:0}];
  const flow={project_id:first,id:"demo-flow",title:main.title,prompt:goal,engine:"agy",session_id:"agy",
    status:"running",active_step:2,job_id:"demo-2",steps,updated_at:now,created_at:now};
  const route={primary:main.key,active:2,steps:steps.map((s,i)=>({...s,key:[main.key,execution.key,"codex:check",main.key][i],
    status:["done","done","running","pending"][i],job_id:i<3?"demo-"+i:""}))};
  tasks.unshift({...flow,route});
  route.steps.slice(0,3).forEach((s,i)=>jobs.unshift({...flow,engine:s.engine,task_id:flow.id,id:s.job_id,
    prompt:transcript[s.key][0].text,step_index:i,session_id:i?"":"agy",resolved_session_id:s.key.split(":")[1],
    status:s.status,output:i===2?"":transcript[s.key].at(-1).text,started_at:now,finished_at:i===2?"":now}));
  Object.assign(main,{active_job:jobs[0]});
}
if((window as any).demoRelay){
  const main=sessions.find(s=>s.engine==="agy")!;
  const coding=sessions.find(s=>s.engine==="codex")!;
  main.title="优化插件的文件夹选择";
  coding.title="实现目录多选";
  sessions.splice(2,0,{...main,id:"install",key:"agy:install",short_id:"install",title:"安装并验证插件"});
  tasks.length=jobs.length=0;
  const work=create({project_id:first,source_engine:"agy",source_session_id:"agy",engine:"codex",prompt:"支持选择多个工作目录"},"done");
  const install=create({project_id:first,source_engine:"codex",source_session_id:"codex",engine:"agy",prompt:"安装并验证插件",parent_task_id:work.task.id},"done");
  install.run!.job.resolved_session_id="install";
  work.run!.job.output="已完成目录多选，重复路径只保留一项。";
  install.run!.job.output="插件已安装，目录多选和去重验证通过。";
  transcript[main.key]=[{role:"user",text:"选择工作目录时，能不能直接选文件夹？有时候需要同时选好几个。"},
    {role:"assistant",text:"可以。已交给 Codex 实现目录多选，完成后我会安装并验证。"}];
  transcript[coding.key]=[{role:"user",text:work.task.prompt},{role:"assistant",text:work.run!.job.output}];
  transcript["agy:install"]=[{role:"user",text:install.task.prompt},{role:"assistant",text:install.run!.job.output}];
}

function previewRelays(key:string){
  const modes=tasks.filter(t=>t.rounds?.length).flatMap(t=>{
    const {id,engine,title,status,project_id,job_id,rounds}=t;
    const last=rounds.at(-1);
    const owner=last.mode==="call"?last.source:last.key;
    const keys=[...new Set<string>(rounds.flatMap((r:any)=>[r.source,r.key]))].filter(Boolean);
    if(!keys.includes(key))return [];
    const relay=keys.map(key=>({key,engine:key.split(":")[0]}));
    const returned=last.mode==="call"&&key===owner&&last.status==="done"?
      {output:jobs.find(j=>j.id===job_id).output,used:jobs.some(j=>j.return_job_id===job_id)}:undefined;
    return [{id,engine,title,status,project_id,job_id,rounds,owner,relay,returned,request:returned?t.prompt:""}];
  });
  const next=tasks.filter(t=>(t.handoff_from_session||t.parent_task_id)&&!t.rounds&&!t.steps?.length);
  const paths=[];
  for(const t of next){
    if(next.some(child=>child.parent_task_id===t.id))continue;
    const chain=[t];
    for(let p=t; p.parent_task_id && chain.length<12;){
      p=next.find(parent=>parent.id===p.parent_task_id);
      if(!p||chain.includes(p))break;
      chain.unshift(p);
    }
    const relay=[{engine:chain[0].source_engine,key:chain[0].handoff_from_session,job_id:"",task_id:"",title:"",status:"source"},
      ...chain.map(item=>{
        const job=jobs.find(j=>j.id===item.job_id);
        const sid=job?.resolved_session_id||item.session_id;
        return {engine:item.engine,key:sid?item.engine+":"+sid:"",task_id:item.id,title:item.title,
                status:item.status,job_id:item.job_id||""};
      })];
    if(relay.some(n=>n.key===key))paths.push({id:t.id,engine:t.engine,title:t.title,status:t.status,relay});
  }
  return [...modes,...paths];
}
const dashboard=()=>{
  return {projects,tasks:tasks.slice(0,100),jobs:jobs.slice(0,30),sessions,targets:sessions,
    engines:{},counts:{
      running_tasks:tasks.filter(t=>t.status==="running").length+jobs.filter(j=>!j.task_id&&["running","queued"].includes(j.status)).length,
      ended_today:tasks.filter(t=>["done","failed"].includes(t.status)&&t.updated_at.slice(0,10)===now.slice(0,10)).length,
    },fetched_at:now,handoff:{handoff_md:"# 访谈记录\n\n优先优化文件夹选择。"}};
};
const rooms=new Map<string,any>();
const preferences={revision:0,agents:{} as Record<string,any>,permissions:{} as Record<string,string>};
function simulateMentions(a:any){
  if(!a.root){
    const id="demo-"+(++seq),root=a.engine+":"+id;
    const row={...session(a.engine,a.prompt.slice(0,48),a.model||""),id,key:root,project_id:a.project_id};
    sessions.unshift(row);
    rooms.set(root,{root,version:0,owner:root,members:[{key:root,label:row.title,engine:a.engine,ack:0,last:0}],events:[]});
    a={...a,root,target:root,version:0};
  }
  const {job}=simulate({...a,kind:"say"});
  const room=rooms.get(a.root);
  room.events.at(-1).coordination={phase:"done",steps:a.invited.map((engine:string,i:number)=>({
    step:i+1,engine,skill:a.skills?.find((s:any)=>s.seat===i+1),status:"done",...preferences.agents[engine],task:i?"核对访谈原话":"归纳用户反馈",
    after:i?[i]:[],output:i?"两条反馈来自不同用户，两人均提到重复选择目录。":"3 人中有 2 人提到重复选择目录。"
  }))};
  const event=room.events.at(-1);
  // Synthetic one-mention example for the offline preview only.
  if(a.invited.length===1&&/(独立|单独).*(验证|测试|复核).*修复/s.test(a.prompt)){
    const first=event.coordination.steps[0];
    event.coordination.steps=[
      ["task","实现目录选择器","新增最近访问目录。",""],
      ["verify","独立验证","窄屏下长目录名遮住了选择按钮。","issues"],
      ["fix","修复窄屏遮挡","长目录名改为省略显示，保留完整路径提示。",""],
      ["retest","复测","宽屏、窄屏下均可点击选择按钮。","pass"]
    ].map(([stage,task,output,verdict],i)=>({...first,step:i+1,stage,task,output,verdict,
      after:i?[i]:[],skill:i?undefined:first.skill,route:i<2?"new":"resume"}));
    event.reply=job.output="**示例结果**\n\n已修复长目录名遮挡按钮的问题。宽屏和窄屏复测均通过。";
    transcript[event.native].at(-1).text=event.reply;
  }
  for(const step of event.coordination.steps){
    const id=step.route==="resume"?event.coordination.steps[step.step-3].sid:"worker-"+(++seq);
    const key=step.engine+":"+id;
    step.sid=id;
    if(step.route!=="resume")children.push({...session(step.engine,step.task,""),key,id,execution_root:a.root});
    (transcript[key]??=[]).push({role:"user",text:step.task},{role:"assistant",text:step.output});
  }
  return {job,root:a.root,room};
}
function simulate(a:any){
  const base=sessions.find(s=>s.key===a.root)!;
  let r=rooms.get(a.root);
  if(!r){
    const events=[{seq:1,engine:base.engine,native:a.root,kind:"origin",prompt:turns[0].text,reply:turns[3].text,status:"done"},
      {seq:2,engine:base.engine,native:a.root,kind:"origin",prompt:turns[4].text,reply:turns[5].text,status:"done"}];
    r={root:a.root,version:0,owner:a.root,members:[{key:a.root,label:base.title,engine:base.engine,ack:0,last:0}],events};
    rooms.set(a.root,r);
  }
  if(r.version!==a.version)throw Error("会话已更新");
  r.version++;
  const id=a.target?a.target.split(":")[1]:"demo-"+(++seq);
  const key=a.engine+":"+id;
  const title=a.prompt.slice(0,40);
  let m=r.members.find((m:any)=>m.key===key);
  if(!m){
    m={key,label:title,engine:a.engine,last:0,ack:0};r.members.push(m);
    if(!sessions.some(x=>x.key===key))children.push({...session(a.engine,title,""),id,key});
  }
  if(a.include)m.ack=r.events.length;
  if(a.kind==="say"){r.owner=key;m.last=r.events.length+1}
  const job=start({...a,id:""});
  job.resolved_session_id=id;
  job.output=a.kind==="call"?"逐份核对了 3 份原始访谈，**2 位用户**提到重复查找目录。":
    a.engine==="agy"?"建议保留最近使用的文件夹，同时提供手动选择入口。":"已更新目录选择器，并在窄屏下检查了布局。";
  r.events.push({seq:r.events.length+1,job:job.id,task_id:job.task_id,native:key,engine:a.engine,kind:a.kind,
    prompt:a.prompt,reply:job.output,status:job.status});
  (transcript[key]??=sessions.some(s=>s.key===key)?[...turns]:[]).push({role:"user",text:a.prompt},{role:"assistant",text:job.output});
  const {events,...metadata}=r;
  Object.assign(base,{poly:metadata});
  return {job};
}
if((window as any).demoPoly){
  const root="codex:codex";
  for(const [i,[engine,kind,prompt]] of [
    ["agy","say","把这个建议整理成具体的交互方案。"],
    ["codex","native","实现最近使用的目录。"],
    ["codex","native","加上多选去重。"],
    ["codex","native","检查窄屏布局。"],
    ["kimi","call","独立核对一下访谈原话。"]
  ].entries())simulate({root,project_id:first,engine,kind,prompt,version:i,target:engine==="codex"?root:"",include:kind!=="native"});
}
// The preview uses only in-memory examples. Never open a local directory or run a CLI.
const archive=new Map<string,{runs:any[];notes:any[]}>();
function overview(key:string){
  const record=archive.get(key);
  const parent=sessions.find(s=>s.key===key) as any;
  return {runs:record?.runs||[],count:record?.notes.filter(n=>n.active).length||0,
    parent:parent?.sampleRoot?{root:parent.sampleRoot}:undefined};
}
function fixture(a:any){
  if(!archive.has(a.root))archive.set(a.root,{runs:[],notes:[]});
  const state=archive.get(a.root)!;
  const {runs,notes}=state;
  const action=a.action;
  if(action==="list")return overview(a.root);
  if(["save","retire","notes"].includes(action)){
    if(a.note&&action!=="notes")notes.find(n=>n.id===a.note).active=false;
    if(action==="save"&&a.content)notes.unshift({id:++seq,category:a.category,content:a.content,active:true,created:now,source:"{}",replaces:a.note});
    return {notes:notes.filter(n=>!a.query||n.content.includes(a.query)),history:[]};
  }
  let run=runs.find(r=>r.id===a.run);
  if(action==="report")return run;
  const output=(engine:string,role:string)=>{
    const id="example-"+(++seq);
    const j={id,engine,role,status:"done",prompt:run.prompt,cwd:"/示例/独立工作区/"+id,
      output:role==="summary"?"**建议保留最近使用的目录。** 两个方案都能减少重复选择。下一步可以对比完成耗时。":
        ["方案一，直接选择最近使用的目录。","方案二，收藏常用目录并显示上次选择。","先用最近记录验证使用频率。","记录选择目录需要的时间。"][run.jobs.length%4]};
    jobs.unshift(j);run.jobs.push(j);run.parts.push(j);
    if(action==="branch"){
      const key=engine+":"+id;
      const child={...session(engine,run.prompt,""),id,key,short_id:id,fork_parent:a.root,sampleRoot:a.root};
      sessions.push(child);
      Object.assign(j,{sid:id,resolved_session_id:id});
      const source=transcript[a.root]||turns;
      const prefix=a.anchor.startsWith("n:")?source.slice(-a.limit).slice(0,Number(a.anchor.slice(2))+1):
        (rooms.get(a.root)?.events||[]).filter((e:any)=>e.seq<=Number(a.anchor.split(":")[1]))
          .flatMap((e:any)=>[{role:"user",text:e.prompt},...(a.anchor==="p:"+e.seq+":q"?[]:[{role:"assistant",text:e.reply}])]);
      transcript[key]=[...prefix,{role:"user",text:run.prompt},{role:"assistant",text:j.output}];
    }
  };
  if(action!=="combine"){
    run={id:"group-"+(++seq),kind:action,mode:a.mode,prompt:a.prompt,jobs:[],parts:[]};
    runs.unshift(run);
    if(action==="flow"){
      const {task}=create({...a,engine:a.steps[0].engine},"todo");
      task.handoff_from_session=a.root;
      const last=execute(task,0);
      Object.assign(run,{task:task.id,stage:task.status,workspace:"/示例/项目",output:last?.output,engine:last?.engine,job_id:last?.id});
    }else{
      a.choices.forEach((c:any)=>output(c.engine,"answer"));
      const conflict=action==="parallel"&&a.mode==="copy";
      run.compare={total:+conflict,conflicts:+conflict,warnings:[],files:conflict?[{path:"目录选择.md",parts:run.jobs.map((j:any)=>j.id),conflict:true}]:[]};
    }
  }
  if(a.summary)output(a.summary,"summary");
  return {id:run.id,ok:true};
}

const welcomeDemo=!!(window as any).welcomeDemo;
let simulated={revision:0,lead:""};
const samples=sessions.slice();
const folders=[
  {id:"research",name:"研究资料",cwd:"~/Documents/研究资料",keys:["codex","agy"]},
  {id:"data",name:"数据分析",cwd:"~/Projects/数据分析",keys:["codex"]},
  {id:"notes",name:"读书笔记",cwd:"~/Documents/读书笔记",keys:["agy"]}
];
if(welcomeDemo){
  projects.splice(2);projects[1].cwds=[];
  sessions.length=0;tasks.length=0;jobs.length=0;
}
export class App {
  resetPolyFixture(){
    rooms.clear();
    for(const s of sessions){delete (s as any).poly;delete transcript[s.key]}
  }
  async connect(){if((window as any).calls)(window as any).previewApp=this}
  getHostContext(){return {};}
  getHostCapabilities(){return {};}
  async callServerTool({name,arguments:a}:any) {
    const w = window as any;
    if(w.calls) w.calls.push({name, a});
    const result = (data:any) => ({structuredContent: JSON.parse(JSON.stringify(data))});
    const task = tasks.find(t=>t.id===(a.task_id || a.id));
    switch(name){
      case "app_first_run":{
        if(!welcomeDemo)throw Error("此预览未开启首次使用体验");
        const rows=folders.map(f=>({...f,engines:f.keys.filter(k=>a.engines?.includes(k))}))
          .filter(f=>f.engines.length).map(f=>({...f,count:f.engines.length}));
        if(a.action==="detect")return result({...simulated,states:w.demoStates||{codex:"signed",agy:"signed",kimi:"unknown",deepseek:"missing"}});
        if(a.action==="preview")return result({projects:w.emptyPreview?[]:rows,failed:w.failedPreview||[]});
        const added=[];
        for(const f of rows.filter(row=>a.projects.includes(row.id))){
          if(!projects.some(p=>p.id===f.id)){
            projects.push({...project(f.id,f.name,root),cwds:[f.cwd]});added.push(f.id);
          }
          for(const key of f.engines){
            const id=f.id+"-"+key;
            if(sessions.some(s=>s.id===id))continue;
            sessions.push({...samples.find(s=>s.engine===key)!,id,key:key+":"+id,project_id:f.id,cwd:f.cwd,
              title:f.id==="data"?"整理实验批次":f.id==="notes"?"归纳本周阅读":key==="agy"?"复核实验设计":"整理研究思路"});
          }
        }
        simulated={revision:simulated.revision+1,lead:a.lead||simulated.lead};
        return result({...simulated,added});
      }
      case "app_studio":return result(fixture(a));
      case "app_open_reference":return result({ok:true,mode:"preview"});
      case "app_import_attachment":return result({ok:true,path:"/fixture/attachments/"+String(a.name||"attachment"),name:a.name,mime:a.mime||"application/octet-stream",size:Math.floor(String(a.data||"").length*.75)});
      case "app_mention_preferences":{
        if(a.action==="save"){
          if(a.revision!==preferences.revision)throw Error("请重新打开设置");
          for(const {engine,...v} of a.agents)if(v.model)preferences.agents[engine]=v;else delete preferences.agents[engine];
          for(const {engine,permission_mode} of a.permissions||[])preferences.permissions[engine]=permission_mode;
          preferences.revision++;
        }
        return result(structuredClone(preferences));
      }
      case "app_mention_send":return result(simulateMentions(a));
      case "app_poly_send":return result(simulate(a));
      case "app_poly_detail":return result({poly:{...rooms.get(a.root),studio:overview(a.root)}});
      case "app_list_skills":return result({items:[
        {name:"review",description:"检查修改与回归风险",scope:"项目",id:"a".repeat(64)},
        {name:"notes",description:"整理讨论记录",scope:"个人",id:"b".repeat(64)},
        {name:a.engine+"-guide",description:"当前助手使用示例",scope:"内置",id:"c".repeat(64)}
      ]});
      case "app_list_models":
        if(w.waitForModels?.[a.engine]) await w.waitForModels[a.engine];
        return result(PREVIEW_MODELS[a.engine]||{models:[]});
      case "app_get_dashboard": {
        if(w.testTasks){
          tasks.unshift(...w.testTasks);
          delete w.testTasks;
        }
        if(w.waitForDashboard?.[a.query])await w.waitForDashboard[a.query];
        const path = (id:string) => {
          const p = projects.find(p=>p.id===id);
          const parent = projects.find(item=>item.id===p?.parent_id);
          return [parent?.name,p?.name||"未归类"].join(" ");
        };
        const words = a.query.normalize("NFKC").toLowerCase().split(/[\s,]+/).filter(Boolean);
        const matches = (text:string) => words.every((q:string)=>text.toLowerCase().includes(q));
        const extras = Array.from({length:w.testPage||0},(_,i)=>({...session("codex","资料 "+i,""),
          id:"more-"+i,key:"codex:more-"+i}));
        const hits = [...sessions,...extras].filter(s=>!library.has(s.key) && (a.engine==="all" || a.engine===s.engine) &&
          (!a.pinned_only || s.pinned) && matches([path(s.project_id),s.engine,s.title].join(" ")));
        const matched_projects = !a.pinned_only && words.length
          ? [...projects.map(p=>p.id),"unassigned"].filter(id=>matches(path(id))) : [];
        return result({...dashboard(),...(welcomeDemo?{setup:simulated,engines:Object.fromEntries(Object.entries(w.demoStates||{codex:"signed",agy:"signed",kimi:"unknown",deepseek:"missing"}).map(([e,s])=>[e,{available:s!=="missing"}]))}:{}),interaction_version:1,permission_defaults:structuredClone(preferences.permissions),assistant_defaults:structuredClone(preferences.agents),pending_inputs:w.previewInputs||[],harness_projects_version:1,mention_routing:1,native_expanded:w.previewGroups||[],library_hidden:[...library.keys()],matched_projects,sessions:hits.slice(0,a.limit),
          session_page:{matched:hits.length,max:1200,pinned:sessions.filter(s=>s.pinned&&!library.has(s.key)).length}});
      }
      case "app_get_session_detail": {
        if(w.waitForHistory?.[a.turns])await w.waitForHistory[a.turns];
        const same=(j:any)=>j.engine===a.engine && [j.session_id,j.resolved_session_id].includes(a.session_id);
        const key=a.engine+":"+a.session_id;
        const task_links=tasks.filter(t=>t.handoff_from_session===key||same(t)||jobs.some(j=>j.task_id===t.id && same(j)))
          .map(t=>({...t,direction:t.handoff_from_session===key?"outbound":"participant"}));
        const long=w.testHistory && a.engine==="codex";
        const history=long?w.testHistory:(transcript[key]||turns);
        const revision=long?String((w.testRevision||1)*100+a.turns).padStart(64,"0"):undefined;
        const page=revision && revision===a.known_revision?{unchanged:true}:{turns:history.slice(-a.turns)};
        return result({studio:overview(key),session:[...sessions,...children].find(s=>s.engine===a.engine && s.id===a.session_id),...page,revision,
          turn_page:{more:a.turns<60 && history.length>a.turns,limited:a.turns>=60 && history.length>a.turns},
          jobs:w.testConflict && same(w.testConflict)?[w.testConflict]:[],task_links,relay_routes:previewRelays(key),live_activity:{tools:["read_file","read_file","exec"]}});
      }
      case "app_pick_folders": return result({directories:w.testFolders || ["/示例/访谈原稿","/示例/对照材料"]});
      case "app_session_library":{
        if(a.action==="list")return result({ok:true,items:[...library.values()].filter(i=>i.state!=="deleted")});
        const s=sessions.find(i=>i.key===a.key)!;
        const item={key:s.key,engine:s.engine,title:s.title,native:s.library_scope,revision:"test-"+(++seq),
          project:projects.find(p=>p.id===s.project_id)?.name,changed:now,synced:["codex","kimi"].includes(s.engine),
          state:a.action==="purge"?"deleted":a.action==="archive"?"archived":"trash"};
        if(a.action==="restore")library.delete(s.key);
        else library.set(s.key,item);
        return result({ok:true,item});
      }
      case "app_session_preference":{
        const s:any=sessions.find(i=>i.id===a.session_id);
        s.original_title??=s.title;
        Object.assign(s,a);s.title=s.alias||s.original_title;
        return result({ok:true});
      }
      case "app_handoff_context":return result({history:turns.slice(-2).map(t=>t.text).join("\n"),document:"项目交接单示例"});
      case "app_task_records":{
        if(w.waitForRecords?.[a.query])await w.waitForRecords[a.query];
        if(w.recordError)return result({ok:false,error:"记录暂时不可用"});
        const words=a.query.normalize("NFKC").toLowerCase().split(/[\s,]+/).filter(Boolean);
        const runs=jobs.filter(j=>!j.task_id && !(j.step_index>=0)).map(j=>({
          ...j,id:"run/"+j.id,job_id:j.id,standalone:true,title:j.prompt.slice(0,70),result_summary:j.output,
          updated_at:j.finished_at||j.created_at,conversation:j.root||j.engine+":"+(j.resolved_session_id||j.session_id)
        }));
        const found=[...runs,...tasks.map(t=>{
          const first=jobs.slice().reverse().find(j=>j.task_id===t.id && (j.session_id||j.resolved_session_id));
          return first?{...t,conversation:first.engine+":"+(first.resolved_session_id||first.session_id)}:t;
        })].filter(t=>{
          const group=projects.find(p=>p.id===t.project_id);
          if(a.project_id!=="all" && t.project_id!==a.project_id && group?.parent_id!==a.project_id)return false;
          if(a.status!=="all" && t.status!==a.status)return false;
          const route=t.steps?.length?t.steps.map((s:any)=>s.engine):[t.engine];
          if(a.engine!=="all" && !route.includes(a.engine))return false;
          const text=[group?.name,projects.find(p=>p.id===group?.parent_id)?.name,t.title,t.prompt,t.id,t.result_summary,...route].join(" ").normalize("NFKC").toLowerCase();
          return words.every((word:string)=>text.includes(word));
        });
        const offset=a.before?found.findIndex(t=>t.id===a.before.id)+1:0;
        const page=found.slice(offset,offset+a.limit),last=page.at(-1);
        return result({tasks:page,next:offset+a.limit<found.length?{id:last.id,updated_at:last.updated_at}:null});
      }
      case "app_task_detail":{
        const ancestry=[];
        for(let p=task?.parent_task_id;p&&ancestry.length<12;){
          const parent=tasks.find(t=>t.id===p);
          if(!parent)break;
          ancestry.unshift(parent);
          p=parent.parent_task_id;
        }
        return result({task,jobs:jobs.filter(j=>j.task_id===a.task_id).reverse(),ancestry,
          origin_job:jobs.find(j=>j.id===task?.source_job_id),
          related:tasks.filter(t=>t.id===task?.parent_task_id||t.parent_task_id===a.task_id)});
      }
      case "app_workflow_template":{
        if(w.waitForReuse)await w.waitForReuse;
        if(!task?.steps?.length)return result({ok:false,error:"找不到原编排，请刷新任务记录"});
        const revision=String(w.workflowRevision||1).padStart(64,"0");
        if(a.expected_revision && a.expected_revision!==revision)
          return result({ok:false,error:"原编排已变更，请重新预览"});
        const notes=task.steps.map((s:any)=>s.instruction||"");
        const steps=task.steps.map(({role,engine,resume}:any,i:number)=>({role,engine,resume,
          instruction:a.include_instructions?.includes(i)?notes[i]:undefined}));
        return result({steps,revision,notes:a.expected_revision?undefined:notes});
      }
      case "app_workflow":{
        const {task}=create({...a,engine:a.steps[0].engine},"todo");
        if(a.run_immediately)execute(task,0);
        return result({task});
      }
      case "app_create_task":case "app_handoff":{
        const eng=a.engine||a.target_engine;
        const prev=tasks.find(t=>t.id===a.continue_task_id);
        if(prev&&prev.job_id!==a.expected_job_id)return result({ok:false,error:"任务已变化"});
        const state="done";
        if(prev)Object.assign(prev,{engine:eng,session_id:a.target_session_id,prompt:a.prompt});
        const r=prev?{task:prev,run:{job:start(prev,state)}}:create({...a,session_id:a.target_session_id},a.run_immediately?state:"todo");
        if(a.mode&&r.run){
          const j=r.run.job,t=r.task;
          const source=a.source_engine+":"+a.source_session_id;
          const sid=a.target_session_id||("demo-"+j.id);
          const key=eng+":"+sid;
          t.rounds??=[];
          j.round_no=t.rounds.length+1;j.relay_mode=a.mode;
          j.resolved_session_id=sid;
          if(!sessions.some(s=>s.key===key))sessions.push({...session(eng,a.prompt,""),id:sid,key});
          j.output=eng==="agy"?"核对了 3 份访谈，2 位用户提到每次都要重新找目录。建议保留最近使用的文件夹。":"已将最近使用的目录放在选择器前面，并保留手动选择入口。";
          (transcript[key]??=sid===eng?[...turns]:[]).push({role:"user",text:a.prompt},{role:"assistant",text:j.output});
          t.rounds.push({number:j.round_no,source,key,engine:eng,mode:a.mode,job_id:j.id,status:"done"});
        }
        return result(r);
      }
      case "app_dispatch": {
        if(a.engine==="poly"&&!a.prompt){
          const x=JSON.parse(a.session_id);
          if(x.action==="open_owner")return result({ok:true});
          if(x.action==="answer_native"){
            w.previewInputs=w.previewInputs.filter((entry:any)=>entry.token!==x.token);
            return result({ok:true});
          }
          if(x.action==="native-fold"){
            const groups=new Set(w.previewGroups);
            if(x.open)groups.add(x.group);else groups.delete(x.group);
            w.previewGroups=[...groups];return result({ok:true});
          }
          if(x.action==="attach"){
            const s=sessions.find(s=>s.key===x.root)!;
            const previous=[0,4].slice(2-Math.min(2,x.count));
            const r=rooms.get(x.room)||{root:x.root,version:0,owner:s.key,members:[],events:[]};
            r.members.push({key:s.key,label:s.title,engine:s.engine,ack:0,last:0});
            for(const i of previous)r.events.push({seq:r.events.length+1,engine:s.engine,native:s.key,kind:"origin",prompt:turns[i].text,reply:turns[i?5:3].text,status:"done"});
            if(x.room){r.version++;children.push(s);sessions.splice(sessions.indexOf(s),1)}
            const {events,...room}=r;
            Object.assign(sessions.find(s=>s.key===r.root)!,{poly:room,project_id:x.destination});
            rooms.set(r.root,r);
            return result({root:r.root,room});
          }
          throw Error("本地预览不支持此操作");
        }
        if(a.return_job_id){
          const key=a.engine+":"+a.session_id;
          (transcript[key]??=[...turns]).push({role:"user",text:a.prompt},{role:"assistant",text:"已参考返回的访谈核对结果。"});
        }
        const job=start({...a,id:""});
        job.task_id="";
        if(!a.session_id){
          const id="example-"+job.id,key=a.engine+":"+id;
          sessions.unshift({...session(a.engine,a.prompt.slice(0,50),a.model||""),id,key,project_id:a.project_id});
          job.resolved_session_id=id;
        }else job.resolved_session_id=a.session_id;
        const k=a.engine+":"+job.resolved_session_id;
        (transcript[k]??=a.session_id?[...turns]:[]).push({role:"user",text:a.prompt},{role:"assistant",text:job.output});
        return result({job});
      }
      case "app_reroute_step": {
        const i=task.active_step;
        if(a.expected_job_id!==task.job_id)return result({ok:false,error:"任务已变化"});
        Object.assign(task.steps[i],{engine:a.target_engine,model:"",reasoning_effort:"",resume:-1});
        for(const step of task.steps.slice(i+1))if(step.resume===i)step.resume=-1;
        if(i===0){task.engine=a.target_engine;task.session_id=""}
        return result({job:execute(task,i)});
      }
      case "app_rework":return result({job:execute(task,Math.max(0,task.active_step-1))});
      case "app_run_task": return result({job:task.steps?.length?execute(task,task.active_step||0):start(task)});
      case "app_job_status":return result({job: a.job_id===w.testConflict?.id?w.testConflict:jobs.find(j=>j.id===a.job_id)});
      case "app_fork_codex":{
        const job=start({...w.testConflict,id:"",session_id:"",writer_conflict:false,can_fork:false,error:""},"running");
        sampleBranch(job);
        w.testConflict.can_fork=false;
        w.testConflict.fork_job_id=job.id;
        return result({job});
      }
      case "app_update_task":Object.assign(task,a);return result({task});
      case "app_delete_task": tasks.splice(tasks.indexOf(task),1);return result({ok:true});
      case "app_cancel_job": {
        jobs.find(j=>j.id===a.job_id).status="cancelled";
        const parent = tasks.find(t=>t.job_id===a.job_id);
        if(parent)parent.status="todo";
        return result({ok:true});
      }
      case "app_assign_session":sessions.find(s=>s.id===a.session_id)!.project_id=a.project_id;return result({ok:true});
      case "app_upsert_project":{
        const p=projects.find(p=>p.id===a.id)||project("demo"+ ++seq,a.name,a.parent_id);
        if(a.agy_projects?.[0]==="@poly/harness-projects/v1"){
          const names=JSON.parse(a.agy_projects[1]);
          Object.assign(p,{...a,id:p.id,harness_projects:names,agy_projects:names.agy,codex_projects:names.codex});
        }else Object.assign(p,{...a,id:p.id});
        if(!projects.includes(p))projects.push(p);
        return result({project:p});
      }
      case "app_delete_project":projects.splice(projects.findIndex(p=>p.id===a.project_id),1);return result({ok:true});
      case "app_scan_projects":return result({discovered:[]});
      default:return result({ok:false,error:"预览中未启用此操作"});
    }
  }
}
