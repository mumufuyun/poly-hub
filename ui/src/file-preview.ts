import {html,icon,markdown} from "./markup";
import {colorCode} from "./code";
import {cleanup} from "./lifetime";

export type View = {
  mode:"panel"; name:string; dir?:string; line?:number; label?:string; page?:number; pages?:number;
} & ({kind:"text"|"markdown"|"html"|"code";data:string;language?:string}
  | {kind:"image";mime:string;data:string}
  | {kind:"table";rows:string[][]}
  | {kind:"external"});

// Parse in an inert template. Rebuild only document elements and local styles.
// No links, forms, embedded documents, scripts or external resources survive.
function staticHTML(source:string){
  const frame=document.createElement("iframe");
  frame.title="HTML 静态预览";
  frame.setAttribute("sandbox","");
  frame.referrerPolicy="no-referrer";
  const tpl=document.createElement("template");
  tpl.innerHTML=source;
  for(const el of tpl.content.querySelectorAll("*")){
    if(el.namespaceURI!=="http://www.w3.org/1999/xhtml"||
       /^(SCRIPT|NOSCRIPT|IFRAME|META|TITLE|LINK|BASE|TEMPLATE|OBJECT|EMBED|AUDIO|VIDEO|SOURCE|APPLET|FRAME|FRAMESET|PORTAL)$/.test(el.tagName)){
      el.remove();continue;
    }
    for(const attr of Array.from(el.attributes)){
      if(/^(class|style|id|colspan|rowspan|lang|dir|alt|width|height)$/.test(attr.name))continue;
      if(/^(PROGRESS|METER)$/.test(el.tagName)&&/^(min|max|value)$/.test(attr.name))continue;
      if(el.tagName==="IMG"&&attr.name==="src"&&/^data:image\/(png|jpe?g|gif|webp);base64,/i.test(attr.value))continue;
      el.removeAttribute(attr.name);
    }
  }
  frame.srcdoc=`<!doctype html><meta charset="utf-8"><meta http-equiv="Content-Security-Policy" content="default-src 'none'; base-uri 'none'; form-action 'none'; img-src data:; style-src 'unsafe-inline'"><style>body{overflow-wrap:anywhere}img{max-width:100%}</style>`+tpl.innerHTML;
  return frame;
}

function content(body:HTMLElement,view:View){
  body.className="file-content";
  body.replaceChildren();
  body.scrollTop=body.scrollLeft=0;
  body.dataset.kind=view.kind;
  body.dataset.refCwd=view.dir||"";
  if(view.kind==="image"){
    const image=document.createElement("img");
    image.alt=view.name;
    image.onerror=()=>{if(body.contains(image))body.textContent="图片无法预览"};
    if(/^image\/(?:jpeg|png|gif|webp)$/.test(view.mime))image.src="data:"+view.mime+";base64,"+view.data;
    body.append(image);
  }else if(view.kind==="markdown"){
    body.classList.add("prose");
    body.innerHTML=html`${markdown(view.data)}`.value;
  }else if(view.kind==="html"){
    body.append(staticHTML(view.data));
  }else if(view.kind==="table"){
    const [columns,...rows]=view.rows;
    body.innerHTML=html`<table><thead><tr>${columns.map(c=>html`<th>${c}</th>`)}</tr></thead>
      <tbody>${rows.map(row=>html`<tr>${row.map(c=>html`<td>${c}</td>`)}</tr>`)}</tbody></table>`.value;
  }else if(view.kind==="code"||view.kind==="text"){
    const pre=document.createElement("pre");
    body.append(pre);
    if(view.kind==="code"&&view.data.split("\n",4001).length<=4000){
      pre.className="file-lines code-block";
      pre.innerHTML=html`${view.data.split("\n").map((line,i)=>html`<span class="file-line" data-number="${i+1}">${colorCode(line,view.language||"")}</span>`)}`.value;
      const focus=view.line&&pre.children[view.line-1];
      if(focus){
        focus.classList.add("file-highlight");
        body.scrollTop=Math.max(0,(focus as HTMLElement).offsetTop-body.clientHeight*.32);
      }
    }else pre.textContent=view.data;
  }else{
    body.textContent="此文件无法在这里预览";
    const launch=document.createElement("button");
    launch.type="button";launch.className="outlined";launch.textContent="用系统应用打开";
    launch.onclick=()=>body.closest("dialog")?.querySelector<HTMLButtonElement>(".file-external")?.click();
    body.append(launch);
  }
}

