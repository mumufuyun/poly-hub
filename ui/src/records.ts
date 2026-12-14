import { byId, html, icon, paint } from "./markup";
import { type Dashboard, type Task } from "./model";
import { taskRecords } from "./panels";

type Cursor = Pick<Task,"updated_at"|"id">;
export type RecordPage = {tasks:Task[];next:Cursor|null};

// The service pages standalone dispatches and workflows in a single stable order.
export class TaskHistory {
  private search=byId<HTMLInputElement>("record-search");
  private scope=byId<HTMLSelectElement>("record-scope");
  private engine=byId<HTMLSelectElement>("record-engine");
  private status=byId<HTMLSelectElement>("record-status");
  private data?:Dashboard;
  private requested?:string;
  private timer?:number;
  private version=0;
  private key="";
  private cursors:Cursor[]=[];
  private page?:RecordPage;
  private composing=false;
  constructor(private read:(params:Record<string,unknown>)=>Promise<RecordPage>){
    this.search.addEventListener("compositionstart",()=>{this.composing=true});
    this.search.addEventListener("compositionend",()=>{this.composing=false;this.load(160)});
    this.search.addEventListener("input",()=>{if(!this.composing)this.load(160)});
    this.search.addEventListener("keydown",event=>{
      if(event.key==="Enter" && !event.isComposing && !this.composing){event.preventDefault();this.load()}
    });
    for(const select of [this.scope,this.engine,this.status])
      select.addEventListener("change",()=>this.load());
  }
  find(id:string){return this.page?.tasks.find(t=>t.id===id)}
  reset(project="all",status="all"){
    this.requested=project;
    this.search.value="";
    this.status.value=status;
    this.engine.value="all";
    this.key="";
    this.cursors=[];
  }
  leave(){
    this.version++;
    window.clearTimeout(this.timer);
    this.composing=false;
    this.data=undefined;
    paint("record-jump",html``);
  }
  show(data:Dashboard){
    if(this.data===data && this.key)return;
    this.data=data;
    const id=this.requested??(this.scope.value||"all");
    this.requested=undefined;
    paint("record-scope",html`<option value="all">所有项目</option>
      ${data.projects.map(p=>html`<option value="${p.id}">${p.name}</option>`)}
      <option value="unassigned">未归类</option>`);
    this.scope.value=[...this.scope.options].some(o=>o.value===id)?id:"all";
    if(!this.composing)this.load();
  }
  navigate(direction:string){
    if(!this.data)return;
    if(direction==="older" && this.page?.next)this.cursors.push(this.page.next);
    else if(direction==="newer" && this.cursors.length)this.cursors.pop();
    else if(direction==="first")this.cursors=[];
    else if(direction!=="retry")return;
    this.load(0,true);
  }
  private load(delay=0,navigating=false){
    const data=this.data;
    if(!data)return;
    const filters={query:this.search.value.trim(),project_id:this.scope.value,
                   engine:this.engine.value,status:this.status.value};
    const key=JSON.stringify(filters);
    const version=++this.version;
    window.clearTimeout(this.timer);
    for(const select of [this.engine,this.scope,this.status]){
      select.classList.toggle("filtered",select.value!=="all");
      select.title=select.selectedOptions[0]?.text||"";
    }
    const list=byId("record-list");
    list.setAttribute("aria-busy","true");
    if(this.key!==key)this.cursors=[];
    if(this.key!==key || navigating){
      this.page=undefined;
      byId("records").scrollTop=0;
      paint("record-pages",html``);
      paint("record-jump",html``);
      paint("record-list",html`<p role="status" class="empty">查找执行记录…</p>`);
    }
    this.key=key;
    const before=this.cursors.at(-1);
    const fetchPage=async()=>{
      try{
        const page=await this.read({...filters,before,limit:20});
        if(version!==this.version)return;
        if(!page.tasks.length && before){
          // The last row on this page may have been completed or deleted elsewhere.
          this.navigate("first");return;
        }
        this.page=page;
        const paged=!!before||!!page.next;
        paint("record-list",html`${taskRecords(data,page.tasks,paged)}
          ${!page.tasks.length&&html`<p class="empty" role="status">没有符合条件的记录</p>`}`);
        paint("record-jump",html`${paged&&html`
          <button class="icon-btn" aria-label="上一页记录" data-action="record-page" data-id="newer" ${!before&&html`disabled`}>${icon("right",15)}</button>
          <span class="hint">第 ${this.cursors.length+1} 页</span>
          <button class="icon-btn" aria-label="下一页记录" data-action="record-page" data-id="older" ${!page.next&&html`disabled`}>${icon("right",15)}</button>`}`);
        paint("record-pages",html`${paged&&html`
          ${this.cursors.length>1&&html`<button data-action="record-page" data-id="first">首页</button>`}
          ${!!before&&html`<button data-action="record-page" data-id="newer">上一页</button>`}
          <span class="hint" role="status">第 ${this.cursors.length+1} 页</span>
          ${!!page.next&&html`<button class="outlined" data-action="record-page" data-id="older">下一页${icon("right",13)}</button>`}`}`);
        if(navigating && (document.activeElement===document.body || document.activeElement===byId("drawer")))
          list.querySelector<HTMLElement>("button[data-action=trace],button[data-action=job]")?.focus({preventScroll:true});
      }catch(error){
        if(version!==this.version)return;
        this.page=undefined;
        paint("record-jump",html``);
        paint("record-list",html`<p class="error" role="status">${error instanceof Error?error.message:"读取记录失败"}</p>`);
        paint("record-pages",html`<button class="outlined" data-action="record-page" data-id="retry">重试</button>`);
      }finally{
        if(version===this.version)list.removeAttribute("aria-busy");
      }
    };
    if(delay)this.timer=window.setTimeout(fetchPage,delay);
    else void fetchPage();
  }
}
