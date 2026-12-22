// The native window uses the same packaged MCP server. Navigation and reconnect
// are handled locally and cannot be forwarded as assistant commands.
type Request = {name:string; arguments:Record<string,unknown>};
type Link = {sequence:number; online:boolean; retrying:boolean; uncertain:boolean; launch?:Record<string,string>};
declare const webkit:{messageHandlers:{hub:{postMessage:(v:Request)=>Promise<unknown>}}};
export function applyDocumentTheme(theme:string){document.documentElement.dataset.theme=theme}
export function applyHostStyleVariables(){}

export class App {
  onhostcontextchanged?: (ctx:{theme:string})=>void;
  ontoolinput?: (req:{arguments:Record<string,string>})=>void;
  private sequence=-1;
  private online=false;
  private status=document.createElement("div");
  private label=document.createElement("span");
  private action=document.createElement("button");
  private async local(name:string) {
    return await webkit.messageHandlers.hub.postMessage({name,arguments:{}}) as Link;
  }
  private place=()=>{
    if(this.status.hidden)return;
    const target=document.querySelector("#first-run[open]") || document.querySelector("#confirm[open]") || document.querySelector("#modal[open]") ||
      document.querySelector("#drawer[open]") ||
      document.getElementById("main")?.inert && document.getElementById("sidebar") ||
      document.getElementById("main");
    if(target && this.status.parentElement!==target)target.prepend(this.status);
  };
  private update=(link:Link)=>{
    if(link.sequence<this.sequence)return;
    const changed=this.sequence<0||this.online!==link.online;
    this.sequence=link.sequence;
    this.online=link.online;
    document.documentElement.dataset.service=link.online?"ready":link.retrying?"reconnecting":"offline";
    this.status.hidden=link.online&&!link.uncertain;
    this.status.setAttribute("aria-busy",String(link.retrying));
    this.label.textContent=link.online?"上次操作结果尚未确认，请先核对执行记录。":
      link.retrying?"正在重新连接本机服务…":"本机服务已断开，请检查 Node.js 22+ 和 Python 3.9+。草稿仍在此窗口。";
    this.action.hidden=link.retrying;
    this.action.disabled=false;
    this.action.textContent=link.online?"知道了":"重新连接";
    this.place();
    if(changed)window.dispatchEvent(new CustomEvent("polyhub-service",{detail:link.online}));
  };
  // This adapter outlives the mounted view. Rebind to the current root
  // without adding another transport or a second set of service listeners.
  private observer=new MutationObserver(this.place);
  bindView(){
    this.observer.disconnect();
    for(const el of document.querySelectorAll("dialog,#main"))
      this.observer.observe(el,{childList:true,attributes:true,attributeFilter:["open","inert"]});
    this.place();
  }
  nativeProbe(current:string){
    return webkit.messageHandlers.hub.postMessage({name:"native_probe",arguments:{current}});
  }
  nativeStage(current:string,sha256:string){
    return webkit.messageHandlers.hub.postMessage({name:"native_stage",arguments:{current,sha256}});
  }
  async connect(){
    const dark=matchMedia("(prefers-color-scheme: dark)");
    dark.addEventListener("change", e=>this.onhostcontextchanged?.({theme:e.matches?"dark":"light"}));
    document.documentElement.dataset.native="true";
    this.status.id="native-link";
    this.status.hidden=true;
    this.status.setAttribute("role","status");
    this.action.type="button";
    this.status.append(this.label,this.action);
    this.action.addEventListener("click",async()=>{
      this.action.disabled=true;
      try{this.update(await this.local(this.online?"native_ack":"native_retry"))}
      catch{this.label.textContent="连接请求未完成，请重试"}
      finally{this.action.disabled=false}
    });
    this.bindView();
    window.addEventListener("polyhub-link",e=>this.update((e as CustomEvent<Link>).detail));
    const link=await this.local("native_start");
    this.update(link);
    if(link.launch && Object.keys(link.launch).length)this.ontoolinput?.({arguments:link.launch});
  }
  getHostContext(){return {}}
  getHostCapabilities(){return {}}
  callServerTool(req:Request){
    if(!this.online)throw new Error("本机服务未连接，此操作未提交");
    return webkit.messageHandlers.hub.postMessage(req);
  }
  async request(){return {isError:true}}
}
