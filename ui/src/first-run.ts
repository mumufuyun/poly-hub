import {engineIds, engines, type Engine} from "./model";
import {byId, brand, engineIcon, icon, html, paint} from "./markup";

type State = "signed"|"login"|"unknown"|"missing";
type Detection = {revision:number; lead?:Engine; states:Record<Engine,State>};
type Project = {id:string; name:string; cwd:string; count:number; engines:Engine[]};
type Preview = {projects:Project[]; failed:Engine[]};
type Receipt = {lead?:Engine; added:string[]};
type Call = <T>(name:string, args:Record<string,unknown>)=>Promise<T>;

const labels={signed:"已登录", login:"待登录", unknown:"登录待核验", missing:"未检测到"};
const help:Record<Engine,string>={
  codex:"安装 Codex 桌面版或 Codex CLI，打开后登录。使用命令行时可运行 codex login。",
  agy:"安装 Antigravity 的 agy 命令行工具，在终端运行 agy login。",
  kimi:"安装 Kimi Code CLI，在终端运行 kimi login。登录状态请在 Kimi 中确认。",
  deepseek:"安装 DeepSeek Harness 桌面版并打开，按提示配置模型。请在原客户端确认账号。"
};

export function firstRun(call:Call, finished:(r?:Receipt)=>void){
  const box=byId<HTMLDialogElement>("first-run");
  let detected:Detection|undefined, preview:Preview|undefined, fresh=false, busy=false;
  let selected=new Set<Engine>(), picked=new Set<string>();
  let explain:Engine|undefined, error="";
  function lead(){
    return engineIds.find(e=>selected.has(e)&&detected?.states[e]==="signed")
      ||engineIds.find(e=>selected.has(e)&&detected?.states[e]==="unknown");
  }
  const button=(action:string,text:string,primary=false,off=false)=>html`<button type="button" data-setup="${action}" class="${primary?"primary":""}" ${(busy||off)&&html`disabled`}>${text}</button>`;

  function assistants(d:Detection){
    return html`<div class="on-list">${engineIds.map(e=>{
      const status=d.states[e];
      return html`<div class="on-item"><label>
        <input type="checkbox" name="agent" value="${e}" ${selected.has(e)&&html`checked`} ${(busy||status==="missing")&&html`disabled`}>
        <span class="on-mark ${e}">${engineIcon(e,21)}</span><strong>${engines[e]}</strong>
        </label>
        ${status==="signed"?html`<span class="on-signed">已登录</span>`:html`<button type="button" class="on-help" data-setup="help" data-agent="${e}" aria-expanded="${String(explain===e)}" ${busy&&html`disabled`}>${labels[status]} ${icon("down",13)}</button>`}
        ${explain===e&&html`<p>${help[e]}</p>`}</div>`;
    })}</div>
    <div class="on-info">${selected.size?"点击「查找项目」后，读取所选助手的本地会话索引。":"选择至少一位助手，或稍后在设置中添加。"}</div>`;
  }

  function projects(p:Preview){
    return html`${p.projects.length?html`<div class="on-list on-projects">${p.projects.map(row=>html`
      <label><input type="checkbox" name="directory" value="${row.id}" ${picked.has(row.id)&&html`checked`} ${busy&&html`disabled`}>
        ${icon("folder",19)}<span><strong>${row.name}</strong><small title="${row.cwd}">${row.cwd}</small></span>
        <span class="on-count">${row.count} 条</span></label>`)}</div>`:
      html`<div class="on-empty">${icon("folder",28)}${p.failed.length?"暂时没有可导入的项目":"没有找到可用的项目目录"}<p>可以先开始新会话，随时选择工作文件夹。</p></div>`}
      ${p.failed.length>0&&html`<p class="on-warn">${p.failed.map(e=>engines[e]).join("、")} 的索引读取失败，可返回重试。</p>`}
      ${p.projects.length>0&&html`<div class="on-info">仅在本机关联所选目录，原会话保留在各助手中。</div>`}`;
  }

  function render(){
    const before=box.querySelector(".on-list")?.scrollTop||0;
    const head=preview? "选择项目":fresh?"欢迎使用 Poly Hub":"助手与项目";
    const title=preview?(preview.projects.length?`从最近的会话中找到 ${preview.projects.length} 个目录`:""):
      fresh?"选择你想使用的助手。":"添加新的项目关联，已有项目保持不变。";
    const again=html`<button type="button" data-setup="refresh" ${busy&&html`disabled`}>${icon("refresh",14)}重新检测</button>`;
    paint("first-run",html`<section>
      <header>${brand}${!preview&&detected&&again}${preview&&button("back","返回")}</header>
      <h1 id="on-title">${head}</h1><p>${title}</p>
      ${preview?projects(preview):detected?assistants(detected):html`<div class="on-empty">${busy?"正在检测本机助手…":"未能完成检测"}</div>`}
      <div role="alert" class="error">${error}</div>
      <footer>${!fresh&&button("close","取消")}
        ${fresh&&(!preview||preview.projects.length>0)&&button("blank",detected&&!selected.size?"稍后设置":"从空白开始",!!detected&&!selected.size,!detected)}
        <span class="spacer"></span>
        ${!detected&&!busy?again:preview?
          button("import",busy?"正在保存…":preview.projects.length?`导入所选项目 (${picked.size})`:"进入工作台",true,preview.projects.length>0&&!picked.size):
          detected&&selected.size>0?button("preview",busy?"正在读取…":"查找项目",true):""}
      </footer></section>`,true);
    const list=box.querySelector(".on-list");
    if(list)list.scrollTop=before;
  }

  function leave(r?:Receipt){
    box.close();
    box.replaceChildren();
    finished(r);
  }
  async function run(action:string){
    if(busy)return;
    if(action==="back"){preview=undefined;error="";render();return}
    if(action==="close"){leave();return}
    busy=true;error="";
    if(action==="refresh"){preview=undefined;detected=undefined;explain=undefined}
    render();
    try{
      const api=<T>(args:Record<string,unknown>)=>call<T>("app_first_run",args);
      if(action==="refresh"){
        const d=await api<Detection>({action:"detect"});
        if(fresh&&d.revision!==0){leave();return}
        detected=d;
        selected=new Set(engineIds.filter(e=>d.states[e]==="signed"||d.states[e]==="unknown"));
      }else{
        const base={revision:detected!.revision,engines:[...selected]};
        if(action==="preview"){
          preview=await api<Preview>({...base,action});
          picked=new Set(preview.projects.map(p=>p.id));
        }else if(action==="blank"||action==="import"){
          const receipt=await api<Receipt>({...base,action:"finish",lead:fresh||!detected!.lead?lead():undefined,
            projects:action==="blank"?[]:[...picked]});
          leave(receipt);
          return;
        }
      }
    }catch(e){
      error=e instanceof Error?e.message:"未能读取，请重试";
      if(error.includes("其他窗口")||error.includes("连接")){detected=undefined;preview=undefined}
    }finally{busy=false;if(box.open)render()}
  }
  box.oncancel=e=>{e.preventDefault();if(!busy&&!fresh)leave()};
  box.onclick=event=>{
    const b=(event.target as HTMLElement).closest<HTMLButtonElement>("button[data-setup]");
    if(!b||busy)return;
    if(b.dataset.setup==="help"){
      explain=explain===b.dataset.agent?undefined:b.dataset.agent as Engine;
      render();
      box.querySelector<HTMLButtonElement>('[data-agent="'+b.dataset.agent+'"]')?.focus();
    }else void run(b.dataset.setup!);
  };
  box.onchange=event=>{
    const item=event.target as HTMLInputElement;
    if(busy)return;
    if(item.name==="agent"){
      if(item.checked)selected.add(item.value as Engine);else selected.delete(item.value as Engine);
    }else if(item.checked)picked.add(item.value);else picked.delete(item.value);
    render();
    [...box.querySelectorAll("input")].find(i=>i.value===item.value)?.focus({preventScroll:true});
  };
  return {get open(){return box.open},show(first:boolean){
    if(box.open)return;
    fresh=first;
    box.showModal();
    void run("refresh");
  }};
}
