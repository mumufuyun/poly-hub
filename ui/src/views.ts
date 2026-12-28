import {answer} from "./transcript";
import {forkLink} from "./forks";
import { directoryEditor, modelControls } from "./controls";
import { brand, engineIcon, html, icon, iconButton } from "./markup";
import {
  elapsed, engineIds, engines, sessionKinds, promptText, isActive, jobStates, stages,
  shortNames, taxonomy,
  type Dashboard, type Engine, type Job, type JobSummary, type Project, type Session,
} from "./model";

export function projectOptions(projects: Project[]) {
  const { groups, children, loose } = taxonomy(projects);
  const option = (p: Project) => html`<option value="${p.id}">${p.name}</option>`;
  return html`${groups.map(g => {
    const kids = children(g.id);
    return kids.length ? html`<optgroup label="${g.name}">${kids.map(option)}</optgroup>` : option(g);
  })}
    ${loose.map(option)}<option value="unassigned">未归类</option>`;
}

export function engineOptions(except?: Engine) {
  return engineIds.filter(e => e !== except)
    .map(e => html`<option value="${e}">${engines[e]}</option>`);
}

function engineSelect(id: string) {
  return html`<label class="picker engine-picker">
    <span id="${id}-icon">${engineIcon("codex", 18)}</span>
    <select id="${id}" name="engine" aria-label="主助手">${engineOptions()}</select>${icon("down", 13)}
  </label>`;
}

function projectSelect(id: string, label: string) {
  return html`<label class="picker project-picker">${icon("layers", 16)}
    <select id="${id}" name="project_id" aria-label="${label}" required></select>${icon("down", 13)}
  </label>`;
}

