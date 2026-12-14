import { directoryEditor } from "./controls";
import {forkLink} from "./forks";
import { badge, html, icon, iconButton, markdown } from "./markup";
import {
  PERSONAL, promptText, relative, ROOT, shortNames, stages, taxonomy, roles,
  type Dashboard, type Engine, type Project, type Task, type Step,
} from "./model";
import { engineOptions, projectOptions } from "./views";

function projectTag(projects: Project[], id: string) {
  const p = projects.find(item => item.id === id);
  return html`<span class="project-tag" title="${p?.name || "未归类"}"><span class="clip">${p?.name || "未归类"}</span></span>`;
}

function time(iso: string) {
  return html`<time title="${iso}" datetime="${iso}">${relative(iso)}</time>`;
}

export function taskRecords(data: Dashboard, scoped: Task[], paged=false) {
  function card(t: Task) {
    const prompt = promptText(t.prompt || "");
    const blocked = t.standalone || t.status === "running";
    const run = !t.standalone && (t.status === "todo" || t.status === "failed");
    const result = t.status === "done";
    return html`<article class="task" data-ref-cwd="${t.cwd}">
      <div class="spread">${badge(t.steps?.[t.active_step||0]?.engine||t.engine)}${time(t.updated_at)}</div>
      <h3>${t.title}</h3>
      ${!!t.steps?.length && html`<p class="route-list">${t.steps.map((s,i)=>html`<span class="${i===t.active_step?"here":""}">${shortNames[s.engine]}</span>${i<t.steps!.length-1&&icon("right",12)}`)}</p>`}
      ${prompt && t.title !== prompt && !t.result_summary && html`<div class="task-text">${prompt}</div>`}
      ${t.cwd && html`<span class="task-dir clip" title="${[t.cwd, ...(t.extra_dirs || [])].join("\n")}">${icon("folder", 13)}${t.cwd.split("/").pop() || "/"}${t.extra_dirs?.length ? ` +${t.extra_dirs.length}` : ""}</span>`}
      ${t.result_summary && html`<div class="result prose">${markdown(t.result_summary)}</div>`}
      ${projectTag(data.projects, t.project_id)}
      <div class="task-actions">
        ${run && html`<button class="add" data-action="run" data-id="${t.id}">${icon("play", 12)}${t.status === "failed" ? "重试" : "执行"}</button>`}
        ${t.conversation && html`<button data-action="record-session" data-id="${t.id}">${icon("sessions",14)}回到会话</button>`}
        ${t.fork_job_id && forkLink(t)}
        <button data-action="${t.standalone?"job":"trace"}" data-id="${t.standalone?t.job_id:t.id}">${icon("clock",14)}${result?"查看结果":t.steps?.length?"编排进度":"查看记录"}</button>
        ${(t.steps?.length||0)>1 && html`<button data-action="reuse-flow" data-id="${t.id}">复用编排</button>`}
        ${!blocked && iconButton("delete-task", "删除", "trash", t.id)}
      </div>
    </article>`;
  }
  return html`${Object.entries(stages).map(([id, label]) => {
    const tasks = scoped.filter(t => t.status === id);
    if (!tasks.length) return "";
    return html`<section class="lane ${id}">
      <h2><i class="dot"></i>${label}<span class="count">${paged?"本页 ":""}${tasks.length}</span></h2>
      <div>${tasks.map(card)}</div>
    </section>`;
  })}`;
}

export function documents(data: Dashboard, scope: string) {
  const h = data.handoff;
  const source = data.projects.find(p => p.id === ROOT) || data.projects[0];
  return html`<article class="doc">
    <header><h2>${icon("handoff", 18)}HANDOFF.md</h2>
      ${h.path && html`<button class="outlined" data-action="open-file">${icon("side")}在侧栏打开 HANDOFF.md</button>`}</header>
    ${scope === "all" && source && html`<span class="project-tag">${source.name}</span>`}
    ${h.path && html`<div class="path">${h.path}</div>`}
    ${h.handoff_md ? markdown(h.handoff_md) : html`<p>暂无可读取的交接单</p>`}
  </article>
  <article class="doc"><header><h2>${icon("pulse", 18)}RECENT_ACTIVITY.md</h2></header>
    ${h.recent_activity ? markdown(h.recent_activity) : html`<p>暂无近期活动</p>`}
  </article>`;
}

function modalHead(title: string) {
  return html`<header class="spread"><h2 id="modal-title">${title}</h2>${iconButton("close-modal", "关闭", "close")}</header>`;
}
function cancel() {
  return html`<button type="button" data-action="close-modal">取消</button>`;
}
export type Source = { engine: Engine; sessionId: string; title: string; projectId: string; cwd?: string; extra_dirs?: string[]; taskId?: string; jobId?: string; prompt?: string };

export type FlowPreview = { steps:Step[]; notes:string[]; revision:string };
export function reuseForm(taskId:string,projects:Project[],preview:FlowPreview,replace:boolean,hasGoal:boolean,paths:string[]) {
  const {steps,notes,revision}=preview;
  return html`<form id="reuse-flow-form">
    ${modalHead("复用编排")}
    <input type="hidden" name="task_id" value="${taskId}">
    <input type="hidden" name="expected_revision" value="${revision}">
    <label>目标项目<select name="project_id" required>${projectOptions(projects)}</select></label>
    ${paths.length>0&&html`<label id="reuse-paths"><input type="checkbox" name="keep_paths">
      <span>保留当前草稿的工作目录</span><span class="reuse-note">${paths.join("\n")}</span></label>`}
    <ol class="reuse-list" aria-label="编排步骤">${steps.map((s,i)=>html`<li>
      <div class="row"><span class="step-index">${i+1}</span><strong>${roles[s.role]}</strong>${badge(s.engine)}
        <span class="hint">${s.resume>=0?`接第 ${s.resume+1} 步`:"独立会话"}</span></div>
      ${notes[i]&&html`<label><input type="checkbox" name="note" value="${i}" aria-label="带入第 ${i+1} 步补充指令">
        <span>带入补充指令</span><span class="reuse-note">${notes[i]}</span></label>`}
    </li>`)}</ol>
    <p class="hint">${hasGoal?"保留已写的任务目标。":""}使用默认模型，不带入原会话、目录和结果。</p>
    <footer>${cancel()}<button type="submit" class="primary">${replace?"替换草稿编排":"用于新会话"}</button></footer>
  </form>`;
}

