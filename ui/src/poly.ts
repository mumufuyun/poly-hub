import {stopping} from "./execution";
import {coordination,type Coordination} from "./mentions";
import {keepTarget} from "./controls";
import {byId,engineIcon,html,icon,markdown,paint,userText} from "./markup";
import {forkLink} from "./forks";
import {historySources,quotable,replyAction,type Source} from "./replies";
import type {ForkLink} from "./model";
import type {Row} from "./transcript";
import {engineIds,engines,shortNames,promptText,type Engine,type Session,type Dashboard,type Job,type TaskLink} from "./model";

export type Participant={key:string;engine:Engine;label:string;ack:number;last:number;step?:boolean;viewOnly?:boolean;failed?:boolean;clock?:string;linked?:boolean;unavailable?:boolean};
export type LiveExecutionEvent={seq:number;job:string;at:string;source:string;kind:string;name?:string;status?:string;text?:string;input?:string;output?:string;path?:string};
export type LiveExecution={job:string;engine:Engine;status:Job["status"]|string;started_at?:string;updated_at?:string;events:LiveExecutionEvent[];total:number;counts?:Record<string,number>;current?:string;elapsed_seconds?:number;source_available?:boolean;notice?:string};
export type Entry=ForkLink & {stop_state?:Job["stop_state"];can_continue?:boolean;excluded?:boolean;native_delivery?:Job["native_delivery"];coordination?:Coordination;seq:number;native:string;engine:Engine;prompt:string;reply:string;job?:string;task_id?:string;
  reply_to?:number[];reply_sources?:Source[];anchor_seq?:number;anchor_used?:boolean;
  status:Job["status"];kind:"native"|"origin"|"say"|"call";context_mode?:string;model?:string;reasoning_effort?:string;
  execution?:{engine:Engine;session:string;job?:string;status:Job["status"];trace_available?:boolean};live_execution?:LiveExecution};
export type Room={reply_version?:number;extra_dirs?:string[];conversation_id?:string;requests?:import("./dialogue").Decision[];pending?:number;assets?:import("./dialogue").Reference[];studio?:import("./studio").Overview;root:string;version:number;owner:string;members:Participant[];events?:Entry[];more?:boolean;missing?:string[];task_links?:TaskLink[]};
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
export const deliveryCaptions={confirm:"等你确认",approved:"正在核对设置",submitting:"正在发送",
  pending:"已提交",withdraw:"正在撤回",active:"执行中"};

