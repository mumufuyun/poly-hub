import {byId, html, paint} from "./markup";
import {engines, type Engine, type Session} from "./model";

type Scope=Engine|"";
type Entry={key:string;title:string;project:string;engine:Engine;state:"archived"|"trash";
  revision:string;native:Scope;synced:boolean;changed:string;incomplete:boolean};
type Change={item:Entry;warning?:string};
type Hooks={
  call:<T>(args:Record<string,unknown>)=>Promise<T>;
  confirm:(title:string,body:string,action:string)=>Promise<boolean>;
  changed:(key:string,hide:boolean)=>Promise<void>;
  notify:(text:string)=>void;
};

export class SessionLibrary {
  readonly dialog=byId<HTMLDialogElement>("session-library");
  private input=byId<HTMLInputElement>("library-search");
  private entries:Entry[]=[];
  private tab:Entry["state"]="archived";
  private busy=false;
  private revision=0;
  constructor(private hooks:Hooks){
    this.input.addEventListener("input",()=>this.draw());
    this.dialog.addEventListener("close",()=>{this.revision++;this.input.value="";this.entries=[]});
    this.dialog.addEventListener("click",e=>{
      const b=e.target instanceof Element?e.target.closest<HTMLButtonElement>("button"):null;
      if(!b)return;
      if(b.id==="library-close"){this.dialog.close();return}
      if(this.busy)return;
      if(b.id==="library-reload"){void this.load();return}
      if(b.dataset.tab){
        this.tab=b.dataset.tab==="trash"?"trash":"archived";
        this.input.value="";
        this.draw();
        return;
      }
      const row=this.entries.find(r=>r.key===b.dataset.key);
      if(row&&b.dataset.op)void this.perform(b.dataset.op,row);
    });
  }
  async open(){
    if(!this.dialog.open)this.dialog.showModal();
    await this.load(true);
  }
  private async load(opening=false){
    const version=++this.revision;
    paint("library-rows",html`<p class="empty">正在读取…</p>`);
    try{
      const {items}=await this.hooks.call<{items:Entry[]}>({action:"list"});
      if(version!==this.revision)return;
      this.entries=items;
      if(opening && items.length && !items.some(i=>i.state===this.tab))this.tab=items[0].state;
      this.draw();
    }catch(e){
      if(version===this.revision)paint("library-rows",html`<p class="error">${String(e)}</p><button id="library-reload">重新加载</button>`);
    }
  }
  private draw(){
    const archived=this.tab==="archived";
    for(const tab of this.dialog.querySelectorAll<HTMLButtonElement>("[data-tab]")){
      tab.setAttribute("aria-pressed",String(tab.dataset.tab===this.tab));
      const count=this.entries.filter(e=>e.state===tab.dataset.tab).length;
      tab.querySelector("span")!.textContent=count?String(count):"";
    }
    const term=this.input.value.normalize("NFKC").toLowerCase().trim();
    const rows=this.entries.filter(r=>r.state===this.tab && [r.title,r.project,engines[r.engine],r.key]
      .join(" ").normalize("NFKC").toLowerCase().includes(term));
    paint("library-rows",rows.length?html`${rows.map(r=>html`
      <article>
        <div><h3 title="${r.title}">${r.title}</h3>
        <small>${[r.project,engines[r.engine],r.incomplete?"同步未完成":r.synced?"原生已归档":"仅 Poly Hub",r.changed.slice(5,10)].filter(Boolean).join(" · ")}</small></div>
        <div class="row">
          ${r.incomplete&&html`<button data-op="retry" data-key="${r.key}">重试同步</button>`}
          <button data-op="restore" data-key="${r.key}">恢复</button>
          ${!r.incomplete && (archived||r.native) && html`<button class="danger" data-op="${archived?"trash":"purge"}" data-key="${r.key}">${archived?"删除":"永久删除"}</button>`}
        </div>
      </article>`)}`:html`<p class="empty">${term?"没有匹配的会话":archived?"暂无归档会话":"回收站为空"}</p>`);
  }
  async remove(row:Session,action:"archive"|"trash"){
    if(this.busy)return;
    if(row.live_state==="running"||row.active_job){this.hooks.notify("会话仍在执行，请等任务结束后再操作。");return}
    const scope=row.library_scope||"";
    await this.perform(action,{key:row.key,title:row.title,native:scope});
  }
  private async perform(action:string,row:Pick<Entry,"title"|"key"|"native">&Partial<Entry>){
    if(this.busy)return;
    const {key,native,revision}=row;
    const sync=native==="kimi"||native==="codex";
    const name=native?engines[native]:"";
    this.busy=true;
    try{
      if(action==="trash"){
        const note=sync?(revision?name+" 原生会话保持归档。":"同时将 "+name+" 原生会话归档。"):
          "只从 Poly Hub 列表移除，原生会话保留。";
        if(!await this.hooks.confirm("将「"+row.title+"」移入回收站？",
          note+"可在设置中恢复。分支、执行记录和项目文件保留。","移入回收站"))return;
      }
      if(action==="purge"){
        if(!native||!revision||!await this.hooks.confirm("永久删除「"+row.title+"」？",
          "将从 "+name+" 永久删除这条原生会话，无法恢复。其他会话、Poly Hub 中的执行记录和项目文件保留。","永久删除"))return;
      }
      this.dialog.setAttribute("aria-busy","true");
      if(!revision)this.hooks.notify(action==="archive"?"正在归档…":"正在移入回收站…");
      const result=await this.hooks.call<Change>({action,key,scope:native,...(revision?{revision}:{}),
        ...(action==="purge"?{confirm:key}:{})});
      const msg=action==="restore"?"已恢复会话":action==="purge"?"已永久删除 "+name+" 原生会话":
        action==="retry"?"已同步":action==="archive"?(sync?"已同步归档到 "+name:"已在 Poly Hub 归档"):"已移入回收站";
      if(action==="archive"||action==="trash")this.tab=action==="archive"?"archived":"trash";
      this.hooks.notify(result.warning||msg);
      if(this.dialog.open)await this.load();
      await this.hooks.changed(key,action==="archive"||action==="trash");
    }catch(e){
      this.hooks.notify(e instanceof Error?e.message:String(e));
      if(this.dialog.open)await this.load();
    }finally{
      this.busy=false;
      this.dialog.removeAttribute("aria-busy");
    }
  }
}