export function rerouteForm(task:Task) {
  const steps=task.steps!;
  const index=task.active_step||0;
  const current=steps[index];
  const detached=steps.flatMap((s,i)=>s.resume===index?[i+1]:[]);
  return html`<form id="reroute-form">
    ${modalHead(`第 ${index+1} 步 · ${roles[current.role]}`)}
    <input type="hidden" name="task_id" value="${task.id}">
    <input type="hidden" name="expected_job_id" value="${task.job_id}">
    <div class="source">${badge(current.engine)}<strong class="clip" title="${task.title}">${task.title}</strong></div>
    <label>由谁接手<select name="replacement" required autofocus>
      <option value="" disabled selected>选择助手</option>${engineOptions(current.engine)}
    </select></label>
    <p class="hint">接手助手将收到原任务、前序结果和本步要求。${index>0&&"已完成的步骤不会重跑。"}
      ${detached.length>0&&html`<strong>第 ${detached.join("、")} 步将改用独立会话。</strong>`}</p>
    ${task.cwd&&html`<span class="task-dir clip" title="${task.cwd}">${icon("folder",14)}${task.cwd}</span>`}
    <p class="hint" id="replacement-note" role="status" hidden></p>
    <footer>${cancel()}<button type="submit" class="primary" value="run" disabled>换助手继续</button></footer>
  </form>`;
}

export function projectForm(projects: Project[], scope: string, createSpace: boolean, p?: Project) {
  const { groups } = taxonomy(projects);
  const parent = p ? p.parent_id : groups.find(g => g.id === scope)?.id ||
    projects.find(item => item.id === scope)?.parent_id || ROOT;
  const protect = p?.id === ROOT || p?.id === PERSONAL;
  const group = p ? p.kind === "group" : createSpace || !groups.length;
  const rules = (name: "cwds" | "keywords" | "agy_projects", label: string, placeholder: string) =>
    html`<label>${label}<textarea rows="2" name="${name}" placeholder="${placeholder}">${p?.[name]?.join("\n")}</textarea></label>`;
  return html`<form id="modal-project-form">
    ${modalHead(p ? (group ? "空间设置" : "项目设置") : (group ? "新建空间" : "新建项目"))}
    <div class="fields">
      <label>类型<select name="kind" id="kind" ${p && html`disabled`}>
        <option value="group">空间</option>
        <option value="project" ${!group && html`selected`} ${!groups.length && !p && html`disabled`}>项目</option></select></label>
      <label id="parent-field" ${group && html`hidden`}>所属空间<select name="parent_id" ${!group && parent && html`required`}>
        ${p && !parent && html`<option value="">独立项目</option>`}
        ${groups.map(g => html`<option value="${g.id}" ${parent === g.id && html`selected`}>${g.name}</option>`)}
      </select></label>
    </div>
    <label>名称<input required autofocus name="name" value="${p?.name}"></label>
    <label>描述<input name="description" value="${p?.description}" placeholder="范围与用途"></label>
    ${directoryEditor("project-folders", p?.cwds)}
    <div class="fields">${rules("keywords", "关键词", "换行或逗号分隔")}${rules("agy_projects", "Antigravity 项目名", "每行一个项目")}</div>
    <details class="document-settings"><summary>项目交接单</summary>
      <label>文件路径<input name="handoff_path" value="${p?.handoff_path}" placeholder="默认查找 .agent-context/HANDOFF.md"></label>
      ${p && html`<button type="button" data-action="project-context" data-id="${p.id}">${icon("handoff",15)}查看已保存的交接单</button>`}
    </details>
    <footer>
      ${p && !protect && html`<button type="button" class="danger" data-action="delete-project">${icon("trash", 15)}删除</button>`}
      <span class="spacer"></span>${cancel()}<button type="submit" class="primary">保存</button>
    </footer>
  </form>`;
}

export function scanView(found?: { cwd: string; session_count: number }[]) {
  return html`<div class="scan-results">${modalHead("扫描本地目录")}
    ${found ? html`<p>发现 ${found.length} 个未绑定的工作目录</p>
      ${found.map(f => html`<div class="spread"><span class="path">${f.cwd}</span><span class="count">${f.session_count}</span></div>`)}`
      : html`<p>正在检查本地会话的工作目录…</p>`}
    <footer>${cancel()}${!!found?.length && html`<button class="primary" data-action="apply-scan">添加全部项目</button>`}</footer>
  </div>`;
}



export function aliasForm(s:{title:string;alias?:string;original_title?:string}){
  return html`<form id="alias-form">${modalHead("会话名称")}
    <label>仅在 Poly Hub 显示<input maxlength="80" autofocus name="alias" value="${s.alias}" placeholder="${s.original_title||s.title}"></label>
    <footer>${cancel()}<button type="submit" class="primary">保存</button></footer></form>`;
}
