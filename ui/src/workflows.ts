import { byId, html, paint, icon, iconButton, engineIcon, badge, markdown } from "./markup";
import { configure, choiceChanged, modelControls, selection, type Catalog } from "./controls";
import { engineOptions, duration } from "./views";
import { roles, engines, engineIds, jobStates, stages, relative, promptText, type TaskLink,
  type Step, type Dashboard, type Target, type Engine, type Trace, type Task } from "./model";

const step = (role:Step["role"], engine:Engine, resume=-1): Step => ({role, engine, resume});
const recipes:Record<string,Step[]> = {
  full:[step("plan","agy"),step("execute","codex"),step("verify","codex"),step("summary","agy",0)],
  same_agy:[step("plan","agy"),step("execute","agy",0),step("summary","agy",1)],
  verify:[step("execute","codex"),step("verify","codex")],
  research:[step("execute","kimi"),step("verify","deepseek"),step("summary","agy")],
};

function defaultResume(steps:Step[], index:number): number {
  const s = steps[index];
  if (!s || s.role === "verify") return -1;
  for (let k = index - 1; k >= 0; k--) {
    if (steps[k].engine === s.engine) return k;
  }
  return -1;
}

export function targetOptions(data:Dashboard, engine:string, pid:string, exclude="") {
  const candidates:Target[] = data.targets || data.sessions;
  const list=candidates.filter(t=>t.engine===engine && t.project_id===pid && t.id!==exclude);
  return html`<option value="">新建会话</option>
    ${list.map(t=>html`<option value="${t.id}" ${t.live_state==="running" && html`disabled`}>
      ${t.title} · ${t.id.slice(0,8)}${t.live_state==="running"?" · 执行中": t.store==="agy-app"?" · CLI 接力":""}
    </option>`)}`;
}

