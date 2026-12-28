import type {PickedSkill} from "./skills";
import {groupLabel,groupButtons,stopping,type Group,type StopState} from "./execution";
import type {Participant} from "./poly";
import {listen} from "./lifetime";
import {html,icon,engineIcon,byId,markdown} from "./markup";
import {engines,engineIds,shortNames,jobStates,type Engine,type Job} from "./model";
import {configure,choiceChanged,modelControls,selection,type Choice,type Catalog} from "./controls";
import {configuredAccess,policyChoices} from "./interactions";

type Tool=<T>(name:string,args?:Record<string,unknown>)=>Promise<T>;
type Prefs={revision:number;agents:Partial<Record<Engine,Choice>>;permissions?:Partial<Record<Engine,string>>};
type Step=Choice&{stage?:"task"|"verify"|"fix"|"retest";verdict?:"pass"|"issues"|"";skill?:PickedSkill;can_retry?:boolean;stop_state?:StopState;step:number;route?:"new"|"resume"|"";engine:Engine;job?:string;sid?:string;task:string;after:number[];
  access?:"read"|"context"|"edit"|"native";denied?:boolean;runtime?:boolean;reused?:boolean;retry?:number[];
  search?:{signature:string;folder:string;depth:number;pattern:string;ignore_case:boolean};
  status:Job["status"]|"skipped"|"pending"|"unneeded";output:string;error:string};
export type Coordination=Group&{lead?:string;summary_waiting?:boolean;steps:Step[];phase:Job["status"]|"planning"|"confirm"|"working"|"summary"};
const aliases:Record<string,Engine>={codex:"codex",agy:"agy",antigravity:"agy",kimi:"kimi","kimi code":"kimi",
  deepseek:"deepseek","deepseek harness":"deepseek",dsh:"deepseek"};
