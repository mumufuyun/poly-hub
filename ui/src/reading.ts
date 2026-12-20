import {byId} from "./markup";
import type {Detail, Engine, Job, JobSummary} from "./model";
import {transcript, windowShift, type Row} from "./transcript";
import {Viewport} from "./viewport";

export type WireDetail = Omit<Detail,"turns"> & {turns?:Detail["turns"]; unchanged?:boolean};

export function resolveDetail(value:WireDetail, engine:Engine, sid:string, previous?:Detail):Detail {
  if(value.session?.engine!==engine || value.session.id!==sid)throw new Error("会话已变化，请刷新后重试");
  if(value.unchanged){
    if(!value.revision || previous?.revision!==value.revision ||
       previous.session.id!==sid || previous.session.engine!==engine)throw new Error("会话版本已变化，请重新打开");
    const {unchanged,...latest}=value;
    return {...latest,turns:previous.turns};
  }
  if(!Array.isArray(value.turns))throw new Error("会话内容暂不可用，请重试");
  return {...value,turns:value.turns};
}

type Mounted=Pick<Row,"key"|"signature"|"anchors">&{node:HTMLElement};

// A newly started task may acquire an id before its first reply. A resumed,
// forked or shared thread can contain unrelated turns, even with the same prompt.
export function newJobPage(detail:Detail|undefined,job:JobSummary & {fork_from_job?:string}){
  if(!detail||job.session_id||job.fork_from_job||!job.resolved_session_id||
     detail.turn_page?.more||detail.turn_page?.limited||detail.poly||detail.session.poly||
     detail.session.engine!==job.engine||detail.session.id!==job.resolved_session_id||
     detail.jobs[0]?.id!==job.id||detail.jobs[0].status!==job.status)return false;
  const [first,...rest]=detail.turns;
  return first?.role==="user"&&first.text.trim()===job.prompt.trim()&&rest.every(t=>t.role==="assistant");
}

function create(row:Row){
  const template=document.createElement("template");
  template.innerHTML=row.render().value;
  return template.content.firstElementChild as HTMLElement;
}

// Older pages prepend turns. The same text is still on screen, but a branch
// must address its new position in this exact revision.
function reindex(old:Mounted,row:Row){
  if(!row.anchors?.length||row.anchors.every((key,i)=>key===old.anchors?.[i]))return;
  if(old.node.hasAttribute("data-anchor"))old.node.dataset.anchor="n:"+row.anchors[0];
  else old.node.querySelectorAll<HTMLElement>("[data-anchor]").forEach((element,i)=>{
    element.dataset.anchor="n:"+row.anchors![i];
  });
}

// Patch just the changed blocks. WebKit clears a selection even when a node
// merely passes through a DocumentFragment. Keep live details, summaries,
// scroll containers and unrelated paragraphs attached during a refresh.
// Links, action buttons and check marks carry their own changing attributes.
// Replace those leaves instead of keeping a stale destination or status.
const containers=[
  ".prose", ".poly-answer", ".user", ".native-full", ".at-progress", ".at-progress>div",
  ".at-progress section", "summary", "p", "h3", "blockquote", "ul", "ol", "li", "strong", "em", "del",
  ".table-wrap", "table", "thead", "tbody", "tr", "th", "td",
  ".code-block", ".code-block>pre", "code", "code>span"
].join(",");

function mergeBlocks(parent:HTMLElement,source:HTMLElement){
  // A waiting turn keeps its row key. Restore visibility as soon as it resumes.
  if(parent.hidden!==source.hidden)parent.hidden=source.hidden;
  if(source.hasAttribute("data-anchor"))parent.dataset.anchor=source.dataset.anchor;
  if(source.hasAttribute("data-origin"))parent.dataset.origin=source.dataset.origin;
  if(parent.tagName==="OL"){
    if(source.hasAttribute("start"))parent.setAttribute("start",source.getAttribute("start")!);
    else parent.removeAttribute("start");
  }
  if(parent.tagName==="SUMMARY"){
    for(const name of ["title","aria-label"]){
      const value=source.getAttribute(name);
      if(value===null)parent.removeAttribute(name);
      else parent.setAttribute(name,value);
    }
  }
  const action=parent.lastElementChild?.classList.contains("message-actions")?parent.lastElementChild:null;
  if(action&&!parent.dataset.anchor)action.remove();
  let cursor=parent.firstChild;
  if(parent.classList.contains("native-full")&&parent.firstElementChild&&source.firstElementChild){
    // Align by question before patching. A rolling page drops whole pairs
    // at the front. Loading older history adds pairs at the same edge.
    const first=parent.firstElementChild.getAttribute("data-anchor");
    const start=source.firstElementChild.getAttribute("data-anchor");
    if(first!==start){
      const kept=Array.from(parent.children).find(el=>el.getAttribute("data-anchor")===start);
      if(kept){
        while(cursor&&cursor!==kept){cursor.remove();cursor=parent.firstChild}
      }else{
        while(source.firstElementChild&&source.firstElementChild.getAttribute("data-anchor")!==first){
          parent.insertBefore(source.firstElementChild,cursor);
        }
      }
    }
  }
  for(const next of Array.from(source.childNodes)){
    if(!cursor||cursor===action){parent.insertBefore(next,cursor);continue}
    const before=cursor;
    cursor=before.nextSibling;
    if(before.isEqualNode(next))continue;
    if(before instanceof Text&&next instanceof Text&&next.data.startsWith(before.data)){
      before.appendData(next.data.slice(before.length));
    }else if(before instanceof HTMLElement&&next instanceof HTMLElement&&
      before.tagName===next.tagName&&before.className===next.className&&
      before.matches(containers)){
      mergeBlocks(before,next);
    }else before.replaceWith(next);
  }
  while(cursor&&cursor!==action){
    const after=cursor.nextSibling;
    cursor.remove();
    cursor=after;
  }
}