export class FlowEditor {
  private steps:Step[]=structuredClone(recipes.full);
  private opened=new WeakSet<Step>();
  private revision=0;
  active=false;
  constructor(private catalog:(e:Engine)=>Promise<Catalog>,private update:()=>void,private prefix="") {}
  get first(){return this.steps[0].engine}
  get origin(){return this.active ? byId<HTMLSelectElement>(this.prefix+"origin").value : ""}
  setMode(active:boolean) {
    this.active=active;
    byId("workflow").hidden=byId(this.prefix+"recipe").hidden=!active;
    byId("single-target").hidden=active;
    byId("new-task").classList.toggle("arranging",active);
    for(const el of document.querySelectorAll<HTMLElement>('[data-action="mode"]'))
      el.setAttribute("aria-pressed",String((el.dataset.id==="flow")===active));
    if(active && !byId(this.prefix+"steps").children.length) this.render();
    this.update();
  }
  load(recipe:string){
    this.steps=structuredClone(recipes[recipe] || recipes.full);
    byId<HTMLSelectElement>(this.prefix+"origin").value="";
    this.render();
  }
  reuse(steps:Step[]){
    // Keep the current goal and project. Discard all saved model and session bindings.
    this.steps=steps.map(({role,engine,resume,instruction})=>({role,engine,resume,instruction}));
    this.opened=new WeakSet(this.steps.filter(s=>s.instruction));
    byId<HTMLSelectElement>(this.prefix+"origin").value="";
    this.custom();
    this.render();
    this.setMode(true);
  }
  private rows(){return [...byId(this.prefix+"steps").querySelectorAll<HTMLElement>(".flow-step")]}
  private capture(){
    this.rows().forEach((row,i)=>{
      const s=this.steps[i];
      s.instruction=row.querySelector("textarea")!.value;
      if(!row.dataset.loading) Object.assign(s,selection(row));
    });
  }
  read(){
    if(this.rows().some(r=>r.dataset.loading))throw new Error("正在读取步骤模型，请稍后再试");
    this.capture();
    return this.steps.map(s=>({...s,instruction:s.instruction?.trim()}));
  }
  settings(index:number){
    const row=this.rows()[index];
    const s=this.steps[index];
    const panel=row.querySelector<HTMLElement>(".step-panel")!;
    const button=row.querySelector<HTMLButtonElement>(".step-settings")!;
    if(panel.hidden)this.opened.add(s);
    else this.opened.delete(s);
    panel.hidden=!this.opened.has(s);
    button.setAttribute("aria-expanded",String(!panel.hidden));
    button.focus({preventScroll:true});
    (panel.hidden?button:row).scrollIntoView?.({block:"nearest"});
  }
  edit(action:string,index:number){
    this.capture();
    const references=this.steps.map(s=>this.steps[s.resume]);
    const old=this.steps.slice();
    let dest=index;
    if(action==="add-step" && this.steps.length<8){
      const prev=this.steps.at(-1);
      const nextEngine=prev ? prev.engine : "codex";
      const added=step("execute",nextEngine);
      dest=this.steps.push(added)-1;
      added.resume=defaultResume(this.steps,dest);
    }else if(action==="remove-step" && this.steps.length>2 && old[index]){
      this.steps.splice(index,1);
      dest=Math.min(index,this.steps.length-1);
    }else if(action==="move-step"||action==="lower-step"){
      dest+=action==="move-step"?-1:1;
      if(!old[index]||!old[dest])return;
      this.steps.splice(dest,0,...this.steps.splice(index,1));
    }else return;
    this.steps.forEach((s,i)=>{
      const prevIdx=old.indexOf(s);
      if(prevIdx<0)return;
      const target=references[prevIdx];
      const pos=this.steps.indexOf(target);
      s.resume=pos<i?pos:-1;
    });
    if(old[0]!==this.steps[0])byId<HTMLSelectElement>(this.prefix+"origin").value="";
    this.custom();
    this.render();
    const row=this.rows()[dest];
    const selector=action==="add-step"?'[name="flow-role"]':'.step-settings';
    row.querySelector<HTMLElement>(selector)!.focus({preventScroll:true});
    row.scrollIntoView?.({block:"nearest"});
  }
  private custom(){byId<HTMLSelectElement>(this.prefix+"recipe").value="custom"}
  changed(el:HTMLSelectElement){
    const row=el.closest<HTMLElement>(".flow-step")!;
    const i=Number(row.dataset.index);
    if(el.name==="model"||el.name==="reasoning_effort"){choiceChanged(row,el.name,false);return}
    if(!el.name.startsWith("flow-"))return;
    this.custom();
    this.capture();
    const s=this.steps[i];
    if(el.name==="flow-engine"){
      s.engine=el.value as Engine; s.model=undefined;s.reasoning_effort=undefined;
      s.resume=defaultResume(this.steps,i);
      for(let j=i+1;j<this.steps.length;j++){
        const st=this.steps[j];
        if(st.resume===i && st.engine!==s.engine)st.resume=-1;
      }
      if(i===0)byId<HTMLSelectElement>(this.prefix+"origin").value="";
    }else if(el.name==="flow-role"){
      s.role=el.value as Step["role"];
      if(s.role==="verify")s.resume=-1;
      else if(s.resume<0)s.resume=defaultResume(this.steps,i);
    }else if(el.name==="flow-resume")s.resume=Number(el.value);
    else return;
    this.render();
    this.rows()[i].querySelector<HTMLElement>(`[name="${el.name}"]`)?.focus({preventScroll:true});
  }
  private render(){
    const rev=++this.revision;
    const origin=byId<HTMLSelectElement>(this.prefix+"origin");
    byId(this.prefix+"steps").innerHTML=html`${this.steps.map((s,i)=>{
      const options=this.steps.map((o,n)=>({n,...o})).filter(o=>o.n<i&&o.engine===s.engine);
      const label="补充指令";
      return html`<div class="flow-step" data-index="${i}">
        <div class="step-main row"><span class="step-index">${i+1}</span>
          <select aria-label="第 ${i+1} 步职责" name="flow-role">${Object.entries(roles).map(([k,v])=>html`<option value="${k}">${v}</option>`)}</select>
          <label class="picker">${engineIcon(s.engine,16)}<select aria-label="第 ${i+1} 步助手" name="flow-engine">${engineOptions()}</select>${icon("down",13)}</label>
          ${options.length>0 ? html`<select class="routing" name="flow-resume" aria-label="第 ${i+1} 步会话">
            <option value="-1">独立会话</option>${options.map(o=>html`<option value="${o.n}">接第 ${o.n+1} 步</option>`)}</select>` :
            html`<span class="routing">${i===0?"":"独立会话"}</span>`}
          <button type="button" class="step-settings" data-action="step-settings" data-id="${i}"
            aria-controls="${this.prefix}step-panel-${i}" aria-expanded="${String(this.opened.has(s))}"
            aria-label="第 ${i+1} 步${label}" aria-keyshortcuts="Alt+ArrowUp Alt+ArrowDown"
            title="${label} · ⌥↑ / ⌥↓ 移动步骤">${icon("settings",15)}<span>${label}</span></button>
          <div class="row step-actions">
            ${i>0 && iconButton("move-step",`第 ${i+1} 步上移`,"up",String(i))}
            ${i<this.steps.length-1 && iconButton("lower-step",`第 ${i+1} 步下移`,"down",String(i))}
            ${this.steps.length>2 && iconButton("remove-step",`删除第 ${i+1} 步`,"close",String(i))}
          </div>
        </div>
        ${modelControls()}
        <div class="step-panel" id="${this.prefix}step-panel-${i}" ${!this.opened.has(s)&&html`hidden`}>
          <textarea rows="2" maxlength="1500" aria-label="第 ${i+1} 步补充指令" placeholder="补充本步的范围、产出或验证条件"></textarea>
        </div>
      </div>`;
    })}`.value;
    this.rows().forEach((row,i)=>{
      const s=this.steps[i];
      if(!i){
        const route=row.querySelector(".routing")!;
        origin.hidden=false;
        route.replaceWith(origin);
      }
      row.querySelector("textarea")!.value=s.instruction??"";
      for(const [key,value] of Object.entries({"flow-role":s.role,"flow-engine":s.engine,"flow-resume":s.resume})){
        const field=row.querySelector<HTMLSelectElement>(`[name="${key}"]`);
        if(field)field.value=String(value);
      }
      void configure(row,s.engine,`step-${rev}-${i}`,()=>this.catalog(s.engine),s.model?s:undefined);
    });
    byId(this.prefix+"workflow").querySelector<HTMLButtonElement>('[data-action="add-step"]')!.disabled=this.steps.length>=8;
    this.update();
  }
}

