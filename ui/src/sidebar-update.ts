import type {App} from "@modelcontextprotocol/ext-apps";
import {cleanup,dispose,lifetime,listen} from "./lifetime";

export type Build={version:string;sha256:string;format:number};
type Mount=(app:App,restore?:any)=>void;
type View={version:string;mount:Mount;dispose:()=>void};
type Panel=Window & {__polyStage?:(view:View)=>void};
const panel=window as Panel;

// A second module must register, never reconnect to the host or dispatch a tool during staging.
export function start(version:string,create:()=>App,mount:Mount){
  const view={version,mount,dispose};
  if(panel.__polyStage)panel.__polyStage(view);
  else if(!document.documentElement.hasAttribute("data-poly-mounted")){
    document.documentElement.setAttribute("data-poly-mounted","");
    mount(create());
  }
}
function newer(current:string,next:string){
  if(!/^\d{1,6}\.\d{1,6}\.\d{1,6}$/.test(next))return false;
  const a=current.split(".").map(Number),b=next.split(".").map(Number);
  for(let i=0;i<3;i++)if(a[i]!==b[i])return b[i]>a[i];
  return false;
}

async function read(app:App,build:Build){
  // The server chooses the installed version. Never follow a URL, path or code from a conversation.
  let page:unknown;
  if(app.getHostCapabilities()?.serverResources){
    const uri=`ui://agent-hub/app-${build.version}-${build.sha256.slice(0,12)}.html`;
    const {contents}=await app.readServerResource({uri},{timeout:12000});
    const item=contents[0];
    if(contents.length===1 && item?.uri===uri && item.mimeType==="text/html;profile=mcp-app" && "text" in item)page=item.text;
  }else{
    const reply=await app.callServerTool({name:"app_sidebar_bundle",arguments:{sha256:build.sha256}},
      {timeout:12000});
    if(!reply.isError)page=(reply.structuredContent as {page?:unknown}|undefined)?.page;
  }
  if(typeof page!=="string" || page.length>4_000_000)throw Error("页面读取失败");
  const bytes=await crypto.subtle.digest("SHA-256",new TextEncoder().encode(page));
  const hash=Array.from(new Uint8Array(bytes),n=>n.toString(16).padStart(2,"0")).join("");
  if(hash!==build.sha256)throw Error("版本校验失败");
  // Extract only the single bundled stylesheet and module. No HTML or network resources are inserted.
  const parts=page.match(/<style data-poly>([\s\S]*?)<\/style>\s*<\/head>\s*<body>\s*<div id="app"><\/div>\s*<script type="module">([\s\S]*?)<\/script>\s*<\/body>\s*<\/html>\s*$/);
  if(!parts || !parts[1] || !parts[2])throw Error("界面格式已变化");
  return {css:parts[1],js:parts[2]};
}

function stage(build:Build,source:string){
  return new Promise<View>((resolve,reject)=>{
    const script=document.createElement("script");
    script.type="module";
    const nonce=document.querySelector<HTMLScriptElement>('script[type="module"]')?.nonce;
    if(nonce)script.nonce=nonce;
    const timer=window.setTimeout(fail,6000);
    function clear(){
      window.clearTimeout(timer);
      delete panel.__polyStage;
      script.remove();
    }
    function fail(){clear();reject(Error("当前面板无法载入新版"))}
    panel.__polyStage=view=>{
      if(view.version!==build.version){fail();return}
      clear();
      resolve(view);
    };
    script.onerror=fail;
    script.textContent=source;
    document.body.append(script);
  });
}

type NativeHost={
  nativeProbe:(current:string)=>Promise<Build|null>;
  nativeStage:(current:string,sha256:string)=>Promise<{version:string;css:string;stylesOnly:boolean}>;
  bindView:()=>void;
};

// WebKit stages only verified local code through its native bridge. A
// dashboard hint cannot select a path, supply JavaScript, or load a Codex
// sidebar bundle into the standalone client.
async function nativeView(host:NativeHost,current:string,build:Build){
  let candidate:View|undefined;
  if(panel.__polyStage)throw Error("仍在载入上次更新");
  const register=(next:View)=>{candidate=next};
  panel.__polyStage=register;
  try{
    const result=await host.nativeStage(current,build.sha256);
    if(result.version!==build.version||!result.css||
       (result.stylesOnly?!!candidate:candidate?.version!==build.version))
      throw Error("界面版本不一致");
    return {css:result.css,next:candidate};
  }catch(e){candidate?.dispose();throw e}
  finally{if(panel.__polyStage===register)delete panel.__polyStage}
}