export const shell = html`
  <dialog id="first-run" aria-labelledby="on-title"></dialog>
  <div id="shade" hidden></div>
  <aside id="sidebar" aria-label="空间与会话">
    <header class="rail-top row">
      <button type="button" id="collapse-sidebar" class="icon-btn rail-switch" data-action="close-sidebar" aria-controls="sidebar" aria-expanded="true" aria-label="收起会话栏" title="收起会话栏">${icon("sideClose", 21)}</button>
      <div class="identity row">${brand}<strong>Poly Hub</strong></div>
      <button class="add" data-action="new-task">${icon("plus")}新会话</button>
    </header>
    <div class="search-group row">
    <label class="search row">${icon("search", 17)}
      <input type="search" id="session-search" placeholder="搜索项目或会话" aria-label="搜索项目或会话" autocomplete="off"
        aria-keyshortcuts="/" aria-controls="tree" title="↑ ↓ 选择会话，回车打开，Esc 清空"><kbd>/</kbd>
    </label>
    <button class="icon-btn" id="session-filters" data-action="filters" aria-label="筛选会话" title="筛选会话" aria-expanded="false" aria-controls="filter-options">${icon("filter",17)}</button>
    </div>
    <div id="filter-options" hidden>
      <div id="session-kinds" role="toolbar" aria-label="会话类型">
        ${Object.entries(sessionKinds).map(([id,label])=>html`<button data-action="kind" data-id="${id}" tabindex="${id==="all"?0:-1}" aria-pressed="${String(id==="all")}">${label}</button>`)}
      </div>
      <div class="filters"><div id="engines" role="toolbar" aria-label="筛选助手" class="row"></div></div>
      <div class="row">
        <button data-action="active" aria-pressed="true" id="active" title="只看活跃和置顶会话">${icon("check", 12)}仅活跃</button>
        <button data-action="pinned-only" id="pinned-only" aria-pressed="false" hidden>${icon("pin", 14)}只看置顶</button>
      </div>
    </div>
    <nav id="tree" aria-label="空间、项目与会话"><p class="empty">正在连接 Poly Hub…</p></nav>
    <footer class="row">
      <div id="task-totals" class="row" aria-label="执行统计" title="普通发送逐次计数，编排按整项计数。今日结束包含已完成、失败和已停止。">
        <span title="进行中">${icon("pulse",14)}<span>进行中</span> <b id="running-count">–</b></span>
        <span title="今日结束">${icon("clock",13)}<span>今日结束</span> <b id="ended-count">–</b></span>
      </div>
      <button class="icon-btn" data-action="maintenance" aria-label="设置" title="设置"
        aria-controls="maintenance" aria-expanded="false" data-ready disabled>${icon("settings", 17)}</button>
      <div id="maintenance" hidden>
        <button data-action="new-space">${icon("plus",16)}新建空间</button>
        <button type="button" id="at-config"><b>@</b>助手默认设置</button>
        <button data-action="library" data-ready disabled>${icon("archive",16)}归档与回收站</button>
        <button id="show-records" data-action="history-records" data-ready disabled>${icon("clock",16)}执行记录</button>
        <button data-action="refresh">${icon("refresh",16)}手动刷新</button>
        <button id="poll" data-action="poll" aria-pressed="true">${icon("pulse",16)}自动同步<i aria-hidden="true"></i></button>
        <button data-action="assistant-setup">${icon("sessions",16)}助手与项目</button>
        <button data-action="scan">${icon("scan",16)}扫描本地目录</button>
        <button data-action="reset">${icon("refresh",16)}重置默认分类</button>
        <small id="hub-version">Poly Hub 2.12.0</small>
      </div>
    </footer>
  </aside>
  <main id="main">
    <button type="button" id="toggle" class="icon-btn rail-switch" data-action="sidebar" aria-controls="sidebar" aria-expanded="false" aria-label="展开会话栏" title="展开会话栏" hidden>${icon("side", 21)}</button>
    <div id="notice" role="status"></div>
    <button hidden id="missing-assistant" data-action="assistant-setup">未检测到可用助手，查看安装方法</button>
    <div id="pending-native" hidden aria-live="polite"></div>
    <section id="new-task" aria-label="新会话">
      <form class="welcome" id="new-form">
        <div class="composer new-box">
          <div class="attachment-chips" hidden aria-label="已添加的附件"></div>
          <div class="at-chips" hidden></div>
          <textarea rows="3" name="prompt" aria-label="会话指令" placeholder="输入任务，@ 助手，/ 技能…" required></textarea>
          <div id="workflow" hidden>
            <select id="recipe" aria-label="编排模板" hidden>
              <option value="full">四步协作</option>
              <option value="same_agy">Antigravity 单会话全流程</option>
              <option value="verify">执行与验证</option>
              <option value="research">整理与复核</option>
              <option value="custom" disabled>自定义编排</option>
            </select>
            <div id="steps"></div>
            <div class="spread flow-extra">
              <button type="button" data-action="add-step">${icon("plus",14)}添加步骤</button>
              <select id="origin" class="routing" aria-label="首步会话" hidden></select>
            </div>
          </div>
          <div class="entry-bar row">
            <button type="button" id="new-attach" class="icon-btn attach-button" aria-label="添加文件或图片" title="添加文件或图片">${icon("plus",17)}</button>
            <input id="new-file-input" class="attachment-input" type="file" multiple accept="image/*,.pdf,.txt,.md,.csv,.json,.doc,.docx,.xls,.xlsx,.ppt,.pptx" tabindex="-1" aria-hidden="true">
            <div id="single-target" class="row">${engineSelect("new-engine")}${modelControls()}${accessControl()}</div>
            <div class="row buttons">
              <button type="button" id="ask-new" class="icon-btn" aria-label="@ 助手参与编排" title="@ 助手参与编排" aria-expanded="false">@</button>
              <button type="button" data-action="mode" data-id="flow" aria-pressed="false" aria-controls="workflow" title="退出手动编排" aria-label="退出手动编排" hidden>${icon("close",14)}<span>退出编排</span></button>
              <details id="compose-extra"><summary aria-label="更多操作" title="更多操作">${icon("dots",16)}</summary>
                <button type="submit" value="save" data-ready disabled>${icon("save", 15)}存为待办</button>
              </details>
              <button type="submit" class="primary" id="start" value="run" aria-label="发送" title="发送 · Enter" data-ready disabled>${icon("up",18)}</button>
            </div>
          </div>
        </div>
        <div class="compose-place row" id="new-heading">
          ${projectSelect("new-project","所属项目")}
          <button type="button" class="cwd" data-action="cwd" aria-controls="cwd-field" aria-expanded="false" aria-label="工作目录">
            ${icon("folder",15)}<span class="clip" id="cwd-label">选择工作目录</span>${icon("down",12)}
          </button>
        </div>
        <div id="cwd-field" hidden>
          ${directoryEditor("new-folders")}
          <button type="button" data-action="reset-cwd">恢复项目默认目录</button>
        </div>
      </form>
    </section>
    <section id="conversation" aria-label="会话" hidden>
      <div id="canvas-context" class="canvas-context" hidden role="status" aria-live="polite">
        <div class="canvas-context-copy">
          <span id="canvas-context-kind"></span>
          <span id="canvas-context-project" class="canvas-context-project" hidden></span>
          <span id="canvas-context-state" class="canvas-context-state"></span>
          <span id="canvas-context-detail" class="canvas-context-detail"></span>
        </div>
        <button type="button" id="canvas-context-back" data-action="back-poly" hidden>返回主会话</button>
      </div>
      <div id="detail-error" role="status"></div>
      <div id="stream" tabindex="0">
        <div class="column">
          <button id="older-turns" data-action="older-turns" aria-controls="transcript" hidden>${icon("up",14)}<span id="older-label">更早的消息</span></button>
          <p id="turn-limit" hidden>仅显示近期消息，更多内容请在原助手查看</p>
          <div id="transcript"></div><div id="room-decisions" aria-live="polite"></div>
          <div id="fork-links"></div>
          <div class="native-progress"><div id="run-status" class="row"></div><div id="native-turn" class="turn-actions" hidden></div></div>
          <details id="log-block" hidden><summary>${icon("log")}原始日志</summary><pre id="log"></pre></details>
          <div id="result"></div>
          <details id="history" hidden><summary>${icon("clock")}<span id="history-label">失败记录</span></summary><div id="runs"></div></details>
          <div id="studio-results"></div>
          <div id="call-result" aria-live="polite"></div>
        </div>
      </div>
      <div class="jump-slot"><button data-action="jump-request" id="jump-request" hidden>待处理</button><button id="jump-latest" data-action="jump-latest" aria-controls="stream" hidden>回到最新${icon("down",14)}</button></div>
      <section id="session-route" class="column" aria-label="编排进度与关联会话" hidden></section>
      <section id="live-questions" aria-live="polite" hidden></section>
      <section id="turn-queue" class="column" aria-label="待发消息" aria-live="polite" hidden></section>
      <div class="reply">
        <form id="continue-form" class="composer column">
          <div class="attachment-chips" hidden aria-label="已添加的附件"></div>
          <div id="reply-quotes" aria-label="引用的回复" role="group" aria-live="polite" hidden></div>
          <div id="turn-destination" role="status" hidden></div>
          <div class="at-chips" hidden></div>
          <textarea rows="1" name="prompt" placeholder="输入追问或下一步指令…" aria-label="执行指令" required></textarea>
          <div class="row reply-bar">
            <select id="reply-engine" name="engine" hidden>${engineOptions()}</select>
            <details id="reply-settings" class="engine-picker">
              <summary aria-label="选择助手"><span id="reply-engine-icon"></span>${icon("down",13)}</summary>
              <div class="reply-menu">
                <div id="assistant-options" role="group" aria-label="主助手">
                  ${engineIds.map(e=>html`<button type="button" data-engine="${e}" aria-pressed="false">
                    ${engineIcon(e,17)}${engines[e]}${icon("check",15)}</button>`)}
                </div>
                <button type="button" id="run-separately" data-action="turn-new" aria-pressed="false" hidden>
                  ${icon("branch",17)}另开会话执行${icon("check",15)}
                </button>
                <div id="route-tools" hidden>
                  <label id="reply-target-field" hidden><span id="reply-target-label">原生会话</span>
                    <span class="picker native-picker"><select id="reply-target" name="target_session_id" aria-labelledby="reply-target-label"></select>${icon("down",13)}</span>
                  </label>
                  <label class="check-option"><input type="checkbox" id="share-context" checked>带入共享上下文</label>
                  <div id="shared-preview"></div>
                </div>
              </div>
            </details>
            ${modelControls()}${accessControl()}
            <div class="reply-actions row">
              <button type="button" id="reply-attach" class="icon-btn attach-button" aria-label="添加文件或图片" title="添加文件或图片">${icon("plus",17)}</button>
              <input id="reply-file-input" class="attachment-input" type="file" multiple accept="image/*,.pdf,.txt,.md,.csv,.json,.doc,.docx,.xls,.xlsx,.ppt,.pptx" tabindex="-1" aria-hidden="true">
              <button type="button" id="ask-once" title="@ 助手参与编排" aria-label="@ 助手参与编排" aria-expanded="false">@</button>
              <button type="button" id="back-poly" data-action="back-poly" hidden>返回主会话</button>
              <button type="button" id="more-session" class="icon-btn" data-action="more-session" aria-controls="session-options"
                aria-expanded="false" aria-label="会话操作" title="会话操作" hidden>${icon("dots",17)}</button>
              <details id="turn-options" hidden>
                <summary title="发送方式" aria-label="发送方式">${icon("down",15)}</summary>
                <div id="turn-options-list"></div>
              </details>
              <button type="submit" value="run" class="primary" id="send"></button>
            </div>
          </div>
        </form>
      </div>
    </section>
  </main>
  <div id="session-options" role="group" aria-label="会话操作" hidden>
    <div id="assignment">${projectSelect("assign", "所属空间或项目")}</div>
    <button data-action="room-attach" id="room-attach" hidden>${icon("layers")}接入主会话</button><button data-action="pin" id="pin-session">${icon("pin")}<span>置顶</span></button>
    <button data-action="rename" id="rename-session">${icon("edit")}重命名</button>
    <button data-action="session-memory" aria-haspopup="dialog" hidden>${icon("save")}长期记忆</button>
    <button data-action="session-records" aria-haspopup="dialog" hidden>${icon("clock")}协作记录</button>
    <button data-action="archive-session" id="archive-session">${icon("archive")}归档会话</button>
    <button data-action="trash-session" id="trash-session">${icon("trash")}删除会话</button>
    <button id="quick-new" data-action="new-task" hidden>${icon("plus")}新会话</button>
  </div>
  <dialog id="queue-edit" aria-labelledby="queue-title">
    <form method="dialog">
      <h2 id="queue-title">编辑待发消息</h2>
      <textarea rows="5" aria-label="修改指令" autofocus required></textarea>
      <footer><button value="cancel" formnovalidate>取消</button><button class="primary" value="ok">保存</button></footer>
    </form>
  </dialog>
  <dialog id="drawer" aria-labelledby="drawer-title">
    <header class="drawer-top row"><h2 id="drawer-title"></h2><span id="drawer-scope" class="clip"></span>
      <nav id="record-jump" aria-label="切换记录页"></nav>
      ${iconButton("close-drawer", "关闭", "close")}</header>
    <section id="records" hidden>
      <div id="record-tools">
        <input type="search" id="record-search" maxlength="240" placeholder="搜索指令与结果" aria-label="搜索指令与结果">
        <div class="row">
          <select id="record-scope" aria-label="按项目筛选记录"></select>
          <select id="record-engine" aria-label="按助手筛选记录">
            <option value="all">所有助手</option>${engineIds.map(e=>html`<option value="${e}">${engines[e]}</option>`)}
          </select>
          <select id="record-status" aria-label="按状态筛选记录">
            <option value="all">所有状态</option>${Object.entries(stages).map(([s,v])=>html`<option value="${s}">${v}</option>`)}
          </select>
        </div>
      </div>
      <div id="record-list"></div>
      <nav id="record-pages" aria-label="执行记录翻页"></nav>
    </section>
    <section id="trace" hidden></section>
    <section id="documents" hidden></section>
  </dialog>
  <dialog id="session-library" aria-label="归档与回收站">
    <header class="row"><button data-tab="archived" aria-pressed="true">已归档<span></span></button>
      <button data-tab="trash" aria-pressed="false">回收站<span></span></button>
      <button id="library-close" class="icon-btn" aria-label="关闭">${icon("close")}</button></header>
    <input type="search" id="library-search" placeholder="搜索会话、项目或助手" aria-label="搜索归档与回收站">
    <div id="library-rows" aria-live="polite"></div>
  </dialog>
  <dialog id="modal" aria-labelledby="modal-title"></dialog>
  <dialog id="native-decision" aria-labelledby="native-question"></dialog>
  <dialog id="confirm" aria-labelledby="confirm-title"></dialog>
  <div id="skill-list" role="listbox" aria-label="技能和命令" hidden></div>
  <div id="mention-list" role="group" aria-label="选择协作助手" hidden></div>
  <dialog id="at-prefs" aria-labelledby="at-title"></dialog>
  <dialog id="studio" aria-labelledby="studio-title"></dialog>
  <div id="toast" role="status" popover="manual"></div>`;

