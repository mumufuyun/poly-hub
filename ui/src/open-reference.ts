import {listen,lifetime} from "./lifetime";
import type {App} from "@modelcontextprotocol/ext-apps";
import {z} from "zod";
import {reference} from "./display";
import {html} from "./markup";
import {filePanel,type View} from "./file-preview";

type Response = View | {mode:"host";path:string;uri:string} |
  {mode:"system"|"web"|"file"|"text"|"reveal"|"preview"};
type Invoke=(name:string,args:Record<string,unknown>)=>Promise<Response>;
function fallback(message:string,target:string){
  const box=document.createElement("dialog");
  box.className="reference-error";
  box.setAttribute("aria-labelledby","reference-error-title");
  box.innerHTML=html`<h2 id="reference-error-title">${message}</h2>
    <textarea readonly rows="3" aria-label="原始地址">${target}</textarea>
    <footer><button type="button">关闭</button><button class="primary" type="button">复制地址</button></footer>`.value;
  const [close,copy]=box.querySelectorAll("button");
  const field=box.querySelector("textarea")!;
  box.addEventListener("keydown",e=>e.stopPropagation());
  box.addEventListener("click",e=>e.stopPropagation());
  close.onclick=()=>box.close();
  copy.onclick=async()=>{
    field.select();
    try{await navigator.clipboard.writeText(target);box.close()}
    catch{
      if(document.execCommand?.("copy"))box.close();
      else{field.focus();field.select();copy.textContent="按 ⌘C 复制"}
    }
  };
  box.addEventListener("close",()=>box.remove(),{once:true});
  document.body.append(box);
  box.showModal();
  field.select();
}


const replySchema=z.object({isError:z.boolean().optional(),cancelled:z.boolean().optional()}).passthrough();
function hostRoute(app:App){
  if(typeof app.request!=="function")return;
  const capability=app.getHostCapabilities()?.experimental?.["openai/files"];
  if(capability&&typeof capability==="object")return "codex";
  const name=app.getHostVersion?.()?.name||"";
  const ctx=app.getHostContext?.()||{};
  const entry=ctx.entrypoint as {type?:string}|string|undefined;
  if(/antigravity|^agy$/i.test(name)||Object.keys(ctx).some(k=>k.startsWith("com.google.antigravity/"))||
    (typeof entry==="string"?entry:entry?.type)==="aux_pane")return "agy";
}

async function nativeOpen(app:App,route:"codex"|"agy",file:{path:string;uri:string}){
  // Unsupported is the only retryable result. A cancellation, timeout or
  // permission error must never turn into another launch behind the user.
  if(!file.path.startsWith("/")||file.path.startsWith("//")||!file.uri.startsWith("file:///"))
    throw Error("无法确认文件路径");
  try{
    const answer=await app.request(route==="codex"
      ? {method:"openai/files/open",params:{path:file.path}}
      : {method:"com.google.antigravity/toggle-aux-pane",params:{tabType:"fileView",uri:file.uri}},
      replySchema,{timeout:12000});
    if(answer.cancelled)return "cancelled";
    return answer.isError?"rejected":"opened";
  }catch(error){
    if((error as {code?:number})?.code===-32601)return "unsupported";
    return "rejected";
  }
}

export function attachReferences(app:App,invoke:Invoke,currentDir:()=>string|undefined,notify:(s:string)=>void){
  const pending=new Set<string>();
  const panel=filePanel();
  let revision=0;
  function close(){revision++;panel.dismiss()}
  async function open(el:HTMLElement,raw:string,cwd?:string,page=1){
    const ref=reference(raw,true);
    if(!ref)return;
    const {target,kind}=ref;
    const key=JSON.stringify([cwd,target,page]);
    if(pending.has(key))return;
    pending.add(key);
    el.setAttribute("aria-busy","true");
    const ticket=kind==="file"?++revision:revision;
    const current=()=>!lifetime.aborted&&ticket===revision;
    const call=(address:string)=>invoke("app_open_reference",{target:address,...(kind==="file"&&cwd?{cwd}:{})});
    const system=async()=>{
      const result=await call(target);
      if(current()&&result.mode==="reveal")notify("已在 Finder 中定位");
      if(current()&&result.mode==="preview")fallback("离线示例仅展示地址",target);
    };
    let timer:number|undefined;
    try{
      if(kind==="web"){
        if(app.getHostCapabilities()?.openLinks&&typeof app.openLink==="function"){
          const result=await app.openLink({url:target},{timeout:12000});
          if(current()&&result?.isError)fallback("当前客户端未打开网页",target);
        }else await system();
        return;
      }
      const route=hostRoute(app);
      if(route&&page===1){
        const file=await call("poly-hub:resolve/"+target);
        if(!current())return;
        if(file.mode==="preview")return fallback("离线示例仅展示地址",target);
        if(file.mode==="system")return await system();
        if(file.mode!=="host")throw Error("请重新打开 Poly Hub");
        const result=await nativeOpen(app,route,file);
        if(!current())return;
        if(result==="rejected")return fallback("客户端未确认打开文件",target);
        if(result!=="unsupported")return;
      }
      // No bound host viewer (including DeepSeek's global page). Render a
      // separate, disposable preview without switching the active session.
      let launching=false;
      const actions={close,page:(n:number)=>void open(el,raw,cwd,n),external:async()=>{
        if(launching||!current())return;
        launching=true;
        try{await system()}catch{if(current())fallback("未能打开文件",target)}
        finally{launching=false}
      }};
      timer=window.setTimeout(()=>{if(current())panel.show(undefined,ref.label,el,actions)},220);
      const view=await call("poly-hub:preview/"+page+"/"+target);
      if(!current())return;
      window.clearTimeout(timer);
      if(view.mode!=="panel"){
        panel.dismiss();
        if(view.mode==="system")await system();
        else if(view.mode==="preview")fallback("离线示例仅展示地址",target);
        return;
      }
      panel.show(view,ref.label,el,actions);
    }catch(e){
      if(!current())return;
      if(kind==="file")panel.dismiss();
      const msg=e instanceof Error?e.message:"";
      fallback(kind==="file"&&msg.length<90&&msg?msg:kind==="file"?"未能打开文件":"未能打开网页",target);
    }finally{
      window.clearTimeout(timer);
      el.removeAttribute("aria-busy");
      pending.delete(key);
    }
  }
  function handle(e:MouseEvent|KeyboardEvent){
    const el=(e.target as Element)?.closest?.<HTMLAnchorElement>("a[data-reference]");
    if(!el)return;
    if(e instanceof KeyboardEvent){
      if(e.key!=="Enter"&&e.key!==" "||e.repeat||e.isComposing)return;
    }else if(e.button>1)return;
    e.preventDefault();
    e.stopImmediatePropagation();
    const cwd=el.closest<HTMLElement>("[data-ref-cwd]")?.dataset.refCwd||
      (el.closest("#stream,#log-block")?currentDir():undefined);
    void open(el,el.dataset.reference||"",cwd);
  }
  listen(document,"click",handle,true);
  listen(document,"auxclick",handle,true);
  listen(document,"keydown",handle,true);
  return {open,close,get active(){return panel.active||!!pending.size}};
}
