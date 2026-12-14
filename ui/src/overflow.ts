import {listen,cleanup} from "./lifetime";
// Wide code and tables scroll independently. Only a real overflow should
// add a keyboard stop or draw a fade. Keep short tables in the normal flow.
const selector=".table-wrap,.code-block pre";

function edges(el:HTMLElement,offset=el.scrollLeft,remaining=el.scrollWidth-el.clientWidth-offset){
  const edge=(side:string,distance:number)=>{
    el.toggleAttribute("data-"+side,distance>1);
    // Leave the last characters legible when only a few pixels remain.
    if(distance>1&&distance<26)el.style.setProperty("--edge-"+side,Math.round(distance+4)+"px");
    else el.style.removeProperty("--edge-"+side);
  };
  edge("left",offset);
  edge("right",remaining);
}

function resize(elements:Iterable<HTMLElement>){
  // Measure the whole batch before changing sticky cells or scroll masks.
  const measurements=[];
  for(const el of elements){
    if(!el.isConnected)continue;
    const width=el.clientWidth;
    const range=width?el.scrollWidth-width:0;
    const first=range>1?el.querySelector("th")?.clientWidth||0:0;
    measurements.push({el,width,range,first,left:range>1?el.scrollLeft:0});
  }
  for(const {el,width,range,first,left} of measurements){
    const pin=first>0&&first<width*.4&&width-first>=158;
    el.toggleAttribute("data-pinned",pin);
    if(pin)el.style.setProperty("--pinned-width",(first+8)+"px");
    else el.style.removeProperty("--pinned-width");
    if(range>1){
      el.tabIndex=0;
      el.setAttribute("role","group");
      el.setAttribute("aria-label",first?"表格，可左右滚动":"代码，可左右滚动");
      edges(el,left,range-left);
    }else{
      el.style.removeProperty("--edge-left");
      el.style.removeProperty("--edge-right");
      for(const name of ["tabindex","role","aria-label","data-left","data-right"])el.removeAttribute(name);
    }
  }
}

export function watchOverflow(root:HTMLElement){
  const observer=typeof ResizeObserver==="undefined"?null:new ResizeObserver(records=>{
    resize(records.map(record=>record.target as HTMLElement));
  });
  const watch=(node:Node,added:boolean,dirty:Set<HTMLElement>)=>{
    if(!(node instanceof HTMLElement))return;
    const track=(el:HTMLElement)=>{
      if(added){observer?.observe(el);dirty.add(el)}
      else{observer?.unobserve(el);dirty.delete(el)}
    };
    if(node.matches(selector))track(node);
    node.querySelectorAll<HTMLElement>(selector).forEach(track);
  };
  const mutations=new MutationObserver(changes=>{
    const dirty=new Set<HTMLElement>();
    for(const change of changes){
      const target=change.target instanceof Element?change.target:change.target.parentElement;
      if(!target||target.closest("#sidebar,.composer"))continue;
      const parent=target.closest<HTMLElement>(selector);
      if(parent)dirty.add(parent);
      change.removedNodes.forEach(el=>watch(el,false,dirty));
      change.addedNodes.forEach(el=>watch(el,true,dirty));
    }
    if(dirty.size)resize(dirty);
  });
  cleanup(()=>{observer?.disconnect();mutations.disconnect()});
  mutations.observe(root,{childList:true,characterData:true,subtree:true});
  root.addEventListener("scroll",event=>{
    const el=event.target;
    if(el instanceof HTMLElement&&el.tabIndex===0&&el.matches(selector))edges(el);
  },{capture:true,passive:true});
  if(!observer)listen(window,"resize",()=>resize(root.querySelectorAll<HTMLElement>(selector)));
}
