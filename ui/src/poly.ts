import {coordination,type Coordination} from "./mentions";
import {keepTarget} from "./controls";
import {byId,engineIcon,html,icon,markdown,paint,userText} from "./markup";
import {forkLink} from "./forks";
import type {ForkLink} from "./model";
import type {Row} from "./transcript";
import {engineIds,engines,shortNames,type Engine,type Session,type Dashboard,type Job,type TaskLink} from "./model";

export type Participant={key:string;engine:Engine;label:string;ack:number;last:number;linked?:boolean};
export type Entry=ForkLink & {coordination?:Coordination;seq:number;native:string;engine:Engine;prompt:string;reply:string;job?:string;task_id?:string;
  status:Job["status"];kind:"native"|"origin"|"say"|"call";context_mode?:string;model?:string;reasoning_effort?:string};
export type Room={studio?:import("./studio").Overview;root:string;version:number;owner:string;members:Participant[];events?:Entry[];more?:boolean;missing?:string[];task_links?:TaskLink[]};
export type RoomResponse=
  | {poly:Room;revision?:string;unchanged?:false}
  | {root:string;revision:string;unchanged:true};
export function owner(r:Room){
  return r.members.find(m=>m.key===r.owner)?.engine || r.members[0].engine;
}
export function nativeRow(parent:Session,m:Participant):Session{
  const id=m.key.slice(m.engine.length+1);
  return {...parent,poly:undefined,poly_parent:parent.key,id,key:m.key,short_id:id.slice(0,8),engine:m.engine,title:m.label,
    live_state:"idle",live_detail:"",active_job:null,derived_from:undefined,model:"",reasoning_effort:undefined};
}
function replies(e:Entry){
  const working=["queued","running"].includes(e.status);
  return html`<div class="poly-answer" data-seq="${e.seq}">
    <div class="poly-byline ${e.engine}">
      <button data-action="poly-native" data-id="${e.native}" title="查看原生会话" ${!e.native?"disabled":""}>
        ${engineIcon(e.engine,16)} ${engines[e.engine]}${e.native&&icon("right",12)}</button>
      ${e.kind==="call"&&html`<span>${e.status==="done"?"已返回":"临时调用"}</span>`}
      ${working&&!e.coordination&&html`<span class="poly-working">${e.status==="queued"?"等待执行":"执行中"}</span>`}
      ${e.fork_job_id?forkLink(e):e.status==="failed"&&html`<button data-action="job" data-id="${e.job}">执行失败 ${icon("right",12)}</button>`}
      ${e.status==="cancelled"&&html`<span>已停止</span>`}
    </div>
    ${e.coordination&&coordination(e.coordination)}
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
    if(e.kind==="native"&&prev?.[0].kind==="native"&&prev[0].native===e.native)prev.push(e);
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
      <summary>${engineIcon(e.engine,16)}在 ${engines[e.engine]} 中继续了 ${g.length} 轮<span class="native-outline clip">${last.prompt.split("\n")[0]}</span></summary>
      <div class="native-full">${g.map(x=>[prompt(x),replies(x)])}</div></details>`});
  }
  if(!room.events)output.push({key:"sync",signature:"",render:()=>html`<p class="empty">正在同步会话…</p>`});
  return output;
}

export function targetPicker(data:Dashboard,room:Room|undefined,root:string,project:string,
                             engine:Engine,choice:string|undefined,turns?:{role:string;text:string}[],withTeam=false){
  const linked=(room?.members||[]).filter(m=>m.engine===engine&&!/:poly-[a-f0-9]{32}$/.test(m.key)).sort((a,b)=>b.last-a.last);
  if(!room&&root.startsWith(engine+":"))linked.push({key:root,engine,label:"当前会话",ack:0,last:0});
  const suggested=linked.find(m=>m.key===room?.owner)||linked[0];
  const dest=byId<HTMLSelectElement>("reply-target");
  const others=(data.targets||[]).filter(t=>t.engine===engine&&t.project_id===project&&t.live_state!=="running"&&
    engine+":"+t.id!==root&&!linked.some(m=>m.key===engine+":"+t.id));
  const name=(m:Participant)=>m.key===room?.owner?"当前会话":m.label.slice(0,46)||engines[m.engine];
  paint("reply-target",html`${linked.map(m=>html`<option value="${m.key}">${name(m)}${linked.some(n=>m.key!==n.key && name(n)===name(m))?" · "+m.key.split(":")[1].slice(0,6):""}</option>`)}
    <option value="">新建会话</option>
    ${others.length>0&&html`<optgroup label="关联项目内已有会话">${others.map(t=>html`<option value="${engine+":"+t.id}">${t.title.slice(0,52)}</option>`)}</optgroup>`}`);
  keepTarget(dest,choice??suggested?.key??"");
  const member=linked.find(m=>m.key===dest.value);
  const events=(room?.events||[]).filter(e=>e.status==="done"&&(withTeam||(e.native!==dest.value&&e.seq>(member?.ack||0))));
  const requests=room?events.map(e=>({engine:e.engine,prompt:e.prompt})):
    (turns||[]).filter(t=>t.role==="user").map(t=>({engine:root.split(":")[0] as Engine,prompt:t.text}));
  const preview=byId<HTMLInputElement>("share-context").checked?requests.slice(-2):[];
  const info=byId("shared-preview");
  const isLinked=!!dest.value&&!member&&dest.value!=="__missing__";
  info.hidden=!(preview.length||isLinked);
  paint("shared-preview",html`${isLinked&&html`<p>仅同步关联后的新增对话。</p>`}
    ${preview.map(e=>html`<div class="clip" title="${e.prompt.slice(0,240)}">${shortNames[e.engine]} · ${e.prompt.slice(0,78)}</div>`)}`);
  const title="发送给 "+engines[engine];
  byId("reply-settings").querySelector("summary")!.title=title+" · "+(dest.selectedOptions[0]?.text||"新建会话");
  byId("reply-target").title=dest.selectedOptions[0]?.text||"新建会话";
  byId("reply-settings").classList.toggle("custom",choice!==undefined||!byId<HTMLInputElement>("share-context").checked);
}
