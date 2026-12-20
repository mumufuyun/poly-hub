import {coordination,type Coordination} from "./mentions";
import {keepTarget} from "./controls";
import {byId,engineIcon,html,icon,markdown,paint,userText} from "./markup";
import {forkLink} from "./forks";
import type {ForkLink} from "./model";
import type {Row} from "./transcript";
import {engineIds,engines,shortNames,type Engine,type Session,type Dashboard,type Job,type TaskLink} from "./model";

export type Participant={key:string;engine:Engine;label:string;ack:number;last:number;step?:boolean;viewOnly?:boolean;failed?:boolean;clock?:string;linked?:boolean;unavailable?:boolean};
export type Entry=ForkLink & {can_continue?:boolean;excluded?:boolean;native_delivery?:Job["native_delivery"];coordination?:Coordination;seq:number;native:string;engine:Engine;prompt:string;reply:string;job?:string;task_id?:string;
  status:Job["status"];kind:"native"|"origin"|"say"|"call";context_mode?:string;model?:string;reasoning_effort?:string;
  execution?:{engine:Engine;session:string;job?:string;status:Job["status"];trace_available?:boolean}};
export type Room={extra_dirs?:string[];conversation_id?:string;requests?:import("./dialogue").Decision[];pending?:number;assets?:import("./dialogue").Reference[];studio?:import("./studio").Overview;root:string;version:number;owner:string;members:Participant[];events?:Entry[];more?:boolean;missing?:string[];task_links?:TaskLink[]};
export type RoomResponse=
  | {poly:Room;revision?:string;unchanged?:false}
  | {root:string;revision:string;unchanged:true};
