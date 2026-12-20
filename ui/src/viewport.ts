import {listen,cleanup} from "./lifetime";
import type {Detail} from "./model";

type Marker={path:number[];y:number;top:number;selectionY?:number};
type Position={marker:Marker;limit?:number;revision:string;opened:number[]};
function revision(d:Detail){
  if(!d.poly)return d.revision;
  // Native imports can move every row without advancing the room's send
  // counter. Never apply saved disclosure indices to a different window.
  if(d.polyRevision)return "room:"+d.polyRevision;
  const page=d.poly.events;
  return page?.length?`room:${d.poly.version}:${page[0].seq}:${page.at(-1)!.seq}:${page.length}`:undefined;
}

// Rows are in document order. Finding a visible block should not force
// layout for every paragraph of a long transcript on every scroll event.
function firstVisible(rows:HTMLCollection,top:number){
  let lo=0,hi=rows.length;
  // The floating message menu is outside the flow of the answer.
  if(rows[hi-1]?.classList.contains("message-actions"))hi--;
  const end=hi;
  while(lo<hi){
    const mid=(lo+hi)>>1;
    if(rows[mid].getBoundingClientRect().bottom>top)hi=mid;
    else lo=mid+1;
  }
  return lo<end?lo:-1;
}

// Follow only vertically laid-out children. A shared room can nest an
// entire transcript inside one disclosure, including long tables or lists.
const vertical=[
  ".native-turns[open]",".native-full",".poly-answer",".progress[open]",".prose",
  "blockquote","ul","ol",".table-wrap","table","thead","tbody",
  ".at-progress[open]",".at-progress>div"
].join(",");

