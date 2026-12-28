import {codeFences,displayText} from "./display";
import {lifetime} from "./lifetime";
import {promptText,type Detail,type JobStatus} from "./model";
import type {Entry} from "./poly";
import {newJobPage,resolveDetail,type WireDetail} from "./reading";
import {knownToolLabel} from "./transcript";

function plainUpdate(text:string){
  const fenced=codeFences();
  for(const raw of displayText(text).split("\n")){
    if(fenced(raw))continue;
    const line=raw.trim().replace(/^(?:#+\s+|[-*]\s+)/,"")
      .replace(/\[([^\]]+)\]\([^)]+\)/g,"$1").replace(/\*\*|`/g,"").trim();
    if(!line)continue;
    if(/^(?:HUB_|\{|\[|<|\||【|https?:|\$ )|<\/?\w+>|\\x[0-9a-f]{2}/i.test(line))return "";
    return line.length>160?line.slice(0,159)+"…":line;
  }
  return "";
}

// Require a job match, not a title match. For a resumed Codex session only
// accept an unambiguous open turn that started after this dispatch. Never
// promote reasoning, terminal output, tool arguments or a previous reply.
export function publicUpdate(e:Entry,detail:Detail){
  const job=detail.jobs[0], latest=detail.turns.at(-1);
  if(!job||!latest||job.id!==e.job||job.engine!==e.engine||job.status!=="running"||
     detail.session.engine!==e.engine||detail.session.key!==e.engine+":"+detail.session.id||
     detail.jobs.slice(1).some(j=>j.status==="running"))return "";
  const trace=detail.trace||[];
  if(!newJobPage(detail,job)){
    if(e.engine!=="codex"||job.native_delivery?.phase!=="active"||e.native_delivery?.phase!=="active"||
       detail.session.key!==e.native||job.session_id!==detail.session.id)return "";
    const start=Date.parse(job.started_at);
    const boundaries=trace.filter(t=>t.kind==="status"&&Date.parse(t.at||"")>=start&&
      /^(task|turn)_(started|complete|completed)$/.test(t.status||""));
    if(boundaries.length!==1||!boundaries[0].status?.endsWith("_started")||
       trace.slice(trace.indexOf(boundaries[0])).some(t=>t.status==="turn_aborted"||t.status==="task_failed"))return "";
    const questions=detail.turns.filter(t=>t.role==="user");
    const match=(text:string)=>promptText(text).trim()===e.prompt.trim();
    if(!e.prompt.trim()||!match(job.prompt)||!match(questions.at(-1)?.text||"")||
       questions.filter(t=>match(t.text)).length!==1)return "";
  }
  if(latest.role==="assistant"&&latest.phase==="commentary"){
    const update=plainUpdate(latest.text);
    if(update)return update;
  }
  const last=trace.at(-1);
  if(last?.kind!=="tool_call"||!last.name||!(Date.parse(last.at||"")>=Date.parse(job.started_at)))return "";
  const label=knownToolLabel(last.name);
  return label?"正在"+label:"";
}

type Read=<T>(name:string,args:Record<string,unknown>)=>Promise<T>;

// Piggyback on the room refresh. Limit native reads to one visible in-flight
// turn per pass. No independent timer, no snapshot persisted across sessions.
export class RunProgress {
  private pending=false;
  private checked=new WeakMap<Element,number>();
  constructor(private read:Read){}
  sync(events:Entry[],jobs:JobStatus[]){
    if(this.pending||document.hidden||lifetime.aborted)return;
    const stream=document.getElementById("stream")!;
    const bounds=stream.getBoundingClientRect();
    const now=Date.now();
    const candidates=[...stream.querySelectorAll<HTMLButtonElement>(".run-toggle")].flatMap(button=>{
      const e=events.find(item=>item.job===button.dataset.id);
      if(!e||e.coordination||e.stop_state==="stopping"||e.stop_state==="unconfirmed"||e.status!=="running"||e.native_delivery&&e.native_delivery.phase!=="active")return [];
      // Poly Hub now receives a job-scoped public event stream. Let the room
      // refresh own that summary and expanded timeline instead of replacing
      // it with the older one-line native fallback below.
      if (e.live_execution || button.closest(".run-shell")?.querySelector(".live-execution")) return [];
      const job=jobs.find(j=>j.id===e.job&&j.engine===e.engine&&j.status==="running");
      const sid=job?.resolved_session_id||job?.session_id;
      if(!sid||!job||job.session_id&&e.native_delivery?.phase!=="active")return [];
      const rect=button.getBoundingClientRect();
      const checked=this.checked.get(button)||0;
      if(rect.bottom<=bounds.top||rect.top>=bounds.bottom||now-checked<8000)return [];
      return [{button,e,sid,checked}];
    });
    const next=candidates.sort((a,b)=>a.checked-b.checked)[0];
    if(!next)return;
    const {button,e,sid}=next;
    this.pending=true;
    this.checked.set(button,now);
    this.read<WireDetail>("app_get_session_detail",{engine:e.engine,session_id:sid,turns:12})
      .then(wire=>publicUpdate(e,resolveDetail(wire,e.engine,sid)))
      .catch(()=>"")
      .then(update=>{
        if(lifetime.aborted||!button.isConnected||button.dataset.id!==e.job)return;
        const text=button.querySelector<HTMLElement>(".run-caption")!;
        const expanded=button.closest(".run-shell")!.querySelector<HTMLElement>(".run-update");
        if(!expanded)return;
        const label=update||"执行中";
        if(text.textContent!==label)text.textContent=label;
        expanded.hidden=!update||text.scrollWidth<=text.clientWidth;
        if(expanded.textContent!==update)expanded.textContent=update;
      }).finally(()=>{this.pending=false});
  }
}