function hasThread(e:Entry,room:Room){
  return !!e.native&&e.native.startsWith(e.engine+":")&&!/:poly-[a-f0-9]{32}$/.test(e.native)&&
    !room.missing?.includes(e.native)&&!!room.members?.some(m=>m.key===e.native&&!m.unavailable);
}
function progressLabel(kind:string,name=""){
  if(kind==="status"&&name==="推理")return "推理";
  return ({action:"执行动作",file_change:"文件变更",permission:"权限请求",error:"错误",status:"状态"} as Record<string,string>)[kind]||"执行事件";
}
function progressStatus(value:string){
  return ({in_progress:"进行中",pending:"等待中",waiting:"等待确认",completed:"已完成",failed:"失败",cancelled:"已停止",connected:"已连接"} as Record<string,string>)[value]||value;
}
function progressBody(event:LiveExecutionEvent){
  return [event.text,event.output,event.path?`路径：${event.path}`:""].filter(Boolean).join("\n");
}
function progressTime(value:string){
  const parsed=Date.parse(value||"");
  return Number.isFinite(parsed)?new Date(parsed).toLocaleTimeString("zh-CN",{hour12:false}):value?.slice(11,19)||"";
}
function executionEvents(e:Entry){
  // The server filters these markers. Keep a defensive UI filter so an older
  // snapshot cannot expose the transport's userMessage or echo the prompt.
  const prompt=(e.prompt||"").replace(/\s+/g," ").trim();
  const raw=e.live_execution?.events||[];
  const results=raw.filter(event=>event.kind==="tool_result");
  const transportMarkers=new Set(["taskstarted","taskstart","taskcomplete","taskcompleted","taskfinished","turnstarted","turncomplete","turncompleted","turnfinished","tokencount","sessionstarted","sessionupdated"]);
  let resultIndex=0;
  let action:LiveExecutionEvent|undefined;
  const visible:LiveExecutionEvent[]=[];
  const appendAction=(event:LiveExecutionEvent)=>{
    if(!action){
      action={...event,kind:"action",name:"执行动作",status:event.status,text:"",output:"",path:""};
      visible.push(action);
    }
    const result=results[resultIndex++];
    const next=result?.status||event.status||action.status;
    if(next)action.status=next;
  };
  raw.forEach(event=>{
    const name=(event.name||"").replace(/[ _-]/g,"").toLowerCase();
    const text=(event.text||event.output||"").replace(/\s+/g," ").trim();
    const textName=text.replace(/[ _-]/g,"").toLowerCase();
    if(name==="usermessage"||event.kind==="tool_result")return;
    // Tool details belong to the full execution trace. Collapse the whole
    // tool phase into one public action row instead of repeating an anonymous
    // row for every underlying call.
    if(event.kind==="tool_call"){appendAction(event);return;}
    // Transport lifecycle markers are useful to the backend, but carry no
    // user-facing progress. They should never become visible timeline rows.
    if(event.kind==="status"&&(transportMarkers.has(name)||transportMarkers.has(textName)))return;
    const state=(event.status||"").toLowerCase();
    if(event.kind==="status"&&!text)return;
    if(prompt&&event.kind==="status"&&["completed","done"].includes(state)&&
      ["codex","antigravity","kimicode","deepseekharness"].includes(name)&&text===prompt
      )return;
    visible.push(event);
  });
  return visible;
}
function runStateCaption(state:string){
  return ({queued:"已提交",running:"执行中",waiting:"等待确认",done:"已完成",completed:"已完成",failed:"执行失败",cancelled:"已停止"} as Record<string,string>)[state]||"执行中";
}
// The disclosure and stop control are siblings. A stop click cannot navigate
// or expand the wrong task, even with multiple runs inside one conversation.
function runLine(e:Entry,room:Room){
  const phase=e.native_delivery?.phase;
  const step=e.coordination?.steps[0];
  const engine=step?.engine||e.engine;
  const id=step?.job||e.job;
  const state=step?.status||e.status;
  const target=step?(step.sid?engine+":"+step.sid:""):hasThread(e,room)?e.native:"";
  const model=[step?.model||(!step&&e.model),step?.reasoning_effort||(!step&&e.reasoning_effort)].filter(Boolean).join(" · ");
  const caption=e.native_delivery?.waiting??(phase?deliveryCaptions[phase]:runStateCaption(state));
  const status=step?.stop_state||e.stop_state;
  const events=executionEvents(e);
  const label=phase==="withdraw"?caption:stopping(status)||caption;
  const controls="run-details-"+e.seq;
  const external=phase==="active";
  return html`<div class="poly-answer" data-seq="${e.seq}">
    <div class="run-shell">
      <div class="run-line">
        <button type="button" class="run-toggle ${step?"at-row":""}" data-action="run-toggle" data-id="${id}"
                aria-expanded="true" aria-controls="${controls}" title="收起执行过程" aria-description="执行过程">
          ${engineIcon(engine,16)}<b>${engines[engine]}</b><i class="status ${state}" aria-hidden="true"></i>
          <span class="run-caption clip" role="status">${label}</span>
          ${events.length&&html`<span class="run-live-count" role="status">${events.length} 条事件</span>`}
          ${icon("right",14)}
        </button>
        ${id&&html`<div class="turn-actions" data-turn-job="${id}" data-turn-title="${(step?.task||e.prompt).slice(0,80)}"
          data-turn-stop="${phase==="withdraw"?"":e.job||id}" data-native-stop="${String(external)}" data-stop-state="${status}" data-stop-group="${e.coordination?.control?.can_stop?e.coordination.run:""}" data-turn-after="${e.job||id}"
          data-stop-label="${phase==="pending"||phase==="submitting"?"撤回":""}" data-turn-active></div>`}
      </div>
      <div id="${controls}" class="run-details">
        ${external&&html`<p class="run-help" role="status" hidden>这轮由 Codex 控制。请在 Codex 客户端打开对应会话，点击停止。</p>`}
        ${events.length&&html`<section class="live-execution" aria-label="执行进度">
          <header class="live-execution-head"><b>执行进度</b></header>
          <div class="live-events">
            ${events.map(event=>html`<article class="live-event kind-${event.kind}">
              <div class="live-event-top"><span>${progressLabel(event.kind,event.name)}${event.name&&event.name!==progressLabel(event.kind,event.name)?` · ${event.name}`:""}${event.status?` · ${progressStatus(event.status)}`:""}</span><time>${progressTime(event.at)}</time></div>
              ${progressBody(event)&&html`<pre>${progressBody(event)}</pre>`}
            </article>`)}
          </div>
        </section>`}
        <div class="run-meta">
          <time class="timer" hidden></time>
          ${model&&html`<span>${model}</span>`}
          ${target&&html`<button type="button" class="run-open" data-action="${step?"at-visit":"poly-native"}" data-id="${target}">打开原会话 ${icon("right",12)}</button>`}
        </div>
      </div>
    </div>
    ${step&&e.job&&html`<div class="turn-actions" data-turn-job="${e.job}" data-turn-title="${e.prompt.slice(0,80)}"></div>`}
  </div>`;
}
function replies(e:Entry,room:Room){
  const working=["queued","running"].includes(e.status);
  const phase=e.native_delivery?.phase;
  const step=e.coordination?.steps[0];
  const delegateActive=e.coordination?.steps.length===1&&step?.job&&["queued","running","waiting"].includes(step.status);
  if(working&&phase!=="confirm"&&(!e.coordination||
    (delegateActive&&(!e.coordination.control||e.coordination.control.state==="running")&&e.coordination.phase==="working"&&step?.status!=="waiting"&&!step?.error&&!step?.denied&&!step?.retry?.length))){
    return runLine(e,room);
  }
  const stopLabel=phase==="pending"||phase==="submitting"?"撤回":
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
      ${e.fork_job_id?forkLink(e):e.status==="failed"&&html`<button data-action="job" data-id="${e.job}">${stopping(e.stop_state)||"执行失败"} ${icon("right",12)}</button>`}
      ${e.status==="cancelled"&&!e.coordination&&html`<span>已停止</span>${!e.can_continue&&hasThread(e,room)&&e.job&&html`<button class="resume-original" type="button" data-action="draft-continue" title="回到原会话编辑后继续" data-id="${e.job}">${icon("play",12)}继续</button>`}`}
    </div>`}
    ${e.job&&html`<div class="turn-actions" data-turn-job="${e.job}" data-turn-title="${e.prompt.slice(0,80)}"
      data-turn-stop="${phase==="withdraw"?"":e.job}" data-stop-label="${stopLabel}" data-native-stop="${String(phase==="active")}"
      data-stop-state="${e.stop_state}" data-turn-confirm="${phase==="confirm"?e.job:""}" ${working&&!delegateActive&&(!e.coordination?.control||e.stop_state==="external")&&"data-turn-active"}></div>`}
    ${!e.fork_job_id&&e.reply&&html`<div class="prose assistant" data-anchor="${e.status==="done"?"p:"+e.seq+":a":""}">${markdown(e.reply)}</div>`}
    ${room.reply_version===1&&quotable(e)&&replyAction(e)}
  </div>`;
}
function prompt(e:Entry,room:Room){
  return html`<article class="user" data-anchor="p:${e.seq}:q">${historySources(e,room)}${userText(e.prompt)}</article>`;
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
      output.push({key:"q:"+e.seq,signature:JSON.stringify([e.prompt,e.reply_to,e.reply_sources]),render:()=>prompt(e,room)},
        {key:"p:"+e.seq,signature:JSON.stringify([e,hasThread(e,room),room.reply_version]),render:()=>replies(e,room)});
      continue;
    }
    // The oldest entry can fall off the page on every refresh. The newest
    // one stays in the next window as long as these two groups overlap.
    const last=g.at(-1)!;
    output.push({key:"native:"+last.seq,signature:JSON.stringify([g,room.reply_version]),native:g.map(x=>x.seq),
      render:()=>html`<details class="native-turns" data-origin="${e.seq}">
      <summary>${engineIcon(e.engine,16)}${engines[e.engine]} 原生记录 · ${g.length} 轮${e.excluded&&" · 已排除"}<span class="native-outline clip">${last.prompt.split("\n")[0]}</span></summary>
      <button class="context-option" data-action="exclude-turns" data-id="${g.map(x=>x.seq).join(",")}">${e.excluded?"已排除 · 恢复共享":"从后续共享中排除"}</button><div class="native-full">${g.map(x=>[prompt(x,room),replies(x,room)])}</div></details>`});
  }
  if(!room.events)output.push({key:"sync",signature:"",render:()=>html`<p class="empty">正在同步会话…</p>`});
  return output;
}

export function targetPicker(data:Dashboard,room:Room|undefined,root:string,project:string,
                             engine:Engine,choice:string|undefined,turns?:{role:string;text:string}[],withTeam=false,busy=false,quoting=false){
  // Count only native threads of this assistant in this conversation. Project
  // candidates and the new-thread action must never make the picker appear.
  const members=room?.members||[];
  const summary=room&&data.sessions.find(s=>s.key===room.root);
  const native=members.filter(m=>m.engine===engine&&!m.unavailable&&!room?.missing?.includes(m.key)&&
    !/:poly-[a-f0-9]{32}$/.test(m.key)).sort((a,b)=>b.last-a.last);
  const ready=data.turns_version===1?native:native.filter(m=>!summary?.busy_natives?.includes(m.key));
  const show=!!room?.events&&(!busy||data.turns_version===1)&&(ready.length>1||
    (quoting&&ready.length===1&&!!choice&&!ready.some(m=>m.key===choice)));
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