export function owner(r:Room){
  return r.members.find(m=>m.key===r.owner)?.engine || r.owner.split(":")[0] as Engine;
}
export function nativeRow(parent:Session,m:Participant):Session{
  const id=m.key.slice(m.engine.length+1);
  return {...parent,poly:undefined,poly_parent:parent.key,id,key:m.key,short_id:id.slice(0,8),engine:m.engine,title:m.label,
    live_state:"idle",live_detail:"",active_job:null,derived_from:undefined,model:"",reasoning_effort:undefined};
}
function replies(e:Entry){
  const working=["queued","running"].includes(e.status);
  const phase=e.native_delivery?.phase;
  const step=e.coordination?.steps[0];
  const delegateActive=e.coordination?.steps.length===1&&step?.job&&["queued","running","waiting"].includes(step.status);
  const stopLabel=phase==="active"?"请在 Codex 原会话停止":phase==="pending"||phase==="submitting"?"撤回":
    phase==="confirm"?"取消发送":e.coordination?"停止协作":"停止";
  const contextLabel=e.context_mode === "handoff" ? "摘要交接" :
    e.context_mode === "fork" ? "复制会话" : e.context_mode === "new" ? "新会话" :
    e.context_mode === "reuse" || e.context_mode === "native" ? "继续原生会话" : "";
  const modelLabel=[e.model,e.reasoning_effort].filter(Boolean).join(" · ");
  if(e.status==="waiting"&&!e.coordination)return html`<div class="poly-answer" data-seq="${e.seq}" hidden></div>`;
  return html`<div class="poly-answer" data-seq="${e.seq}">
    ${e.coordination&&coordination(e.coordination)}
    ${(!e.coordination||!working||phase)&&html`<div class="poly-byline ${e.engine}">
      <button data-action="poly-native" data-id="${e.native}" title="${e.execution?.trace_available?"查看完整执行":"查看原生会话"}" ${!e.native?"disabled":""}>
        ${engineIcon(e.engine,16)} ${e.execution?.trace_available?"查看完整执行":engines[e.engine]}${e.native&&icon("right",12)}</button>
      ${phase==="confirm"&&html`<span>${e.native_delivery?.reason}</span>`}
      ${e.kind==="call"&&html`<span>${e.status==="done"?"已返回":"临时调用"}</span>`}
      ${contextLabel&&html`<span class="poly-context" title="${contextLabel}">${contextLabel}</span>`}
      ${modelLabel&&html`<span class="poly-model clip" title="${modelLabel}">${modelLabel}</span>`}
      ${e.can_continue&&html`<button class="resume-original" data-action="continue-stopped" data-id="${e.job}">${icon("right",12)} 继续原指令</button>`}
      ${working&&!e.coordination&&html`<span class="poly-working">${e.status==="queued"?"等待执行":"执行中"}</span>`}
      ${e.fork_job_id?forkLink(e):e.status==="failed"&&html`<button data-action="job" data-id="${e.job}">执行失败 ${icon("right",12)}</button>`}
      ${e.status==="cancelled"&&html`<span>已停止</span>`}
    </div>`}
    ${e.job&&html`<div class="turn-actions" data-turn-job="${e.job}" data-turn-title="${e.prompt.slice(0,80)}"
      data-turn-stop="${phase==="withdraw"?"":e.job}" data-stop-label="${stopLabel}" data-stop-disabled="${String(phase==="active")}"
      data-turn-confirm="${phase==="confirm"?e.job:""}" ${working&&!delegateActive&&"data-turn-active"}></div>`}
    ${!e.fork_job_id&&e.reply&&html`<div class="prose assistant" data-anchor="${e.status==="done"?"p:"+e.seq+":a":""}">${markdown(e.reply)}</div>`}
  </div>`;
}
function prompt(e:Entry){
  return html`<article class="user" data-anchor="p:${e.seq}:q">${userText(e.prompt)}</article>`;
}
export function timeline(room:Room):Row[]{
  const groups:Entry[][]=[];
  for(const e of room.events||[]){
    const prev=groups.at(-1);
    if(e.kind==="native"&&prev?.[0].kind==="native"&&prev[0].native===e.native&&prev[0].excluded===e.excluded)prev.push(e);
    else groups.push([e]);
  }
  const output:Row[]=[];
  for(const g of groups){
    const e=g[0];
    if(e.kind!=="native"){
      output.push({key:"q:"+e.seq,signature:e.prompt,render:()=>prompt(e)},
        {key:"p:"+e.seq,signature:JSON.stringify(e),render:()=>replies(e)});
      continue;
    }
    // The oldest entry can fall off the page on every refresh. The newest
    // one stays in the next window as long as these two groups overlap.
    const last=g.at(-1)!;
    output.push({key:"native:"+last.seq,signature:JSON.stringify(g),native:g.map(x=>x.seq),
      render:()=>html`<details class="native-turns" data-origin="${e.seq}">
      <summary>${engineIcon(e.engine,16)}${engines[e.engine]} 原生记录 · ${g.length} 轮${e.excluded&&" · 已排除"}<span class="native-outline clip">${last.prompt.split("\n")[0]}</span></summary>
      <button class="context-option" data-action="exclude-turns" data-id="${g.map(x=>x.seq).join(",")}">${e.excluded?"已排除 · 恢复共享":"从后续共享中排除"}</button><div class="native-full">${g.map(x=>[prompt(x),replies(x)])}</div></details>`});
  }
  if(!room.events)output.push({key:"sync",signature:"",render:()=>html`<p class="empty">正在同步会话…</p>`});
  return output;
}

