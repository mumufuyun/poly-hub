import {byId,engineIcon,html,icon,paint} from "./markup";
import {engines,type Engine,type Dashboard} from "./model";

type Option=[string,string,string];
const policies:Record<Engine,Option[]>={
  codex:[["","原生","沿用 Codex 设置"],["read","只读","只读沙箱，禁用联网与提权"],
    ["ask","按需批准","工作区可写，超出范围时请求批准"],["full","完全访问","本轮不受沙箱限制，发送前再次确认"]],
  agy:[["","跟随原生","按工作区设置选择桌面极速或命令行权限"],
    ["interactive","按需批准","本轮由 Antigravity 请求授权，无法交互时停止"],
    ["turbo","本轮极速","仅这次自动执行，发送前确认"],
    ["sandbox","沙箱","启用命令行沙箱，无法接收实时审批"],
    ["workspace","工作区偏好","发送前重新选择是否跟随桌面极速"]],
  kimi:[["","原生","交互连接，沿用 Kimi 会话模式"],["manual","手动审批","要求手动审批，已有模式不符时停止"]],
  deepseek:[["","后台","使用 headless 配置，无法接收实时审批"],["interactive","交互","使用独立 ACP 配置，模型和账号可能不同"]]
};
export function accessPicker(form:HTMLElement,engine:Engine,key:string,enabled:boolean,
    profile?:Dashboard["agy_access"],cwd="",extra=false){
  const field=form.querySelector<HTMLElement>(".access-mode")!;
  const input=field.querySelector("select")!;
  field.hidden=!enabled;
  const identity=JSON.stringify([enabled,engine,key]);
  const before=field.dataset.key===identity?input.value:"";
  const workspace=profile?.workspaces?.[cwd];
  const reason=profile?.reason||workspace?.reason||(extra?"含附加目录":"");
  const agy=engine==="agy";
  const hint=agy?JSON.stringify([reason,workspace?.choice,!!profile]):"";
  if(field.dataset.key===identity&&field.dataset.hint===hint)return;
  field.dataset.key=identity;
  field.dataset.hint=hint;
  const choices=policies[engine].slice();
  if(agy&&profile){
    if(reason)choices[0]=["","命令行",reason+"，沿用命令行权限"];
    else if(workspace?.choice==="follow")choices[0]=["","极速","跟随桌面极速，发送时复核权限"];
    else if(workspace?.choice==="cli")choices[0]=["","命令行","此工作区按命令行规则执行"];
    else choices[0]=["","跟随原生","桌面已开启极速，首次使用时确认工作区权限"];
  }
  if(agy&&reason&&workspace?.choice==="follow")
    choices[4]=["workspace","停止跟随","发送前确认改用命令行权限"];
  input.replaceChildren(...choices.map(([value,label,note])=>{
    const unavailable=agy&&(value==="turbo"||value==="workspace"&&workspace?.choice!=="follow")&&!!reason;
    const option=new Option(label+" · "+(unavailable?reason:note),value);
    option.disabled=unavailable;
    return option;
  }));
  input.value=before;
  input.onchange=()=>{
    const [value,label,note]=choices.find(c=>c[0]===input.value)!;
    field.dataset.mode=value;
    field.toggleAttribute("data-turbo",agy&&(value==="turbo"||!value&&label==="极速"));
    field.querySelector("span")!.textContent=label;
    input.title=engines[engine]+" · "+note;
  };
  input.dispatchEvent(new Event("change"));
}
export function accessChoice(form:HTMLElement,engine:Engine){
  const field=form.querySelector<HTMLElement>(".access-mode");
  const input=field?.querySelector("select");
  if(!input||!field||field.hidden||!input.value)return {args:{},commit:()=>{}};
  if(input.selectedOptions[0]?.disabled)throw Error("工作区权限已变化，请重新选择权限");
  if(!policies[engine].some(c=>c[0]===input.value))throw Error("助手已变化，请重新选择权限");
  const permission_mode=input.value, option=input.selectedOptions[0];
  // Only consume a confirmed submission. A later draft may already belong
  // to a different session, recipient or control instance.
  return {args:{permission_mode},commit(){
    if(input.selectedOptions[0]!==option)return;
    input.value="";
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