function stageLabel(t:Task){
  const s=t.steps?.[t.active_step||0];
  return s && ["running","failed"].includes(t.status) ? `${(t.active_step||0)+1}/${t.steps!.length} · ${roles[s.role]} · ${stages[t.status]}` : stages[t.status];
}

function taskLink(link:TaskLink, label:string) {
  return html`<button class="work-link route-link" data-action="trace" data-id="${link.id}" title="${link.title}">
    <span class="route-kind">${label}</span>${badge(link.engine)}
    <span class="clip">${link.title}</span><span class="flow-state ${link.status}">${stages[link.status]}</span>${icon("right",13)}
  </button>`;
}

function sourceLink(key:string, data?:Dashboard) {
  const engine=engineIds.find(id=>key.startsWith(id+":"));
  if(!engine)return html``;
  const id=key.slice(engine.length+1);
  if(!id)return html``;
  const title=(data?.targets||data?.sessions||[]).find(s=>s.engine===engine&&s.id===id)?.title || id.slice(0,12);
  return html`<button class="work-link route-link" data-action="linked-session" data-id="${key}" title="${title}">
    <span class="route-kind">源会话</span>${badge(engine)}<span class="clip">${title}</span>${icon("right",13)}
  </button>`;
}

const originLabels = {manual:"手动回填", selected:"选取回复", edited:"选取后编辑",history:"历史回复",history_edited:"历史回复已编辑"};

