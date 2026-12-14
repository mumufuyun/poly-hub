import {listen} from "./lifetime";
import {html,icon} from "./markup";

export class MessageMenu {
  private menu=document.createElement("div");
  private button?:HTMLButtonElement;
  constructor(private choose:(mode:"branch"|"notes",anchor:string,source:HTMLElement)=>void){
    const menu=this.menu;
    menu.id="message-menu";
    menu.hidden=true;
    menu.setAttribute("role","group");
    menu.setAttribute("aria-label","消息操作");
    menu.innerHTML=html`<button type="button" data-choice="branch">${icon("branch",15)}从这里创建分支</button>
      <button type="button" data-choice="notes">${icon("save",15)}记入长期记忆</button>`.value;
    document.body.append(menu);
    menu.addEventListener("click",event=>{
      const mode=(event.target as Element).closest<HTMLButtonElement>("button")?.dataset.choice;
      const source=this.button?.parentElement;
      const anchor=source?.dataset.anchor;
      this.close(true);
      if(source && anchor && (mode==="branch"||mode==="notes"))this.choose(mode,anchor,source);
    });
    menu.addEventListener("keydown",e=>{
      if(e.key==="Escape"){e.preventDefault();e.stopPropagation();this.close(true);return}
      if(["ArrowUp","ArrowDown","Home","End"].includes(e.key)){
        e.preventDefault();
        const items=menu.querySelectorAll("button");
        items[e.key==="Home"?0:e.key==="End"?1:Number(items[0]===document.activeElement)].focus();
      }
    });
    const outside=(event:Event)=>{
      if(this.button&&!this.button.contains(event.target as Node)&&!menu.contains(event.target as Node))this.close();
    };
    listen(document,"pointerdown",outside,true);
    listen(document,"focusin",outside);
    listen(window,"resize",()=>this.close());
    document.getElementById("stream")!.addEventListener("scroll",()=>this.close(),{passive:true});
  }
  attach(node:HTMLElement){
    if(node.querySelector(".message-actions"))return;
    const button=document.createElement("button");
    button.type="button";
    button.className="message-actions";
    button.title="消息操作";
    button.setAttribute("aria-label","消息操作");
    button.setAttribute("aria-controls",this.menu.id);
    button.setAttribute("aria-expanded","false");
    button.innerHTML=icon("dots",16).value;
    button.onclick=()=>{
      const same=this.button===button;
      this.close();
      if(same)return;
      this.button=button;
      button.setAttribute("aria-expanded","true");
      const rect=button.getBoundingClientRect(), menu=this.menu;
      menu.hidden=false;
      const x=Math.min(innerWidth-menu.offsetWidth-8,rect.right-menu.offsetWidth);
      const y=rect.bottom+menu.offsetHeight+12<innerHeight?rect.bottom+4:rect.top-menu.offsetHeight-4;
      menu.style.left=Math.max(8,x)+"px";
      menu.style.top=Math.max(8,y)+"px";
      menu.querySelector("button")!.focus({preventScroll:true});
    };
    node.append(button);
  }
  sync(){if(this.button&&!this.button.isConnected)this.close()}
  close(restore=false){
    this.menu.hidden=true;
    this.button?.setAttribute("aria-expanded","false");
    if(restore)this.button?.focus({preventScroll:true});
    this.button=undefined;
  }
}
