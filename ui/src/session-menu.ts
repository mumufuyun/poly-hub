import {listen} from "./lifetime";
import {byId} from "./markup";

// Keep this popover outside both scroll containers, including the mobile
// sidebar where the conversation is inert. Polls may replace the opener.
export class SessionMenu<T> {
  readonly panel = byId("session-options");
  private anchor?: HTMLButtonElement;
  private value?: T;
  constructor(private openFor: (trigger:HTMLButtonElement) => T | undefined) {
    const tree = byId("tree");
    const closeOutside = (e:Event) => {
      if (!this.anchor || !(e.target instanceof Element)) return;
      if (!this.panel.contains(e.target) && !this.anchor.contains(e.target)) this.close();
    };
    listen(document,"focusin",closeOutside);
    listen(document,"pointerdown",closeOutside);
    listen(document,"click",closeOutside);
    tree.addEventListener("contextmenu",e=>{
      const trigger=this.rowButton(e.target);
      if (!trigger) return;
      e.preventDefault();
      this.open(trigger);
    });
    tree.addEventListener("keydown",e=>{
      if (e.key!=="ContextMenu" && !(e.key==="F10" && e.shiftKey)) return;
      const trigger=this.rowButton(e.target);
      if (trigger) {e.preventDefault();this.open(trigger)}
    });
    this.panel.addEventListener("keydown",e=>{
      if(e.target instanceof HTMLSelectElement || !["ArrowDown","ArrowUp","Home","End"].includes(e.key))return;
      const entries=[...this.panel.querySelectorAll<HTMLButtonElement>("button:enabled:not([hidden])")];
      const i=entries.indexOf(document.activeElement as HTMLButtonElement);
      const next=e.key==="Home"?0:e.key==="End"?entries.length-1:i+(e.key==="ArrowUp"?-1:1);
      e.preventDefault();
      entries[(next+entries.length)%entries.length]?.focus();
    });
    tree.addEventListener("scroll",()=>{if(this.anchor?.dataset.id)this.position()});
    listen(window,"resize",()=>this.close());
  }
  private rowButton(target:EventTarget|null) {
    if(target instanceof Element)return target.closest(".session-row")?.querySelector<HTMLButtonElement>(".session-more");
  }
  get target(){return this.value}
  toggle(button:HTMLButtonElement){
    if(this.anchor===button)this.close(true);
    else this.open(button);
  }
  private open(button:HTMLButtonElement){
    this.close();
    const value=this.openFor(button);
    if (!value) return;
    this.value=value;
    this.anchor=button;
    button.setAttribute("aria-expanded","true");
    this.panel.hidden=false;
    this.position();
    this.panel.querySelector<HTMLButtonElement>("button:enabled:not([hidden])")?.focus({preventScroll:true});
  }
  refresh(){
    const anchor=this.anchor;
    if(!anchor)return;
    if(!anchor.isConnected && anchor.dataset.id){
      this.anchor=[...byId("tree").querySelectorAll<HTMLButtonElement>(".session-more")].find(b=>b.dataset.id===anchor.dataset.id);
    }
    if(!this.anchor || this.anchor.hidden){this.close();return}
    this.anchor.setAttribute("aria-expanded","true");
    this.position();
  }
  private position(){
    if(!this.anchor)return;
    const r=this.anchor.getBoundingClientRect();
    const tree=byId("tree").getBoundingClientRect();
    if(this.anchor.dataset.id && (r.bottom<tree.top || r.top>tree.bottom)){this.close();return}
    const pad=8, width=this.panel.offsetWidth, height=this.panel.offsetHeight;
    const beside=this.anchor.dataset.id && r.right+width+pad*2<=innerWidth;
    const left=beside?r.right+pad:r.right-width;
    const top=beside?r.top-4:r.bottom+height+pad*2<=innerHeight?r.bottom+4:r.top-height-4;
    this.panel.style.left=Math.max(pad,Math.min(left,innerWidth-width-pad))+"px";
    this.panel.style.top=Math.max(pad,Math.min(top,innerHeight-height-pad))+"px";
  }
  close(restore=false){
    const trigger=this.anchor;
    this.value=undefined;
    this.anchor=undefined;
    this.panel.hidden=true;
    trigger?.setAttribute("aria-expanded","false");
    if(restore)trigger?.focus({preventScroll:true});
  }
}
