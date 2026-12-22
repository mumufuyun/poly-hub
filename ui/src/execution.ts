import {html,icon} from "./markup";

export type StopState="stopping"|"unconfirmed"|"stopped"|"external"|"";
export type GroupControl={
  state:"running"|"paused"|"stopping"|"stopped"|"blocked"|"unconfirmed"|"done"|"failed";
  can_pause:boolean;can_resume:boolean;can_stop:boolean;remaining:number;
};
export type Group={run?:string;control?:GroupControl};
export type Confirm=(title:string,body:string,action:string,preview?:string)=>Promise<boolean>;
type Tool=<T>(name:string,args:Record<string,unknown>)=>Promise<T>;

export function stopping(state?:StopState){
  return state==="stopping"?"正在停止…":state==="unconfirmed"?"停止未确认":"";
}
export function groupLabel(c?:GroupControl){
  if(!c)return "";
  if(c.state==="stopping"||c.state==="unconfirmed"){
    if(c.remaining)return c.state==="unconfirmed"?`仍有 ${c.remaining} 项未确认停止`:`正在停止 · 剩余 ${c.remaining} 项`;
    return stopping(c.state);
  }
  return c.state==="paused"?"编排已暂停":c.state==="blocked"?"依赖步骤等待中":c.state==="stopped"?"已停止":"";
}
export function groupButtons(run:string,c:GroupControl,studio=false){
  const button=(op:string,label:string,hint:string,glyph?:"pause"|"play"|"stop")=>studio?
    html`<button type="button" title="${hint}" data-do="group-${op}" data-key="${run}">${glyph&&icon(glyph,14)}${label}</button>`:
    html`<button type="button" title="${hint}" data-action="group-${op}" data-id="${run}">${glyph&&icon(glyph,14)}${label}</button>`;
  return html`<span class="group-actions">
    ${c.can_pause&&button("pause","暂停编排","暂停后续派发，正在执行的步骤继续","pause")}
    ${c.can_resume&&button("resume","继续编排","沿用已完成的结果，继续后续步骤","play")}
    ${c.can_stop&&button("stop_all","停止全部","停止这组任务并取消后续派发","stop")}
  </span>`;
}

// Both @ and manual runs use the immutable run identifier. A stale action
// cannot fall through to a different step on a newer orchestration.
export async function controlGroup(tool:Tool,confirm:Confirm,group:Group,op:string,job?:string){
  const {run,control:c}=group;
  if(!run||!c||!(op==="stop_all"?c.can_stop:op==="pause"?c.can_pause:op==="resume"?c.can_resume:
       (op==="retry_step"||op==="stop_step")&&job))throw Error("编排状态已变化，请刷新");
  if(op==="stop_all"&&!await confirm("停止这组任务？","后续步骤将停止派发，已完成的操作不会撤销。","停止全部"))return;
  if(op==="stop_step"&&!await confirm("停止这一步？","依赖这一步的任务将等待，其他独立任务继续。","停止此步"))return;
  if((op==="retry_step"||op==="resume"&&c.state!=="paused")&&!await confirm(
      op==="retry_step"?"重新执行这一步？":"继续这组任务？",
      "已完成的结果会保留。请先核对中断前的操作，避免重复执行。",
      op==="retry_step"?"重新执行":"继续编排"))return;
  return tool<{message?:string}>("app_dispatch",{engine:"poly",prompt:"",
    session_id:JSON.stringify({action:"group_control",op,run,job_id:job||undefined})});
}
export function openOwner(tool:Tool,job:string){
  return tool("app_dispatch",{engine:"poly",prompt:"",session_id:JSON.stringify({action:"open-owner",job,for_stop:true})});
}
