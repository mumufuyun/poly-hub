import {byId,engineIcon,html,icon,paint} from "./markup";
import {engines,type Engine,type Dashboard} from "./model";

export type Option=[string,string,string];
export const policies:Record<Engine,Option[]>={
  codex:[["ask","请求批准","由 Codex 在需要时请求批准"],["full","完全访问","本轮完全访问，不再请求批准"]],
  agy:[["interactive","请求确认","由 Antigravity 在需要时请求确认"],["turbo","极速","自动执行，不再重复确认"]],
  kimi:[["manual","请求批准","由 Kimi 在需要时请求批准"],["full","自动执行","使用 Kimi 的自动执行模式"]],
  deepseek:[["interactive","请求批准","由 DeepSeek 在需要时请求批准"],["full","完全访问","本轮完全访问，不再请求批准"]]
};
export const defaultPermissionMode:Record<Engine,string>={
  codex:"ask",agy:"interactive",kimi:"manual",deepseek:"interactive",
};
export function policyChoices(engine:Engine){return policies[engine].slice()}
export function configuredAccess(engine:Engine,requested?:string){
  return requested && policies[engine].some(c=>c[0]===requested) ? requested : defaultPermissionMode[engine];
}
export function accessPicker(form:HTMLElement,engine:Engine,key:string,enabled:boolean,
    profile?:Dashboard["agy_access"],cwd="",extra=false,
    defaults?:Partial<Record<Engine,string>>){
  const field=form.querySelector<HTMLElement>(".access-mode")!;
  const input=field.querySelector("select")!;
  field.hidden=!enabled;
  const identity=JSON.stringify([enabled,engine,key]);
  const choices=policies[engine].slice();
  const configured=configuredAccess(engine,defaults?.[engine]);
  const agy=engine==="agy";
  const hint=JSON.stringify([configured,agy]);
  if(field.dataset.key===identity&&field.dataset.hint===hint)return;
  field.dataset.key=identity;
  field.dataset.hint=hint;
  input.replaceChildren(...choices.map(([value,label,note])=>{
    return new Option(label+" · "+note,value);
  }));
  input.value=configured;
  field.dataset.default=configured;
  input.onchange=()=>{
    const [value,label,note]=choices.find(c=>c[0]===input.value)!;
    field.dataset.mode=value;
    field.toggleAttribute("data-turbo",agy&&value==="turbo");
    field.querySelector("span")!.textContent=label;
    input.title=engines[engine]+" · "+note;
  };
  input.dispatchEvent(new Event("change"));
}
export function accessChoice(form:HTMLElement,engine:Engine){
  const field=form.querySelector<HTMLElement>(".access-mode");
  const input=field?.querySelector("select");
  if(!input||!field||field.hidden)return {args:{},commit:()=>{}};
  if(input.selectedOptions[0]?.disabled)throw Error("工作区权限已变化，请重新选择权限");
  if(!policies[engine].some(c=>c[0]===input.value))throw Error("助手已变化，请重新选择权限");
  const permission_mode=input.value, option=input.selectedOptions[0];
  // Only consume a confirmed submission. A later draft may already belong
  // to a different session, recipient or control instance.
  return {args:{permission_mode},commit(){
    if(input.selectedOptions[0]!==option)return;
    // A deliberate override applies to this send only. New turns return to
    // the configured Harness default.
    input.value=field.dataset.default||defaultPermissionMode[engine];
    input.dispatchEvent(new Event("change"));
  }};
}
type NativeRule={kind:"allow_always"|"reject_always";name:string;ref:string};
export type NativeInput={id:string;engine:Engine;project:string;cwd:string;session:string;step:number;token:string;
  rules?:NativeRule[];
  kind:"ask"|"confirm"|"external";root?:string;multiple?:boolean;fixed?:boolean;
  scope?:"once"|"turn"|"session"|"policy";question:string;detail:string;options:string[]};
