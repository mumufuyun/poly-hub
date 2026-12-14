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

export function sidebarUpdates(app:App,version:string,idle:()=>boolean,save:()=>unknown,notify:(s:string)=>void){
  let pending:Build|undefined, loading=false, retryAt=0, warned=false;
  let idleUntil=0;
  let timer:number|undefined;
  cleanup(()=>window.clearTimeout(timer));
  function later(ms:number){
    window.clearTimeout(timer);
    timer=window.setTimeout(()=>void apply(),ms);
  }
  function activity(){idleUntil=Date.now()+1500}
  function safe(){
    return !lifetime.aborted && !document.hidden && Date.now()>=idleUntil &&
      !document.querySelector('dialog[open]') && !window.getSelection()?.toString() && idle();
  }
  async function apply(){
    const build=pending;
    if(!build||loading||document.hidden||lifetime.aborted)return;
    if(!safe()||Date.now()<retryAt){later(Math.max(1600,retryAt-Date.now()));return}
    loading=true;
    try{
      const {css,js}=await read(app,build);
      if(!safe()||pending!==build)return;
      const next=await stage(build,js);
      if(!safe()||pending!==build){next.dispose();return}
      const style=document.querySelector<HTMLStyleElement>("style[data-poly]");
      if(!style)throw Error("样式不可用");
      const restore=save(),previous=style.textContent;
      // Commit without yielding between the last idle check and detaching the old view.
      const root=document.getElementById("app")!;
      const menu=document.getElementById("message-menu");
      const fresh=document.createElement("div");fresh.id="app";
      const callbacks=[app.ontoolinput,app.ontoolresult,app.onhostcontextchanged] as const;
      window.clearTimeout(timer);
      root.replaceWith(fresh);
      menu?.remove();
      try{
        style.textContent=css;
        next.mount(app,restore);
      }catch(err){
        next.dispose();
        style.textContent=previous;
        document.getElementById("message-menu")?.remove();
        fresh.replaceWith(root);
        if(menu)document.body.append(menu);
        [app.ontoolinput,app.ontoolresult,app.onhostcontextchanged]=callbacks;
        throw err;
      }
      dispose();
    }catch{
      retryAt=Date.now()+60000;
      if(!warned){warned=true;notify("新版暂未加载，已保留当前页面。可从侧栏重新打开。")}
    }finally{
      loading=false;
      if(!lifetime.aborted && pending && !document.hidden)later(Math.max(1600,retryAt-Date.now()));
    }
  }
  listen(document,"visibilitychange",()=>{if(!document.hidden&&pending)later(300)});
  for(const event of ["pointerdown","keydown","input","wheel"] as const)
    listen(document,event,activity,{capture:true,passive:true});
  return (build?:Build)=>{
    if(lifetime.aborted)return;
    if(!build||build.format!==1||typeof build.version!=="string"||typeof build.sha256!=="string"||!newer(version,build.version)||!/^[a-f0-9]{64}$/.test(build.sha256)){
      pending=undefined;window.clearTimeout(timer);return;
    }
    if(pending?.sha256!==build.sha256){pending=build;retryAt=0;warned=false}
    void apply();
  };
}
