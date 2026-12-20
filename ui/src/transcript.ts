import {displayText} from "./display";
import {timeline} from "./poly";
import {html, icon, markdown, userText} from "./markup";
import type {Fragment} from "./html";
import {promptText, type Detail, type Job, type JobSummary, type TraceEvent} from "./model";

// A row has one root element. Keys and signatures live only in the active
// reader, never in DOM attributes, local storage, or the session database.
export type Row = {
  key: string;
  signature: string;
  anchors?: number[];
  native?: number[];
  render: () => Fragment;
};

export function answer(text: string,anchor="") {
  const request=text.match(/^HUB_(?:ASK|MATERIAL)\s*[:：]\s*([\s\S]+)$/);
  if(request)try{text=JSON.parse(request[1]).question||request[1]}catch{text=request[1]}
  return html`<article class="assistant prose" data-anchor="${anchor}">${markdown(text)}</article>`;
}

function question(text: string,anchor="") {
  return html`<article class="user" data-anchor="${anchor}">${userText(promptText(text))}</article>`;
}

const toolLabels: Record<string, string> = { read_file: "读取文件", run_command: "执行命令",
    exec: "使用工具", exec_command: "执行命令", shell_command: "执行命令",
    grep_search: "检索代码", web__run: "搜索网页", write_stdin: "读取输出", apply_patch: "修改文件", edit_file: "修改文件", search_web: "搜索网页",
    write_file: "写入文件", view_file: "查看文件", find_by_name:"查找文件", invoke_subagent:"调用子助手" };
export function knownToolLabel(tool: string) {
  const name=tool.split(".").at(-1)!;
  return Object.hasOwn(toolLabels,name)?toolLabels[name]:"";
}
function stepSummary(tools: string[]) {
  const counts = new Map<string, number>();
  for (const tool of tools) {
    const label = knownToolLabel(tool)||tool;
    counts.set(label, (counts.get(label) || 0) + 1);
  }
  return [...counts].map(([name, n]) => n > 1 ? `${name} × ${n}` : name).join(" · ");
}

type Indexed=Detail["turns"][number]&{index:number};

function progress(prompt:string,items:Indexed[],tools:string[]):Row{
  // The native transcript returns only the most recent thirty tool calls.
  const scope=tools.length===30?"最近 ":"";
  const summary=[items.length&&`${items.length} 条进展`,tools.length&&`${scope}${tools.length} 次工具调用`].filter(Boolean).join(" · ");
  return {
    key:"progress:"+prompt,
    signature:JSON.stringify([items.map(t=>t.text),tools]),
    anchors:items.map(t=>t.index),
    render:()=>html`<details class="progress">
      <summary title="${summary}" aria-label="处理过程，${summary}">处理过程</summary>
      ${items.map(t=>html`<div class="prose" data-anchor="n:${t.index}">${markdown(t.text)}</div>`)}
      ${tools.length>0&&html`<p class="step-list">${scope&&"最近 30 次 · "}${stepSummary(tools)}</p>`}
    </details>`
  };
}

function promptRow(text:string,index?:number,offset=0):Row{
  return {key:index===undefined?"pending":"user:"+(index+offset),signature:text,
    anchors:index===undefined?undefined:[index],
    render:()=>question(text,index===undefined?"":"n:"+index)};
}

function traceLabel(kind:string){
  return ({reasoning:"推理",tool_call:"工具调用",tool_result:"工具结果",permission:"权限请求",
    file_change:"文件变更",error:"错误",status:"状态"} as Record<string,string>)[kind]||kind;
}

function traceRow(events:TraceEvent[],page?:Detail["trace_page"]):Row{
  const counts=new Map<string,number>();
  events.forEach(e=>counts.set(e.kind,(counts.get(e.kind)||0)+1));
  const summary=[...counts].map(([kind,n])=>`${traceLabel(kind)} ${n}`).join(" · ");
  const count=page?.total&&page.total>events.length?`最近 ${events.length} / ${page.total} 条`:`${events.length} 条`;
  return {key:"native-trace",signature:JSON.stringify([events,page]),render:()=>html`<details class="native-trace">
    <summary>${icon("log",14)}完整执行轨迹 · ${count}<span class="trace-summary clip">${summary}</span></summary>
    <div class="trace-events">${events.map((e,i)=>{
      const body=[e.text,e.input&&`输入\n${e.input}`,e.output&&`输出\n${e.output}`,e.path&&`路径\n${e.path}`].filter(Boolean).join("\n\n");
      const title=[traceLabel(e.kind),e.name,e.status].filter(Boolean).join(" · ");
      return html`<details class="trace-event trace-${e.kind}" data-index="${i}">
        <summary><span>${title}</span><time>${e.at||""}</time></summary>
        ${body&&html`<pre>${userText(body)}</pre>`}
      </details>`;
    })}</div></details>`};
}

