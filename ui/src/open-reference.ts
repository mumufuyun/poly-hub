import {listen} from "./lifetime";
import type {App} from "@modelcontextprotocol/ext-apps";
import {reference} from "./display";
import {html} from "./markup";

type Invoke=(name:string,args:Record<string,unknown>)=>Promise<{mode:string}>;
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

export function attachReferences(app:App,invoke:Invoke,currentDir:()=>string|undefined,notify:(s:string)=>void){
  const pending=new Set<string>();
  async function open(el:HTMLAnchorElement){
    const ref=reference(el.dataset.reference||"",true);
    if(!ref||pending.has(ref.target))return;
    const {target,kind}=ref;
    pending.add(target);
    el.setAttribute("aria-busy","true");
    try{
      if(kind==="web"&&app.getHostCapabilities()?.openLinks&&typeof app.openLink==="function"){
        // The host may reject a link or the user may cancel. Never retry via the OS on denial.
        const result=await app.openLink({url:target},{timeout:12000});
        if(result?.isError)fallback("当前客户端未打开网页",target);
        return;
      }
      const cwd=el.closest<HTMLElement>("[data-ref-cwd]")?.dataset.refCwd||
        (el.closest("#stream,#log-block")?currentDir():undefined);
      const result=await invoke("app_open_reference",{target,...(kind==="file"&&cwd?{cwd}:{})});
      if(result.mode==="reveal")notify("已在 Finder 中定位");
      if(result.mode==="preview")fallback("离线示例仅展示地址",target);
    }catch(e){
      const msg=e instanceof Error?e.message:"";
      fallback(kind==="file"&&msg.length<90&&msg?msg:kind==="file"?"未能打开文件":"未能打开网页",target);
    }finally{
      el.removeAttribute("aria-busy");
      pending.delete(target);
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
    void open(el);
  }
  // Some dialogs consume bubbled clicks. Resolve links before their row or modal handlers.
  listen(document,"click",handle,true);
  listen(document,"auxclick",handle,true);
  listen(document,"keydown",handle,true);
}