export function markSessions(snapshot:Dashboard,entries:NativeInput[]){
  for(const s of snapshot.sessions){
    const matches=entries.filter(x=>x.root===s.key||x.engine+":"+x.session===s.key||
      s.active_job?.id===x.id||s.poly?.members.some(m=>m.key===x.engine+":"+x.session));
    s.pendingJobs=matches.length?matches.map(x=>x.engine+":"+x.session):undefined;
  }
}
type Send=(input:NativeInput,yes:boolean,text:string)=>Promise<void>;
const saved=new Map<string,{text:string;values:number[]}>();
const busy=new Set<string>();
export function pruneInputs(entries:NativeInput[]){
  for(const key of saved.keys())if(!entries.some(x=>x.token===key))saved.delete(key);
}
export function renderDecision(el:HTMLElement,x:NativeInput,send:Send,modal=false){
  const ask=x.kind==="ask",external=x.kind==="external",multi=!!x.multiple;
  const rules=x.engine==="agy"&&x.kind==="confirm"&&x.scope==="once"?x.rules||[]:[];
  const label=(rule:NativeRule)=>rule.kind==="allow_always"?"始终允许":"始终拒绝";
  const approve={once:"确认这一次",turn:"允许本轮",session:"允许本次会话",policy:"同意修改规则"}[x.scope||"once"];
  const state=saved.get(x.token)||{text:"",values:[]};
  saved.set(x.token,state);
  el.dataset.token=x.token;
  el.innerHTML=html`<div class="live-card">
    <header>${engineIcon(x.engine,16)}<strong>${engines[x.engine]}</strong>
      ${x.step?"第 "+x.step+" 步":""}
      <span class="clip" title="${x.cwd}">${x.cwd?.split("/").pop()} ${x.session?" · "+x.session.slice(-7):""}</span>
      ${modal&&html`<button type="button" aria-label="稍后处理" data-later>${icon("close",16)}</button>`}</header>
    <h2 id="${modal?"native-question":"decision-"+x.id}">${x.question}</h2>
    ${x.detail?.trim()&&html`<pre>${x.detail}</pre>`}
    ${ask&&html`<div class="user-options" role="group" aria-label="${multi?"多选":"选项"}">${x.options.map((v,i)=>html`<button type="button" data-choice="${i}">${multi&&html`<span class="check-mark" aria-hidden="true"></span>`}${v}</button>`)}</div>
    ${!x.fixed&&html`<textarea aria-label="补充回答" placeholder="${x.options.length?"也可以直接输入回答":"输入回答"}" rows="2"></textarea>`}`}
    ${!ask&&html`<small>${x.cwd} ${x.session?" · "+x.session:""}</small>`}
    ${rules.length>0&&html`<details class="native-rules">
      <summary>更多授权选项 ${icon("down",14)}</summary>
      ${rules.map((r,i)=>html`<button type="button" data-rule="${i}"><strong>${label(r)}</strong><bdi>${r.name}</bdi></button>`)}
    </details>
    <div class="rule-review" hidden role="status">
      <strong>这条 Antigravity 规则可能影响后续会话</strong><bdi></bdi>
    </div>`}
    <div role="alert"></div>
    <footer>${!external&&html`<button type="button" class="stop-question" data-action="stop" data-id="${x.id}" aria-label="停止本次任务" title="停止并关闭本次请求">${icon("stop",13)}停止</button><button type="button" data-no>拒绝</button>`}<button type="button" class="primary" data-yes>${external?"打开 Codex 原会话":ask?"提交回答":approve}</button>
      ${rules.length>0&&html`<button type="button" data-back hidden>返回</button><button type="button" class="primary" data-confirm-rule hidden></button>`}
    </footer>
  </div>`.value;
  const text=el.querySelector("textarea");
  const options=Array.from(el.querySelectorAll<HTMLButtonElement>("[data-choice]"));
  const alert=el.querySelector<HTMLElement>("[role=alert]")!;
  const buttons=el.querySelectorAll<HTMLButtonElement>("button");
  function refresh(){
    options.forEach((b,i)=>{
      const on=state.values.includes(i);
      b.setAttribute("aria-pressed",String(on));
      const mark=b.querySelector(".check-mark");
      if(mark)mark.textContent=on?"✓":"";
    });
    alert.textContent="";
  }
  if(text){
    text.value=state.text;
    text.oninput=()=>{state.text=text.value;state.values=[];refresh()};
  }
  options.forEach((b,i)=>b.onclick=()=>{
    if(multi){
      state.values=state.values.includes(i)?state.values.filter(n=>n!==i):[...state.values,i];
    }else{
      state.values=[i];state.text=x.options[i];if(text)text.value=state.text;
    }
    refresh();
  });
  refresh();
  const later=el.querySelector<HTMLButtonElement>("[data-later]");
  if(later)later.onclick=()=>byId<HTMLDialogElement>("native-decision").close();
  async function submit(yes:boolean,rule?:NativeRule){
    if(busy.has(x.token)||el.dataset.token!==x.token)return;
    const value=multi?(state.values.length?JSON.stringify(state.values.map(i=>x.options[i])):""):state.text.trim();
    if(yes&&ask&&!value){alert.textContent="请先回答问题";return}
    busy.add(x.token);buttons.forEach(b=>b.disabled=true);
    try{await send(x,yes,rule?rule.ref:yes?value:"")}
    catch(e){alert.textContent=e instanceof Error?e.message:String(e)}
    finally{busy.delete(x.token);buttons.forEach(b=>b.disabled=false)}
  }
  el.querySelector<HTMLButtonElement>("[data-yes]")!.onclick=()=>void submit(true);
  const no=el.querySelector<HTMLButtonElement>("[data-no]");
  if(no)no.onclick=()=>void submit(false);
  if(rules.length&&no){
    const menu=el.querySelector<HTMLDetailsElement>(".native-rules")!;
    const review=el.querySelector<HTMLElement>(".rule-review")!;
    const once=el.querySelector<HTMLButtonElement>("[data-yes]")!;
    const back=el.querySelector<HTMLButtonElement>("[data-back]")!;
    const confirm=el.querySelector<HTMLButtonElement>("[data-confirm-rule]")!;
    const showReview=(on:boolean)=>{
      menu.hidden=once.hidden=no.hidden=on;
      review.hidden=back.hidden=confirm.hidden=!on;
      alert.textContent="";
    };
    menu.querySelectorAll<HTMLButtonElement>("[data-rule]").forEach((button,i)=>{
      button.onclick=()=>{
        const rule=rules[i];
        review.querySelector("bdi")!.textContent=rule.name;
        confirm.textContent="确认"+label(rule);
        showReview(true);
        back.focus();
        back.onclick=()=>{showReview(false);confirm.onclick=null;button.focus()};
        confirm.onclick=event=>{
          if(event.detail<=1&&!review.hidden)void submit(rule.kind==="allow_always",rule);
        };
      };
    });
  }
}
export function renderInputs(entries:NativeInput[],root:string,sid:string,job:string,send:Send){
  const local=entries.filter(x=>!!job&&x.id===job||!!sid&&x.engine+":"+x.session===sid||!!root&&x.root===root);
  const others=entries.filter(x=>!local.includes(x));
  const area=byId("live-questions");
  area.hidden=!local.length;
  for(const child of Array.from(area.children) as HTMLElement[])
    if(!local.some(x=>x.token===child.dataset.token))child.remove();
  for(const x of local){
    if(Array.from(area.children).some(el=>(el as HTMLElement).dataset.token===x.token))continue;
    const card=document.createElement("section");
    renderDecision(card,x,send);
    area.append(card);
  }
  byId("pending-native").hidden=!others.length;
  paint("pending-native",html`${others.map(x=>html`<button type="button" data-action="native-review" data-id="${x.id}">
    ${engineIcon(x.engine)}<span class="clip">${engines[x.engine]} · ${x.question}</span>${icon("right",14)}</button>`)}`);
}