const names={codex:"Codex",agy:"Antigravity",kimi:"Kimi",deepseek:"DeepSeek"};
// Kept in sync with mentions.names on the dispatch boundary. Ignore mail, links, escaped @ and code.
const pattern=/```[\s\S]*?(?:```|$)|~~~[\s\S]*?(?:~~~|$)|``(?:[^`\n]|`(?!`))*(?:``|(?=\n|$))|`[^`\n]*(?:`|(?=\n|$))|(?:https?:\/\/|www\.)[^\s，。]+|(?<![a-z0-9_./+%\\@＠-])[@＠](antigravity|agy|codex|kimi(?: code)?|deepseek(?: harness)?|dsh)(?![a-z0-9_@＠/-]|\.[a-z0-9])/gi;
function directive(s:string,end:number){
  return s.slice(end).match(/^\[(?:新建|续用|复用)(?::[a-zA-Z0-9_.-]{1,160})?\]/)?.[0]||"";
}
function tagFor(m:Participant){
  const sid=m.key.slice(m.engine.length+1);
  return /^[a-zA-Z0-9_.-]{1,160}$/.test(sid)?"[续用:"+sid+"]":"";
}
function tokens(s:string){
  if(!/[@＠]/.test(s))return [];
  return [...s.matchAll(pattern)].flatMap(m=>m[1]?[{id:aliases[m[1].toLowerCase()],start:m.index!,end:m.index!+m[0].length}]:[]);
}
export const mentions=(text:string)=>tokens(text).map(t=>t.id);
function inlineRoutes(text:string,modes:string[]){
  tokens(text).reverse().forEach((t,n,all)=>{
    const mode=modes[all.length-n-1];
    if(mode&&!directive(text,t.end))text=text.slice(0,t.end)+mode+text.slice(t.end);
  });
  return text;
}
// Queued @ instructions contain private routing directives on the wire.
// Editing words must not drop the selected threads or expose their IDs.
export function queuedMention(encoded:string){
  const tags=tokens(encoded),modes=tags.map(t=>directive(encoded,t.end));
  let text=encoded;
  for(let i=tags.length-1;i>=0;i--){
    const end=tags[i].end;
    if(modes[i])text=text.slice(0,end)+text.slice(end+modes[i].length);
  }
  return {text,encode:(value:string)=>inlineRoutes(value,modes)};
}
export function requestId(){return Array.from(crypto.getRandomValues(new Uint32Array(4))).join("-")}
function stepRow(s:Step,c:Coordination,single=false,summary=""){
  const {lead,run,control}=c;
  const label=stopping(s.stop_state)||summary||(s.denied?"权限受限":s.reused&&s.status==="done"?"沿用结果":
    s.verdict==="issues"?"发现问题":s.verdict==="pass"?"通过":s.status==="unneeded"?"无需执行":s.status==="pending"?(control?.state==="paused"?"已暂停":"等待执行"):s.status==="skipped"?"已跳过":jobStates[s.status]);
  const title=s.task?.replace(/^(负责|请)/,"").split(/[。；，\n]/)[0]||s.task;
  const active=["queued","running","waiting"].includes(s.status);
  const body=html`${!single&&html`<span class="step-number">${s.step}</span>`}${engineIcon(s.engine,15)}<b>${names[s.engine]}</b>${s.skill&&html`<span class="clip">/${s.skill.name}</span>`}
    <span class="clip" title="${s.task}">${title}</span><small class="${summary?"running":s.verdict==="issues"?"issues":s.status}">${label}</small>`;
  return html`<section>
    <div class="at-line">
    ${s.sid&&s.status!=="skipped"&&s.status!=="pending"?html`<button class="at-row" data-action="at-visit" data-id="${s.engine+":"+s.sid}"
      aria-label="进入第 ${s.step} 步 ${names[s.engine]} 会话，${s.task}，${label}">${body}${icon("right",13)}</button>`:
      html`<div class="at-row">${body}</div>`}
    ${s.job&&html`<div class="turn-actions" data-turn-title="${title}" data-turn-job="${s.job}"
      data-turn-stop="${single&&lead&&!control?lead:s.job}" data-stop-state="${s.stop_state}" data-run="${control?run:""}" data-turn-after="${single&&lead?lead:s.job}" ${active&&"data-turn-active"}></div>`}
    </div>
    ${s.error&&html`<p class="error">${s.error}</p>`}
    ${s.can_retry&&run&&s.job&&html`<button type="button" class="at-retry" data-action="group-retry_step" data-id="${run}" data-job="${s.job}">${icon("play",13)}继续此步</button>`}
    ${!s.can_retry&&!!s.retry?.length&&lead&&html`<button class="at-retry" data-action="at-retry" data-id="${lead+":"+s.step}">${s.runtime?"重试文件编辑":s.denied?"处理权限并重试":s.status==="skipped"?"继续此步":"重试此步"}</button>`}
    ${(s.task||s.output||s.job)&&html`<details class="at-extra"><summary>执行详情</summary>
      ${s.task&&html`<p>${s.task}</p>`}
      <div class="at-meta">${s.route&&html`<span>${s.route==="resume"?"续用原生会话":"新建原生会话"}</span>`}${s.after.length?"接第 "+s.after.join("、")+" 步":""}
        ${s.model&&html`<span>${s.model} ${s.reasoning_effort}</span>`}
        ${s.job&&html`<button data-action="job" data-id="${s.job}">执行记录</button>`}</div>
      ${s.output&&html`<div class="prose">${markdown(s.output)}</div>`}
    </details>`}
  </section>`;
}
export function coordination(c:Coordination){
  const count=(status:Step["status"])=>c.steps.filter(s=>s.status===status).length;
  const failed=count("failed"), skipped=count("skipped"), cancelled=count("cancelled");
  const blocked=c.steps.find(s=>s.denied&&s.retry?.length);
  const label=groupLabel(c.control)||(c.phase==="confirm"?"等待确认方案":c.phase==="waiting"?"等你处理":blocked?"第 "+blocked.step+(blocked.runtime?" 步未完成":" 步需要确认"):c.phase==="planning"?"正在分工":c.phase==="working"?"协作中":c.phase==="summary"?(c.summary_waiting?"等待汇总":"正在汇总"):
      c.phase==="failed"?(failed&&count("done")?"部分完成":"协作中断"):c.phase==="cancelled"?"已停止":failed||skipped||cancelled?"部分完成":"已汇总");
  const controlled=c.run&&c.control&&(c.control.can_pause||c.control.can_stop||c.control.can_resume||groupLabel(c.control));
  const actions=controlled&&groupButtons(c.run!,c.control!);
  if(c.steps.length===1&&!controlled)return html`<div class="at-progress single">${stepRow(c.steps[0],c,true,c.phase==="summary"||c.phase==="confirm"?label:"")}</div>`;
  if(!c.steps.length)return html`<div class="group-head"><span class="poly-working">${label}</span>${actions}</div>`;
  const open=failed>0||c.phase==="working"||c.phase==="waiting"||!!controlled;
  return html`<div class="group-run"><details class="at-progress" ${open&&"open"}>
    <summary><span class="at-avatars">${[...new Set(c.steps.map(s=>s.engine))].map(a=>engineIcon(a,16))}</span>
      <span>${label}</span><small>${count("done")} / ${c.steps.length-count("unneeded")}</small>
      ${count("unneeded")>0&&html`<small>${count("unneeded")} 无需执行</small>`}
      ${failed>0&&html`<small class="failed">${failed} 失败</small>`}${skipped>0&&html`<small>${skipped} 跳过</small>`}
      ${cancelled>0&&!groupLabel(c.control)&&html`<small>${cancelled} 已停止</small>`}${icon("down",14)}${actions}</summary>
    <div>${c.steps.map(s=>stepRow(s,c))}</div></details></div>`;
}

export function retryDialog(c:Coordination,s:Step){
  const next=(s.retry||[]).slice(1).map(n=>c.steps[n-1]);
  const search=s.search;
  const writes=next.some(n=>n.access==="edit"||n.access==="native");
  return html`<form method="dialog" id="retry-step">
    <h2 id="confirm-title">${s.job?"重试":"继续"}第 ${s.step} 步 · ${engines[s.engine]}</h2>
    <p>${s.task}</p>
    ${s.access==="edit"&&html`<p>这一步可以修改项目文件。请先核对已完成的改动。</p>`}
    ${s.access==="native"&&html`<p>重试前请核对原助手是否已经完成操作。</p>`}
    ${s.runtime&&html`<p>上次查询运行环境时被拒绝。重试将要求 Antigravity 直接读写文件，跳过环境探测。已完成的步骤会沿用原结果。</p>`}
    ${s.denied&&!s.runtime&&html`<p>后台工具调用被拒绝。${search?"可仅用已知资料重试，或允许 Poly Hub 查找一次文件名。":"请确认所需权限已在原客户端处理。重试会沿用原权限。"}</p>`}
    ${search&&html`<div class="lookup"><label class="check-option"><input type="checkbox" name="lookup">允许本次查找并将结果交给 ${engines[s.engine]}</label>
      <code>${search.folder}</code><div>${search.pattern} · 最多 ${search.depth} 层 · ${search.ignore_case?"忽略大小写":"区分大小写"}</div>
      <small>最多返回 40 个路径，排除隐藏项与链接。不会开放终端权限。</small></div>`}
    ${next.length>0&&html`<label class="check-option"><input type="checkbox" name="downstream" ${writes?"":"checked"}>
      成功后继续${next.map(n=>"第 "+n.step+" 步 "+engines[n.engine]+(n.access==="edit"?"（可修改文件）":n.access==="native"?"（原生工具）":"")).join("、")}</label>`}
    <footer><button value="cancel" autofocus>取消</button><button class="primary" value="ok">${s.job?"确认重试":"确认继续"}</button></footer>
  </form>`;
}

export class Mentions {
  private list=byId("mention-list");
  private settings=byId<HTMLDialogElement>("at-prefs");
  private field?:HTMLTextAreaElement;
  private range=[0,0];
  private typed=false;
  private plans=new WeakMap<HTMLTextAreaElement,{text:string;modes:string[];skills:PickedSkill[]}>();
  restoreRoutes(field:HTMLTextAreaElement,modes:string[]=[],skills:PickedSkill[]=[]){
    this.plans.set(field,{text:field.value,modes:[...modes],skills:[...skills]});
    field.required=!skills.some(s=>s.seat===0);
  }
  routes(field:HTMLTextAreaElement){
    const old=this.plans.get(field),text=field.value;
    if(old?.text===text)return [...old.modes];
    const modes:string[]=[];
    const skills=old?.skills.filter(s=>s.seat===0)||[];
    if(old&&(old.modes.length||old.skills.length)){
      // Carry only untouched @ tokens. The caret disambiguates deletion of
      // the first of two identical mentions.
      let start=0,tail=0;
      const end=Math.min(text.length,old.text.length);
      while(start<end&&old.text[start]===text[start])start++;
      if(text.length<old.text.length&&field.selectionStart<start&&
        text.slice(field.selectionStart)===old.text.slice(field.selectionStart+old.text.length-text.length))
        start=field.selectionStart;
      while(tail<end-start&&old.text[old.text.length-tail-1]===text[text.length-tail-1])tail++;
      const current=tokens(text);
      tokens(old.text).forEach((t,i)=>{
        const pos=t.end<=start?t.start:t.start>=old.text.length-tail?t.start+text.length-old.text.length:-1;
        const next=current.findIndex(n=>n.start===pos&&n.id===t.id);
        if(next<0)return;
        if(old.modes[i])modes[next]=old.modes[i];
        const skill=old.skills.find(s=>s.seat===i+1);
        if(skill)skills.push({...skill,seat:next+1});
      });
    }
    this.restoreRoutes(field,modes,skills);
    return modes;
  }
  skills(field:HTMLTextAreaElement){
    this.routes(field);
    return [...this.plans.get(field)!.skills];
  }
  canMention(field:HTMLTextAreaElement){return !!this.enabled.get(field)}
  canPlan(field:HTMLTextAreaElement){return !this.skills(field).length&&this.manual(field)}
  command(field:HTMLTextAreaElement,command:string){
    if(command==="models")this.openPrefs();
    if(command==="mention")this.button.get(field)?.click();
    if(command==="workflow"&&this.canPlan(field))this.manual(field,field.value);
  }
  recipient(field:HTMLTextAreaElement,pos:number,engine:Engine){
    const tags=this.canMention(field)?tokens(field.value):[];
    if(!tags.length)return {seat:0,engine};
    const seat=tags.filter(t=>t.end<=pos).length;
    if(seat)return {seat,engine:tags[seat-1].id};
  }
  pickSkill(field:HTMLTextAreaElement,pick:PickedSkill){
    const skills=this.skills(field).filter(s=>s.seat!==pick.seat);
    this.restoreRoutes(field,this.routes(field),[...skills,pick]);
  }
  // Human-readable labels survive queue edits. Only the structured picks
  // authorize translation to a native invocation at the worker boundary.
  encode(field:HTMLTextAreaElement,text:string,engine:Engine,invited:Engine[]){
    const skills=this.skills(field);
    let prompt=invited.length?inlineRoutes(text,this.routes(field)):text;
    const tags=tokens(prompt);
    for(const s of skills.sort((a,b)=>b.seat-a.seat)){
      const label="【技能 "+s.name+"】";
      if(s.seat===0&&!invited.length&&engine===s.engine){
        prompt=label+(prompt?" "+prompt:"");
      }else if(s.seat>0&&invited[s.seat-1]===s.engine){
        const end=tags[s.seat-1].end;
        const offset=end+directive(prompt,end).length;
        prompt=prompt.slice(0,offset)+label+prompt.slice(offset);
      }else throw Error("技能与当前助手不匹配，请移除后重新选择");
    }
    return prompt;
  }
  private candidates=new WeakMap<HTMLTextAreaElement,Participant[]>();
  private enabled=new Map<HTMLTextAreaElement,boolean>();
  private button=new Map<HTMLTextAreaElement,HTMLButtonElement>();
  private preferences?:Prefs;
  private epoch=0;
  private saving=false;
  constructor(private tool:Tool,private notify:(s:string)=>void,private changed:()=>void,
    private manual:(field:HTMLTextAreaElement,goal?:string)=>boolean,private onSaved:()=>void){
    this.list.addEventListener("click",e=>{
      const b=(e.target as Element).closest<HTMLButtonElement>("button");
      if(!b||!this.field)return;
      if(b.dataset.id)this.insert(b.dataset.id as Engine);
      else if(b.id==="manual-flow"){
        const field=this.field,[start,end]=this.range;
        // Only a typed completion owns a trigger. Opening the button while
        // text is selected must never drop that selection from the goal.
        const goal=this.typed?field.value.slice(0,start)+field.value.slice(end):field.value;
        this.close();
        field.focus({preventScroll:true});
        if(!this.manual(field,goal))this.notify("会话已变化，请重新选择手动编排");
      }
      else this.openPrefs();
    });
    byId("at-config").onclick=()=>this.openPrefs();
    this.settings.addEventListener("change",e=>{
      e.stopPropagation();
      const input=e.target as HTMLSelectElement;
      const form=input.closest<HTMLElement>(".at-agent")!;
      if(input.name==="permission_mode"){
        form.dataset.permissionTouched="true";
        return;
      }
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
      else if(["ArrowUp","ArrowDown","Home","End"].includes(e.key)){
        const items=[...this.list.querySelectorAll<HTMLButtonElement>("button")];
        const cursor=items.indexOf(e.target as HTMLButtonElement);
        const next=e.key==="Home"?0:e.key==="End"?items.length-1:
          cursor<0?(e.key==="ArrowDown"?0:items.length-1):(cursor+(e.key==="ArrowDown"?1:-1)+items.length)%items.length;
        items[next]?.focus();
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
      if(!this.enabled.get(field)){this.sync(field,false,undefined,!button.hidden);return}
      const changed=this.sync(field,true);
      const before=field.value.slice(0,field.selectionStart);
      const prefix=before.match(/[@＠]([a-z]*)$/i);
      // Use the dispatch lexer for completions too. A literal @ in pasted
      // code or a URL must never turn Enter into an invitation.
      if(prefix&&!aliases[prefix[1].toLowerCase()]&&field.selectionStart===field.selectionEnd&&
         tokens(before.slice(0,prefix.index)+"@codex").at(-1)?.start===prefix.index)
        this.menu(field,prefix.index!,before.length,prefix[1],true);
      else this.close();
      if(changed)this.changed();
    };
    let composing=false;
    field.addEventListener("compositionstart",()=>{composing=true;this.close()});
    field.addEventListener("input",e=>{if(!composing&&!(e as InputEvent).isComposing)update()});
    field.addEventListener("compositionend",()=>{composing=false;update()});
    field.addEventListener("click",()=>this.close());
    const chips=field.parentElement!.querySelector<HTMLElement>(".at-chips")!;
    chips.onchange=e=>{
      const select=e.target as HTMLSelectElement;
      if(!select.matches(".at-route"))return;
      e.stopPropagation();
      const token=tokens(field.value)[Number(select.dataset.index)];
      if(!token||token.id!==select.dataset.engine)return;
      const end=token.end+directive(field.value,token.end).length;
      const modes=this.routes(field);
      modes[Number(select.dataset.index)]=select.value;
      if(end!==token.end)field.setRangeText("",token.end,end,"preserve");
      this.restoreRoutes(field,modes,this.plans.get(field)?.skills);
      field.dispatchEvent(new Event("input",{bubbles:true}));
      field.focus({preventScroll:true});
    };
    chips.onclick=e=>{
      const b=(e.target as Element).closest<HTMLButtonElement>("button");
      if(!b)return;
      if(b.dataset.skill!==undefined){
        const skills=this.skills(field).filter(s=>s.seat!==Number(b.dataset.skill));
        this.restoreRoutes(field,this.routes(field),skills);
        field.focus();field.dispatchEvent(new Event("input",{bubbles:true}));
        return;
      }
      const token=tokens(field.value)[Number(b.dataset.index)];
      if(!token)return;
      const modes=this.routes(field);
      const seat=Number(b.dataset.index)+1;
      const skills=this.skills(field).filter(s=>s.seat!==seat).map(s=>s.seat>seat?{...s,seat:s.seat-1}:s);
      modes.splice(seat-1,1);
      field.setRangeText("",token.start,token.end+directive(field.value,token.end).length,"start");
      this.restoreRoutes(field,modes,skills);field.focus();
      field.dispatchEvent(new Event("input",{bubbles:true}));
    };
  }
  sync(field:HTMLTextAreaElement,enabled:boolean,available?:Participant[],manualOnly=false){
    if(available)this.candidates.set(field,available);
    if(!enabled&&!manualOnly&&this.field===field)this.close();
    this.enabled.set(field,enabled);
    const trigger=this.button.get(field)!;
    trigger.hidden=!enabled&&!manualOnly;
    const label=manualOnly?"手动编排":"@ 助手参与编排";
    trigger.title=label;
    trigger.setAttribute("aria-label",label);
    const chips=field.parentElement!.querySelector<HTMLElement>(".at-chips")!;
    const tags=enabled?tokens(field.value):[];
    const members=this.candidates.get(field)||[];
    const modes=this.routes(field);
    const skills=this.skills(field);
    const key=tags.length||skills.length?JSON.stringify([skills,tags.map((t,i)=>[t.id,directive(field.value,t.end)||modes[i]]),members.map(m=>[m.key,m.label])]):"";
    if(chips.dataset.key===key)return false;
    chips.dataset.key=key;
    chips.hidden=!tags.length&&!skills.length;
    const chip=(s:PickedSkill)=>html`<button type="button" class="skill-chip" data-skill="${s.seat}"
      title="${engines[s.engine]} · /${s.name}" aria-label="移除${s.seat?"第 "+s.seat+" 步 ":""}${engines[s.engine]} 技能 ${s.name}">
      ${!s.seat&&engineIcon(s.engine,14)}<span class="clip">/${s.name}</span>${icon("close",12)}</button>`;
    chips.innerHTML=html`${skills.filter(s=>!s.seat).map(chip)}${tags.map(({id,end},i)=>{
      const mode=directive(field.value,end)||modes[i]||"";
      const list=members.filter(m=>m.engine===id);
      const choices=[["","自动"],["[新建]","新建会话"]];
      for(const m of list){
        const tag=tagFor(m);
        if(tag)choices.push([tag,"续用 · "+(m.label||names[id])]);
      }
      if(mode&&!choices.some(([v])=>mode===v))choices.push([mode,mode.includes(":")?"请重新选择":"续用会话"]);
      return html`<span class="mention-chip">${engineIcon(id,14)}<span>${names[id]}</span>
        ${skills.filter(s=>s.seat===i+1).map(chip)}
        <span class="chip-route"><select class="at-route" data-index="${i}" data-engine="${id}" aria-label="第 ${i+1} 步 ${names[id]} 会话">
          ${choices.map(([v,label])=>html`<option value="${v}" ${v===mode?"selected":""}>${label}</option>`)}
        </select>${icon("down",11)}</span>
        <button type="button" data-index="${i}" aria-label="移除第 ${i+1} 个 @${names[id]}">${icon("close",12)}</button></span>`;
    })}`.value;
    return true;
  }
  close(){
    if(this.field)this.button.get(this.field)!.setAttribute("aria-expanded","false");
    this.field=undefined;this.list.hidden=true;
  }
  private menu(field:HTMLTextAreaElement,start:number,end:number,filter:string,typed=false){
    this.close();
    // A linked native thread accepts plain text. Keep its existing manual
    // workflow reachable without tokenising the user's native input.
    const direct=this.enabled.get(field);
    const ids=direct?engineIds.filter(id=>[engines[id],names[id],shortNames[id],id].some(n=>n.toLowerCase().startsWith(filter.toLowerCase()))):[];
    if(direct?!ids.length:!this.manual(field))return;
    this.field=field;this.range=[start,end];this.typed=typed;
    this.list.innerHTML=html`${ids.map(id=>html`<button type="button" data-id="${id}">${engineIcon(id,17)}${engines[id]}</button>`)}
      ${!filter&&this.canPlan(field)&&html`<button type="button" id="manual-flow">${icon("layers",17)}手动编排</button>`}
      ${direct&&html`<button type="button">${icon("settings",15)}默认模型</button>`}`.value;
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
    byId("at-title").textContent="助手默认设置";
    byId("at-models").innerHTML=html`${engineIds.map(id=>html`<div class="at-agent" data-engine="${id}">
      <strong>${engineIcon(id,18)}${engines[id]}</strong>${modelControls()}
      <label class="at-permission"><span>默认权限</span><select name="permission_mode" aria-label="${engines[id]} 默认权限">
        ${policyChoices(id).map(([value,label,note])=>html`<option value="${value}" title="${note}">${label}</option>`)}
      </select></label></div>`)}`.value;
    await Promise.all(engineIds.map(async id=>{
      const row=this.settings.querySelector<HTMLElement>('[data-engine="'+id+'"]')!;
      const original=defaults.agents[id];
      await configure(row,id,"at-pref-"+rev,()=>this.tool<Catalog>("app_list_models",{engine:id}),original||{});
      const model=row.querySelector<HTMLSelectElement>('[name=model]')!;
      const effort=row.querySelector<HTMLSelectElement>('[name=reasoning_effort]')!;
      model.setAttribute("aria-label",engines[id]+" 默认模型");
      effort.setAttribute("aria-label",engines[id]+" 默认推理强度");
      const option=[...model.options].find(o=>!o.value);
      if(option)option.text="默认模型";
      else model.add(new Option("默认模型",""),0);
      if(!original?.model){model.value="";choiceChanged(row,"model",false)}
      if(model.disabled&&model.options.length===1){
        model.options[0].text=id==="deepseek"?"默认模型":"未读取到模型";
      }
      if(original?.model&&selection(row).model!==original.model){
        const stale=new Option("已不可用 · "+original.model,"__stale__",true,true);
        stale.disabled=true;model.add(stale);model.value=stale.value;model.disabled=false;
        effort.parentElement!.hidden=true;
      }
      const permission=row.querySelector<HTMLSelectElement>('[name="permission_mode"]')!;
      permission.value=configuredAccess(id,defaults.permissions?.[id]);
    }));
    if(this.epoch===rev)byId<HTMLButtonElement>("at-save").disabled=false;
  }
  private async save(){
    if(this.saving||!this.preferences)return;
    this.saving=true;
    const rows=[...this.settings.querySelectorAll<HTMLElement>(".at-agent[data-touched]")];
    try{
      this.settings.setAttribute("aria-busy","true");
      const permissionRows=[...this.settings.querySelectorAll<HTMLElement>(".at-agent[data-permission-touched]")];
      if(rows.length||permissionRows.length)await this.tool("app_mention_preferences",{action:"save",revision:this.preferences.revision,
        agents:rows.map(row=>({engine:row.dataset.engine,...selection(row)})),
        permissions:permissionRows.map(row=>({engine:row.dataset.engine,permission_mode:(row.querySelector<HTMLSelectElement>('[name="permission_mode"]')!).value}))});
      this.settings.close();this.onSaved();this.notify("已保存助手默认设置");
    }catch(err){byId("at-error").textContent=String(err)}
    finally{this.saving=false;this.settings.removeAttribute("aria-busy")}
  }
}