export function traceView({task:t,jobs,related,ancestry,ancestry_stop,more_children,origin_job}:Trace, data?:Dashboard){
  const parents=ancestry||related?.filter(link=>link.id===t.parent_task_id)||[];
  const children=related?.filter(link=>link.id!==t.parent_task_id)||[];
  const last=jobs.at(-1);
  const original=jobs.filter(j=>!t.steps?.length||j.step_index===0).reverse().find(j=>j.resolved_session_id||j.session_id);
  const origin=original && original.engine+":"+(t.session_id||original.resolved_session_id||original.session_id);
  const resultShown=t.status==="done" && !!last?.output;
  const ancestryLinks=parents.map((p,i)=>taskLink(p,i===parents.length-1?"来自":i===0&&!ancestry_stop?"起点":"上游"));
  const plan=t.steps?.length?t.steps:[step("execute",t.engine)];
  const interrupted=t.status==="failed" || (t.status==="todo" && last?.status==="cancelled");
  const at=t.active_step||0;
  const canRetryFresh=plan[at]?.resume>=0 || (at===0 && !!t.session_id);
  return html`<div class="trace-top">
    <button data-action="drawer" data-id="records">${icon("clock",14)}执行记录</button>
    ${origin && html`<button data-action="linked-session" data-id="${origin}">${icon("sessions",14)}回到会话</button>`}
    <span class="flow-state ${t.status}" role="status">${stageLabel(t)}</span>
  </div>
  ${(parents.length>0||t.handoff_from_session||ancestry_stop||origin_job)&&html`<nav class="route-origin" aria-label="转交来源">
    ${ancestry_stop&&html`<span class="hint">${ancestry_stop==="limit"?"显示最近 12 级":ancestry_stop==="cycle"?"已停止追溯循环引用":"更早的任务已移除"}</span>`}
    ${ancestryLinks.length<=3 ? ancestryLinks : html`${ancestryLinks[0]}
      <details data-attempt="parents"><summary>中间 ${parents.length-2} 次转交</summary>${ancestryLinks.slice(1,-1)}</details>
      ${ancestryLinks.at(-1)}`}
    ${sourceLink(t.handoff_from_session||"",data)}
    ${origin_job&&html`<button class="work-link route-link origin-job" data-action="job" data-id="${origin_job.id}">
      <span class="route-kind">源记录</span>${badge(origin_job.engine)}
      <span class="clip">${(origin_job.step_index??-1)>=0?`第 ${origin_job.step_index!+1} 步 · `:""}${new Date(origin_job.created_at).toLocaleString("zh-CN",{hour12:false})}</span>${icon("right",13)}
    </button>`}
  </nav>`}
  <h2>${t.title}</h2>
  ${t.cwd && html`<div class="trace-dir">${icon("folder",14)}<span class="clip" title="${t.cwd}">${t.cwd}</span></div>`}
  ${promptText(t.prompt)!==t.title&&html`<div class="trace-goal">${promptText(t.prompt)}</div>`}
  ${t.status==="failed" && html`<p class="error">${t.result_summary || last?.error || "步骤未完成"}</p>`}
  ${resultShown && last && html`<article class="prose trace-result" data-ref-cwd="${last.cwd}">${markdown(last.output)}</article>`}
  <div class="timeline">${plan.map((s,i)=>{
    const results=jobs.filter(j=>!t.steps?.length||j.step_index===i);
    const current=i>at&&t.status!=="done" ? undefined : results.at(-1);
    return html`<div class="milestone ${current?.status||""}">
      <div class="row"><span class="step-index">${current?.status==="done"?icon("check",13):i+1}</span>
        <strong>${roles[s.role]}</strong>${badge(s.engine)}
        <span class="stage-end">${t.status==="failed"&&at===i&&last?.step_index!==i&&t.steps?.length?"未启动":current?jobStates[current.status]:"待执行"}</span></div>
      <div class="trace-body">
        <p>${[s.model, s.reasoning_effort, s.resume>=0?`接第 ${s.resume+1} 步`: i===0&&t.session_id?"指定会话":"独立会话"].filter(Boolean).join(" · ")}</p>
        ${s.instruction&&html`<p>${s.instruction}</p>`}
        ${results.map((j,n)=>html`<details data-attempt="${j.id}">
          <summary>${(j.relay_mode||j.engine!==s.engine)&&badge(j.engine)}${j.relay_mode?`第 ${j.round_no} 轮 · ${j.relay_mode==="call"?"调用":"接手"} · `:results.length>1?`第 ${n+1} 次 · `:""}${results.length>1 ? jobStates[j.status]+" · ":""}${j.reply_origin ? originLabels[j.reply_origin] : j.resolved_session_id?.slice(0,8) || relative(j.created_at)}
            ${duration(j)}</summary>
          ${j.relay_mode && html`<p>${promptText(j.prompt)}</p>`}
          ${j.error&&html`<p class="error">${j.error}</p>`}
          ${j.output&&!(resultShown&&j===last)&&html`<div class="prose" data-ref-cwd="${j.cwd}">${markdown(j.output)}</div>`}
          <div class="attempt-links row">
            <button class="outlined" data-action="job" data-id="${j.id}">${icon("log",14)}查看本步记录</button>
            ${j.resolved_session_id&&html`<button data-action="linked-session" data-id="${j.engine}:${j.resolved_session_id}">打开会话${icon("right",13)}</button>`}
          </div>
        </details>`)}
      </div></div>`;
  })}</div>
  <div class="trace-actions row">
    ${(t.status==="todo"||t.status==="failed") && html`<button class="primary" data-action="run" data-id="${t.id}">${t.status==="failed"?"重试当前步骤":last?"继续执行":"开始执行"}</button>`}
    ${!!t.steps?.length && interrupted && html`<button class="outlined" data-action="reroute" data-id="${t.id}">${icon("swap",14)}换助手继续</button>`}
    ${t.status==="failed" && last?.status==="failed" && last.step_index===at && plan[at]?.role==="verify" && plan.slice(0,at).some(s=>s.role==="execute") &&
      html`<button class="outlined" data-action="rework" data-id="${t.id}">退回执行</button>`}
    ${!!t.steps?.length && interrupted && canRetryFresh && html`<button class="outlined" data-action="retry-fresh" data-id="${t.id}">新会话重试</button>`}
    ${t.status==="running"&&html`<button class="danger" data-action="stop" data-id="${t.job_id}">停止执行</button>`}
    ${plan.length>1&&html`<button data-action="reuse-flow" data-id="${t.id}">${icon("tasks",14)}复用编排</button>`}
  </div>
  ${children.length>0&&html`<nav aria-label="后续任务">${children.map(link=>taskLink(link,"转至"))}
    ${more_children&&html`<span class="hint">显示最近 40 项</span>`}</nav>`}`;
}
