import {listen} from "./lifetime";
import {byId,engineIcon,html} from "./markup";
import {engines,type Engine} from "./model";
import type {Mentions} from "./mentions";

type Field=HTMLTextAreaElement;
type Entry={name:string;description:string;scope:string;id:string};
export type PickedSkill=Pick<Entry,"name"|"id">&{engine:Engine;seat:number};
type Scope={engine:Engine;cwd:string;key:string};
type Request=Scope&{field:Field;seat:number;start:number;end:number;text:string;filter:string};
type Row={name:string;description:string;item?:Entry};
type Catalog={items:Entry[];incomplete?:boolean};

// Open only at a token boundary, never inside a URL, path or code example.
function trigger(field:Field){
  if(field.selectionStart!==field.selectionEnd)return;
  const before=field.value.slice(0,field.selectionStart);
  const token=before.match(/(?:^|[\s，。；：、（(])\/([\p{L}\p{N}_.-]{0,96})$/u);
  if(!token||/^[\p{L}\p{N}_.\/-]/u.test(field.value.slice(field.selectionEnd)))return;
  const start=before.length-token[1].length-1;
  const spans=before.matchAll(/```[\s\S]*?(?:```|$)|~~~[\s\S]*?(?:~~~|$)|``[^\n]*?(?:``|(?=\n|$))|`[^`\n]*(?:`|(?=\n|$))/g);
  for(const s of spans)if(s.index!+s[0].length>start)return;
  return {start,filter:token[1].toLowerCase()};
}

export class SkillMenu {
  private list=byId("skill-list");
  private active?:Request;
  private rows:Row[]=[];
  private index=0;
  private pending?:Promise<Catalog>;
  private loaded?:Catalog;
  private failure=false;
  constructor(private at:Mentions,private load:(engine:Engine,cwd:string)=>Promise<Catalog>,
    private scope:(field:Field)=>Scope|undefined){
    this.list.onpointerdown=e=>e.preventDefault();
    this.list.onclick=e=>{
      const button=(e.target as Element).closest<HTMLButtonElement>("[data-entry]");
      if(button)this.pick(Number(button.dataset.entry));
    };
    listen(document,"keydown",e=>this.key(e),true);
    for(const name of ["pointerdown","focusin"]){
      listen(document,name,e=>{
        if(this.active&&!this.list.contains(e.target as Node)&&e.target!==this.active.field)this.close();
      },true);
    }
    listen(window,"resize",()=>this.position());
    listen(document,"scroll",e=>{if(e.target!==this.list)this.position()},true);
  }
  connect(field:Field){
    field.setAttribute("aria-controls",this.list.id);
    field.setAttribute("aria-autocomplete","list");
    let composing=false;
    field.addEventListener("compositionstart",()=>{composing=true;this.close()});
    field.addEventListener("compositionend",()=>{composing=false;this.update(field)});
    field.addEventListener("input",e=>{
      if(!composing&&!(e as InputEvent).isComposing)this.update(field);
    });
    field.addEventListener("click",()=>this.close());
  }
  private request(field:Field):Request|undefined{
    const t=trigger(field);
    if(!t)return;
    const scope=this.scope(field);
    if(!scope)return;
    const seat=this.at.recipient(field,t.start,scope.engine);
    if(!seat)return;
    return {...scope,...t,...seat,field,text:field.value,end:field.selectionStart};
  }
  private valid(){
    const a=this.active;
    if(!a)return false;
    const next=this.request(a.field);
    if(next&&next.key===a.key&&next.cwd===a.cwd&&next.text===a.text&&next.end===a.end&&next.engine===a.engine)return true;
    this.close();
    return false;
  }
  private update(field:Field){
    const req=this.request(field);
    if(!req){this.close();return}
    const old=this.active;
    if(!old||old.field!==field||old.engine!==req.engine||old.key!==req.key||old.cwd!==req.cwd||old.start!==req.start){
      this.close();
      const pending=this.pending=this.load(req.engine,req.cwd);
      pending.then(c=>{
        if(this.pending!==pending||!this.valid())return;
        this.loaded=c;this.render();
      }).catch(()=>{
        if(this.pending!==pending||!this.valid())return;
        this.failure=true;this.render();
      });
    }
    this.at.close();
    this.active=req;
    this.render();
  }
  close(){
    this.active?.field.removeAttribute("aria-activedescendant");
    this.active=undefined;this.pending=undefined;this.loaded=undefined;
    this.failure=false;this.list.hidden=true;this.rows=[];
  }
  private render(){
    const a=this.active!;
    const items=(this.loaded?.items||[]).map(item=>({name:item.name,description:item.description,item}));
    const commands:Row[]=[{name:"models",description:"助手默认模型"}];
    if(this.at.canMention(a.field))commands.unshift({name:"mention",description:"选择协作助手"});
    if(this.at.canPlan(a.field))commands.push({name:"workflow",description:"手动编排"});
    const rank=(r:Row)=>{
      const name=r.name.toLowerCase();
      return name===a.filter?0:name.startsWith(a.filter)?1:name.includes(a.filter)?2:
        r.description.toLowerCase().includes(a.filter)?3:4;
    };
    this.rows=[...items,...commands].filter(r=>rank(r)<4).sort((x,y)=>rank(x)-rank(y));
    const status=this.failure?"技能读取失败，重新输入 / 重试":!this.loaded?"正在读取技能…":
      !this.rows.length?"没有匹配的技能或命令":!items.length?"当前助手未发现本地技能":
      this.loaded.incomplete?"部分技能未能读取":"";
    this.index=0;
    this.list.innerHTML=html`<div class="skill-owner">${engineIcon(a.engine,15)}${engines[a.engine]}${a.seat?" · 第 "+a.seat+" 步":""}</div>
      ${status&&html`<div class="skill-status" role="status">${status}</div>`}
      ${this.rows.map((r,i)=>html`<button type="button" role="option" tabindex="-1" id="skill-option-${i}"
        data-entry="${i}" aria-selected="${i===this.index}" title="${r.description}">
        <span class="clip">/${r.name}</span><small>${r.item?.scope||"命令"}</small>
        ${r.description&&html`<span class="clip">${r.description}</span>`}</button>`)}`.value;
    this.list.hidden=false;
    this.list.scrollTop=0;
    if(this.rows.length)a.field.setAttribute("aria-activedescendant","skill-option-0");
    else a.field.removeAttribute("aria-activedescendant");
    this.position();
  }
  private position(){
    if(!this.active)return;
    const rect=this.active.field.getBoundingClientRect();
    const above=rect.top-12,below=innerHeight-rect.bottom-12;
    const list=this.list;
    list.style.maxHeight=Math.max(80,Math.min(344,Math.max(above,below)))+"px";
    list.style.left=Math.max(6,Math.min(rect.left,innerWidth-list.offsetWidth-6))+"px";
    list.style.top=(above>=list.offsetHeight||above>below?Math.max(6,rect.top-6-list.offsetHeight):rect.bottom+6)+"px";
  }
  private key(e:KeyboardEvent){
    if(!this.active||e.target!==this.active.field||e.isComposing||e.keyCode===229||!this.valid())return;
    if(["ArrowLeft","ArrowRight","Home","End"].includes(e.key)){this.close();return}
    if(e.shiftKey||e.altKey||e.metaKey||e.ctrlKey)return;
    if(!["Escape","ArrowDown","ArrowUp","Tab","Enter"].includes(e.key))return;
    e.preventDefault();e.stopPropagation();
    if(e.key==="Escape"){this.close();return}
    if(e.key==="Enter"||e.key==="Tab"){
      if(!e.repeat&&(this.loaded||this.failure))this.pick(this.index);
      return;
    }
    const size=this.rows.length;
    if(!size)return;
    byId("skill-option-"+this.index).setAttribute("aria-selected","false");
    this.index=(this.index+(e.key==="ArrowDown"?1:-1)+size)%size;
    const el=byId("skill-option-"+this.index);
    el.setAttribute("aria-selected","true");
    this.active.field.setAttribute("aria-activedescendant",el.id);
    el.scrollIntoView?.({block:"nearest"});
  }
  private pick(i:number){
    const row=this.rows[i];
    if(!row||!this.valid())return;
    const {field,start,end,engine,seat}=this.active!;
    this.close();
    field.setRangeText("",start,end,"end");
    field.focus({preventScroll:true});
    if(row.item)this.at.pickSkill(field,{engine,seat,id:row.item.id,name:row.name});
    field.dispatchEvent(new Event("input",{bubbles:true}));
    if(!row.item)this.at.command(field,row.name);
  }
}
