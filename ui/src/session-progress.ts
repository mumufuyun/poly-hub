import { byId, html, icon, paint } from "./markup";
import { type Detail, type Job, jobStates, roles, shortNames, stages, type TaskLink } from "./model";

// Preserve a historical receipt without letting a legacy relay mask a workflow.
export function progressLinks(detail?:Detail, job?:Job){
  const paths=new Map<string,TaskLink>();
  const covered=new Set<string>();
  for(const source of [job,detail]){
    for(const path of source?.relay_routes||[]){
      if(!path.relay?.length&&!path.rounds?.length)continue;
      paths.set(path.id,path);
      covered.add(path.id);
      for(const step of path.relay||[])if(step.task_id)covered.add(step.task_id);
    }
  }
  const result=new Map<string,TaskLink>();
  for(const source of [job,detail]){
    for(const link of source?.task_links||[])if(link.route||!covered.has(link.id))result.set(link.id,link);
  }
  for(const path of paths.values())result.set(path.id,{...path,route:result.get(path.id)?.route});
  const priority=(t:TaskLink)=>t.status==="running"?0:
    t.status==="failed"?1:2;
  return [...result.values()].sort((a,b)=>priority(a)-priority(b));
}

export function matchesRoute(t:TaskLink,key:string){
  return !!key && (t.route?.steps.some(s=>s.key===key) || t.relay?.some(s=>s.key===key));
}

const labels = {...jobStates, pending:"待开始", blocked:"未启动"};

export class SessionProgress {
  private session = "";
  private choice = new Map<string,string>();
  private expanded = new Map<string,boolean>();
  private current?:TaskLink;
  private open = false;
  private region = byId("session-route");

  constructor(private redraw:()=>void) {
    this.region.addEventListener("change", event => {
      if(event.target instanceof HTMLSelectElement) {
        this.select(this.session,event.target.value);
        this.redraw();
        this.region.querySelector("select")?.focus({preventScroll:true});
      }
    });
  }
  snapshot(){return {choice:new Map(this.choice),expanded:new Map(this.expanded)}}
  resume(saved:ReturnType<SessionProgress["snapshot"]>){
    this.choice=saved.choice;
    this.expanded=saved.expanded;
  }
  get selected(){ return this.current?.id || ""; }
  has(key:string){ return this.current && matchesRoute(this.current,key); }
  select(session:string,id:string){ this.choice.set(session,id); }
  toggle(id:string){
    if(id!==this.selected)return;
    this.expanded.set(id,!this.open);
    this.redraw();
  }

  render(session:string,links:TaskLink[],preferred?:string,run?:{id:string;started_at?:string;created_at?:string}){
    this.session=session;
    const flows=links.filter(t=>(t.route?.steps.length||0)>1);
    const chosen=this.choice.get(session);
    const task=this.current=flows.find(t=>t.id===chosen) ||
      flows.find(t=>t.id===preferred) || flows[0];
    this.region.hidden=!task;
    if(!task){paint("session-route",html``);return false;}
    const primary=task.route!.primary || task.owner || "";
    const child=primary && primary!==session && matchesRoute(task,session);
    const action=task.status==="failed"?"处理":"详情";
    const controls=html`
      ${flows.length>1 && html`<select aria-label="切换编排">${flows.map(f=>html`
        <option value="${f.id}" ${f.id===task.id?"selected":""}>${f.title}</option>`)}</select>`}
      ${child && html`<button data-action="route-session" data-id="${primary}">回到发起会话</button>`}
      <button data-action="trace" data-id="${task.id}">${action}${icon("right",12)}</button>`;
    this.open=this.expanded.get(task.id)??(task.status!=="done" || !!child);
    const {steps,active}=task.route!;
    const keys=Array.from(new Set(steps.map(s=>s.key).filter(Boolean)));
    const here=steps[active];
    const stopped=here.status==="cancelled";
    const stage=shortNames[here.engine]+" "+roles[here.role];
    // A workflow can run in a different assistant from its main session.
    // Suppress the duplicate activity line only for this active step.
    const covered=task.status==="running" && (run ? run.id===here.job_id : session===primary||session===here.key);
    const start=covered&&(run?.started_at||run?.created_at);
    const state=task.status==="running" ? stage+(here.status==="queued"?"排队中":"中") :
      task.status==="failed" ? stage+(here.status==="blocked"?"未启动":"失败") :
      stopped?"已停止":stages[task.status];
    paint("session-route",html`
      <div class="route-head">
        <button class="route-toggle" data-action="fold-route" data-id="${task.id}" title="${task.title}"
          aria-expanded="${String(this.open)}" aria-label="${this.open?"收起":"展开"}编排 · ${task.title} · ${state}">
          ${icon(this.open?"down":"right",14)}<b>${active+1}/${steps.length}</b>
          <span class="route-state ${task.status}">${state}</span>
          ${start&&Number.isFinite(Date.parse(start))&&html`<time class="timer" data-start="${start}"></time>`}
          ${keys.length>0 && html`<span class="route-count">${keys.length} 个会话</span>`}
        </button>
        ${controls}
      </div>
      ${this.open && html`<ol class="route-steps" style="--step-count:${Math.min(4,steps.length)}">
        ${steps.map((s,i)=>{
          const same=!!s.key && s.key===session;
          const link=s.key && !same;
          const name=!s.key ? labels[s.status] : s.key===primary ? "发起会话" : "会话 "+(keys.indexOf(s.key)+1);
          const reused=s.key && steps.slice(0,i).some(p=>p.key===s.key);
          const caption=(reused?"沿用":"")+name;
          const label=roles[s.role]+" · "+shortNames[s.engine];
          const tip=[label,labels[s.status],s.key&&caption,same&&"当前会话",s.key].filter(Boolean).join(" · ");
          const content=html`<span class="route-mark">${s.status==="done"?icon("check",12):
            s.status==="failed"||s.status==="blocked"?"!":i+1}</span>
            <span class="route-name">${label}</span>
            <span class="route-caption">${caption}${link?" ↗":""}${same&&!reused?" · 当前":""}</span>`;
          return html`<li class="step-${s.status}" title="${tip}">
            ${link?html`<button data-action="route-session" data-id="${s.key}" aria-label="${tip}">${content}</button>`:
              html`<div role="group" aria-label="${tip}" aria-current="${same?"true":"false"}">${content}</div>`}
          </li>`;
        })}
      </ol>`}`);
    return covered;
  }
}
