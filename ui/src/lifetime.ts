// The MCP transport belongs to the panel. A view owns only its listeners and timers.
const controller=new AbortController();
const stops=new Set<()=>void>();
export const lifetime=controller.signal;
export function cleanup(stop:()=>void){stops.add(stop)}
export function dispose(){
  controller.abort();
  for(const stop of stops)stop();
  stops.clear();
}

export function listen<K extends keyof WindowEventMap>(el:Window,name:K,fn:(ev:WindowEventMap[K])=>void,options?:boolean|AddEventListenerOptions):void;
export function listen<K extends keyof DocumentEventMap>(el:Document,name:K,fn:(ev:DocumentEventMap[K])=>void,options?:boolean|AddEventListenerOptions):void;
export function listen(el:EventTarget,name:string,fn:(ev:any)=>void,options?:boolean|AddEventListenerOptions):void;
export function listen(el:EventTarget,name:string,fn:EventListener,options?:boolean|AddEventListenerOptions){
  el.addEventListener(name,fn,options);
  cleanup(()=>el.removeEventListener(name,fn,options));
}
