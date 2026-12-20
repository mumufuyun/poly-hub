import {byId,engineIcon,html,icon,paint} from "./markup";
import {engines,promptText,type Engine,type Job} from "./model";
import {queuedMention,requestId} from "./mentions";

type Tool=<T>(name:string,args?:Record<string,unknown>)=>Promise<T>;
type QueueItem={method?:string;id:string;engine:Engine;prompt:string;root:string;target:string;after?:string;error?:string;reply_to?:number[];
  status:"queued"|"paused"|"failed"|"sending";revision:number};
type Active={stage?:string;job_id:string;engine:Engine;role:string;target:string;root:string;prompt:string;step?:number;lead?:string;status:string};
type Live={job_id:string;turn_id:string;engine:Engine};
type Snapshot={items:QueueItem[];running:Active[];live:Live[];history:{job_id:string;prompt:string;status:string;token:string}[]};
type Scope={root?:string;target?:string;job_id?:string};
export type Intent={kind:"after"|"steer";id:string;label:string;turn?:string;token:string;sent?:string};
type Controls={job?:string;target?:string;intent?:Intent;independent:boolean;busy:boolean};
const empty:Snapshot={items:[],running:[],live:[],history:[]};
const short=(text:string)=>text.replace(/\s+/g," ").trim().slice(0,45);
const isUserTask=(job:Active)=>job.role!=="planner"&&job.role!=="internal_summary";
const queueLabels={queued:"排队中",paused:"已暂停",failed:"未发送",sending:"提交中"};

