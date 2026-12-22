import {html, byId, icon, engineIcon, paint, markdown} from "./markup";
import {engines, jobStates, type Engine, type Detail, type Job} from "./model";
import {configure, choiceChanged, selection, modelControls, type Catalog} from "./controls";
import {controlGroup,groupButtons,groupLabel,openOwner,stopping,type Confirm,type Group} from "./execution";
import {engineOptions} from "./views";
import {FlowEditor} from "./workflows";
import {MessageMenu} from "./message-menu";
import {sessionTitle} from "./forks";

type Part={id:string;can_retry?:boolean;stop_state?:Job["stop_state"];selected?:string;engine:Engine;role:string;status:Job["status"];sid:string;output:string;error:string;cwd:string;model:string};
type Run=Group&{id:string;prompt:string;kind:"parallel"|"flow"|"branch";parts:Part[];task?:string;stage?:string;result_summary?:string;mode:string};
type Note={id:number;created:string;category:string;content:string;source:string;replaces?:number;active:boolean};
type Notes={notes:Note[];history:{seq:number;engine:Engine;prompt:string;reply:string}[]};
type Report=Run&{stop_state?:Job["stop_state"];workspace?:string;output?:string;job_id?:string;engine?:Engine;anchor:string;jobs:Part[];compare?:{total:number;conflicts:number;files:{path:string;overlap:boolean;conflict:boolean;source_changed:boolean;parts:string[]}[];warnings:string[]}};
export type Overview={runs:Run[];count:number;parent?:{root:string;id:string}};
type Hooks={confirm:Confirm;tool:<T>(name:string,args:Record<string,unknown>)=>Promise<T>;refresh:()=>Promise<void>;
  notice:(text:string)=>void;visit:(key:string)=>Promise<void>;job:(id:string)=>Promise<void>;trace:(id:string)=>void};
type Mode="flow"|"parallel"|"branch"|"notes"|"list";
const labels={flow:"编排",parallel:"并行",branch:"从这里创建分支",notes:"长期记忆",list:"协作记录"};
const running=(p:Part)=>p.status==="queued"||p.status==="running"||p.status==="waiting";
const q=<T extends HTMLElement=HTMLElement>(id:string)=>byId<T>("co-"+id);
const val=(id:string)=>q<HTMLInputElement>(id).value;
const btn=(action:string,label:string,id="",style="")=>html`<button type="button" data-do="${action}" data-key="${id}" class="${style}">${label}</button>`;
function rows(runs:Run[],inline=false){
  return html`${runs.map(r=>{
    const working=r.parts.some(running)||r.stage==="running";
    const failed=r.parts.some(j=>j.status==="failed")||r.stage==="failed";
    const stop=r.parts.some(j=>j.status==="cancelled")||r.stage==="todo";
    const answer=r.kind==="branch"?r.parts.find(p=>p.role==="answer"):undefined;
    if(inline && answer?.sid && answer.status==="done"){
      const key=answer.engine+":"+answer.sid;
      const title=sessionTitle(key)||r.prompt;
      return html`<div class="related-session">
        <button class="session-link" data-do="visit" data-key="${key}" title="${title}">
          ${engineIcon(answer.engine,15)}<span class="clip">${title}</span>${icon("right",13)}
        </button>${btn("report","查看结果",r.id)}</div>`;
    }
    return html`<button class="co-run" data-do="report" data-key="${r.id}">
     <span class="co-kind">${answer?engineIcon(answer.engine,15):labels[r.kind]}</span>
     <span class="clip">${r.prompt}</span>
     <span class="co-status ${working?"busy":failed?"bad":""}">${groupLabel(r.control)||(working?"进行中":failed?"有失败":stop?"已停止":r.kind==="flow"?"已完成":r.parts.some(j=>j.role==="summary")?"已汇总":"查看结果")}${icon("right",13)}</span>
    </button>`
  })}`;
}