export function filters(active: string, data?: Dashboard) {
  return html`${(["all", ...engineIds] as const).map(id => {
    const available = id === "all" ? undefined : data?.engines[id]?.available;
    const title = id === "all" ? "全部助手" : engines[id] + (available === false ? " · 未检测到 CLI" : "");
    return html`<button data-action="engine" data-id="${id}" tabindex="${id===active?0:-1}" aria-pressed="${String(id === active)}" title="${title}">${id === "all" ? "全部" : shortNames[id]}</button>`;
  })}`;
}

type Run = Pick<Job,"status"|"engine"|"created_at"> & Partial<Pick<Job,"started_at"|"finished_at"|"prompt">>;
export function duration(job: Run) {
  const start = job.started_at || job.created_at;
  return html`<time class="timer" data-start="${isActive(job) ? start : ""}">${elapsed(start, job.finished_at)}</time>`;
}

export function runStatus(job?:Run,session?:Session,progress="") {
  const engine=job?.engine??session?.engine;
  const status=job?.status??(session?.live_state==="running"?"running":undefined);
  if(!engine||!status||status==="done"||status==="failed")return html``;
  const active=status!=="cancelled";
  const start=job&&(job.started_at||job.created_at);
  const task=promptText(job?.prompt||session?.title||"").trim();
  const summary=progress.trim()||session?.live_detail||"正在推进中";
  return html`<div class="main-run-card" role="status">
    <div class="main-run-head">
      <span class="main-run-state">${active&&html`<i aria-hidden="true" class="status ${status}"></i>`}
        <b>${engines[engine]}</b><span>${jobStates[status]}</span>
        ${active&&start&&Number.isFinite(Date.parse(start))&&html`<time class="timer" data-start="${start}"></time>`}</span>
      ${session&&html`<button type="button" class="run-open" data-action="job-session">打开原会话 ${icon("right",12)}</button>`}
    </div>
    ${task&&html`<p class="main-run-task">${task}</p>`}
    <p class="main-run-progress">${summary}</p>
  </div>`;
}

export function jobResult(job: Job) {
  return html`${job.error && !job.fork_job_id && !job.can_fork && html`<p class="error">${job.error}</p>`}
    ${job.output && answer(job.output)}
    ${(job.resolved_session_id || job.session_id) && html`<button class="outlined" data-action="job-session">${icon("sessions")}回到会话</button>`}`;
}

export function jobLinks(jobs: JobSummary[]) {
  return html`${jobs.map(j => j.fork_job_id ? forkLink(j,j.prompt) : html`<button class="log-link" data-action="job" data-id="${j.id}">
    ${icon("log")}${jobStates[j.status]}<span class="clip">${promptText(j.prompt)}</span>${duration(j)}${icon("right", 14)}
  </button>`)}`;
}

function accessControl(){
  return html`<label class="access-mode" hidden>
    <svg viewBox="0 0 24 24" width="15" height="15" fill="none" stroke="currentColor" stroke-width="1.8">
      <path d="M12 3 4 6v6q1 6 8 9 7-3 8-9V6z"/><path d="m9 12 2 2 4-5"/>
    </svg><span></span><select aria-label="本次操作权限"></select>
  </label>`;
}