export function sidebarUpdates(app:App,version:string,idle:()=>boolean,save:()=>unknown,notify:(s:string)=>void,
    pinReading:()=>()=>void){
  const host="nativeProbe" in app ? app as unknown as NativeHost : undefined;
  let pending:Build|undefined, loading=false, retryAt=0, warned=false;
  let idleUntil=0;
  let timer:number|undefined,probeTimer:number|undefined;
  cleanup(()=>{window.clearTimeout(timer);window.clearTimeout(probeTimer)});
  function later(ms:number){
    window.clearTimeout(timer);
    timer=window.setTimeout(()=>void apply(),ms);
  }
  function activity(){idleUntil=Date.now()+1500}
  function safe(){
    const editing=host&&document.activeElement?.matches("#continue-form textarea,#new-form textarea,#session-search");
    return !lifetime.aborted && !document.hidden && Date.now()>=idleUntil &&
      !document.querySelector('dialog[open]') && (editing||!window.getSelection()?.toString()) && idle();
  }
  async function apply(){
    const build=pending;
    if(!build||loading||document.hidden||lifetime.aborted)return;
    if(!safe()||Date.now()<retryAt){later(Math.max(1600,retryAt-Date.now()));return}
    loading=true;
    let next:View|undefined;
    try{
      const style=document.querySelector<HTMLStyleElement>("style[data-poly]");
      if(!style)throw Error("样式不可用");
      let css:string;
      if(host){
        ({css,next}=await nativeView(host,version,build));
      }else{
        const page=await read(app,build);
        if(!safe()||pending!==build)return;
        css=page.css;
        next=await stage(build,page.js);
      }
      if(!safe()||pending!==build)return;
      if(!next){
        // No remount for a stylesheet-only change. Keep the native text
        // editor, its undo stack, selection, and scroll containers intact.
        const align=pinReading();
        style.textContent=css;
        align();
        version=build.version;
        const label=document.getElementById("hub-version");
        if(label)label.textContent="Poly Hub "+version;
        pending=undefined;
        return;
      }
      const restore=save(),previous=style.textContent;
      // Commit without yielding between the final idle check and the swap.
      const root=document.getElementById("app")!;
      const menu=document.getElementById("message-menu");
      const focus=document.activeElement,align=host&&pinReading();
      const fresh=document.createElement("div");fresh.id="app";
      const callbacks=[app.ontoolinput,app.ontoolresult,app.onhostcontextchanged] as const;
      window.clearTimeout(timer);
      root.replaceWith(fresh);
      menu?.remove();
      try{
        style.textContent=css;
        next.mount(app,restore);
        host?.bindView();
      }catch(err){
        style.textContent=previous;
        document.getElementById("message-menu")?.remove();
        fresh.replaceWith(root);
        if(menu)document.body.append(menu);
        [app.ontoolinput,app.ontoolresult,app.onhostcontextchanged]=callbacks;
        host?.bindView();
        if(focus instanceof HTMLElement && root.contains(focus))focus.focus({preventScroll:true});
        align?.();
        throw err;
      }
      next=undefined;
      dispose();
    }catch{
      retryAt=Date.now()+(host?10000:60000);
      if(!warned){warned=true;notify(host?"暂未更新，当前页面已保留，稍后自动重试。":"新版暂未加载，已保留当前页面。可从侧栏重新打开。")}
    }finally{
      next?.dispose();
      loading=false;
      if(!lifetime.aborted && pending && !document.hidden)later(Math.max(1600,retryAt-Date.now()));
    }
  }
  function offer(build?:Build|null){
    if(lifetime.aborted)return;
    if(!build||build.format!==1||typeof build.version!=="string"||typeof build.sha256!=="string"||!newer(version,build.version)||!/^[a-f0-9]{64}$/.test(build.sha256)){
      pending=undefined;window.clearTimeout(timer);return;
    }
    if(pending?.sha256!==build.sha256){pending=build;retryAt=0;warned=false}
    void apply();
  }
  let probing=false;
  function scheduleProbe(delay:number){
    if(!host||document.hidden||lifetime.aborted)return;
    window.clearTimeout(probeTimer);
    probeTimer=window.setTimeout(()=>void probe(),delay);
  }
  async function probe(){
    if(!host||lifetime.aborted||document.hidden||probing)return;
    probing=true;
    try{
      if(!loading&&document.documentElement.dataset.service==="ready")offer(await host.nativeProbe(version));
    }catch{ /* A temporary transport failure leaves the mounted view in place. */ }
    finally{probing=false;scheduleProbe(4000)}
  }
  listen(document,"visibilitychange",()=>{if(host)scheduleProbe(250);else if(!document.hidden&&pending)later(300)});
  for(const event of ["pointerdown","keydown","input","wheel"] as const)
    listen(document,event,activity,{capture:true,passive:true});
  if(host){
    listen(window,"focus",()=>scheduleProbe(300));
    scheduleProbe(1800);
    return (_build?:Build)=>{}; // Independent of sidebar polling and its auto-sync setting.
  }
  return offer;
}