function reconcile(root:HTMLElement,old:Mounted[],rows:Row[]){
  const byKey=new Map(old.map(item=>[item.key,item]));
  const matched=rows.map(row=>{
    // An open group can grow at either end while its first entries roll off.
    const previous=byKey.get(row.key)||row.native?.map(seq=>byKey.get("native:"+seq)).find(item=>!!item);
    if(previous)byKey.delete(previous.key);
    return previous;
  });
  for(const item of byKey.values())item.node.remove();
  let cursor=root.firstElementChild;
  return rows.map((row,i)=>{
    const item=matched[i];
    const node=item?.node??create(row);
    if(cursor===node)cursor=cursor.nextElementSibling;
    else root.insertBefore(node,cursor);
    if(item){
      if(item.signature===row.signature)reindex(item,row);
      else mergeBlocks(node,create(row));
    }
    return {key:row.key,signature:row.signature,anchors:row.anchors,node};
  });
}

export class ReadingPane {
  private turns?:Detail["turns"];
  private events?:NonNullable<Detail["poly"]>["events"];
  private state="";
  private offset=0;
  private stream=byId("stream");
  private root=byId("transcript");
  private more=byId<HTMLButtonElement>("older-turns");
  readonly view=new Viewport(this.stream,this.root,byId("jump-latest"));
  private mounted:Mounted[]=[];
  focusForReading(){
    const pane=this.stream;
    if(pane.ownerDocument.activeElement===pane)return;
    // Scripted focus inherits the browser's last keyboard modality. Keep
    // scrolling on the pane without painting a ring around the transcript.
    pane.dataset.autoFocus="";
    pane.focus({preventScroll:true});
    const clear=()=>{delete pane.dataset.autoFocus};
    if(pane.ownerDocument.activeElement===pane)pane.addEventListener("blur",clear,{once:true});
    else clear();
  }
  toEnd(){
    this.stream.scrollTop=this.stream.scrollHeight;
    this.view.sync();
    this.focusForReading();
  }
  /**
   * Place the latest visible user question near the top of the reading area.
   * A long final answer can extend well below the question, so scrolling to
   * scrollHeight makes a newly opened session appear to have skipped the
   * latest prompt. Hidden questions inside collapsed native groups are
   * ignored and the normal end position remains the fallback.
   */
  toLatestQuestion(){
    const question=[...this.root.querySelectorAll<HTMLElement>(".user")].reverse()
      .find(node=>node.getClientRects().length>0&&node.getBoundingClientRect().height>0);
    if(!question){this.toEnd();return false}
    const streamTop=this.stream.getBoundingClientRect().top;
    const target=this.stream.scrollTop+question.getBoundingClientRect().top-streamTop-18;
    const max=Math.max(0,this.stream.scrollHeight-this.stream.clientHeight);
    this.stream.scrollTop=Math.max(0,Math.min(max,Math.round(target)));
    this.view.sync();
    this.focusForReading();
    return true;
  }
  busy(value:boolean){
    this.more.setAttribute("aria-busy",String(value));
    byId("older-label").textContent=value?"正在读取…":"更早的消息";
  }
  clear(){
    this.root.replaceChildren();
    this.mounted=[];
    this.turns=this.events=undefined;
    this.state="";
    this.offset=0;
  }
  render(detail:Detail|undefined, job:Job|undefined, continuation:JobSummary|undefined, first:boolean, follow:boolean, expanding=false){
    if(job){
      if(job.status==="running"&&!job.output&&newJobPage(detail,job))job=undefined;
      else detail=undefined;
    }
    const state=JSON.stringify([detail?.turn_page,detail?.live_activity?.tools,detail?.trace_page,
      detail?.trace,continuation?.prompt,job?.id,job?.prompt]);
    const turns=detail?.turns;
    const events=detail?.poly?.events;
    if(!first&&this.turns===turns&&this.events===events&&state===this.state)return;
    const focused=document.activeElement;
    const restore=!first&&!follow&&this.turns?this.view.pin():undefined;
    if(first){
      this.clear();
      this.busy(false);
    }
    if(turns&&this.turns)this.offset+=windowShift(this.turns,turns,expanding);
    this.turns=turns;
    this.events=events;
    this.state=state;
    this.more.hidden=!!job||!detail?.turn_page?.more;
    this.more.dataset.id=detail?.session.key||"";
    byId("turn-limit").hidden=!!job||!detail?.turn_page?.limited;
    this.mounted=reconcile(this.root,this.mounted,transcript(detail,job,continuation,this.offset));
    restore?.();
    if(focused===this.more&&this.more.hidden)this.focusForReading();
  }
}