export function targetPicker(data:Dashboard,room:Room|undefined,root:string,project:string,
                             engine:Engine,choice:string|undefined,turns?:{role:string;text:string}[],withTeam=false,busy=false){
  // Count only native threads of this assistant in this conversation. Project
  // candidates and the new-thread action must never make the picker appear.
  const members=room?.members||[];
  const summary=room&&data.sessions.find(s=>s.key===room.root);
  const native=members.filter(m=>m.engine===engine&&!m.unavailable&&!room?.missing?.includes(m.key)&&
    !/:poly-[a-f0-9]{32}$/.test(m.key)).sort((a,b)=>b.last-a.last);
  const ready=data.turns_version===1?native:native.filter(m=>!summary?.busy_natives?.includes(m.key));
  const show=!!room?.events&&(!busy||data.turns_version===1)&&ready.length>1;
  // A temporarily busy primary thread still has its native queue. Do not
  // switch an automatic continuation to a new thread just because it is busy.
  const linked=!show&&choice===undefined&&!ready.some(m=>!m.step)?native:ready;
  byId("reply-target-field").hidden=!show||choice==="";
  // The select still supplies the destination for send and context preview.
  if(!room&&root.startsWith(engine+":"))linked.push({key:root,engine,label:"当前会话",ack:0,last:0});
  const suggested=linked.find(m=>m.key===room?.owner)||linked.find(m=>!m.step);
  const dest=byId<HTMLSelectElement>("reply-target");
  const others=show?(data.targets||[]).filter(t=>t.engine===engine&&t.project_id===project&&t.live_state!=="running"&&
    engine+":"+t.id!==root&&!members.some(m=>m.key===engine+":"+t.id)):[];
  const caption=engines[engine]+" 原生会话";
  byId("reply-target-label").textContent=caption;
  dest.setAttribute("aria-label",caption);
  const name=(m:Participant)=>m.label.trim().slice(0,60)||engines[m.engine];
  const option=(m:Participant)=>{
    const occupied=summary?.busy_natives?.includes(m.key);
    const disambiguate=linked.some(n=>m.key!==n.key&&name(n)===name(m));
    return html`<option value="${m.key}">${m===suggested?(room?"续用 · ":"续用"):""}${name(m)}${occupied?" · 执行中":""}${disambiguate?" · "+m.key.split(":")[1].slice(0,6):""}</option>`;
  };
  paint("reply-target",html`${suggested&&option(suggested)}
    ${linked.filter(m=>m!==suggested).map(option)}
    <option value="" ${room&&data.turns_version===1&&suggested&&"hidden"}>${room&&choice===""?"另开会话执行":"新建原生会话"}</option>
    ${others.length>0&&html`<optgroup label="关联同项目的其他会话">${others.map(t=>html`<option value="${engine+":"+t.id}">${t.title.slice(0,60)}</option>`)}</optgroup>`}`);
  keepTarget(dest,choice??suggested?.key??"");
  const member=linked.find(m=>m.key===dest.value);
  const events=(room?.events||[]).filter(e=>!e.excluded&&e.status==="done"&&(withTeam||(e.native!==dest.value&&e.seq>(member?.ack||0))));
  const requests=room?events.map(e=>({engine:e.engine,prompt:e.prompt})):
    (turns||[]).filter(t=>t.role==="user").map(t=>({engine:root.split(":")[0] as Engine,prompt:t.text}));
  const preview=byId<HTMLInputElement>("share-context").checked?requests.slice(-2):[];
  const info=byId("shared-preview");
  const isLinked=!!dest.value&&!member&&dest.value!=="__missing__";
  info.hidden=!(room||preview.length||isLinked);
  paint("shared-preview",html`${isLinked&&html`<p>仅同步关联后的新增对话。</p>`}
    ${room?.conversation_id&&html`<button type="button" class="context-option" data-action="context-view">上下文 · ${events.length} 轮 · ${room.assets?.filter(a=>!a.excluded).length||0} 份材料 ${icon("right",12)}</button>`}
    ${preview.map(e=>html`<div class="clip" title="${e.prompt.slice(0,240)}">${shortNames[e.engine]} · ${e.prompt.slice(0,78)}</div>`)}`);
  const title="发送给 "+engines[engine];
  byId("reply-settings").querySelector("summary")!.title=title+" · "+(dest.selectedOptions[0]?.text||"新建会话");
  byId("reply-target").title=dest.selectedOptions[0]?.text||"新建会话";
  byId("reply-settings").classList.toggle("custom",choice!==undefined||!byId<HTMLInputElement>("share-context").checked);
}
