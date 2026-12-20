import {html,icon} from "./markup";
import {listen,cleanup} from "./lifetime";

// Keep the original select as the source of truth for model dependencies,
// project assignment, form submission and host-driven changes.
const targets='select:is([name=model],[name=reasoning_effort],[name=project_id],#attach-project,#record-scope,#reply-target,.at-route)';
function control(e:Event){
  const el=e.target;
  if(el instanceof HTMLSelectElement&&el.matches(targets)&&!el.multiple&&el.size<=1&&!el.matches(":disabled"))return el;
}
const enabled=(o:HTMLOptionElement)=>!o.matches(":disabled")&&!o.hidden&&!o.closest("optgroup[hidden]");
export function installChoiceMenu(){
  const menu=document.createElement("div");
  menu.id="choice-menu";
  menu.setAttribute("role","listbox");
  menu.tabIndex=-1;
  const topLayer=typeof menu.showPopover==="function";
  if(topLayer)menu.setAttribute("popover","manual");
  let source:HTMLSelectElement|undefined;
  let options:HTMLOptionElement[]=[];
  let active=-1,initial=-1;
  let prefix="",lastKey=0;
  const observer=new MutationObserver(()=>close());
  const resize=typeof ResizeObserver==="undefined"?undefined:new ResizeObserver(()=>position());
  function close(restore=false){
    const el=source;
    if(!el)return;
    source=undefined;
    observer.disconnect();
    resize?.disconnect();
    if(topLayer&&menu.matches(":popover-open"))menu.hidePopover();
    menu.remove();
    menu.replaceChildren();
    el.removeAttribute("aria-expanded");
    el.removeAttribute("aria-controls");
    if(restore&&el.isConnected)el.focus({preventScroll:true});
    options=[];
    active=initial=-1;
    prefix="";
  }
  function valid(){
    return source&&source.isConnected&&!source.matches(":disabled")&&source.getClientRects().length&&
      source.selectedIndex===initial&&source.options.length===options.length;
  }
  function position(){
    if(!source)return;
    if(!valid()){close();return}
    const r=source.getBoundingClientRect();
    const gap=6,pad=8,w=innerWidth,h=innerHeight;
    if(r.bottom<=0||r.top>=h||r.right<=0||r.left>=w){close();return}
    const panel=source.closest("#session-options,.reply-menu")?.getBoundingClientRect();
    const width=menu.offsetWidth;
    const side=panel&&(panel.right+gap+width<=w-pad?panel.right+gap:
        panel.left-gap-width>=pad?panel.left-gap-width:undefined);
    const above=r.top-gap-pad,below=h-pad-r.bottom-gap;
    const space=side!=null?h-pad*2:Math.max(above,below);
    menu.style.maxHeight=Math.min(Math.max(96,space),Math.max(180,h*.64),480)+"px";
    const height=menu.offsetHeight;
    const up=below<height&&above>below;
    const x=side??(menu.dataset.kind==="effort"?r.right-width:r.left);
    const y=side!=null?r.top-7:up?r.top-gap-height:r.bottom+gap;
    menu.style.left=Math.round(Math.max(pad,Math.min(w-width-pad,x)))+"px";
    menu.style.top=Math.round(Math.max(pad,Math.min(h-height-pad,y)))+"px";
  }
  function highlight(index:number,scroll=true){
    const row=menu.querySelector<HTMLElement>(`[data-index="${index}"]`);
    if(!row||!enabled(options[index]))return;
    menu.querySelector("[data-current]")?.removeAttribute("data-current");
    active=index;
    row.dataset.current="";
    menu.setAttribute("aria-activedescendant",row.id);
    if(scroll){
      const top=row.offsetTop-6,bottom=row.offsetTop+row.offsetHeight+6;
      if(top<menu.scrollTop)menu.scrollTop=top;
      else if(bottom>menu.scrollTop+menu.clientHeight)menu.scrollTop=bottom-menu.clientHeight;
    }
  }
  function commit(index:number){
    const el=source;
    if(!el||!valid()||!options[index]||el.options[index]!==options[index]||!enabled(options[index])){close();return}
    const same=index===initial;
    close(true);
    if(same)return;
    el.selectedIndex=index;
    el.dispatchEvent(new Event("input",{bubbles:true}));
    el.dispatchEvent(new Event("change",{bubbles:true}));
  }
  function item(o:HTMLOptionElement){
    if(o.hidden)return html``;
    return html`<div id="choice-item-${o.index}" role="option" aria-selected="${String(o.selected)}"
      aria-disabled="${String(!enabled(o))}" data-index="${o.index}"><span>${o.label}</span>${icon("check",16)}</div>`;
  }
  function open(el:HTMLSelectElement){
    if(source===el){close(true);return}
    close();
    if(!el.getClientRects().length||![...el.options].some(enabled))return;
    source=el;
    initial=el.selectedIndex;
    options=[...el.options];
    menu.dataset.kind=el.name==="model"?"model":el.name==="reasoning_effort"?"effort":el.id==="reply-target"||el.matches(".at-route")?"native":"project";
    menu.setAttribute("aria-label",el.getAttribute("aria-label")||"所属项目");
    menu.removeAttribute("aria-activedescendant");
    menu.innerHTML=html`${[...el.children].map(node=>{
      if(node instanceof HTMLOptionElement)return item(node);
      if(!(node instanceof HTMLOptGroupElement)||node.hidden)return html``;
      return html`<div role="group" aria-label="${node.label}"><div class="choice-heading" aria-hidden="true">${node.label}</div>
        ${[...node.querySelectorAll("option")].map(item)}</div>`;
    })}`.value;
    // A submenu belongs to its parent for outside clicks and modal focus.
    (el.closest("#session-options,.reply-menu,dialog")||document.body).append(menu);
    el.setAttribute("aria-expanded","true");
    el.setAttribute("aria-controls",menu.id);
    if(topLayer)menu.showPopover();
    menu.scrollTop=0;
    position();
    menu.focus({preventScroll:true});
    highlight(options[initial]&&enabled(options[initial])?initial:options.findIndex(enabled));
    observer.observe(el,{childList:true,subtree:true,attributes:true,attributeFilter:["disabled","hidden","label","value","selected"]});
    resize?.observe(el);
  }
  function move(key:string){
    const rows=options.filter(enabled);
    const i=rows.indexOf(options[active]);
    const next=key==="Home"?0:key==="End"?rows.length-1:key==="ArrowDown"?i+1:key==="ArrowUp"?i-1:
      key==="PageDown"?i+7:key==="PageUp"?i-7:i;
    const row=rows[Math.max(0,Math.min(rows.length-1,next))];
    if(row)highlight(row.index);
  }
  function typeAhead(key:string){
    const now=performance.now();
    prefix=(now-lastKey<650?prefix:"")+key.toLowerCase();
    lastKey=now;
    const match=options.findIndex(o=>enabled(o)&&o.label.toLowerCase().startsWith(prefix));
    if(match>=0)highlight(match);
  }
  function indexOf(e:Event){
    const row=(e.target as Element).closest<HTMLElement>("[data-index]");
    return row?Number(row.dataset.index):-1;
  }
  menu.addEventListener("mousedown",e=>{if(indexOf(e)>=0)e.preventDefault()});
  menu.addEventListener("pointermove",e=>{
    const index=indexOf(e);
    if(e.pointerType==="mouse"&&index>=0&&index!==active)highlight(index,false);
  });
  menu.addEventListener("click",e=>{
    e.stopPropagation();
    const index=indexOf(e);
    if(index>=0&&enabled(options[index]))commit(index);
  });
  function outside(e:Event){
    if(source&&e.target!==source&&!menu.contains(e.target as Node))close();
  }
  listen(document,"pointerdown",outside,true);
  listen(document,"focusin",outside,true);
  listen(document,"mousedown",e=>{
    if(e.button===0&&control(e))e.preventDefault();
  },true);
  listen(document,"click",e=>{
    const el=control(e);
    if(!el||e.button!==0)return;
    e.preventDefault();
    open(el);
  },true);
  listen(document,"keydown",e=>{
    if(e.isComposing||e.metaKey||e.ctrlKey)return;
    const typed=e.key.length===1&&!e.altKey&&e.key!==" ";
    if(!source){
      const el=control(e);
      if(!el||(!typed&&!["ArrowUp","ArrowDown"," ","Enter","F4","Home","End"].includes(e.key)))return;
      e.preventDefault();e.stopPropagation();
      open(el);
      if(typed)typeAhead(e.key);
      else if(e.key==="Home"||e.key==="End")move(e.key);
      return;
    }
    if(e.key==="Tab"){close(true);return}
    if(e.target!==menu&&e.target!==source)return;
    e.stopPropagation();
    if(["Escape","Enter"," ","ArrowDown","ArrowUp","Home","End","PageDown","PageUp","F4"].includes(e.key)||typed)e.preventDefault();
    if(e.key==="Escape"||e.key==="F4"||(e.altKey&&e.key==="ArrowUp"))close(true);
    else if(e.key==="Enter"||e.key===" ")commit(active);
    else if(typed)typeAhead(e.key);
    else move(e.key);
  },true);
  listen(document,"scroll",e=>{if(source&&e.target!==menu)position()},true);
  listen(document,"close",e=>{if(source&&(e.target as Node).contains(source))close()},true);
  listen(window,"resize",position);
  listen(window,"blur",()=>close());
  cleanup(()=>close());
}