export class Studio{
  private messageMenu=new MessageMenu((mode,point,source)=>this.launch(mode,point,"",source));
  private dialog=byId<HTMLDialogElement>("studio");
  private draft=byId("continue-form").querySelector("textarea")!;
  private detail?:Detail;
  private execution=false;
  private startDraft="";
  private startGoal="";
  private goal="";
  private forms=new Map<Mode,DocumentFragment>();
  private engine:Engine="codex";
  private state?:Overview;
  private count=16;
  private source:Record<string,unknown>={};
  private point="";
  private quote="";
  private mode:Mode="flow";
  private editor?:FlowEditor;
  private epoch=0;
  private pending=false;
  private token="";
  private timer?:number;
  private list:Note[]=[];
  private result?:Report;
  private noteId?:number;
  constructor(private hooks:Hooks){
    byId("studio-results").addEventListener("click",e=>{
      const b=(e.target as Element).closest<HTMLButtonElement>("button");
      if(!b)return;
      if(b.dataset.do==="parent"||b.dataset.do==="visit")void this.safe(()=>this.hooks.visit(b.dataset.key!));
      else this.launch("list","",b.dataset.key);
    });
    this.dialog.addEventListener("cancel",e=>{if(this.pending)e.preventDefault()});
    this.dialog.addEventListener("close",()=>{
      // A close event from the previous conversation can arrive after
      // the newly selected conversation has already opened its dialog.
      if(!this.dialog.open){this.epoch++;window.clearTimeout(this.timer)}
    });
    this.dialog.addEventListener("click",e=>{
      e.stopPropagation();
      const b=(e.target as Element).closest<HTMLButtonElement>("button");
      if(!b||this.pending)return;
      const a=b.dataset.action;
      if(a){
        if(a==="step-settings")this.editor?.settings(Number(b.dataset.id));
        else this.editor?.edit(a,Number(b.dataset.id));
      }else if(b.dataset.do)void this.safe(()=>this.action(b.dataset.do!,b.dataset.key||""));
    });
    this.dialog.addEventListener("change",e=>{
      if(this.result)this.updateCombine();
      e.stopPropagation();
      const field=e.target as HTMLSelectElement;
      if(field.id==="co-recipe")this.editor?.load(field.value);
      else if(field.closest(".flow-step"))this.editor?.changed(field);
      else if(field.closest(".co-assistant")){
        const area=field.closest<HTMLElement>(".co-assistant")!;
        if(field.name==="assistant")this.setup(area,field.value as Engine);
        else choiceChanged(area,field.name,false);
      }else if(field.id==="co-mode")this.scope();
    });
    this.dialog.addEventListener("keydown",e=>{
      e.stopPropagation();
      if(e.key==="Enter"&&e.target===document.getElementById("co-search")&&!e.isComposing)
        void this.safe(()=>this.fetchNotes());
      const step=(e.target as HTMLElement).closest<HTMLElement>(".flow-step");
      if(step&&e.altKey&&["ArrowUp","ArrowDown"].includes(e.key)){
        e.preventDefault();this.editor?.edit(e.key==="ArrowUp"?"move-step":"lower-step",Number(step.dataset.index))
      }
    });
  }
  leave(){this.messageMenu.close();this.epoch++;this.detail=undefined;this.dialog.close();window.clearTimeout(this.timer)}
  get available(){
    const session=this.detail?.session;
    return !!session&&!this.execution&&!session.is_sidecar&&session.session_kind!=="feishu";
  }
  show(mode:"flow"|"notes"|"list",goal?:string){
    if(!this.available||this.pending||this.dialog.open)return false;
    this.launch(mode,"","",undefined,goal);
    return true;
  }
  render(detail:Detail|undefined,count:number,engine:Engine,execution=false){
    this.detail=detail;this.count=count;this.engine=engine;
    this.state=detail?.poly?.studio||detail?.studio;
    this.execution=execution;
    const all=this.state?.runs||[];
    const parent=execution?undefined:this.state?.parent;
    paint("studio-results",parent||all.length?html`${parent?btn("parent","返回来源会话",parent.root):""}${rows(all.slice(0,2),true)}`:html``);
    this.messageMenu.sync();
    if(!this.available){this.messageMenu.close();return}
    for(const node of byId("transcript").querySelectorAll<HTMLElement>('[data-anchor]:not([data-anchor=""])')){
      this.messageMenu.attach(node);
    }
  }
  private launch(mode:Mode,point="",id="",source?:HTMLElement,goal?:string){
    const d=this.detail;
    if(!d)return;
    this.forms.clear();
    this.point=point;
    this.quote="";
    if(point){
      if(point.startsWith("n:"))this.quote=d.turns[Number(point.slice(2))]?.text||"";
      else{
        const [_,seq,side]=point.split(":");
        const event=d.poly?.events?.find(x=>x.seq===Number(seq));
        this.quote=(side==="q"?event?.prompt:event?.reply)||"";
      }
      if(!this.quote){this.hooks.notice("原消息已变化，请重新选择");return}
    }
    this.source={root:d.poly?.root||d.session.key,project_id:d.session.project_id,timeline:!!d.poly,
      version:d.poly?.version,revision:d.revision,limit:this.count};
    this.startDraft=this.draft.value;
    this.startGoal=this.goal=point?"":goal??this.startDraft;
    this.mode=mode;
    const manual=mode==="flow"||mode==="parallel";
    const tabs=["flow","parallel"] as const;
    // Quote what was visible. Keep the actual anchor, editable source and
    // server-side conversation prefix independent of the visual excerpt.
    const excerpt=mode==="branch"&&(source?.innerText||this.quote).trim().replace(/\s+/g," ");
    this.dialog.innerHTML=html`<header><h2 id="studio-title">${manual?"手动编排":labels[mode]}</h2>
      <button class="icon-btn" data-do="close" aria-label="关闭">${icon("close",16)}</button></header>
      ${excerpt&&html`<blockquote>${excerpt.slice(0,180)}${excerpt.length>180?"…":""}</blockquote>`}
      ${manual&&html`<nav>${tabs.map(k=>btn("tab",labels[k],k))}</nav>`}
      <div id="co-body"></div><div id="co-error" role="alert"></div>`.value;
    this.dialog.showModal();
    this.tab(mode,id);
  }
  private tab(mode:Mode,id=""){
    this.epoch++;
    window.clearTimeout(this.timer);
    this.mode=mode;this.noteId=undefined;
    this.result=undefined;
    q("error").textContent="";
    for(const el of this.dialog.querySelectorAll<HTMLElement>("nav button"))el.setAttribute("aria-pressed",String(el.dataset.key===mode));
    this.dialog.classList.toggle("comparison",!!id);
    const kept=this.forms.get(mode);
    if(kept){
      q("body").replaceChildren(kept);
      this.forms.delete(mode);
      q<HTMLTextAreaElement>("goal").value=this.goal;
      return;
    }
    if(mode==="list"){
      q("body").textContent="读取中…";
      void this.safe(async()=>{
        if(id)return this.report(id);
        const rev=this.epoch;
        const data=await this.call<Overview>("list");
        if(rev!==this.epoch)return;
        q("body").innerHTML=data.runs.length?rows(data.runs).value:"当前会话还没有协作记录";
      });
      return;
    }
    if(mode==="notes"){
      q("body").innerHTML=html`<div id="co-edit">
        <textarea id="co-content" rows="${this.quote?6:3}" maxlength="2000" placeholder="只记录后续仍需遵守或引用的内容" aria-label="记忆内容"></textarea>
        ${this.quote.length>2000&&html`<small id="co-clipped" role="status">原消息较长，已截取开头。保存前可编辑。</small>`}
        <div class="row"><select id="co-category" aria-label="记忆类型">${["决定","要求","目标","产物","资料"].map(k=>html`<option>${k}</option>`)}</select>
        ${btn("new-note","清空")}${btn("save","保存记忆","","primary")}</div></div>
        <div class="row"><input id="co-search" type="search" maxlength="160" placeholder="${this.source.timeline?"搜索记忆和历史对话":"搜索记忆和已加载的消息"}">${btn("search","搜索")}</div>
        <div id="co-notes"></div>`.value;
      const editor=q<HTMLTextAreaElement>("content");
      editor.value=this.quote.slice(0,2000).replace(/[\ud800-\udbff]$/,"");
      editor.focus({preventScroll:true});editor.setSelectionRange(0,0);editor.scrollTop=0;
      void this.safe(()=>this.fetchNotes());
      return;
    }
    this.token=Array.from(crypto.getRandomValues(new Uint32Array(4))).join("-");
    const flow=mode==="flow",parallel=mode==="parallel";
    q("body").innerHTML=html`${this.point?html`<small>只带入截至此处的近期消息，不带入长期记忆。</small>`:""}<textarea id="co-goal" rows="3" maxlength="12000" aria-label="协作指令"
      placeholder="${flow?"在本会话接着做什么？":parallel?"给所有助手同一条指令…":"给新会话的第一条指令…"}"></textarea>
      ${flow?html`<div id="co-workflow">
        <select id="co-recipe" aria-label="选择编排模板"></select>
        <select class="routing" id="co-origin" aria-label="首步会话" disabled><option value="">独立会话</option></select>
        <div id="co-steps"></div>
        <button data-action="add-step">${icon("plus",14)}添加步骤</button></div>`:
        html`<div id="co-people"></div>${parallel?html`<div class="row co-summary">${btn("add","＋ 添加助手")}
        <label>汇总 <select id="co-summary"><option value="">稍后选择</option>${engineOptions()}</select></label></div>`:""}`}
      <div class="co-work"><select id="co-mode" aria-label="工作区">
        <option value="shared">当前工作目录</option>
        <option value="empty">独立空目录</option><option value="copy">独立项目副本</option></select>
        <span id="co-path"></span></div>
      <footer>${btn("start",flow?"启动编排":parallel?"并行发送":"创建分支并发送","","primary")}</footer>`.value;
    q<HTMLTextAreaElement>("goal").value=this.goal;
    this.scope();
    if(flow){
      q("recipe").innerHTML=byId("recipe").innerHTML;
      this.editor=new FlowEditor(e=>this.catalog(e),()=>{},"co-");
      this.editor.load("full");
    }else{
      this.add(this.engine);
      if(parallel){
        this.add(this.engine==="codex"?"agy":"codex");
        q<HTMLSelectElement>("summary").value=this.engine;
      }
    }
    q("goal").focus();
  }
  private scope(){
    const folder=this.detail?.session.cwd||"";
    q("path").textContent=val("mode")==="empty"?"仅带入对话，无法直接修改原项目文件":val("mode")==="copy"?
      "副本跳过隐藏文件、依赖、密钥和链接 · "+folder:"共享原目录 · "+folder;
  }
  private catalog(engine:Engine){return this.hooks.tool<Catalog>("app_list_models",{engine})}
  private setup(row:HTMLElement,engine:Engine){
    row.querySelector("select")!.value=engine;
    row.querySelector("i")!.innerHTML=engineIcon(engine,18).value;
    void configure(row,engine,"co-"+this.token,()=>this.catalog(engine));
  }
  private add(engine:Engine){
    if(q("people").children.length>=4)return;
    const el=document.createElement("div");
    el.className="co-assistant row";
    el.innerHTML=html`<i></i><select name="assistant" aria-label="选择助手">${engineOptions()}</select>
      ${modelControls()}${this.mode==="parallel"?html`<button data-do="remove" class="icon-btn" aria-label="移除助手">${icon("close",14)}</button>`:""}`.value;
    q("people").append(el);
    el.querySelector("button")?.addEventListener("click",e=>{e.stopPropagation();if(!this.pending&&q("people").childElementCount>2){el.remove();this.recount()}});
    this.setup(el,engine);this.recount();
  }
  private recount(){
    if(this.mode!=="parallel")return;
    const count=q("people").childElementCount;
    for(const b of q("people").querySelectorAll<HTMLButtonElement>("button"))b.hidden=count<=2;
    this.dialog.querySelector<HTMLButtonElement>('[data-do="add"]')!.disabled=count>=4;
  }
  private async call<T>(action:string,fields:Record<string,unknown>={}){
    return this.hooks.tool<T>("app_studio",{...this.source,action,...fields});
  }
  private async safe(action:()=>Promise<void>){
    const epoch=this.epoch;
    try{await action()}catch(err){
      const text=err instanceof Error?err.message:String(err);
      if(this.dialog.open && epoch===this.epoch)q("error").textContent=text;
      else if(!this.dialog.open)this.hooks.notice(text);
    }
  }
  private async fetchNotes(){
    const rev=++this.epoch;
    const page=await this.call<Notes>("notes",{query:val("search")}).catch(err=>{if(rev===this.epoch)q("error").textContent=String(err);return undefined});
    if(page&&rev===this.epoch)this.paintNotes(page);
  }
  private paintNotes(data:Notes){
    this.list=data.notes;
    q("notes").innerHTML=html`${data.notes.map(n=>{
      let excerpt="";
      try{
        const source=JSON.parse(n.source);
        if(typeof source?.excerpt==="string")excerpt=source.excerpt;
      }catch{/* A legacy note may have no source metadata. */}
      return html`<article class="co-note ${n.active?"":"off"}">
      <div class="row"><b>${n.category}</b>${!n.active?"已停用":n.replaces?"已更新":""}
      <small>${n.created.slice(0,10)}</small>${n.active?html`${btn("edit","替换",String(n.id))}${btn("retire","停用",String(n.id))}`:""}</div>
      <p>${n.content}</p>${excerpt&&html`<details><summary>原消息</summary>${excerpt}</details>`}</article>`})}
      ${data.history.map(h=>html`<details><summary>${engines[h.engine]} · ${h.prompt.slice(0,60)}</summary><p>${h.prompt}</p><p>${h.reply}</p></details>`)}
      ${!data.history.length&&!data.notes.length?html`<small>${val("search")?"没有匹配记录":"保存后会随当前会话传给助手"}</small>`:""}`.value;
  }
  private updateCombine(){
    const button=this.dialog.querySelector<HTMLButtonElement>('[data-do="combine"]');
    if(!button)return;
    const selected=[...this.dialog.querySelectorAll<HTMLInputElement>("input:checked")].map(el=>el.value);
    const same=this.result?.jobs.some(j=>{
      if(j.role!=="summary"||j.status!=="done"||j.engine!==val("summary")||!j.selected)return false;
      const ids:string[]=JSON.parse(j.selected);
      return ids.length===selected.length&&ids.every(k=>selected.includes(k));
    });
    button.disabled=!selected.length||!!same;
    button.textContent=same?"已汇总所选结果":"汇总所选结果";
  }
  private async report(id:string){
    const rev=this.epoch;
    const data=await this.call<Report>("report",{run:id});
    if(rev!==this.epoch||!this.dialog.open)return;
    const old=this.result;
    const active=data.stage==="running"||data.jobs.some(running)||!!data.control&&["running","stopping","paused","blocked","unconfirmed"].includes(data.control.state);
    this.result=data;
    if(JSON.stringify(old)!==JSON.stringify(data)){
      const diff=data.compare;
      const checked=[...this.dialog.querySelectorAll<HTMLInputElement>("input:checked")].map(e=>e.value);
      const summ=document.getElementById("co-summary") as HTMLSelectElement|null;
      const available=data.jobs.filter(j=>j.role==="answer"&&j.status==="done");
      q("body").innerHTML=html`<div class="row group-head">${btn("records","返回协作记录")}${data.control&&html`<small role="status">${groupLabel(data.control)}</small>${groupButtons(data.run||id,data.control,true)}`}</div>
        <h3>${data.prompt}</h3>${data.anchor?html`<blockquote>${data.anchor}</blockquote>`:""}
        ${data.task?html`<div class="prose" data-ref-cwd="${data.workspace}">${markdown(data.output||data.result_summary||"")}</div>
          <div class="row">${data.control&&data.job_id&&data.stage==="running"&&html`${stopping(data.stop_state)||(data.stop_state==="external"?btn("open-owner","打开原会话",data.job_id):btn("group-stop_step","停止此步",data.job_id))}`}${btn("trace","查看步骤与执行结果",data.task)}${data.output?btn("quote","引用到输入框",data.job_id):""}</div>
          <details><summary>工作目录</summary><code>${data.workspace}</code></details>`:""}
        <div class="co-grid">${data.jobs.map(j=>html`<article class="co-result ${j.role}"><div class="row">
         ${j.role==="answer"&&j.status==="done"&&data.kind==="parallel"?html`<input type="checkbox" aria-label="选取 ${engines[j.engine]} 的结果" value="${j.id}" ${(!old||!old.jobs.some(x=>x.id===j.id&&x.status==="done")||checked.includes(j.id))&&html`checked`}>`:""}
          ${engineIcon(j.engine,17)}<b>${engines[j.engine]}${j.role==="summary"?" · 汇总":""}</b><small>${stopping(j.stop_state)||jobStates[j.status]}</small></div>
          ${j.model?html`<small>${j.model}</small>`:""}
          <div class="prose" data-ref-cwd="${j.cwd}">${markdown(j.output||j.error||"")}</div>
          <div class="row">${running(j)&&!stopping(j.stop_state)?(j.stop_state==="external"?btn("open-owner","打开原会话",j.id):data.control?btn("group-stop_step","停止此步",j.id):btn("stop","停止",j.id)):""}
          ${j.can_retry&&btn("group-retry_step","继续此步",j.id)}${j.sid?btn("visit","进入会话",j.engine+":"+j.sid):""}
            ${j.output?btn("quote","引用到输入框",j.id):""}${btn("job","执行记录",j.id)}</div>
          <details><summary>工作目录</summary><code>${j.cwd}</code></details>
        </article>`)}</div>
        ${diff?html`<details class="co-diff" ${(diff.conflicts||diff.warnings.length)?html`open`:""}><summary>文件变化 ${diff.total} · 冲突 ${diff.conflicts}</summary>
         ${diff.warnings.map(w=>html`<p>${w}</p>`)}
         ${diff.files.map(f=>html`<p class="${f.conflict?"bad":""}">${f.path} · ${f.parts.map(k=>engines[data.jobs.find(j=>j.id===k)?.engine as Engine]||"编排").join(" / ")} ${f.source_changed?"原文件已变更":f.conflict?"内容冲突":f.overlap?"改动相同":""}</p>`)}
         ${diff.total>diff.files.length?"仅显示前 150 项":""}</details>`:""}
        ${!active&&available.length&&data.kind==="parallel"?html`<footer><select id="co-summary" aria-label="汇总助手">${engineOptions()}</select>${btn("combine","汇总所选结果",id,"primary")}</footer>`:""}
        ${btn("reload","刷新结果",id)}`.value;
      if(document.getElementById("co-summary"))q<HTMLSelectElement>("summary").value=summ?.value||this.engine;
    }
    this.updateCombine();
    if(active){window.clearTimeout(this.timer);this.timer=window.setTimeout(()=>void this.safe(()=>this.report(id)),3000)}
  }
  private async action(action:string,id:string){
    q("error").textContent="";
    if(action==="tab"){
      if(this.mode===id||id!=="flow"&&id!=="parallel")return;
      this.goal=val("goal");
      const kept=document.createDocumentFragment();
      kept.append(...q("body").childNodes);
      this.forms.set(this.mode,kept);
      this.tab(id);return
    }
    if(action==="records"){this.tab("list");return}
    if(action==="report"){this.tab("list",id);return}
    if(action==="reload"){await this.report(id);return}
    if(action==="close"){this.dialog.close();return}
    if(action==="search"){await this.fetchNotes();return}
    if(action==="new-note"||action==="edit"){
      document.getElementById("co-clipped")?.remove();
      const item=this.list.find(n=>n.id===Number(id));
      this.noteId=item?.id;
      q<HTMLTextAreaElement>("content").value=item?.content||"";
      q<HTMLSelectElement>("category").value=item?.category||"决定";
      this.dialog.querySelector('[data-do="save"]')!.textContent=item?"替换并保存":"保存记忆";
      q("content").focus();return;
    }
    if(action==="add"){
      const used=[...q("people").querySelectorAll<HTMLSelectElement>('select[name="assistant"]')].map(x=>x.value);
      this.add((["kimi","deepseek","agy","codex"] as Engine[]).find(x=>!used.includes(x))||"codex");return;
    }
    if(["trace","visit","job","quote"].includes(action)){
      const answer=this.result?.jobs.find(j=>j.id===id)||(this.result?.job_id===id?this.result:undefined);
      this.dialog.close();
      if(action==="trace")this.hooks.trace(id);
      if(action==="visit")await this.hooks.visit(id);
      if(action==="job")await this.hooks.job(id);
      if(action==="quote"&&answer?.engine&&answer.output){
        this.draft.value+=(this.draft.value?"\n\n":"")+"引用 "+engines[answer.engine]+" 的结果\n"+answer.output+"\n\n";
        this.draft.dispatchEvent(new Event("input",{bubbles:true}));
        this.draft.focus();
      }
      return;
    }
    this.pending=true;
    this.dialog.setAttribute("aria-busy","true");
    window.clearTimeout(this.timer);
    const rev=this.epoch;
    try{
      if(action==="start"){
        const input=val("goal").trim();
        if(!input)throw new Error("请填写本次指令");
        if(this.dialog.querySelector("[data-loading]"))throw new Error("正在读取模型，请稍后再试");
        const choices=[...this.dialog.querySelectorAll<HTMLElement>(".co-assistant")].map(row=>({
          engine:row.querySelector("select")!.value,...selection(row)}));
        const mode=this.mode;
        await this.call(mode,{token:this.token,prompt:input,mode:val("mode"),anchor:this.point||undefined,
          steps:mode==="flow"?this.editor!.read():undefined,choices:choices.length?choices:undefined,
          summary:mode==="parallel"?val("summary")||undefined:undefined});
        if(rev!==this.epoch)return;
        if(mode!=="branch"&&this.startDraft===this.draft.value&&input===this.startGoal.trim()){
          this.draft.value="";this.draft.dispatchEvent(new Event("input",{bubbles:true}));
        }
        this.dialog.close();await this.hooks.refresh();
        byId("studio-results").scrollIntoView?.({block:"nearest"});
      }else if(action==="save"||action==="retire"){
        const saved=await this.call<Notes>(action,action==="retire"?{note:Number(id)}:{
          category:val("category"),content:val("content").trim(),note:this.noteId,
          anchor:!this.noteId&&this.point?this.point:undefined});
        if(rev!==this.epoch)return;
        q<HTMLInputElement>("search").value="";
        this.paintNotes(saved);
        await this.action("new-note","");
        await this.hooks.refresh();
      }else if(action.startsWith("group-")||action==="open-owner"){
        const report=this.result;
        if(!report||!id)throw Error("请刷新执行记录");
        const flow=report.kind==="flow"&&report.job_id===id&&report.stage==="running";
        const part=report.jobs.find(j=>j.id===id);
        try{
          if(action==="open-owner"){
            if((flow?report.stop_state:part?.stop_state)!=="external")throw Error("任务状态已变化，请刷新");
            await openOwner(this.hooks.tool,id);
          }else{
            const op=action.slice(6);
            const step=op==="retry_step"||op==="stop_step";
            if(step?(!(flow&&op==="stop_step")&&(!part||(op==="retry_step"?!part.can_retry:!running(part)))):id!==(report.run||report.id))
              throw Error("这一步状态已变化，请刷新");
            const response=await controlGroup(this.hooks.tool,this.hooks.confirm,{...report,run:report.run||report.id},op,step?id:"");
            if(response?.message)this.hooks.notice(response.message);
          }
        }finally{
          if(rev===this.epoch&&this.dialog.open)await this.report(report.id);
          await this.hooks.refresh();
        }
      }else if(action==="combine"||action==="stop"){
        if(action==="stop")await this.hooks.tool("app_cancel_job",{job_id:id});
        else{
          const selected=[...this.dialog.querySelectorAll<HTMLInputElement>("input:checked")].map(el=>el.value);
          if(!selected.length)throw new Error("请选择至少一项结果");
          await this.call("combine",{run:id,selected,summary:val("summary")});
        }
        await this.report(this.result!.id);
        await this.hooks.refresh();
      }
    }finally{this.pending=false;this.dialog.removeAttribute("aria-busy")}
  }
}
