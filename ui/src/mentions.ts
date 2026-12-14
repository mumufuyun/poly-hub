import {listen} from "./lifetime";
import {html,icon,engineIcon,byId,markdown} from "./markup";
import {engines,engineIds,shortNames,jobStates,type Engine,type Job} from "./model";
import {configure,choiceChanged,modelControls,selection,type Choice,type Catalog} from "./controls";

type Tool=<T>(name:string,args?:Record<string,unknown>)=>Promise<T>;
type Prefs={revision:number;agents:Partial<Record<Engine,Choice>>};
type Step=Choice&{step:number;engine:Engine;job?:string;sid?:string;task:string;after:number[];
  status:Job["status"]|"skipped"|"pending";output:string;error:string};
export type Coordination={steps:Step[];phase:Job["status"]|"planning"|"working"|"summary"};
const aliases:Record<string,Engine>={codex:"codex",agy:"agy",antigravity:"agy",kimi:"kimi","kimi code":"kimi",
  deepseek:"deepseek","deepseek harness":"deepseek",dsh:"deepseek"};
const names={codex:"Codex",agy:"Antigravity",kimi:"Kimi",deepseek:"DeepSeek"};
// Kept in sync with mentions.names on the dispatch boundary. Ignore mail, links, escaped @ and code.
const pattern=/```[\s\S]*?(?:```|$)|~~~[\s\S]*?(?:~~~|$)|``(?:[^`\n]|`(?!`))*(?:``|(?=\n|$))|`[^`\n]*(?:`|(?=\n|$))|(?:https?:\/\/|www\.)[^\s，。]+|(?<![a-z0-9_./+%\\@＠-])[@＠](antigravity|agy|codex|kimi(?: code)?|deepseek(?: harness)?|dsh)(?![a-z0-9_@＠/-]|\.[a-z0-9])/gi;
function tokens(s:string){
  if(!/[@＠]/.test(s))return [];
  return [...s.matchAll(pattern)].flatMap(m=>m[1]?[{id:aliases[m[1].toLowerCase()],start:m.index!,end:m.index!+m[0].length}]:[]);
}
export const mentions=(text:string)=>tokens(text).map(t=>t.id);
export function requestId(){return Array.from(crypto.getRandomValues(new Uint32Array(4))).join("-")}
export function coordination(c:Coordination){
  const finished=c.steps.filter(s=>s.status==="done").length;
  const failed=c.steps.filter(s=>["failed","cancelled","skipped"].includes(s.status)).length;
  const label=c.phase==="planning"?"正在分工":c.phase==="working"?"协作中":c.phase==="summary"?"正在汇总":
      c.phase==="failed"?"协作中断":c.phase==="cancelled"?"已停止":failed?"部分完成":"已汇总";
  return html`<details class="at-progress">
    <summary><span class="at-avatars">${c.steps.map(s=>engineIcon(s.engine,16))}</span>
      <span>${label}</span><small>${finished} / ${c.steps.length}</small>${icon("down",14)}</summary>
    <div>${c.steps.map(s=>html`<section>
      <header><span>${s.step}</span> ${engineIcon(s.engine,15)}<b>${engines[s.engine]}</b>
      <small>${s.status==="pending"?"等待执行":s.status==="skipped"?"已跳过":jobStates[s.status]}</small></header>
      ${s.task&&html`<p>${s.task}</p>`}
      <div class="at-meta">${s.after.length?"接第 "+s.after.join("、")+" 步":""}
       ${s.model&&html`<span>${s.model} ${s.reasoning_effort}</span>`}
       ${s.job&&html`<button data-action="job" data-id="${s.job}">执行记录</button>`}
       ${s.sid&&html`<button data-action="at-visit" data-id="${s.engine+":"+s.sid}">进入会话</button>`}</div>
      ${s.error?html`<p class="error">${s.error}</p>`:s.output?html`<div class="prose">${markdown(s.output)}</div>`:""}
    </section>`)}</div></details>`;
}

export class Mentions {
  private list=byId("mention-list");
  private settings=byId<HTMLDialogElement>("at-prefs");
  private field?:HTMLTextAreaElement;
  private range=[0,0];
  private enabled=new Map<HTMLTextAreaElement,boolean>();
  private button=new Map<HTMLTextAreaElement,HTMLButtonElement>();
  private preferences?:Prefs;
  private epoch=0;
  private saving=false;
  constructor(private tool:Tool,private notify:(s:string)=>void,private changed:()=>void){
    this.list.addEventListener("click",e=>{
      const b=(e.target as Element).closest<HTMLButtonElement>("button");
      if(!b)return;
      if(b.dataset.id)this.insert(b.dataset.id as Engine);
      else this.openPrefs();
    });
    byId("at-config").onclick=()=>this.openPrefs();
    this.settings.addEventListener("change",e=>{
      e.stopPropagation();
      const input=e.target as HTMLSelectElement;
      const form=input.closest<HTMLElement>(".at-agent")!;
      form.dataset.touched="true";
      choiceChanged(form,input.name,false);
      form.querySelector(".missing-choice")?.remove();
    });
    this.settings.addEventListener("click",e=>{
      e.stopPropagation();
      const b=(e.target as Element).closest("button");
      if(!b||this.saving)return;
      if(b.id==="at-save")void this.save();
      if(b.id==="at-close")this.settings.close();
    });
    this.settings.addEventListener("close",()=>this.epoch++);
    this.settings.addEventListener("cancel",e=>{if(this.saving)e.preventDefault()});
    listen(document,"pointerdown",e=>{
      if(!this.field||this.list.contains(e.target as Node)||this.button.get(this.field)?.contains(e.target as Node))return;
      this.close();
    });
    listen(document,"focusin",e=>{
      if(!this.field||e.target===this.field||this.list.contains(e.target as Node)||e.target===this.button.get(this.field))return;
      this.close();
    });
    listen(document,"keydown",e=>{
      if(this.settings.open){e.stopPropagation();return}
      if(!this.field||e.isComposing||e.keyCode===229)return;
      const field=this.field;
      const trigger=this.button.get(field);
      if(e.target!==field&&e.target!==trigger&&!this.list.contains(e.target as Node)){this.close();return}
      if(e.target===field&&["ArrowLeft","ArrowRight","Home","End"].includes(e.key)){this.close();return}
      if(e.target===field&&(field.selectionStart!==this.range[0]&&field.selectionStart!==this.range[1]||field.selectionEnd!==this.range[1])){
        this.close();return;
      }
      const buttons=[...this.list.querySelectorAll<HTMLButtonElement>("button[data-id]")];
      if(e.key==="Escape"){this.close();field.focus()}
      else if(["ArrowUp","ArrowDown"].includes(e.key)){
        const items=e.target===field?buttons:[...this.list.querySelectorAll<HTMLButtonElement>("button")];
        const cursor=items.indexOf(e.target as HTMLButtonElement);
        items[cursor<0?(e.key==="ArrowDown"?0:items.length-1):(cursor+(e.key==="ArrowDown"?1:-1)+items.length)%items.length]?.focus();
      }else if(e.target===field&&(e.key==="Enter"&&!e.shiftKey||e.key==="Tab"&&!e.shiftKey)){
        buttons[0]?.click();
      }else return;
      e.preventDefault();e.stopPropagation();
    },true);
    listen(window,"resize",()=>this.position());
  }
  connect(field:HTMLTextAreaElement,id:string){
    const button=byId<HTMLButtonElement>(id);
    this.button.set(field,button);
    button.setAttribute("aria-controls",this.list.id);
    button.onclick=()=>{
      if(this.field===field){this.close();field.focus();return}
      this.menu(field,field.selectionStart,field.selectionEnd,"");
    };
    const update=()=>{
      if(!this.enabled.get(field))return;
      const changed=this.sync(field,true);
      const before=field.value.slice(0,field.selectionStart);
      const prefix=before.match(/[@＠]([a-z]*)$/i);
      // Use the dispatch lexer for completions too. A literal @ in pasted
      // code or a URL must never turn Enter into an invitation.
      if(prefix&&!aliases[prefix[1].toLowerCase()]&&field.selectionStart===field.selectionEnd&&
         tokens(before.slice(0,prefix.index)+"@codex").at(-1)?.start===prefix.index)
        this.menu(field,prefix.index!,before.length,prefix[1]);
      else this.close();
      if(changed)this.changed();
    };
    let composing=false;
    field.addEventListener("compositionstart",()=>{composing=true;this.close()});
    field.addEventListener("input",e=>{if(!composing&&!(e as InputEvent).isComposing)update()});
    field.addEventListener("compositionend",()=>{composing=false;update()});
    field.addEventListener("click",()=>this.close());
    const chips=field.parentElement!.querySelector<HTMLElement>(".at-chips")!;
    chips.onclick=e=>{
      const b=(e.target as Element).closest<HTMLButtonElement>("button");
      if(!b)return;
      const token=tokens(field.value)[Number(b.dataset.index)];
      if(!token)return;
      field.setRangeText("",token.start,token.end,"start");field.focus();
      field.dispatchEvent(new Event("input",{bubbles:true}));
    };
  }
  sync(field:HTMLTextAreaElement,enabled:boolean){
    if(!enabled&&this.field===field)this.close();
    this.enabled.set(field,enabled);
    this.button.get(field)!.hidden=!enabled;
    const chips=field.parentElement!.querySelector<HTMLElement>(".at-chips")!;
    const ids=enabled?mentions(field.value):[];
    const key=ids.join(",");
    if(chips.dataset.key===key)return false;
    chips.dataset.key=key;
    chips.hidden=!ids.length;
    chips.innerHTML=html`${ids.map((id,i)=>html`<button type="button" data-index="${i}" aria-label="移除第 ${i+1} 个 @${names[id]}">
      ${engineIcon(id,14)}${names[id]}${icon("close",12)}</button>`)}`.value;
    return true;
  }
  close(){
    if(this.field)this.button.get(this.field)!.setAttribute("aria-expanded","false");
    this.field=undefined;this.list.hidden=true;
  }
  private menu(field:HTMLTextAreaElement,start:number,end:number,filter:string){
    this.close();
    const ids=engineIds.filter(id=>[engines[id],names[id],shortNames[id],id].some(n=>n.toLowerCase().startsWith(filter.toLowerCase())));
    if(!ids.length)return;
    this.field=field;this.range=[start,end];
    this.list.innerHTML=html`${ids.map(id=>html`<button type="button" data-id="${id}">${engineIcon(id,17)}${engines[id]}</button>`)}
      <button type="button">${icon("settings",15)}默认模型</button>`.value;
    this.list.hidden=false;
    this.button.get(field)!.setAttribute("aria-expanded","true");
    this.position();
  }
  private position(){
    if(!this.field)return;
    const rect=this.field.getBoundingClientRect(),b=this.button.get(this.field)!.getBoundingClientRect();
    const list=this.list;
    list.style.maxHeight=Math.max(102,Math.max(rect.top,innerHeight-rect.bottom)-12)+"px";
    list.style.left=Math.max(6,Math.min(innerWidth-list.offsetWidth-6,b.left-list.offsetWidth/2))+"px";
    list.style.top=(rect.top>list.offsetHeight+10?rect.top-6-list.offsetHeight:Math.min(innerHeight-6-list.offsetHeight,rect.bottom+6))+"px";
  }
  private insert(engine:Engine){
    const field=this.field;if(!field)return;
    const [start,end]=this.range;
    const sep=/[a-z0-9_./+%\\@-]$/i.test(field.value.slice(0,start))?" ":"";
    const tag=sep+"@"+names[engine]+(/\s/.test(field.value[end]||"")?"":" ");
    this.close();field.setRangeText(tag,start,end,"end");field.focus();
    field.dispatchEvent(new Event("input",{bubbles:true}));
  }
  private openPrefs(){
    this.close();
    const rev=++this.epoch;
    this.settings.innerHTML=html`<header><h2 id="at-title">@ 助手默认模型</h2>
      <button type="button" class="icon-btn" id="at-close" aria-label="关闭">${icon("close",16)}</button></header>
      <div id="at-models">读取中…</div><footer><span id="at-error" role="alert"></span>
      <button id="at-save" type="button" class="primary" disabled>保存</button></footer>`.value;
    this.settings.showModal();
    void this.load(rev).catch(err=>{if(this.epoch===rev)byId("at-error").textContent=String(err)});
  }
  private async load(rev:number){
    const defaults=await this.tool<Prefs>("app_mention_preferences",{action:"get"});
    if(this.epoch!==rev)return;
    this.preferences=defaults;
    byId("at-models").innerHTML=html`${engineIds.map(id=>html`<div class="at-agent" data-engine="${id}">
      <strong>${engineIcon(id,18)}${engines[id]}</strong>${modelControls()}</div>`)}`.value;
    await Promise.all(engineIds.map(async id=>{
      const row=this.settings.querySelector<HTMLElement>('[data-engine="'+id+'"]')!;
      const original=defaults.agents[id];
      await configure(row,id,"at-pref-"+rev,()=>this.tool<Catalog>("app_list_models",{engine:id}),original||{});
      const model=row.querySelector<HTMLSelectElement>('[name=model]')!;
      const effort=row.querySelector<HTMLSelectElement>('[name=reasoning_effort]')!;
      model.setAttribute("aria-label",engines[id]+" 默认模型");
      effort.setAttribute("aria-label",engines[id]+" 默认推理强度");
      const option=[...model.options].find(o=>!o.value);
      if(option)option.text="跟随助手默认";
      else model.add(new Option("跟随助手默认",""),0);
      if(!original?.model){model.value="";choiceChanged(row,"model",false)}
      if(model.disabled&&model.options.length===1){
        model.options[0].text=id==="deepseek"?"使用助手默认值":"未读取到模型，使用助手默认值";
      }
      if(original?.model&&selection(row).model!==original.model){
        const stale=new Option("已不可用 · "+original.model,"__stale__",true,true);
        stale.disabled=true;model.add(stale);model.value=stale.value;model.disabled=false;
        effort.parentElement!.hidden=true;
      }
    }));
    if(this.epoch===rev)byId<HTMLButtonElement>("at-save").disabled=false;
  }
  private async save(){
    if(this.saving||!this.preferences)return;
    this.saving=true;
    const rows=[...this.settings.querySelectorAll<HTMLElement>(".at-agent[data-touched]")];
    try{
      this.settings.setAttribute("aria-busy","true");
      if(rows.length)await this.tool("app_mention_preferences",{action:"save",revision:this.preferences.revision,
        agents:rows.map(row=>({engine:row.dataset.engine,...selection(row)}))});
      this.settings.close();this.notify("已保存 @ 助手默认模型");
    }catch(err){byId("at-error").textContent=String(err)}
    finally{this.saving=false;this.settings.removeAttribute("aria-busy")}
  }
}