type Actions={close:()=>void;external:()=>void;page:(n:number)=>void};

export function filePanel(){
  let box:HTMLDialogElement|undefined;
  let previous:HTMLElement|null=null;
  let size:MediaQueryList|undefined;
  function dismiss(){
    if(!box)return;
    const restore=box.contains(document.activeElement);
    size?.removeEventListener("change",present);
    size=undefined;
    box.close();box.remove();box=undefined;
    if(restore&&previous?.isConnected)previous.focus({preventScroll:true});
    previous=null;
  }
  cleanup(dismiss);
  function present(){
    if(!box)return;
    const overlay=!!size?.matches||!!document.querySelector("dialog[open]:not(#file-preview)");
    if(box.open&&box.classList.contains("overlay")===overlay)return;
    if(box.open)box.close();
    box.classList.toggle("overlay",overlay);
    if(overlay)box.showModal();else box.show();
  }
  function show(view:View|undefined,name:string,origin:HTMLElement,actions:Actions){
    if(!box){
      box=document.createElement("dialog");
      box.id="file-preview";
      box.setAttribute("aria-labelledby","file-title");
      box.innerHTML=html`<header><strong id="file-title"></strong><span class="file-label"></span>
        <button type="button" class="icon-btn file-external" title="用系统应用打开" aria-label="用系统应用打开">${icon("external",17)}</button>
        <button type="button" class="icon-btn file-close" title="关闭预览" aria-label="关闭预览" autofocus>${icon("close",18)}</button>
        </header><div class="file-content" tabindex="0"></div><footer></footer>`.value;
      document.getElementById("app")!.append(box);
      size=matchMedia("(max-width:1040px)");
      size.addEventListener("change",present);
    }
    if(!box.contains(origin))previous=origin;
    const node=box;
    node.oncancel=e=>{e.preventDefault();actions.close()};
    node.onclick=e=>{
      if(e.target===node&&e.clientX<node.getBoundingClientRect().left)actions.close();
      e.stopPropagation();
    };
    node.onkeydown=e=>{
      if(e.key==="Escape"&&!e.isComposing){e.preventDefault();actions.close()}
      e.stopPropagation();
    };
    const q=<T extends HTMLElement>(s:string)=>node.querySelector<T>(s)!;
    q(".file-close").onclick=actions.close;
    const external=q<HTMLButtonElement>(".file-external");
    external.onclick=actions.external;
    external.disabled=!view;
    const title=q("#file-title");
    title.title=title.textContent=view?.name||name;
    q(".file-label").textContent=view?.kind==="html"?"静态预览":view?.label||"";
    const foot=q("footer");
    foot.replaceChildren();
    const page=view?.page||1, pages=view?.pages||1;
    if(pages>1){
      foot.innerHTML=html`<button type="button" aria-label="上一页">${icon("right")}</button>
        <span>${page} / ${pages}</span><button type="button" aria-label="下一页">${icon("right")}</button>`.value;
      const [back,next]=foot.querySelectorAll("button");
      back.disabled=page===1;next.disabled=page>=pages;
      back.onclick=()=>actions.page(page-1);
      next.onclick=()=>actions.page(page+1);
    }
    present();
    const body=q(".file-content");
    if(view)content(body,view);
    else{
      body.className="file-content";
      body.dataset.kind="loading";
      body.textContent="正在打开…";
    }
  }
  return {show,dismiss,get active(){return !!box}};
}