// Native readers expose offsets within a sliding window of turns. Vote with
// unique unchanged messages to align windows, ignoring repeated "continue"s.
// This also works if a reply arrives while the previous page is loading.
export function windowShift(previous:Detail["turns"],current:Detail["turns"],prepend:boolean){
  if(previous===current)return 0;
  const positions=(turns:Detail["turns"])=>{
    const result=new Map<string,number>();
    turns.forEach((turn,i)=>{
      const key=turn.role+":"+turn.text;
      result.set(key,result.has(key)?-1:i);
    });
    return result;
  };
  const old=positions(previous),votes=new Map<number,number>();
  let shift=prepend?previous.length-current.length:0;
  for(const [key,i] of positions(current)){
    const j=old.get(key);
    if(i<0||j===undefined||j<0)continue;
    const delta=j-i;
    votes.set(delta,(votes.get(delta)||0)+1);
    if(votes.get(delta)!>(votes.get(shift)||0))shift=delta;
  }
  return shift;
}

export function transcript(detail?:Detail,job?:Job,continuation?:JobSummary,offset=0):Row[]{
  // Reuse this pending bubble when a newly assigned thread catches up.
  if(job)return [{...promptRow(job.prompt),key:"user:0"}];
  if(!detail)return [{key:"loading",signature:"",render:()=>html`<p class="empty">正在读取会话…</p>`}];
  if(detail.poly)return timeline(detail.poly);
  const groups:{user?:Indexed;replies:Indexed[]}[]=[];
  detail.turns.forEach((turn,index)=>{
    if(/^(?:<external_codex_apps_open_page>|::(?:browser-complete|set_thread_archived)\{)/.test(turn.text)&&!displayText(turn.text).trim())return;
    const item={...turn,index};
    if(item.role==="user")groups.push({user:item,replies:[]});
    else{
      if(!groups.length)groups.push({replies:[]});
      groups.at(-1)!.replies.push(item);
    }
  });
  const pending=continuation&&groups.at(-1)?.user?.text.trim()!==promptText(continuation.prompt).trim();
  const output:Row[]=[];
  groups.forEach(({user,replies},i)=>{
    const prompt=user?String(user.index+offset)+":"+user.text:"leading";
    if(user)output.push(promptRow(user.text,user.index,offset));
    const latest=i===groups.length-1;
    const tools=latest?detail.live_activity?.tools||[]:[];
    // Coalesce only intermediate narration. Keep explicit final responses
    // visible even if another assistant update arrived without a new prompt.
    const last=replies.at(-1);
    let steps:Indexed[]=[],part=0;
    if(!last&&tools.length)output.push(progress(prompt,[],tools));
    for(const item of replies){
      if(item!==last&&item.phase!=="final_answer"){steps.push(item);continue}
      const activity=item===last?tools:[];
      if(steps.length||activity.length)output.push(progress(part?prompt+":"+part:prompt,steps,activity));
      steps=[];
      part++;
      const working=item.phase==="commentary";
      output.push({key:(working?"working:":"answer:")+(item.index+offset),signature:item.text,anchors:[item.index],
        render:()=>working
          ? html`<div class="prose working" data-anchor="n:${item.index}">${markdown(item.text)}</div>`
          : answer(item.text,"n:"+item.index)});
    }
  });
  if(pending)output.push(promptRow(continuation.prompt));
  if(detail.trace?.length)output.push(traceRow(detail.trace,detail.trace_page));
  if(!output.length)output.push({key:"empty",signature:"",render:()=>html`<p class="empty">暂无可读取的对话</p>`});
  return output;
}
