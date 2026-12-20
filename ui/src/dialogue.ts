import {byId,html,engineIcon,icon,paint,markdown} from "./markup";
import {engines,type Engine} from "./model";
import type {Room} from "./poly";
export type Reference={url:string;title:string;source:string;revision:number;checked:string;seq:number;excluded:boolean};
export type Decision={id:string;lead:string;job:string;kind:"ask"|"resume"|"confirm"|"material"|"search"|"read"|"write";engine:Engine;
  step:number;sid:string;state:string;question?:string;multiple?:boolean;options?:string[];choices?:{url:string;title:string;time?:string}[];
  target?:string;details?:string;references?:boolean;account?:string;since?:string;until?:string;query?:string;draft?:string;url?:string;revision?:number;title?:string;
  created:number;ready:boolean;stale?:boolean;expired?:boolean;result:string};
const open=(d:Decision)=>d.state==="open"||d.state==="executing";
function card(d:Decision){
  const button=(a:string,t:string,primary=false)=>html`<button type="button" data-action="decision-${a}" data-id="${d.id}" class="${primary?"primary":""}">${t}</button>`;
  const documents=d.choices||[];
  const legacyMaterials=d.kind==="material"&&!d.references;
  const read=d.kind==="read",lookup=d.kind==="search";
  const question=d.question||(lookup?"在飞书查找相关文档？":read?"允许读取选中的原文？":"请补充材料");
  const rich=(title:string,url:string)=>html`<button type="button" class="doc-link" data-action="decision-link" data-id="${url}">${title} ${icon("external",13)}</button>`;
  return html`<section class="decision" id="req-${d.id}" aria-label="${question}">
    <div class="decision-source">${engineIcon(d.engine,16)} ${engines[d.engine]} ${!!d.step&&" · 第 "+d.step+" 步"}${d.account&&" · 飞书用户 "+d.account}</div>
    <strong>${question}</strong>
    ${d.kind==="confirm"&&html`<div class="proposal-target">${d.target}</div><pre>${d.details}</pre>`}
    ${d.result&&html`<p class="error">${d.result}</p>`}
    ${lookup&&html`<p>关键词「${d.query}」 · 创建时间 ${d.since?.slice(0,16).replace("T"," ")} 至 ${d.until?.slice(0,16).replace("T"," ")}（北京时间）</p><p>最多 15 条标题和链接，不查聊天记录。</p>`}
    ${read&&html`${documents.map(x=>html`<div>${rich(x.title,x.url)}<small>${x.url}</small></div>`)}
      <p>每篇最多将前 6000 字交给本步骤的 ${engines[d.engine]}。结论将进入主会话。</p>`}
    ${(read||lookup)&&html`<small>本次有效至 ${new Date((d.created+900)*1000).toLocaleTimeString("zh-CN",{hour:"2-digit",minute:"2-digit"})}</small>`}
    ${d.state==="executing"?d.stale?button("close","操作中断，先核对"):html`<p>正在核对结果…</p>`:!d.ready?html`<p>等待其他步骤返回…</p>`:
      html`${!d.expired?html`${d.kind==="ask"&&html`${d.options?.map(x=>html`<label><input type="${d.multiple?"checkbox":"radio"}" name="answer-${d.id}" value="${x}">${x}</label>`)}
      <textarea rows="2" data-field="answer" placeholder="输入回答或补充说明" aria-label="回答"></textarea>`}
      ${d.kind==="material"&&d.references&&html`${documents.map(x=>html`<label><input type="checkbox" value="${x.url}">${x.title}</label>`)}
        <textarea rows="2" data-field="answer" placeholder="补充文字、文件路径或链接" aria-label="补充材料"></textarea>`}
      ${legacyMaterials&&html`${documents.map(x=>html`<div class="candidate"><label><input type="checkbox" value="${x.url}">${x.title} ${x.time}</label>${rich("",x.url)}</div>`)}
        <textarea rows="2" data-field="links" placeholder="粘贴一至两篇飞书文档链接" aria-label="文档链接"></textarea>
        <div class="decision-actions"><input data-field="query" type="search" placeholder="飞书关键词" aria-label="飞书关键词">${button("lookup","在飞书查找")}</div>
        <details><summary>直接补充文字或文件路径</summary><textarea data-field="answer" rows="2" aria-label="补充材料"></textarea>${button("answer","提交文字并继续")}</details>`}`:html`<p>请求已过期，请重新确认。</p>`}
      <div class="decision-actions">
        ${!d.expired&&(d.kind==="resume"?button("resume","继续原指令",true):d.kind==="confirm"?button("confirm","仅允许这一次",true):d.kind==="ask"?button("answer","回答并继续",true):d.kind==="material"?legacyMaterials?button("choose","选定材料",true):button("answer","补充并继续",true):
        button("allow",lookup?"允许查找一次":"允许本次读取",true))}
        ${(lookup||read)&&button("back","重新选择")}
        ${button("deny",d.kind==="resume"?"取消":d.kind==="ask"||d.kind==="material"?"结束本轮":"拒绝并停止")}</div>`}
    </section>`;
}
type Saved={value:string;checked:boolean};
const responses=new Map<string,Saved[]>();
// Answers typed before switching sessions belong to the old view's memory.
const fields=(node:HTMLElement)=>Array.from(node.querySelectorAll<HTMLInputElement>("input,textarea"));
function rememberResponses(region:HTMLElement){
  region.querySelectorAll<HTMLElement>(".decision").forEach(el=>responses.set(el.id,fields(el).map(e=>({value:e.value,checked:e.checked}))));
}
export function savedResponses(){
  rememberResponses(byId("room-decisions"));
  return new Map(responses);
}
export function restoreResponses(saved:Map<string,Saved[]>){
  for(const [id,fields] of saved)responses.set(id,fields);
}
export function showDecisions(room:Room|undefined,child?:string){
  const region=byId("room-decisions");
  rememberResponses(region);
  const records=(room?.requests||[]).filter(d=>!child||d.engine+":"+d.sid===child)
    .map(d=>d.kind==="write"&&open(d)?{...d,state:"retired",result:"旧草稿已保留"}:d);
  const pending=records.filter(open),past=records.filter(r=>!open(r)&&r.kind!=="material"&&(r.state!=="changed"||r.kind==="write"));
  const jump=byId("jump-request");
  jump.hidden=!pending.length;
  jump.textContent="待处理 "+pending.length;
  paint("room-decisions",html`${!!past.length&&html`<details class="decision-log"><summary>已处理 · ${past.length}</summary>
    ${past.map(r=>html`<div>${engines[r.engine]} ${!!r.step&&" · 第 "+r.step+" 步"}${r.question&&html`<p>${r.question}${r.target&&" · "+r.target}</p>`}<div class="prose">${markdown(r.result)}</div>${r.draft&&html`<details><summary>查看草稿</summary><pre>${r.draft}</pre></details>`}</div>`)}</details>`}
    ${pending.map(card)}`);
  for(const d of records)if(!open(d))responses.delete("req-"+d.id);
  region.querySelectorAll<HTMLElement>(".decision").forEach(el=>fields(el).forEach((e,i)=>{
    const prior=responses.get(el.id)?.[i];if(!prior)return;
    if(e.type==="checkbox"||e.type==="radio")e.checked=prior.checked;
    else if(e.value!==prior.value)e.value=prior.value;
  }));
}
export function replyArgs(id:string,action:string){
  const card=byId("req-"+id);
  if(!card||!card.querySelector(`[data-action="decision-${action}"]`))throw Error("请求已变化，请刷新");
  const read=(name:string)=>card.querySelector<HTMLInputElement>(`[data-field="${name}"]`)?.value.trim()||"";
  const values=Array.from(card.querySelectorAll<HTMLInputElement>("input:checked"),e=>e.value);
  const answer=[...(read("links")||card.querySelector("[data-field=query]")?[]:values),read("answer")].filter(Boolean).join("\n");
  const links=[...values,read("links")].join("\n");
  if(action==="answer"&&!answer)throw Error("请先回答问题");
  if(action==="choose"&&!links.trim())throw Error("请选择材料或粘贴链接");
  return {action,id,answer,links,query:read("query")};
}
export function sharedView(room:Room,dest:string,include:boolean,team:boolean){
  const ack=room.members.find(m=>m.key===dest)?.ack||0;
  const rows=(room.events||[]).filter(e=>!e.excluded&&e.status==="done"&&(team||e.native!==dest&&e.seq>ack));
  const docs=room.assets?.filter(a=>!a.excluded)||[];
  return html`<form method="dialog" class="context-view"><h2 id="confirm-title">共享上下文</h2>
    <p>${include?(team?"本轮分工会使用近期公开对话和材料引用。":"以下为可见范围内尚未接收的对话，长内容会压缩。"):"本轮不附带共享记录。原生助手仍保留自己的历史。"}</p>
    ${include&&!!room.extra_dirs?.length&&html`<h3>附加目录</h3>${room.extra_dirs.map(path=>html`<div>${path}</div>`)}`}
    ${include&&html`${rows.map(e=>html`<details><summary>${engines[e.engine]} · ${e.prompt.slice(0,62)}</summary><pre>${e.prompt+"\n\n"+e.reply}</pre></details>`)}
    ${!rows.length&&html`<p>没有新增对话</p>`}
    ${!!docs.length&&html`<h3>材料引用 · ${docs.length}</h3>${docs.slice(0,20).map(a=>html`<div>${a.title} ${a.revision?"· v"+a.revision:""}<small>${a.url}</small></div>`)}`}`}
    <footer><button>关闭</button></footer></form>`;
}
