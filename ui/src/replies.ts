import {byId,engineIcon,html,icon,paint} from "./markup";
import {engines,type Engine} from "./model";
import type {Entry,Room} from "./poly";

export type Source=Pick<Entry,"seq"|"engine"|"prompt"|"reply">;
type Quote=Source & {native:string};
export type ReplyDraft={sources:Quote[];initial:{engine:Engine;dest?:string};manual?:boolean;team?:boolean};

export function quotable(e:Entry){
  return e.status==="done"&&!e.excluded&&!e.fork_job_id&&!!e.reply?.trim();
}
// Sequence is the order of questions on screen, independent of completion time.
// Folded native imports are opt-in only. Do not infer a reference from them.
export function visibleReply(room?:Room){
  if(room?.reply_version!==1)return;
  return room.events?.slice().reverse().find(e=>e.kind!=="native"&&quotable(e))?.seq;
}
const excerpt=(s:string)=>s.replace(/^[#>*\s-]+/,"").replace(/\s+/g," ").trim().slice(0,160);
function label(q:Source){
  return excerpt(q.prompt)||excerpt(q.reply)||"第 "+q.seq+" 轮";
}
function preview(q:Source){
  const text=excerpt(q.reply);
  return engines[q.engine]+" · "+label(q)+(text?"\n"+text:"");
}
export function changeQuote(room:Room,selected:ReplyDraft|undefined,seq:number,remove:boolean,engine:Engine,dest?:string){
  const sources=(selected?.sources||[]).filter(q=>q.seq!==seq);
  if(!remove&&sources.length===(selected?.sources.length||0)){
    const e=room.events?.find(e=>e.seq===seq);
    if(!e||!quotable(e))throw Error("这条回复已不可用，请重新选择");
    if(sources.length>=8)throw Error("一次最多引用 8 条回复");
    sources.push({seq,native:e.native,engine:e.engine,prompt:excerpt(e.prompt),reply:excerpt(e.reply)});
  }
  return sources.length?{sources,initial:selected?.initial||{engine,dest}}:undefined;
}
export function sourceThread(room:Room,q:Quote){
  return q.native&&q.native.startsWith(q.engine+":")&&!/:poly-[a-f0-9]{32}$/.test(q.native)&&
    room.members.some(m=>m.key===q.native&&!m.unavailable)&&!room.missing?.includes(q.native)?q.native:"__missing__";
}
export function replyAction(e:Entry){
  return html`<button type="button" class="quote-reply" data-action="quote-reply" data-id="${e.seq}" aria-pressed="false"
    title="回复这条消息，可选择多条">${icon("reply",14)}回复</button>`;
}
export function historySources(e:Entry,room:Room){
  if(!e.reply_to?.length)return html``;
  return html`<span class="quote-history">${e.reply_to.map(seq=>{
    const q=e.reply_sources?.find(s=>s.seq===seq)||room.events?.find(x=>x.seq===seq&&!x.excluded);
    return html`<button type="button" data-action="quote-source" data-id="${seq}" title="${q?preview(q):"查看原回复"}">${icon("reply",13)}${q&&engineIcon(q.engine,14)}<span class="clip">${q?label(q):"第 "+seq+" 轮"}</span></button>`;
  })}</span>`;
}
export function updatePressed(ref?:ReplyDraft){
  for(const button of document.querySelectorAll<HTMLButtonElement>("#transcript .quote-reply")){
    const on=!!ref?.sources.some(q=>q.seq===Number(button.dataset.id));
    if(button.getAttribute("aria-pressed")!==String(on)){
      button.setAttribute("aria-pressed",String(on));
      button.title=on?"取消引用":"回复这条消息，可选择多条";
    }
  }
}
export function renderQuotes(ref:ReplyDraft|undefined,missing:boolean){
  const bar=byId("reply-quotes");
  bar.hidden=!ref;
  if(!ref){paint("reply-quotes",html``);return}
  paint("reply-quotes",html`${ref.sources.map(q=>html`<div class="quote-chip">
    <button type="button" data-action="quote-source" data-id="${q.seq}" title="${preview(q)}"
      aria-label="查看原回复 · ${preview(q)}">${engineIcon(q.engine,15)}<span class="clip">${label(q)}</span><span class="clip quote-excerpt">${q.reply}</span></button>
    <button type="button" data-action="quote-remove" data-id="${q.seq}" aria-label="取消引用 · ${label(q)}" title="取消引用">${icon("close",13)}</button>
  </div>`)}${missing&&html`<button type="button" class="quote-missing" data-action="quote-choose">原会话不可用，选择其他会话 ${icon("right",12)}</button>`}`);
}
export function showSource(seq:number){
  const answer=byId("transcript").querySelector<HTMLElement>('.poly-answer[data-seq="'+seq+'"]');
  const text=answer?.querySelector<HTMLElement>('.prose[data-anchor="p:'+seq+':a"]');
  if(!text)return false;
  const group=text.closest("details");
  if(group)group.open=true;
  text.classList.remove("quote-found");
  void text.offsetWidth;
  text.classList.add("quote-found");
  text.scrollIntoView({block:"start",inline:"nearest"});
  return true;
}