export class Viewport {
  private places=new Map<string,Position>();
  private marker?:Marker;
  private size="";
  constructor(private stream:HTMLElement,private root:HTMLElement,private latest:HTMLElement){
    // An iframe resize can clamp scrollTop and emit scroll before either
    // ResizeObserver or the sidebar media query. Keep the pre-resize marker
    // until the new layout has aligned it, including the follow-latest case.
    stream.addEventListener("scroll",()=>{
      if(this.size&&this.size!==this.dimensions())this.reflow();
      else this.sync();
    },{passive:true});
    listen(document,"selectionchange",()=>{
      const selection=document.getSelection();
      if(this.marker&&selection&&!selection.isCollapsed&&root.contains(selection.anchorNode)
        &&this.size===this.dimensions())this.marker=this.locate().marker;
    });
    stream.addEventListener("toggle",()=>this.sync(),true);
    if(typeof ResizeObserver!=="undefined"){
      const observer=new ResizeObserver(()=>this.reflow());
      observer.observe(stream);
      cleanup(()=>observer.disconnect());
    }
  }
  get atEnd(){return this.stream.scrollHeight-this.stream.clientHeight-this.stream.scrollTop<48}
  private locate(){
    const top=this.stream.getBoundingClientRect().top;
    // A partially visible previous bubble is a poor anchor when the user
    // has selected a specific paragraph. Gaps change in a narrow sidebar.
    const selection=document.getSelection();
    let edge=top;
    if(selection?.rangeCount&&!selection.isCollapsed&&this.root.contains(selection.anchorNode)){
      const selected=selection.getRangeAt(0).getBoundingClientRect().top;
      if(selected>top&&selected<top+this.stream.clientHeight)edge=selected;
    }
    let block:Element=this.root;
    const path:number[]=[];
    while(block===this.root||block.matches(vertical)){
      const i=firstVisible(block.children,edge);
      if(i<0)break;
      path.push(i);
      block=block.children[i];
    }
    const marker:Marker={path,y:block.getBoundingClientRect().top-top,
      top:this.stream.scrollTop,selectionY:edge>top?edge-top:undefined};
    return {block,marker};
  }
  private align(marker:Marker){
    let block:Element=this.root;
    for(const i of marker.path){
      block=block.children[i];
      if(!block){this.stream.scrollTop=marker.top;return}
    }
    if(block===this.root){this.stream.scrollTop=marker.top;return}
    this.alignBlock(block,marker.y,marker.selectionY);
  }
  private alignBlock(block:Element,y:number,selectionY?:number){
    const top=this.stream.getBoundingClientRect().top;
    // WebKit can quantize scrollTop even when line heights are fractional.
    // Target the same screen pixel each time instead of accumulating the
    // rounding error from every row that leaves the page.
    const place=(position:number,target:number)=>{
      if(position!==target)this.stream.scrollTop=Math.round(this.stream.scrollTop+position-Math.round(target));
    };
    if(selectionY!==undefined){
      const sel=document.getSelection();
      if(sel?.rangeCount&&!sel.isCollapsed&&block.contains(sel.getRangeAt(0).startContainer)){
        place(sel.getRangeAt(0).getBoundingClientRect().top-top,selectionY);
        return;
      }
    }
    place(block.getBoundingClientRect().top-top,y);
  }
  // Prepending a page can extend a group from the inside. Hold actual
  // elements only for this synchronous patch, never across conversations.
  pin(){
    const {block,marker}=this.locate();
    if(!marker.path.length)return;
    const top=this.stream.getBoundingClientRect().top;
    const fallback:{node:Element;y:number}[]=[];
    for(let row:Element|null=this.root.children[marker.path[0]];row;row=row.nextElementSibling){
      if(row===block)continue;
      const y=row.getBoundingClientRect().top-top;
      if(y>=this.stream.clientHeight)break;
      fallback.push({node:row,y});
    }
    return ()=>{
      if(this.root.contains(block))return this.alignBlock(block,marker.y,marker.selectionY);
      for(const {node,y} of fallback)if(this.root.contains(node))return this.alignBlock(node,y);
    };
  }
  private dimensions(){return this.stream.clientWidth+"x"+this.stream.clientHeight}
  reflow(){
    if(!this.stream.clientWidth||this.size===this.dimensions())return;
    if(this.marker)this.align(this.marker);
    else this.stream.scrollTop=this.stream.scrollHeight;
    this.sync();
  }
  sync(){
    if(!this.stream.clientWidth)return;
    this.size=this.dimensions();
    const tail=this.atEnd;
    this.latest.hidden=tail;
    this.marker=tail?undefined:this.locate().marker;
  }
  // Remember offsets, disclosure states and a revision only while this pane
  // lives. Never put a transcript or a draft into browser storage.
  leave(key:string,detail:Detail|undefined,limit?:number){
    if(!detail)return;
    this.places.delete(key);
    const id=revision(detail);
    if(!id||this.atEnd&&!this.root.querySelector(".at-progress[open]"))return;
    const opened=Array.from(this.root.querySelectorAll("details")).flatMap((el,i)=>el.open?[i]:[]);
    if(this.places.size>=24)this.places.delete(this.places.keys().next().value!);
    this.places.set(key,{revision:id,marker:this.locate().marker,opened,limit});
  }
  // A hot swap keeps the exact same transcript, including live jobs without
  // a stable revision. Transfer geometry and disclosures, never DOM nodes.
  snapshot(){
    const opened=Array.from(this.stream.querySelectorAll("details"),el=>el.open);
    const bottom=this.stream.scrollHeight-this.stream.clientHeight-this.stream.scrollTop<=1;
    return {places:new Map(this.places),opened,marker:bottom?undefined:this.locate().marker};
  }
  resume(saved:ReturnType<Viewport["snapshot"]>){
    this.places=saved.places;
    this.stream.querySelectorAll("details").forEach((el,i)=>{
      if(i<saved.opened.length)el.open=saved.opened[i];
    });
    if(saved.marker)this.align(saved.marker);
    else this.stream.scrollTop=this.stream.scrollHeight;
    this.sync();
  }
  limit(key:string){return this.places.get(key)?.limit}
  restore(key:string,detail:Detail|undefined){
    if(!detail)return false;
    const place=this.places.get(key);
    if(!place)return false;
    this.places.delete(key);
    if(place.revision!==revision(detail))return false;
    const nodes=this.root.querySelectorAll("details");
    for(const i of place.opened)if(nodes[i])nodes[i].open=true;
    this.align(place.marker);
    return true;
  }
}