// The panel does not own a queue or infer delivery from a growing transcript.
// All pending messages, receipts and eligible live turns come from the host.
export class TurnControls {
  private scope="";
  private previous=new WeakMap<HTMLElement,string>();
  private request=0;
  private value:Snapshot=empty;
  private issue="";
  private native=false;
  private list=byId("turn-queue");
  private options=byId<HTMLDetailsElement>("turn-options");
  private form=byId("continue-form");
  private editing=byId<HTMLDialogElement>("queue-edit");
  private open=false;
  private get live(){return this.value.live}
  get active(){return this.value.items.length>0 || this.value.running.length>0}
  constructor(private tool:Tool,private redraw:()=>void,private notify:(message:string)=>void){
    this.options.addEventListener("toggle",()=>{
      if(this.options.open)byId<HTMLDetailsElement>("reply-settings").open=false;
    });
    this.options.addEventListener("focusout",e=>{
      if(e.relatedTarget&&!this.options.contains(e.relatedTarget as Node))this.options.open=false;
    });
  }
  close(){this.options.open=false}
  dismiss(){
    if(!this.options.open)return false;
    this.close();
    this.options.querySelector("summary")?.focus();
    return true;
  }
  private call<T>(op:string,args:Record<string,unknown>={}){
    return this.tool<T>("app_dispatch",{engine:"poly",prompt:"",session_id:JSON.stringify({action:"turns",op,...args})});
  }
  private reset(key:string){
    this.request++;
    this.scope=key;
    this.value=empty;
    this.issue="";
    this.open=false;
    this.close();
    this.editing.close?.();
    this.list.hidden=true;
    paint("turn-queue",html``);
    paint("turn-options-list",html``);
    this.form.removeAttribute("data-steering");
  }
  load(scope?:Scope){
    const key=scope?JSON.stringify(scope):"";
    if(key!==this.scope){this.reset(key);this.native=!!(scope?.target||scope?.job_id)}
    if(!scope)return;
    const stamp=++this.request;
    this.call<Snapshot>("list",scope).then(value=>{
      if(stamp!==this.request)return;
      if(!Array.isArray(value.items)||!Array.isArray(value.running)||!Array.isArray(value.live))throw Error("队列服务暂不可用");
      this.value={...empty,...value};
      this.issue="";
      this.redraw();
    }).catch(e=>{
      if(stamp!==this.request)return;
      this.issue="未能同步待发消息";
      this.value={...this.value,live:[]};
      this.redraw();
    });
  }
  async submit(method:string,args:Record<string,unknown>,intent?:Intent,targetJob?:string){
    const sent=await this.call<{job?:Job;queued?:QueueItem}>("submit",{
      method,args,token:requestId(),after:intent?.kind==="after"?intent.id:undefined,target_job:targetJob
    });
    if(!sent.job&&!sent.queued)throw Error("未能确认提交状态，请先刷新核对");
    return sent;
  }
  private label(id:string){
    const job=this.value.running.find(row=>row.job_id===id);
    const source=[...byId("transcript").querySelectorAll<HTMLElement>("[data-turn-job]")].find(el=>el.dataset.turnJob===id);
    const title=source?.dataset.turnTitle||promptText(job?.prompt||"");
    const engine=this.live.find(l=>l.job_id===id)?.engine||job?.engine;
    return [engine&&engines[engine],job?.step&&job.step>0?"第 "+job.step+" 步":"",short(title)].filter(Boolean).join(" · ")||"当前任务";
  }
  bind(kind:Intent["kind"],id:string):Intent{
    const live=this.live.find(l=>l.job_id===id);
    if(kind==="steer"&&!live)throw Error("当前任务未开放追加，请刷新或排到下一轮");
    return {kind,id,label:this.label(id),turn:live?.turn_id,token:requestId()};
  }
  async supplement(intent:Intent,prompt:string){
    if(!this.available(intent))throw Error("本轮已结束或连接已变化，草稿已保留");
    if(intent.sent!==undefined&&intent.sent!==prompt)intent.token=requestId();
    intent.sent=prompt;
    const reply=await this.call<{status:string}>("steer",{job_id:intent.id,turn_id:intent.turn,prompt,token:intent.token});
    if(reply.status!=="accepted")throw Error("未能确认原生助手已接收，请先核对当前任务。草稿已保留。");
  }
  private available(intent:Intent){
    return this.live.some(l=>l.job_id===intent.id&&l.turn_id===intent.turn);
  }
  async change(action:string,id:string){
    if(action==="expand"){
      this.open=!this.open;
      this.renderQueue();
      return;
    }
    const item=this.value.items.find(row=>row.id===id);
    if(!item||item.status==="sending")throw Error("发送状态已变化，请刷新");
    let prompt:string|undefined;
    if(action==="edit"){
      if(this.editing.open)return;
      const input=this.editing.querySelector("textarea")!;
      const mention=item.method==="app_mention_send"?queuedMention(item.prompt):undefined;
      input.value=mention?.text??item.prompt;
      this.editing.returnValue="cancel";
      this.editing.showModal();
      const ok=await new Promise<boolean>(resolve=>this.editing.addEventListener("close",()=>resolve(this.editing.returnValue==="ok"),{once:true}));
      if(!ok)return;
      prompt=mention?mention.encode(input.value):input.value;
      if(!prompt.trim())throw Error("指令不能为空");
      if(prompt===item.prompt)return;
    }
    await this.call(action,{id,revision:item.revision,prompt});
    this.notify(action==="cancel"?"已撤回":action==="resume"?"已恢复排队":"已更新待发消息");
  }
  private renderQueue(){
    const items=this.value.items;
    this.list.hidden=!items.length&&!this.issue;
    if(this.list.hidden){paint("turn-queue",html``);return}
    const total=items.length;
    const expanded=this.open||total<2;
    const blocked=items.filter(i=>i.status==="paused"||i.status==="failed").length;
    paint("turn-queue",html`${this.issue&&html`<span role="status">${this.issue}</span>`}
      ${total>1&&html`<button class="turn-count" data-action="queue-expand" aria-expanded="${String(expanded)}">${icon("clock",14)}待发 ${total}${blocked?` · ${blocked} 条待处理`:""}${icon(expanded?"up":"down",13)}</button>`}
      ${expanded&&items.map(item=>{
        const prompt=item.method==="app_mention_send"?queuedMention(item.prompt).text:item.prompt;
        const waiting=item.status==="queued"&&item.after;
        const status=waiting?"完成后发送":queueLabels[item.status];
        return html`<div class="turn-item" data-queue-id="${item.id}">
          ${engineIcon(item.engine,15)}<span class="turn-state">${status}</span>
          ${!!item.reply_to?.length&&html`<button type="button" data-action="quote-source" data-id="${item.reply_to[0]}" title="查看引用的回复">${icon("reply",14)}${item.reply_to.length}</button>`}
          <span class="clip" title="${prompt}">${prompt}</span>
          ${item.status!=="sending"&&html`${(item.status==="paused"||item.status==="failed")&&html`<button data-action="queue-resume" data-id="${item.id}">继续</button>`}
          <button data-action="queue-edit" data-id="${item.id}" aria-label="编辑待发消息" title="编辑">${icon("edit",14)}</button>
          <button data-action="queue-cancel" data-id="${item.id}" aria-label="撤回待发消息" title="撤回">${icon("close",15)}</button>`}
        </div>${item.error&&html`<p class="error">${item.error}</p>`}`;
      })}`);
  }
  // Refresh action slots, never replace form controls or the user's draft.
  mount(){
    for(const slot of document.querySelectorAll<HTMLElement>("#transcript [data-turn-job],#native-turn")){
      const id=slot.dataset.turnJob||"";
      const host=slot.id==="native-turn";
      const active=slot.hasAttribute("data-turn-active");
      const stop=slot.dataset.turnStop;
      const confirm=slot.dataset.turnConfirm;
      const external=slot.dataset.nativeStop==="true";
      const label=external?"需在 Codex 原会话中停止":slot.dataset.stopLabel||"停止本次任务";
      const iconOnly=external||!slot.dataset.stopLabel||slot.dataset.stopLabel==="停止";
      const history=this.value.history.filter(row=>host?this.native:row.job_id===id);
      const fragment=html`${active&&html`
        ${confirm&&html`<button type="button" data-action="native-confirm" data-id="${confirm}">在原会话继续</button>`}
        ${stop&&html`<button type="button" class="${iconOnly?"run-stop":""}" data-action="${external?"native-stop":"stop"}" data-id="${stop}" title="${label}" aria-label="${label}">${icon("stop",14)}${!iconOnly&&label}</button>`}`}
        ${history.length>0&&html`<div class="turn-receipts">${history.map(row=>html`<span class="clip" title="${row.prompt}">${row.status==="accepted"?"已接收补充":row.status==="rejected"?"未接收补充":"补充待核实"} · ${row.prompt}</span>`)}</div>`}`;
      if(this.previous.get(slot)!==fragment.value){
        slot.innerHTML=fragment.value;
        this.previous.set(slot,fragment.value);
      }
      slot.hidden=!(active&&(stop||confirm))&&!history.length;
    }
    if(!this.options.hidden){
      const tasks=this.value.running.filter(isUserTask);
      // A single delegated step accepts live input, but a dependent message
      // waits for the lead's summary. Keep both IDs distinct when moving the actions.
      const waitFor=new Map([...byId("transcript").querySelectorAll<HTMLElement>("[data-turn-after]")]
        .map(slot=>[slot.dataset.turnJob,slot.dataset.turnAfter]));
      const options=tasks.flatMap(job=>{
          const id=job.job_id;
          const label=this.label(id);
          const after=waitFor.get(id);
          const covered=after&&after!==id&&tasks.some(t=>t.job_id===after);
          const target=job.role==="lead"?"整轮协作 · "+label:label;
          return [
            this.live.some(l=>l.job_id===id)&&html`<button type="button" data-action="turn-steer" data-id="${id}" title="${label}">补充本轮<span class="clip">${label}</span></button>`,
            !covered&&html`<button type="button" data-action="turn-after" data-id="${id}" title="${target}">完成后发送<span class="clip">${target}</span></button>`
          ];
        });
      paint("turn-options-list",html`${options}`);
    }
  }
  render(c:Controls){
    this.renderQueue();
    const intent=c.intent;
    const steering=intent?.kind==="steer";
    const stale=steering&&!this.available(intent);
    const busy=!!c.target&&this.value.running.some(j=>j.target===c.target&&j.stage!=="coordinating");
    const queued=!!c.target&&this.value.items.some(item=>item.target===c.target&&item.status==="queued");
    const line=intent?((steering?(stale?"本轮暂不可追加":"补充本轮"):"完成后发送")+" · "+intent.label)
      :c.independent?"另开会话执行":(c.busy||busy||queued)&&this.scope?"排到下一轮":"";
    byId("turn-destination").hidden=!line;
    paint("turn-destination",html`${line&&html`<span class="clip" title="${line}">${line}</span>
      ${(intent||c.independent)&&html`<button type="button" data-action="turn-clear" aria-label="取消指定发送方式">${icon("close",14)}</button>`}`}`);
    this.form.toggleAttribute("data-steering",steering);
    this.options.hidden=!this.scope||!!intent||!this.value.running.some(isUserTask);
    if(this.options.hidden)this.close();
    this.mount();
    return {stale,label:steering?"补充到本轮":intent?"完成后发送":line||"发送"};
  }
}
