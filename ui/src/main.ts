import {listen,cleanup} from "./lifetime";
import {attachReferences} from "./open-reference";
import {Mentions,mentions,requestId} from "./mentions";
import { Studio } from "./studio";
import {forkLink,indexSessions} from "./forks";
import {nativeRow,owner,targetPicker,type Room,type RoomResponse} from "./poly";
import { savedChoices, restoreChoices, choiceChanged, configure, directories, keepTarget, retryCatalogs, selection, setDirectories, type Catalog, type Choice } from "./controls";
import { App, applyDocumentTheme, applyHostStyleVariables } from "@modelcontextprotocol/ext-apps";
import { z } from "zod";
import { byId, engineIcon, html, icon, paint } from "./markup";
import {
  ROOT, PERSONAL, PRODUCT, UNASSIGNED, elapsed, engineIds, engines, isActive, promptText, targetProject,
  type Dashboard, type Detail, type Engine, type Job, type JobStatus, type JobSummary, type Project, type Session, type TreeState,
} from "./model";
import {
  filters, jobLinks, jobResult, runStatus, projectOptions,
  shell,
} from "./views";
import { renderReturn } from "./collaboration";
import { FlowEditor, targetOptions, traceView } from "./workflows";
import { focusItem, navigate } from "./navigation-keys";
import { ReadingPane, newJobPage, resolveDetail, type WireDetail } from "./reading";
import {SessionTree} from "./session-tree";
import { SessionMenu } from "./session-menu";
import { SessionProgress, matchesRoute, progressLinks } from "./session-progress";
import { TaskHistory, type RecordPage } from "./records";
import { type Task, type Trace } from "./model";
import {watchOverflow} from "./overflow";
import { aliasForm, rerouteForm, reuseForm, documents, projectForm, scanView, type FlowPreview, type Source } from "./panels";

import {sidebarUpdates,start,type Build} from "./sidebar-update";

type Conversation = {
  key: string;
  engine: Engine;
  session?: Session;
  detail?: Detail;
  turnCount?: number;
  expanding?: boolean;
  job?: Job;
  followHandoff?: boolean;
  followResult?: boolean;
  parent?:Session;
  dest?:string;
  poly?:Room;
  continuation?: JobSummary;
};
type Draft={text:string;engine:Engine;dest?:string;share?:boolean;range?:[number,number];scroll?:number};
type Snapshot = {
  state:TreeState;sessionLimit:number;auto:boolean;collapsed:boolean;treeTop:number;
  newEngine:Engine;limitExpanded?:Set<string>;activeBeforeSearch:boolean;
  lastLaunch:string;drafts:Map<string,Draft>;conversation?:Conversation;
  data:Dashboard;choices:Map<string,Choice>;
};
const version="1.6.3";
start(version,()=>new App({ name:"Poly Hub",version },{}),mount);

function mount(app:App,restore?:Snapshot){
const state: TreeState = {
  activeProjectOrSpaceId: ROOT, engineFilter: "all", query: "", includePings: false, activeOnly: true, pinnedOnly: false,
  polyOpen:new Set(), expanded: new Set([ROOT, PRODUCT]), expandedSessions: new Set(), history: new Set(),
};
const sessionPageSize = 250;
let sessionLimit = sessionPageSize;
let data: Dashboard | undefined;
let connected = false;
let serviceOffline = false;
let auto = true;
let pollTimer: number | undefined;
let searchTimer: number | undefined;
let dashboardVersion = 0;
let displayedVersion = -1;
let pendingResult:{query:string,key:string}|undefined;
let displayedScope = "";
let fetchError = "";
let drawerTab: "records" | "handoff" | "trace" | undefined;
let traceId="", traceRevision=0, traceStamp="";
let traceInfo:Trace|undefined;
let initialTab: typeof drawerTab;
let initialScope: string|undefined;
let initialSessions=false;
let lastLaunch = "";
let activeBeforeSearch=true;
let beforeSearch: Set<string> | undefined;
let revealMatches = false;
let desktopCollapsed = false;
let mobileOpen = false;
let revealScope = true;
const narrow = matchMedia("(max-width: 819.98px)");

paint("app", shell);
watchOverflow(byId("app"));
const search = byId<HTMLInputElement>("session-search");
const drawer = byId<HTMLDialogElement>("drawer");
const modal = byId<HTMLDialogElement>("modal");
const confirmBox = byId<HTMLDialogElement>("confirm");
const assign = byId<HTMLSelectElement>("assign");
const continuation = byId<HTMLFormElement>("continue-form");
const draft = continuation.querySelector("textarea")!;
const newForm = byId<HTMLFormElement>("new-form");
const newPrompt = newForm.querySelector("textarea")!;
const newProject = byId<HTMLSelectElement>("new-project");
const newEngine = byId<HTMLSelectElement>("new-engine");
const replyEngine = byId<HTMLSelectElement>("reply-engine");
const replySettings = byId<HTMLDetailsElement>("reply-settings");
const includeContext=byId<HTMLInputElement>("share-context");
const at=new Mentions(tool,notify,()=>{if(current)drawControls(current)});
at.connect(draft,"ask-once");
at.connect(newPrompt,"ask-new");
const assistantButton=replySettings.querySelector("summary")!;
const assistantMenu=byId("assistant-options");
function placeMenus(){
  if(!replySettings.open)return;
  const bar=replySettings.parentElement!.getBoundingClientRect();
  const menu=replySettings.querySelector<HTMLElement>(".reply-menu")!;
  const offset=assistantButton.getBoundingClientRect().left-bar.left;
  menu.style.left=Math.max(0,Math.min(bar.width-menu.offsetWidth,offset))+"px";
  menu.style.maxHeight=Math.max(100,bar.top-16)+"px";
}
assistantButton.addEventListener("click",event=>{if(replyEngine.disabled)event.preventDefault()});
assistantMenu.addEventListener("click",event=>{
  const engine=(event.target as Element).closest<HTMLButtonElement>("button")?.dataset.engine;
  if(!engine||replyEngine.disabled)return;
  if(engine!==replyEngine.value){
    replyEngine.value=engine;
    replyEngine.dispatchEvent(new Event("change",{bubbles:true}));
  }
  if(byId("route-tools").hidden){replySettings.open=false;draft.focus()}
  else placeMenus();
});
replySettings.addEventListener("keydown",event=>{
  if(replyEngine.disabled || !["ArrowUp","ArrowDown","Home","End"].includes(event.key))return;
  if(event.target!==assistantButton&&!assistantMenu.contains(event.target as Node))return;
  event.preventDefault();
  const options=[...assistantMenu.querySelectorAll("button")];
  const index=options.indexOf(event.target as HTMLButtonElement);
  replySettings.open=true;
  const next=event.key==="Home"?0:event.key==="End"?options.length-1:
    index<0?engineIds.indexOf(replyEngine.value as Engine):(index+(event.key==="ArrowUp"?-1:1)+options.length)%options.length;
  options[next]?.focus();
});
replySettings.addEventListener("toggle",()=>{
  if(replySettings.open){at.close();placeMenus()}
});
replySettings.addEventListener("focusout",event=>{
  if(event.relatedTarget && !replySettings.contains(event.relatedTarget as Node))replySettings.open=false;
});
listen(window,"resize",placeMenus);
function roomBusy(r?:Room){
  return r?.events?.find(e=>["queued","running"].includes(e.status));
}
const replyTarget = byId<HTMLSelectElement>("reply-target");
const folders = byId("new-folders");
const cwd = folders.querySelector("input")!;
let folderScope = "";
const progressView=new SessionProgress(()=>{if(current)drawControls(current)});
let documentScope: string | undefined;
const flow=new FlowEditor(e=>tool<Catalog>("app_list_models",{engine:e}),drawComposer);
const records=new TaskHistory(args=>tool<RecordPage>("app_task_records",args));


function drawComposer(){
  if(!data)return;
  at.sync(newPrompt,!flow.active);
  const hint=flow.active?"输入编排目标…":"输入任务，@ 助手一起完成…";
  if(newPrompt.placeholder!==hint)newPrompt.placeholder=hint;
  const pid=newProject.value;
  const origin=byId<HTMLSelectElement>("origin");
  if(flow.active){
    const key=pid+"/"+flow.first;
    const old=origin.dataset.key===key ? origin.value : "";
    origin.dataset.key=key;
    paint("origin",targetOptions(data,flow.first,pid));
    keepTarget(origin,old);
    origin.hidden=false;
    origin.title=origin.selectedOptions[0]?.text||"首步会话";
  }
  byId("single-target").querySelector<HTMLElement>(".options")!.hidden=false;
  const submit=byId<HTMLButtonElement>("start");
  const label=flow.active?"启动编排":"发送";
  submit.setAttribute("aria-label",label);
  submit.title=label+" · Enter";
  paint("start",html`${flow.active&&"启动编排"}${icon("up",18)}`);
  cwdButton.hidden=!!flow.origin;
  if(flow.origin)showCwd(false);

}
function showTrace(id:string){
  if(!id)return;
  traceRevision++;
  traceId=id;traceStamp="";traceInfo=undefined;
  paint("trace",html`<p class="empty">读取执行详情…</p>`);
  openDrawer("trace");
}
function updateTrace(){
  if(serviceOffline)return;
  const t=data?.tasks.find(t=>t.id===traceId);
  const family = new Set([t?.parent_task_id,...(traceInfo?.ancestry||[]).map(p=>p.id)]);
  const links=data?.tasks.filter(link=>link.parent_task_id===traceId || family.has(link.id))
    .map(link=>[link.id,link.title,link.status,link.updated_at]);
  const stamp=JSON.stringify([traceId,t?.status,t?.job_id,t?.updated_at,t?.active_step,links,!t&&data?.fetched_at]);
  if(traceStamp===stamp)return;
  traceStamp=stamp;
  const version=++traceRevision;
  void tool<Trace>("app_task_detail",{task_id:traceId}).then(info=>{
    if(version!==traceRevision||drawerTab!=="trace")return;
    traceInfo=info;
    const open=[...byId("trace").querySelectorAll<HTMLElement>("details[open]")].map(n=>n.dataset.attempt);
    paint("trace",traceView(info,data));
    byId("trace").querySelectorAll<HTMLDetailsElement>("details").forEach(n=>n.open=open.includes(n.dataset.attempt));
  }).catch(e=>{
    if(version!==traceRevision)return;
    traceStamp="";
    paint("trace",html`<p class="error">${message(e)}</p><button data-action="trace" data-id="${traceId}">重试</button>`);
  });
}
let replyIdentity = "";
const cwdButton = newForm.querySelector<HTMLButtonElement>('[data-action="cwd"]')!;
const maintenance = byId("maintenance");
const maintenanceButton = document.querySelector<HTMLButtonElement>('[data-action="maintenance"]')!;
const stream = byId("stream");
const reading=new ReadingPane();
// Embedded WebKit can defer ResizeObserver while the host is backgrounded.
// Keep the last reply in sight as the draft gains or loses a line.
draft.addEventListener("input",()=>reading.view.reflow());
const refreshButton = document.querySelector<HTMLButtonElement>('[data-action="refresh"]')!;
const pollButton = byId("poll");
const toast = byId("toast");
let toastTimer: number | undefined;
const pendingForks=new Set<string>();
function checkFork(job:JobStatus){
  if(!pendingForks.has(job.id) || (!job.resolved_session_id && isActive(job)))return;
  pendingForks.delete(job.id);
  if(job.resolved_session_id && (job.status==="done" || isActive(job)))notify("已在新会话中继续");
}

function notify(message: string) {
  window.clearTimeout(toastTimer);
  toast.textContent = message;
  toast.classList.add("visible");
  toast.showPopover?.();
  toastTimer = window.setTimeout(() => {
    toast.hidePopover?.();
    toast.classList.remove("visible");
  }, 3600);
}
function message(error: unknown) {
  return error instanceof Error ? error.message : String(error);
}
async function tool<T = unknown>(name: string, args: Record<string, unknown> = {}): Promise<T> {
  activeCalls++;
  const result = await app.callServerTool({name,arguments:args}).finally(()=>{activeCalls--});
  const body = result?.structuredContent as Record<string, unknown> | undefined;
  if (result?.isError || !body || body.ok === false) {
    const text = result?.content?.find(c => c.type === "text")?.text;
    throw new Error(String(body?.error || text || "未收到有效的工具结果"));
  }
  return body as T;
}

let activeCalls=0;
const hostColors = new Set<string>();
function applyTheme(ctx: Partial<NonNullable<ReturnType<App["getHostContext"]>>> | undefined) {
  // The host may change just the scheme. Old inline colors otherwise keep
  // overriding the new palette, leaving dark text on a dark background.
  if (ctx?.theme && ctx.theme!==document.documentElement.dataset.theme) {
    for (const key of hostColors) document.documentElement.style.removeProperty(key);
    hostColors.clear();
    applyDocumentTheme(ctx.theme);
  }
  const variables=ctx?.styles?.variables;
  if(variables){
    for(const key of Object.keys(variables))if(key.startsWith("--color-"))hostColors.add(key);
    applyHostStyleVariables(variables);
  }
}

function setEngine(select: HTMLSelectElement, engine: Engine) {
  if (select.value !== engine) select.value = engine;
  select.title=engines[engine];
  paint(select.id + "-icon", select===replyEngine
    ? html`${engineIcon(engine,18)}<span class="clip">${engines[engine]}</span>`
    : engineIcon(engine,18));
  if(select===replyEngine){
    for(const b of assistantMenu.querySelectorAll("button"))b.setAttribute("aria-pressed",String(b.dataset.engine===engine));
  }
  if (connected) setupChoices(select);
}

function originalChoice(c:Conversation,engine:Engine){
  if(c.poly){
    const latest=c.poly.events?.slice().reverse().find(e=>e.engine===engine&&!!e.job&&e.status==="done"&&
      (c.dest!==undefined?e.native===c.dest:engine!==c.engine||e.native===c.poly?.owner));
    return latest || (c.session?.engine===engine?c.session:undefined);
  }
  if(engine===c.engine)return c.job||c.session;
}
function setupChoices(select: HTMLSelectElement) {
  const form = select.form!;
  const engine = select.value as Engine;
  const original = form===continuation&&current ? originalChoice(current,engine) : undefined;
  const key = form === continuation ? current!.key : "new";
  if (form === continuation) replyIdentity = JSON.stringify([key, engine, original?.model, original?.reasoning_effort]);
  void configure(form, engine, key, () => tool<Catalog>("app_list_models", { engine }), original);
}

function projectFolders() {
  return data?.projects.find(p => p.id === newProject.value)?.cwds || [];
}

function syncFolders() {
  if (!data || !newProject.value) return;
  const key = JSON.stringify([newProject.value, projectFolders()]);
  if (key === folderScope) return;
  if (folderScope && JSON.parse(folderScope)[0] !== newProject.value) {
    setDirectories(folders, [], projectFolders());
    showCwd(false);
  } else {
    const typed = cwd.value;
    setDirectories(folders, directories(folders, false), projectFolders());
    cwd.value = typed;
    if (byId("cwd-field").hidden) showCwd(false);
  }
  folderScope = key;
}

async function editFolders(action: string, id: string, button: HTMLButtonElement) {
  const editor = button.closest<HTMLElement>(".folders")!;
  let paths = directories(editor);
  if (action === "pick") {
    const scope = folderScope;
    button.disabled = true;
    try {
      const result = await tool<{ directories: string[] }>("app_pick_folders");
      if (!editor.isConnected || (editor === folders && scope !== folderScope) || !result.directories.length) return;
      paths = [...directories(editor), ...result.directories];
    } finally { button.disabled = false; }
  } else if (action === "remove-folder") {
    paths.splice(Number(id), 1);
  } else if (action === "primary-folder") {
    paths.unshift(...paths.splice(Number(id), 1));
  } else if (action === "suggest") {
    paths.push(id);
  }
  setDirectories(editor, paths, editor === folders ? projectFolders() : []);
  editor.querySelector("input")!.focus();
}

function updateSelect(select: HTMLSelectElement, value: string) {
  if (!data) return;
  // Legacy sessions can belong to a parent space. Don't imply they have been reassigned.
  const group = select === assign && value !== targetProject(data.projects, value);
  const placeholder = group && html`<option value="" disabled>选择所属项目</option>`;
  paint(select.id, html`${placeholder}${projectOptions(data.projects)}`);
  if (group) value = "";
  if (select.value !== value) select.value = value;
}

function showCwd(open: boolean) {
  byId("cwd-field").hidden = !open;
  cwdButton.setAttribute("aria-expanded", String(open));
  const paths = directories(folders);
  const primary = paths[0] || projectFolders()[0];
  const label = primary ? (primary.split("/").pop() || "/") + (paths.length > 1 ? ` +${paths.length - 1}` : "") : "选择工作目录";
  byId("cwd-label").textContent = open ? "收起工作目录" : label;
  cwdButton.setAttribute("aria-label",open?"收起工作目录":"工作目录，"+label);
  cwdButton.title = paths.length ? paths.join("\n") : primary || "选择工作目录";
  if (open) folders.querySelector("button")?.focus();
}

function showMaintenance(open: boolean) {
  maintenance.hidden = !open;
  maintenanceButton.setAttribute("aria-expanded", String(open));
  if (open) maintenance.querySelector("button")?.focus();
}

function toggle(set: Set<string>, id: string) {
  if (set.has(id)) set.delete(id);
  else set.add(id);
}

function updateMenuAccess(){
  const selected=byId("tree").querySelector<HTMLButtonElement>('.session[aria-current="true"]');
  const onRail=!byId("sidebar").hidden && !!selected && selected.dataset.id===current?.key;
  const more=byId("more-session");
  more.hidden=!current || !!current.parent || replyEngine.value!==current.engine || onRail;
  if(current)more.title=titleFor(current)+" · 会话操作";
  sessionMenu.refresh();
}
function sidebar(open: boolean, fromToggle=false) {
  const trigger=byId("toggle");
  if (narrow.matches) mobileOpen = open;
  else desktopCollapsed = !open;
  byId("sidebar").hidden = !open;
  trigger.hidden=open;
  sessionMenu.close();
  updateMenuAccess();
  if (!open) showMaintenance(false);
  trigger.setAttribute("aria-expanded", String(open));
  byId("shade").hidden = !(narrow.matches && open);
  byId("main").inert = narrow.matches && open;
  if(current)reading.view.reflow();
  if (open && fromToggle) byId("collapse-sidebar").focus({preventScroll:true});
  else if (open && narrow.matches && !byId("sidebar").contains(document.activeElement)) search.focus();
}
function closeMobile() {
  if (mobileOpen) {
    sidebar(false);
    byId("toggle").focus();
  }
}
listen(narrow,"change", () => {
  const browsing=byId("sidebar").contains(document.activeElement);
  mobileOpen = false;
  sidebar(browsing || (!narrow.matches && !desktopCollapsed));
});
byId("shade").addEventListener("click", closeMobile);

const sessionTree=new SessionTree();
function drawTree() {
  paint("engines", filters(state.engineFilter, data));
  byId("active").setAttribute("aria-pressed", String(state.activeOnly && !state.pinnedOnly));
  byId<HTMLButtonElement>("active").disabled = state.pinnedOnly;
  const pin = byId("pinned-only");
  pin.hidden = !state.pinnedOnly && !data?.session_page?.pinned;
  pin.setAttribute("aria-pressed", String(state.pinnedOnly));
  pin.title = state.pinnedOnly ? "取消只看置顶" : "只看置顶";
  const session=current?.session;
  if (data) sessionTree.render(data, state, current?.parent?current.key:session?.derived_from && !data.sessions.some(s=>s.key===session.key)
    ? session.derived_from : session?.key);
  updateMenuAccess();
  const eng=state.engineFilter;
  const filter=byId("session-filters");
  filter.classList.toggle("filtered",eng!=="all" || state.pinnedOnly || !state.activeOnly);
  filter.title = ["筛选会话",eng==="all"?"":engines[eng],state.pinnedOnly?"只看置顶":state.activeOnly?"仅活跃":""].filter(Boolean).join(" · ");
}

function drawDrawer() {
  if (!data) return;
  const { projects } = data;
  const selected = documentScope ?? state.activeProjectOrSpaceId;
  byId("running-count").textContent=String(data.counts.running_tasks??"–");
  byId("ended-count").textContent=String(data.counts.ended_today??"–");
  if(!drawerTab)return;
  byId("drawer-title").textContent=drawerTab==="records"?"执行记录":"项目交接单";
  byId("drawer-scope").textContent="";
  byId("documents").hidden = drawerTab !== "handoff";
  byId("records").hidden = drawerTab !== "records";
  byId("trace").hidden=drawerTab!=="trace";
  if(drawerTab==="trace"){
    byId("drawer-title").textContent="执行详情";
    byId("drawer-scope").textContent="";
    updateTrace();
  }else if(drawerTab==="records"){
    records.show(data);
  }else if(drawerTab==="handoff"){
    byId("drawer-scope").textContent = projects.find(p=>p.id===selected)?.name || (selected==="all"?"所有":"未归类");
    paint("documents", displayedScope === selected ? documents(data, selected)
      : html`<p class="empty">${fetchError || "正在读取交接单…"}</p>`);
  }
}
function openDrawer(tab: "records" | "handoff" | "trace") {
  if(drawerTab==="records" && tab!=="records")records.leave();
  drawerTab = tab;
  drawDrawer();
  if (!drawer.open) drawer.showModal();
  byId(tab === "handoff" ? "documents" : tab).scrollTop = 0;
}
function closeDrawer() {
  if(drawerTab==="records")records.leave();
  drawerTab = undefined;
  documentScope=undefined;
  drawer.close();
}

function syncComposerScope() {
  const projects = data?.projects || [];
  if(current)return;
  updateSelect(newProject,targetProject(projects,state.activeProjectOrSpaceId));
  syncFolders();
  drawComposer();
}

function setScope(id: string) {
  const changed = state.activeProjectOrSpaceId !== id;
  state.activeProjectOrSpaceId = id;
  if (changed) {
    const parent = data?.projects.find(p => p.id === id)?.parent_id;
    if (parent) state.expanded.add(parent);
  }
  syncComposerScope();
  drawDrawer();
  drawTree();
  // All project rows and targets are already available. Only the document
  // drawer needs a project-specific read on a scope change.
  if (changed && drawerTab==="handoff" && !documentScope) void refresh();
}

function drawPoll() {
  pollButton.setAttribute("aria-pressed", String(auto));
  pollButton.title = auto ? "暂停自动同步" : "开启自动同步";
}
function schedulePoll() {
  window.clearTimeout(pollTimer);
  if (!auto || !connected || serviceOffline || document.hidden) return;
  const busy = data?.counts.active_jobs || data?.counts.running_sessions || (current && activeJob(current));
  pollTimer = window.setTimeout(() => refresh(true), busy ? 3000 : 10000);
}

function showNotice() {
  const errors = engineIds.filter(e => data?.engine_errors?.[e]);
  const warning = errors.length ? html`<span title="${errors.map(e => data?.engine_errors?.[e]).join("\n")}">
    ${errors.map(e => engines[e]).join("、")} 会话读取失败</span>` : "";
  paint("notice", html`${fetchError ? html`<span class="clip" title="${fetchError}">${fetchError}</span><button data-action="refresh">重试</button>` : warning}`);
}

function drawDashboard(d: Dashboard) {
  data = d;
  indexSessions(d.sessions);
  if(pendingForks.size)d.jobs.forEach(checkFork);
  const fetched = new Date(d.fetched_at);
  const time = Number.isFinite(fetched.getTime()) ? fetched.toLocaleTimeString("zh-CN", { hour12: false }) : d.fetched_at;
  refreshButton.title = time ? `手动刷新 · 上次同步 ${time}` : "手动刷新";
  const scope = state.activeProjectOrSpaceId;
  if (revealScope) {
    const parent = d.projects.find(p => p.id === scope)?.parent_id;
    if (parent) state.expanded.add(parent);
    revealScope = false;
  }
  if (revealMatches) {
    state.expanded = new Set(beforeSearch);
    const hits = new Set([...d.sessions.map(s => s.project_id), ...(d.matched_projects || [])]);
    for (const id of hits) {
      const p = d.projects.find(item => item.id === id);
      state.expanded.add(p?.id ?? UNASSIGNED);
      if (p?.parent_id) state.expanded.add(p.parent_id);
    }
    revealMatches = false;
  }
  if (scope !== "all" && scope !== UNASSIGNED && !d.projects.some(p => p.id === scope)) {
    if(initialScope===scope){
      initialScope=initialTab=undefined;
      initialSessions=false;
      notify("找不到指定项目，请重新选择");
    }
    state.activeProjectOrSpaceId=!current && d.projects.some(p=>p.id===ROOT)?ROOT:UNASSIGNED;
  }
  // Another host can turn the selected thread into a Poly conversation.
  // Keep typed text and the intended recipient while adopting the new timeline.
  const c=current;
  if(c?.session&&!c.job&&!pending.has(replyKey(c))){
    const key=c.session.key;
    const latest=d.sessions.find(s=>s.key===key);
    if(c.parent){
      const parent=d.sessions.find(s=>s.key===c.parent?.key);
      if(parent?.poly&&(parent.poly.version>=(c.parent.poly?.version||0)))c.parent=parent;
    }else if(latest?.poly){
      c.session=latest;
      if(!c.poly){
        c.poly=latest.poly;
        c.detail=undefined;
        void loadConversation();
      }
    }else if(!c.poly&&!draft.value&&replyEngine.value===c.engine){
      const parent=d.sessions.find(s=>s.poly?.members.some(m=>m.key===key));
      if(parent){
        c.parent=parent;
        c.key="native/"+key;
        state.polyOpen!.add(parent.key);
      }
    }
  }
  drawTree();
  syncComposerScope();
  drawDrawer();
  for (const node of document.querySelectorAll<HTMLButtonElement>("[data-ready]")) node.disabled = false;
  if (current) drawControls(current);
  if (initialTab) {
    if(initialTab==="records")records.reset(initialScope||"all");
    openDrawer(initialTab);
    initialTab = undefined;
  }
  if(initialSessions && narrow.matches && !current && !drawer.open && !modal.open)sidebar(true);
  if(initialScope && !drawer.open && !current && !byId("sidebar").hidden){
    const selected=[...byId("tree").querySelectorAll<HTMLElement>(".project-link")].find(el=>el.dataset.id===initialScope);
    selected?.scrollIntoView?.({block:"nearest"});
  }
  initialSessions=false;
  initialScope=undefined;
}

// Every snapshot covers all projects. Only the handoff document follows the selection.
async function refresh(withDetail = false) {
  if (!connected || serviceOffline) return;
  window.clearTimeout(pollTimer);
  const version = ++dashboardVersion;
  const scope = drawerTab==="handoff" || initialTab==="handoff" ? documentScope ?? state.activeProjectOrSpaceId : "";
  refreshButton.setAttribute("aria-busy", "true");
  const details = withDetail ? loadConversation() : undefined;
  try {
    const d = await tool<Dashboard>("app_get_dashboard", {
      project_id: "all", handoff_project_id: scope||undefined, all_task_engines: true,
      engine: state.engineFilter, query: state.query, limit: sessionLimit, include_pings: state.includePings,
      pinned_only: state.pinnedOnly,
    });
    if (version !== dashboardVersion) return;
    displayedScope = scope;
    fetchError = "";
    drawDashboard(d);
    if(version===dashboardVersion){
      displayedVersion=version;
      finishSearch();
    }
    await details;
    if(version===dashboardVersion)checkUpdate((d as Dashboard&{sidebarRelease?:Build}).sidebarRelease);
  } catch (err) {
    if (version === dashboardVersion) {
      pendingResult=undefined;
      fetchError = `刷新失败 · ${message(err)}`;
      if (!data) paint("tree", html`<button data-action="refresh">重新读取</button>`);
      if (drawerTab === "handoff" && displayedScope !== scope) drawDrawer();
    }
  } finally {
    if (version === dashboardVersion) {
      refreshButton.setAttribute("aria-busy", "false");
      showNotice();
      schedulePoll();
    }
  }
}

function filterTree(engine: TreeState["engineFilter"], query: string) {
  window.clearTimeout(searchTimer);
  sessionLimit = sessionPageSize;
  state.engineFilter = engine;
  state.query = query;
  if (query || engine !== "all" || state.pinnedOnly) {
    if(!beforeSearch){
      activeBeforeSearch=state.activeOnly;
      state.activeOnly=false;
      beforeSearch=new Set(state.expanded);
    }
    revealMatches = true;
  } else if (beforeSearch) {
    state.activeOnly=activeBeforeSearch;
    state.history.clear();
    state.expanded = beforeSearch;
    beforeSearch = undefined;
    revealMatches = false;
  }
  paint("engines", filters(engine, data));
  byId("tree").scrollTop = 0;
  void refresh();
}

// The textarea is shared by all conversations. Reserve the destination,
// including a linked parent's native view, only until its receipt arrives.
function replyKey(c:Conversation) {
  return "reply:"+(c.parent?.key||c.poly?.root||c.session?.key||c.key);
}
let current: Conversation | undefined;
attachReferences(app,tool,()=>current?.job?.cwd||current?.session?.cwd||current?.detail?.session.cwd,notify);
const studio = new Studio({
  tool,refresh:()=>refresh(true),notice:notify,trace:showTrace,
  async visit(key){
    const session=data?.sessions.find(s=>s.key===key);
    if(session){openSession(session);return}
    const engine=engineIds.find(id=>key.startsWith(id+":"));
    if(!engine)return;
    const from=current;
    const detail=await tool<Detail>("app_get_session_detail",{engine,session_id:key.slice(engine.length+1),turns:16});
    if(current===from && detail.session.key===key)openSession(detail.session,detail);
  },
  async job(id){
    const from=current;
    const {job}=await tool<{job:Job}>("app_job_status",{job_id:id});
    if(from===current)openJob(job);
  }
});
const sessionMenu = new SessionMenu<Conversation>(button=>{
  const key=button.dataset.id;
  const row=key && data?.sessions.find(s=>s.key===key);
  // The menu belongs to the clicked row, even when another thread is open.
  const item:Conversation|undefined=!key || current?.key===key ? current :
    row ? {key:row.key,engine:row.engine,session:row} : undefined;
  if(!item)return;
  const session=item.session;
  byId("assignment").hidden=!sessionId(item);
  if(!assign.disabled)updateSelect(assign,conversationScope(item));
  byId("pin-session").hidden=byId("rename-session").hidden=!session;
  byId("pin-session").querySelector("span")!.textContent=session?.pinned?"取消置顶":"置顶";
  byId("session-options").querySelector<HTMLButtonElement>('[data-action="inject"]')!.hidden=!item.detail || !canInject();
  byId("quick-new").hidden=!byId("sidebar").hidden;
  byId("session-options").setAttribute("aria-label",titleFor(item)+" · 会话操作");
  return item;
});
let detailVersion = 0;
const drafts = new Map<string,Draft>(restore?.drafts);

function titleFor(c: Conversation) {
  return c.session?.title || (c.job && promptText(c.job.prompt).split("\n")[0].slice(0, 72)) || "执行日志";
}
function conversationScope(c: Conversation) {
  const id = c.session?.project_id || c.job?.project_id;
  return id && data?.projects.some(p => p.id === id) ? id : UNASSIGNED;
}
function sessionId(c: Conversation) {
  if(c.followHandoff && c.engine==="agy" && c.job?.session_id)return c.job.session_id;
  return c.job?.resolved_session_id || c.job?.session_id || c.session?.id || "";
}
function activeJob(c: Conversation) {
  if(c.poly){
    const e=roomBusy(c.poly);
    return e?.job?{id:e.job,status:e.status,engine:e.engine,prompt:e.prompt,created_at:""}:undefined;
  }
  if (c.job && isActive(c.job)) return c.job;
  if (c.continuation && isActive(c.continuation)) return c.continuation;
  const sid = sessionId(c);
  if (!sid) return;
  const live=c.detail?.jobs.find(isActive);
  if(live)return live;
  // A fresher session response can close a job while the sidebar snapshot
  // still lists it as running. Do not bring back its Stop button.
  const finished=(id:string)=>c.detail?.jobs.some(j=>j.id===id&&!isActive(j));
  const listed=data?.jobs.find(j=>j.engine===c.engine && isActive(j) &&
    (j.session_id===sid || j.resolved_session_id===sid) && !finished(j.id));
  if(listed)return listed;
  const active=c.session?.active_job;
  if(active&&isActive(active)&&!finished(active.id))return active;
}

function canInject() {
  const ctx = app.getHostContext();
  // Antigravity exposes updateModelContext in conversation surfaces. Respect explicit global entrypoints too.
  const entry = ctx?.entrypoint as { type?: string } | string | undefined;
  return Boolean(app.getHostCapabilities()?.updateModelContext) &&
    (typeof entry === "string" ? entry : entry?.type) !== "global";
}

function drawControls(c: Conversation) {
  const sid = sessionId(c);
  const job = activeJob(c);
  // Detail and dashboard responses may complete in either order. Update the
  // indicator and the stop control together from the same job snapshot.
  const links=progressLinks(c.detail,c.job);
  const covered=progressView.render(c.session?.key||c.key,links,c.job?.task_id,job);
  paint("run-status",c.poly||covered?html``:runStatus(c.job||job,c.session));
  const timer=byId(covered?"session-route":"run-status").querySelector<HTMLElement>("time:empty");
  if(timer)tickTimer(timer);
  const stop = byId<HTMLButtonElement>("stop");
  const send = byId<HTMLButtonElement>("send");
  stop.hidden = !job;
  stop.dataset.id = job?.id || "";
  const engine = replyEngine.value as Engine;
  const transfer=engine!==c.engine;
  const room=c.poly;
  const withTeam=!!sid&&!c.parent&&mentions(draft.value).length>0;
  const enhanced=!!sid && !c.parent && (!!room||transfer||withTeam||(!c.session?.is_sidecar && c.session?.session_kind!=="feishu"));
  const busy=roomBusy(room);
  byId("route-tools").hidden=!enhanced;
  at.sync(draft,!!sid&&!c.parent);
  replyEngine.disabled=!!c.parent;
  assistantButton.tabIndex=c.parent?-1:0;
  assistantButton.setAttribute("aria-disabled",String(!!c.parent));
  assistantButton.setAttribute("aria-label",c.parent?engines[engine]:"选择助手和会话，当前为 "+engines[engine]);
  assistantButton.title=engines[engine];
  if(c.parent)replySettings.open=false;
  if(!enhanced)replySettings.classList.remove("custom");
  byId("back-poly").hidden=!c.parent;
  updateMenuAccess();
  continuation.querySelector<HTMLElement>(".options")!.hidden=false;
  const pid=conversationScope(c);
  if(data&&enhanced){
    const root=room?.root||c.engine+":"+sid;
    targetPicker(data,room,root,pid,engine,c.dest,c.detail?.turns,withTeam);
    const share=!!room||transfer||withTeam||replyTarget.value!==root;
    includeContext.parentElement!.hidden=!share;
    if(!share){byId("shared-preview").hidden=true;replySettings.classList.remove("custom")}
    placeMenus();
  }
  renderReturn(links,c.engine+":"+sid,pid);
  const placeholder=c.parent?"继续这个原生会话…":sid?"输入下一步指令，@ 助手一起完成…":"输入下一步指令…";
  if(draft.placeholder!==placeholder)draft.placeholder=placeholder;
  const sending=pending.has(replyKey(c));
  if(sending)continuation.setAttribute("aria-busy","true");
  else continuation.removeAttribute("aria-busy");
  send.disabled=sending||assign.disabled||!!busy||!!job||!!(room&&!room.events)||(!sid&&transfer);
  send.title=sending?"正在发送":assign.disabled?"正在更新所属项目":send.disabled?"等待当前会话就绪":"";
  const label=withTeam?"由 "+engines[engine]+" 编排并汇总":sid?"发送":"执行";
  send.setAttribute("aria-label",sending?"正在发送":label);
  if(!send.disabled)send.title=label+" · Enter 发送，Shift + Enter 换行";
  paint("send", html`${icon("up",18)}`);
}

function terminal(id: string, text: string) {
  const el = byId(id);
  if (el.textContent === text) return;
  const atEnd = el.scrollTop + el.clientHeight >= el.scrollHeight - 8;
  el.textContent = text;
  if (atEnd) el.scrollTop = el.scrollHeight;
}

function drawConversation(c: Conversation, first = false, expanding = false) {
  const { detail, job, session } = c;
  const atEnd = first || (!expanding && reading.view.atEnd);
  const title = titleFor(c);
  byId("conversation").setAttribute("aria-label",title);
  drawControls(c);
  syncComposerScope();
  reading.render(detail,job,c.continuation,first,atEnd,expanding);
  studio.render(!job?detail:undefined,c.turnCount||16,c.engine);
  const source = originalChoice(c,c.engine);
  if (replyEngine.value === c.engine && replyIdentity !== JSON.stringify([c.key, c.engine, source?.model, source?.reasoning_effort])) {
    setupChoices(replyEngine);
  }
  const jobs = job ? [] : detail?.jobs || [];
  const last=job || jobs[0];
  const showLog = !c.poly && last?.status==="failed" && (!!job || !last.fork_job_id);
  byId("log-block").hidden = !showLog;
  terminal("log", showLog ? (job ? job.log_tail : detail?.log_tail) || "暂无日志" : "");
  paint("result", job ? jobResult(job) : html``);
  paint("fork-links",last?.fork_job_id?forkLink(last,job?"":last.prompt):html``);
  const history=jobs.filter(j=>j.status==="failed" && !(j===last && j.fork_job_id));
  byId("history").hidden=!history.length;
  byId("history-label").textContent=history.some(j=>j.fork_job_id)?"历史记录":"失败记录";
  paint("runs",jobLinks(history));
  if(c.poly){
    roomNotice(c.poly);
  }else if(last?.writer_conflict && last.can_fork && !last.fork_job_id){
    paint("detail-error",html`<span>${last.error}</span>
      <button data-action="fork-codex" data-id="${last.id}">在新会话继续</button>`);
  }else if (!job && !last?.fork_job_id && (detail?.session ?? session)?.live_state === "attention") {
    paint("detail-error",html`<span>上次派发失败 · ${(detail?.session ?? session)?.live_detail || "后台执行异常"}</span>`);
  } else if (detail || job) {
    paint("detail-error",html``);
  }
  const restored=!job&&reading.view.restore(c.key,detail);
  if (!restored&&atEnd) stream.scrollTop = stream.scrollHeight;
  reading.view.sync();
}

function roomNotice(room:Room) {
  paint("detail-error",room.missing?.length?html`部分原生会话暂未同步，已保留历史记录`:html``);
}

function readFailure(c:Conversation,err:unknown){
  // The worker can announce a thread before the session index is updated.
  // Allow a few regular polls to pick it up. Surface all other errors.
  const job=c.job;
  if(!c.detail && job?.status==="running" && !job.session_id && job.resolved_session_id &&
     Date.now()-Date.parse(job.started_at)<15000 && message(err)===`未找到 ${c.engine} 会话：${job.resolved_session_id}`)return;
  // Keep the last good transcript on intermittent errors. On first load,
  // remove the loading text as soon as the request has actually failed.
  if(!c.detail&&!c.job){
    reading.clear();
    reading.view.sync();
  }
  paint("detail-error",html`<span>${message(err)}</span>
    <button data-action="refresh" aria-label="重新读取会话">重新读取</button>`);
}

async function loadConversation(expand=false, loadedJob?:Job) {
  const c = current;
  if (!c || c.expanding) return;
  if(c.poly&&c.session){
    const limit=Math.min(200,(c.turnCount||36)+(expand?36:0));
    if(expand){
      if(!c.detail?.turn_page?.more||limit<=(c.turnCount||36))return;
      c.expanding=true;
      reading.busy(true);
    }
    const version=++detailVersion;
    try{
      const known=!expand && c.detail?.poly===c.poly ? c.detail.polyRevision : undefined;
      const reply=await tool<RoomResponse>("app_poly_detail",{root:c.poly.root,limit,known_revision:known});
      if(version!==detailVersion||c!==current)return;
      if(reply.unchanged){
        if(!known||reply.revision!==known||reply.root!==c.poly.root||c.detail?.poly!==c.poly)
          throw new Error("会话版本已变化，请重新打开");
        roomNotice(c.poly);
        drawControls(c);
        return;
      }
      const {poly}=reply;
      if(poly?.root!==c.poly.root||!Array.isArray(poly.events))throw new Error("会话内容暂不可用，请重试");
      const same=!reply.revision&&!expand&&JSON.stringify(c.poly)===JSON.stringify(poly);
      const changeEngine=owner(poly)!==c.engine;
      const follow=replyEngine.value===c.engine&&c.dest===undefined&&!draft.value;
      c.engine=owner(poly);
      c.session.poly=c.poly=poly;
      c.turnCount=limit;
      if(changeEngine&&follow)setEngine(replyEngine,c.engine);
      if(!same||!c.detail){
        c.detail={session:c.session,poly,polyRevision:reply.revision,task_links:poly.task_links,turns:[],jobs:[],live_activity:{},log_tail:"",
           turn_page:{more:!!poly.more&&limit<200,limited:!!poly.more&&limit>=200}};
        drawConversation(c,false,expand);
      }else {
        roomNotice(poly);
        drawControls(c);
      }
    }catch(err){
      if(c===current&&version===detailVersion)readFailure(c,err);
    }finally{
      if(expand){
        c.expanding=false;
        if(c===current)reading.busy(false);
      }
    }
    return;
  }
  const count=c.turnCount||16;
  const requested=expand?Math.min(60,Math.max(count,c.detail?.turns.length||0)+16):count;
  if(expand){
    if(c.job || !c.detail?.turn_page?.more || requested<=count)return;
    c.expanding=true;
    reading.busy(true);
  }
  const version = ++detailVersion;
  const pollJob=async (previous:Job)=>{
    const {job}=await tool<{job:Job}>("app_job_status",{job_id:previous.id,tail_lines:120});
    if(version!==detailVersion)return;
    if(job.id!==previous.id||job.engine!==c.engine)throw new Error("执行记录已变化，请重新打开");
    if(sessionId(c)!==sessionId({...c,job,session:undefined})){
      c.detail=c.session=undefined;
    }
    c.job=job;
    checkFork(job);
    return job;
  };
  try {
    if (c.job && c.job!==loadedJob) {
      const job=await pollJob(c.job);
      if(!job)return;
      // Commit the final answer with its native transcript in one paint.
      if(!c.followResult||job.status!=="done"||!c.detail)drawConversation(c);
    }
    const sid = sessionId(c);
    if (sid) {
      const previous=c.detail;
      const value=await tool<WireDetail>("app_get_session_detail",{
        engine:c.engine, session_id:sid, turns:requested,
        known_revision:expand?undefined:previous?.revision,
      });
      if (version !== detailVersion) return;
      const detail=resolveDetail(value,c.engine,sid,previous);
      // Completion can fall between the two reads. Reconcile just this
      // boundary, without a second dashboard read or retrying a dispatch.
      if(c.job&&isActive(c.job)&&detail.jobs.some(j=>j.id===c.job?.id&&!isActive(j))){
        if(!await pollJob(c.job))return;
        if(sessionId(c)!==sid){drawConversation(c);return}
      }
      const previousScope = conversationScope(c);
      c.turnCount=requested;
      c.detail = detail;
      c.session = detail.session;
      if(c.followResult && c.job?.status==="done" && !drawer.open && !modal.open && !drafts.has(detail.session.key) &&
         c.dest===undefined && replyEngine.value===c.engine &&
         detail.turns.at(-1)?.role==="assistant" && !!c.job.output?.trim() && detail.turns.at(-1)?.text.trim()===c.job.output.trim()){
        if(!c.job.task_id && newJobPage(detail,c.job) &&
           !data?.sessions.some(s=>s.poly?.members.some(m=>m.key===detail.session.key))){
          // Same recipient, same text. Keep the mounted page and the live
          // composer, including the user's selection and unsent follow-up.
          drafts.delete(c.key);
          c.key=detail.session.key;
          c.job=undefined;
          c.followResult=false;
        }else if(!draft.value){
          openSession(detail.session,detail);
          return;
        }
      }
      if(c.followHandoff && c.job && !drawer.open && !modal.open && !draft.value && replyEngine.value===c.engine &&
         c.job.status!=="failed" && c.job.status!=="cancelled" &&
         progressLinks(detail).some(link=>link.id===c.job?.task_id && link.owner===detail.session.key)){
        progressView.select(detail.session.key,c.job.task_id);
        openSession(detail.session,detail);
        return;
      }
      let failedRun: JobSummary | undefined;
      if (c.continuation) {
        const run = detail.jobs.find(j => j.id === c.continuation?.id);
        if (run && run.status === "failed" && !run.fork_job_id) {
          failedRun = run;
          c.continuation = undefined;
          notify(`派发失败：${run.error || "后台执行异常"}`);
          if (!draft.value && run.prompt) {
            draft.value = promptText(run.prompt);
            drafts.set(c.key, { text: draft.value, engine: replyEngine.value as Engine });
          }
        } else {
          c.continuation = run && isActive(run) ? run : undefined;
        }
      }
      // Only follow a reclassification if the user is still browsing this session's scope.
      if (!assign.disabled && state.activeProjectOrSpaceId === previousScope && conversationScope(c) !== previousScope) {
        setScope(conversationScope(c));
      }
      drawConversation(c,false,expand);
      drawTree();
      if (failedRun && !failedRun.writer_conflict) {
        paint("detail-error",html`<span>上次派发失败 · ${failedRun.error || "后台执行异常"}</span>`);
      }
    } else if (c.session?.live_state !== "attention") {
      paint("detail-error",html``);
    }
  } catch (err) {
    if (version === detailVersion && c === current) {
      if(c.followResult&&c.job?.status==="done")drawConversation(c);
      readFailure(c,err);
    }
  } finally {
    if(expand){
      c.expanding=false;
      if(c===current)reading.busy(false);
    }
  }
}

function switchView(c?: Conversation) {
  if (current) {
    if(!current.job)reading.view.leave(current.key,current.detail,current.turnCount);
    if (draft.value || !includeContext.checked || current.dest!==undefined || replyEngine.value!==current.engine)
      drafts.set(current.key,{text:draft.value,engine:replyEngine.value as Engine,dest:current.dest,share:includeContext.checked,
        range:[draft.selectionStart,draft.selectionEnd],scroll:draft.scrollTop});
    else drafts.delete(current.key);
  }
  detailVersion++;
  studio.leave();
  at.close();
  current = c;
  closeDrawer();
  closeMobile();
  byId("new-task").hidden = !!c;
  byId("conversation").hidden = !c;
  sessionMenu.close();
  if (!c){reading.clear();return}
  replySettings.open=false;
  at.close();
  const saved = drafts.get(c.key);
  if(!c.job&&!c.detail)c.turnCount=reading.view.limit(c.key);
  c.dest=saved?.dest;
  includeContext.checked=saved?.share??true;
  draft.value = saved?.text ?? "";
  setEngine(replyEngine, saved?.engine ?? c.engine);
  paint("detail-error",html``);
  byId<HTMLDetailsElement>("history").open = false;
  byId<HTMLDetailsElement>("log-block").open = false;
  terminal("log", "");
  setScope(conversationScope(c));
  drawConversation(c, true);
  if(saved?.range)draft.setSelectionRange(...saved.range);
  draft.scrollTop=saved?.scroll||0;
  stream.focus({ preventScroll: true });
  // app_job_status already returned the complete record for a direct open.
  // Dispatch responses still need their first job poll.
  if(!c.detail) void loadConversation(false,c.job?.log_tail!==undefined?c.job:undefined);
}

async function followRouteSession(key:string){
  const origin=current;
  const route=progressView.selected;
  const engine=engineIds.find(name=>key.startsWith(name+":"));
  if(!origin || !route || !engine || !progressView.has(key))return;
  const parent=origin.parent;
  if(parent?.key===key){
    progressView.select(key,route);
    openSession(parent);
    return;
  }
  const sid=key.slice(engine.length+1);
  const value=await tool<WireDetail>("app_get_session_detail",{engine,session_id:sid,turns:16});
  if(origin!==current || drawer.open || modal.open || progressView.selected!==route || !progressView.has(key))return;
  const detail=resolveDetail(value,engine,sid);
  if(!progressLinks(detail).some(l=>l.id===route && matchesRoute(l,key)))
    throw new Error("关联会话已变化，请打开步骤记录查看");
  progressView.select(detail.session.key,route);
  openSession(detail.session,detail);
}

async function followSession(key:string) {
  const engine=engineIds.find(id=>key.startsWith(id+":"));
  if(!engine)return;
  const sid=key.slice(engine.length+1);
  const revision=traceRevision;
  const detail=await tool<Detail>("app_get_session_detail",{engine,session_id:sid,turns:16});
  if(revision!==traceRevision || drawerTab!=="trace" || modal.open)return;
  if(detail.session.engine!==engine || detail.session.id!==sid)throw new Error("会话已变化，请刷新后重试");
  openSession(detail.session,detail);
}
function openSession(session: Session, detail?:Detail) {
  const root=data?.sessions.find(s=>s.poly?.members.some(m=>m.key===session.key)) || (session.poly?session:undefined);
  if(root&&root.key!==session.key){
    state.polyOpen!.add(root.key);
    switchView({key:"native/"+session.key,engine:session.engine,session,detail,parent:root});
    drawDrawer();
    return;
  }
  if(root?.poly)session=root;
  switchView({ key:session.key, engine:session.poly?owner(session.poly):session.engine,session,
    detail:session.poly?undefined:detail,poly:session.poly });
  drawDrawer();
}
function openJob(job: Job,followHandoff=false,followResult=false) {
  if (data) {
    data.jobs = [job, ...data.jobs.filter(j => j.id !== job.id)];
  }
  switchView({ key: job.id, engine: job.engine, job,followHandoff,followResult });
  drawDrawer();
}
function newTask(id?: string, focus = true) {
  switchView();
  if(focus&&!newPrompt.value && flow.active)flow.setMode(false);
  const scope = id || state.activeProjectOrSpaceId;
  const target = data ? targetProject(data.projects, scope) : scope;
  if (id) state.expanded.add(target);
  if (state.engineFilter !== "all") setEngine(newEngine, state.engineFilter);
  setScope(target);
  if (focus) newPrompt.focus();
}

async function inject() {
  const session = current?.detail;
  if (!session || !canInject()) return;
  const s = session.session;
  const turns = session.poly ? (session.poly.events||[]).filter(e=>e.status==="done").slice(-2)
    .map(e=>"[user] "+e.prompt+"\n["+engines[e.engine]+"] "+e.reply).join("\n") : session.turns.slice(-4).map(t => `[${t.role}] ${t.text}`).join("\n");
  const res = await app.updateModelContext({
    content: [{
      type: "text",
      text: `来自 ${engines[s.engine]} 会话「${s.title}」(${s.short_id})，目录 ${s.cwd || "默认"}\n${turns}`,
      _meta: { "com.google.antigravity/ui": { label: `${engines[s.engine]} · ${s.title.slice(0, 24)}` } },
    }],
  });
  notify(res && "isError" in res && res.isError ? "当前对话无法接收上下文" : "已注入当前对话");
}

async function openFile() {
  const path = data?.handoff.path;
  if (!path || displayedScope !== (documentScope ?? state.activeProjectOrSpaceId)) return;
  try {
    if (!path.startsWith("/") || path.startsWith("//")) throw new Error();
    const uri = "file://" + path.split("/").map(encodeURIComponent).join("/");
    const res = await app.request(
      { method: "com.google.antigravity/toggle-aux-pane", params: { tabType: "fileView", uri } },
      z.object({ isError: z.boolean().optional() }).passthrough()
    );
    if (res?.isError) notify("当前视图不支持在侧栏直接打开文件");
  } catch {
    notify("无法在侧栏打开交接单");
  }
}

let editing: Project | undefined;
let renaming: Session | undefined;
let modalVersion = 0;
function closeModal() {
  modalVersion++;
  modal.close();
  editing = renaming = undefined;
  paint("modal", html``);
}

function showProject(parentId?: string, p?: Project) {
  if (!data) return;
  editing = p;
  paint("modal", projectForm(data.projects, parentId || state.activeProjectOrSpaceId, !parentId, p));
  modal.showModal();
}

function sourceFor(c: Conversation): Source {
  return {
    engine: c.engine, sessionId: sessionId(c), title: titleFor(c), projectId: conversationScope(c),
    cwd: c.job?.cwd || c.session?.cwd, extra_dirs: c.job?.extra_dirs || c.detail?.jobs[0]?.extra_dirs, taskId: c.job?.task_id || undefined, jobId: c.job?.id,
  };
}

async function previewFlow(task_id:string){
  if(!data || modal.open)return;
  if(pending.has("new-form"))throw new Error("请等待当前任务提交完成");
  if(folders.querySelector('[data-action="pick"]:disabled'))throw new Error("请先完成文件夹选择");
  const version=++modalVersion;
  paint("modal",html`<div class="scan-results"><p id="modal-title" role="status">读取编排…</p>
    <button type="button" data-action="close-modal">取消</button></div>`);
  modal.showModal();
  try{
    const preview=await tool<FlowPreview>("app_workflow_template",{task_id});
    if(version!==modalVersion)return;
    paint("modal",reuseForm(task_id,data.projects,preview,!!byId("steps").children.length,!!newPrompt.value.trim(),directories(folders)));
    const target=modal.querySelector<HTMLSelectElement>('[name="project_id"]')!;
    target.value=targetProject(data.projects,newProject.value || state.activeProjectOrSpaceId);
    const paths=modal.querySelector<HTMLElement>("#reuse-paths");
    if(paths){
      const update=()=>{
        paths.hidden=target.value!==newProject.value;
        if(paths.hidden)paths.querySelector("input")!.checked=false;
      };
      target.addEventListener("change",update);
      update();
    }
    target.focus({preventScroll:true});
  }catch(err){
    if(version!==modalVersion)return;
    closeModal();
    throw err;
  }
}

async function scan() {
  const version = ++modalVersion;
  paint("modal", scanView());
  modal.showModal();
  try {
    const result = await tool<{ discovered: { cwd: string; session_count: number }[] }>("app_scan_projects", { apply: false });
    if (version === modalVersion) paint("modal", scanView(result.discovered));
  } catch (err) {
    if (version === modalVersion) closeModal();
    throw err;
  }
}

function confirmAction(title: string, body: string, action: string, preview?:string) {
  paint("confirm", html`<form method="dialog">
    <h2 id="confirm-title">${title}</h2><p>${body}</p>
    ${preview && html`<pre>${preview}</pre>`}
    <footer><button value="cancel" autofocus>取消</button>
    <button class="${preview ? "primary" : "destructive"}" value="ok">${action}</button></footer>
  </form>`);
  confirmBox.returnValue = "cancel";
  confirmBox.showModal();
  return new Promise<boolean>(resolve => {
    confirmBox.addEventListener("close", () => resolve(confirmBox.returnValue === "ok"), { once: true });
  });
}

// Lock the operation, not just the clicked button. A poll may change the job list.
const pending = new Set<string>();
async function once(key: string, action: () => Promise<void>) {
  if (pending.has(key)) return;
  pending.add(key);
  try {
    await action();
  } catch (err) {
    notify(message(err));
    if(key.startsWith("task:")){traceStamp="";void refresh()}
  } finally {
    pending.delete(key);
  }
}

async function runAction(action: string, id: string, item=current) {
  const task = drawerTab==="records"?records.find(id):
    (drawerTab==="trace"&&traceInfo?.task.id===id?traceInfo.task:undefined) || data?.tasks.find(t => t.id === id);
  const project = data?.projects.find(p => p.id === id);
  const s = data?.sessions.find(item => item.key === id);
  switch (action) {
    case "mode":flow.setMode(!flow.active); break;
    case "reuse-flow":await previewFlow(id);break;
    case "step-settings":flow.settings(Number(id));break;
    case "add-step":case "remove-step":case "move-step":case "lower-step":flow.edit(action,Number(id));break;
    case "trace":showTrace(id);break;
    case "linked-session":await followSession(id);break;
    case "history-records":records.reset();openDrawer("records");break;
    case "record-session":{
      const key=task?.conversation;
      if(!key||drawerTab!=="records")return;
      const row=data?.sessions.find(s=>s.key===key||s.poly?.members.some(m=>m.key===key));
      if(row){openSession(row);break}
      const engine=engineIds.find(id=>key.startsWith(id+":"));
      if(!engine)throw new Error("该助手当前不可用，仍可查看执行记录");
      const sid=key.slice(engine.length+1);
      const response=await tool<WireDetail>("app_get_session_detail",{engine,session_id:sid,turns:16});
      if(drawerTab!=="records"||records.find(id)?.conversation!==key||modal.open)return;
      const detail=resolveDetail(response,engine,sid);
      if(detail.session.key!==key)throw new Error("会话已变化，请刷新后重试");
      openSession(detail.session,detail);
      break;
    }
    case "record-page":records.navigate(id);break;
    case "at-visit":{
      const [engine,...parts]=id.split(":");
      const before=current;
      const response=await tool<Detail>("app_get_session_detail",{engine,session_id:parts.join(":"),turns:16});
      if(current===before&&response.session.key===id)openSession(response.session,response);
      break;
    }
    case "poly-fold":toggle(state.polyOpen!,id);drawTree();break;
    case "poly-native":{
      const parent=data?.sessions.find(x=>x.poly?.members.some(m=>m.key===id))||
        (current?.poly?current.session:current?.parent);
      const member=parent?.poly?.members.find(m=>m.key===id);
      if(!member||!parent)throw new Error("请刷新会话");
      state.polyOpen!.add(parent.key);
      switchView({key:"native/"+id,engine:member.engine,session:nativeRow(parent,member),parent});
      break;
    }
    case "back-poly":if(current?.parent)openSession(data?.sessions.find(s=>s.key===current?.parent?.key)||current.parent);break;
    case "pin":
      if(item?.session){
        await tool("app_session_preference",{engine:item.session.engine,session_id:item.session.id,pinned:!item.session.pinned});
        await refresh(true);
      }break;
    case "rename":
      if(item?.session){
        renaming=item.session;
        paint("modal",aliasForm(renaming));
        modal.showModal();
      }break;
    case "reroute":
      if(task?.steps?.length && task.job_id){
        paint("modal",rerouteForm(task));
        modal.showModal();
      }
      break;
    case "rework":
      if(task&&await confirmAction("退回执行？","将携带验证意见重新执行最近的执行步骤，并重跑后续步骤。已完成的文件修改不会撤销。","退回执行")){
        await tool("app_rework",{task_id:id,job_id:task.job_id});showTrace(id);await refresh();
      }
      break;
    case "retry-fresh":
      if(!task)return;
      await tool("app_retry_fresh",{task_id:id,expected_job_id:task.job_id});showTrace(id);await refresh();break;
    case "sidebar": sidebar(true,true); break;
    case "close-sidebar": sidebar(false);byId("toggle").focus({preventScroll:true});break;
    case "filters":{
      const options=byId("filter-options");
      options.hidden=!options.hidden;
      byId("session-filters").setAttribute("aria-expanded",String(!options.hidden));
      break;
    }
    case "project-context":
      if(!project)return;
      documentScope=id;
      openDrawer("handoff");
      await refresh();
      break;
    case "poll":
      auto = !auto;
      drawPoll();
      if (auto) void refresh(true);
      else schedulePoll();
      break;
    case "refresh": await refresh(true); break;
    case "drawer": openDrawer("records");break;
    case "fold-route":{
      const follow=reading.view.atEnd;
      progressView.toggle(id);
      if(follow)reading.toEnd();
      byId("session-route").querySelector<HTMLButtonElement>(".route-toggle")?.focus({preventScroll:true});
      break;
    }
    case "route-session":await followRouteSession(id);break;
    case "close-drawer": closeDrawer(); break;
    case "scope":
      toggle(state.expanded, id);
      setScope(id);
      break;
    case "more": toggle(state.expandedSessions, id); drawTree(); break;
    case "history": toggle(state.history, id); drawTree(); break;
    case "engine": filterTree(id as TreeState["engineFilter"], search.value.trim()); break;
    case "pinned-only":
      state.pinnedOnly = !state.pinnedOnly;
      filterTree(state.engineFilter, search.value.trim());
      break;
    case "more-sessions":
      if (data?.session_page) {
        sessionLimit = Math.min(sessionLimit + sessionPageSize, data.session_page.max);
        if (beforeSearch) revealMatches = true;
        await refresh();
      }
      break;
    case "active":
      state.activeOnly = !state.activeOnly;
      state.history.clear();
      drawTree();
      break;
    case "clear":
      state.pinnedOnly = false;
      search.value = "";
      filterTree("all", "");
      search.focus();
      break;
    case "pings":
      state.includePings = !state.includePings;
      drawTree();
      await refresh();
      break;
    case "new-task": newTask(id); break;
    case "cwd": showCwd(byId("cwd-field").hidden); break;
    case "reset-cwd":
      setDirectories(folders, [], projectFolders());
      showCwd(false);
      cwdButton.focus();
      break;
    case "restore-engine":
      if (current) {
        setEngine(replyEngine, current.engine);
        drawControls(current);
        draft.focus();
      }
      break;
    case "open-file": await openFile(); break;
    case "close-modal": closeModal(); break;
    case "inject": await inject(); break;
    case "session": if (s) openSession(s); break;
    case "older-turns":if(current?.session?.key===id)await loadConversation(true);break;
    case "jump-latest":reading.toEnd();break;
    case "fork-codex":{
      const source=current;
      if(!source || source.engine!=="codex" || !id || confirmBox.open)return;
      const {job}=await tool<{job:Job}>("app_job_status",{job_id:id,tail_lines:1});
      if(current!==source || job.id!==id || job.session_id!==sessionId(source))return;
      if(!job.can_fork){await refresh(true);throw new Error("派发记录已更新，请查看最新进度")}
      if(!await confirmAction("在新的 Codex 会话中继续？",
        "将继承原会话上下文，使用原模型和工作目录执行下面这条指令。两个会话共享文件，请先确认没有重复执行。",
        "创建会话并执行",job.prompt) || current!==source)return;
      const result=await tool<{job:Job}>("app_fork_codex",{job_id:id});
      pendingForks.add(result.job.id);
      checkFork(result.job);
      if(current===source && !modal.open && !drawer.open){
        if(draft.value===job.prompt && replyEngine.value==="codex")draft.value="";
        openJob(result.job);
      }
      await refresh(true);
      break;
    }
    case "job":
    case "view-fork": {
      const source=current;
      const fromDrawer=drawerTab;
      const {job}=await tool<{job:Job}>("app_job_status",{job_id:id,tail_lines:120});
      if(current!==source || job.id!==id || drawerTab!==fromDrawer || modal.open)return;
      const key=job.engine+":"+job.resolved_session_id;
      const branch=action==="view-fork" && job.resolved_session_id && data?.sessions.find(s=>s.key===key);
      if(branch && job.status==="done")openSession(branch);
      else openJob(job);
      break;
    }
    case "job-session":{
      const source=current;
      if(!source)break;
      const sid=sessionId(source);
      const detail=source.detail||await tool<Detail>("app_get_session_detail",{engine:source.engine,session_id:sid,turns:16});
      if(current===source && sid===sessionId(source) && !modal.open && !drawer.open){
        openSession(detail.session,resolveDetail(detail,source.engine,sid));
      }
      break;
    }
    case "stop": {
      if (!id || !await confirmAction("停止执行？", "当前步骤会中断，后续步骤不会启动。", "停止")) return;
      const res = await tool<{ message?: string }>("app_cancel_job", { job_id: id });
      notify(res.message || "已发送停止请求");
      await refresh(true);
      break;
    }
    case "maintenance": showMaintenance(maintenance.hidden); break;
    case "new-space": showProject(); break;
    case "new-project": showProject(id); break;
    case "edit-project": if (project) showProject(id, project); break;
    case "delete-project": {
      const p = editing;
      if (!p || [ROOT, PERSONAL].includes(p.id)) return;
      const warning = p.kind === "group" ? "子项目会保留为独立项目。" : "此操作会移除项目及其匹配规则。";
      if (!await confirmAction(`删除「${p.name}」？`, warning, "删除")) return;
      await tool("app_delete_project", { project_id: p.id });
      closeModal();
      if (state.activeProjectOrSpaceId === p.id) newTask(p.parent_id || ROOT, false);
      await refresh(true);
      break;
    }
    case "reset":
      if (!await confirmAction("重置默认分类？", "将恢复预设空间和项目，删除自建分类并覆盖所有匹配规则。此操作无法撤销。", "确认重置")) return;
      await tool("app_reset_taxonomy");
      state.expanded = new Set([ROOT, PRODUCT]);
      newTask(ROOT, false);
      await refresh();
      break;
    case "scan": await scan(); break;
    case "apply-scan": {
      const version = modalVersion;
      const result = await tool<{ added: unknown[] }>("app_scan_projects", { apply: true });
      if (version === modalVersion) closeModal();
      notify(`已添加 ${result.added.length} 个项目`);
      await refresh();
      break;
    }
    case "run": {
      if (!task || task.standalone || task.status === "running") return;
      const result = await tool<{ job: Job }>("app_run_task", { task_id: id, expected_job_id:task.job_id||"" });
      if(task.steps?.length)showTrace(task.id);
      else openJob(result.job,result.job.relay_mode==="handoff",true);
      await refresh();
      break;
    }
    case "delete-task":
      if (!task || task.standalone || task.status === "running" || !await confirmAction("删除任务？", task.title, "删除")) return;
      await tool("app_delete_task", { task_id: id, expected_job_id:task.job_id||"" });
      await refresh();
      break;
  }
}

async function submit(form: HTMLFormElement, run: boolean) {
  if (form.dataset.loading && !(form===newForm&&flow.active)) throw new Error("正在读取模型，请稍后再试");
  if (form.querySelector('[data-action="pick"]:disabled')) throw new Error("请先完成文件夹选择");
  const fd = new FormData(form);
  const value = (key: string) => String(fd.get(key) || "").trim();
  const list = (key: string) => value(key).split(key === "keywords" ? /[\n,，]+/ : /\n+/).map(s => s.trim()).filter(Boolean);
  const project_id = value("project_id");
  const engine = form===continuation?replyEngine.value:value("engine");
  const prompt = value("prompt");
  const version = modalVersion;
  if(form.id==="reuse-flow-form"){
    if(!modal.open || !modal.contains(form))return;
    const inputs=form.querySelectorAll<HTMLInputElement|HTMLSelectElement>("select,input");
    inputs.forEach(el=>el.disabled=true);
    try{
      const {steps}=await tool<Pick<FlowPreview,"steps">>("app_workflow_template",{
        task_id:value("task_id"),expected_revision:value("expected_revision"),
        include_instructions:fd.getAll("note").map(Number),
      });
      if(version!==modalVersion)return;
      if(!data || targetProject(data.projects,project_id)!==project_id)
        throw new Error("目标项目已变更，请重新选择");
      const keep=fd.has("keep_paths") && project_id===newProject.value;
      closeModal();
      newTask(project_id,false);
      if(!keep)setDirectories(folders,[],projectFolders());
      showCwd(false);
      flow.reuse(steps);
      newPrompt.focus();
    }catch(err){
      if(version!==modalVersion)return;
      closeModal();
      throw err;
    }
    return;
  }
  if(form.id==="reroute-form"){
    const task_id=value("task_id"), expected_job_id=value("expected_job_id"), target_engine=value("replacement");
    if(!target_engine||!run)return;
    try{
      await tool("app_reroute_step",{task_id,expected_job_id,target_engine});
      if(version===modalVersion){closeModal();showTrace(task_id)}
    }catch(err){
      if(version===modalVersion)closeModal();
      throw err;
    }finally{
      traceStamp="";
      await refresh();
    }
    return;
  }
  if(form.id==="alias-form"&&renaming){
    await tool("app_session_preference",{engine:renaming.engine,session_id:renaming.id,alias:value("alias")});
    if(version===modalVersion)closeModal();
    await refresh(true);return;
  }
  if(form===newForm&&flow.active){
    const origin=current;
    const paths=directories(folders);
    if(flow.origin==="__missing__")throw new Error("请重新选择首步会话");
    const steps=flow.read();
    const r=await tool<{task:Task;run?:{ok:boolean;error?:string}}>("app_workflow",{
      project_id,prompt,steps,session_id:flow.origin||undefined,cwd:paths[0],extra_dirs:paths.slice(1),run_immediately:run});
    if(newPrompt.value===fd.get("prompt"))newPrompt.value="";
    if(r.run?.ok===false)notify(r.run.error||"启动失败");
    if(current===origin&&!newPrompt.value&&flow.active&&!drawer.open&&!modal.open)showTrace(r.task.id);
    await refresh();return;
  }
  if (form.id === "modal-project-form") {
    const creating = !editing;
    const kind = editing?.kind || value("kind");
    if (!value("name")) throw new Error("请填写名称");
    const { project } = await tool<{ project: Project }>("app_upsert_project", {
      id: editing?.id, name: value("name"), kind,
      parent_id: kind === "group" ? "" : value("parent_id"),
      description: value("description"), cwds: directories(byId("project-folders")), keywords: list("keywords"),
      agy_projects: list("agy_projects"), handoff_path: value("handoff_path"),
    });
    if (project.parent_id) state.expanded.add(project.parent_id);
    if (version === modalVersion) closeModal();
    state.expanded.add(project.id);
    if (creating && !current) state.activeProjectOrSpaceId = project.id;
    await refresh(true);
    notify(kind === "group" ? "空间已保存" : "项目已保存");
    return;
  }

  const invited=mentions(prompt);
  if(invited.length>8)throw new Error("一轮最多安排 8 个 @ 步骤");
  if(invited.length&&!run)throw new Error("@ 编排请直接发送，或在助手名前加反斜杠作为普通文字保存");
  if(invited.length&&form===continuation&&(current?.parent||!current||!sessionId(current)))
    throw new Error("请在主会话中使用 @ 编排");
  at.close();
  const choice = selection(form);
  let started: Job | undefined;
  let target = current;
  if (form === continuation && target) {
    if (!prompt) throw new Error("请填写执行指令");
    const from = sourceFor(target);
    if (assign.disabled || activeJob(target)) return;
    const customTarget=target.dest!==undefined && target.dest!==from.engine+":"+from.sessionId;
    if(target.poly||target.parent||engine!==from.engine||invited.length||customTarget){
      if(!from.sessionId||roomBusy(target.poly))throw new Error("请等待当前会话就绪");
      const parent=target.parent;
      const room=target.poly||parent?.poly;
      const root=room?.root||from.engine+":"+from.sessionId;
      if(!parent&&byId("route-tools").hidden)throw new Error("该会话不支持切换助手");
      const dest=parent?target.engine+":"+from.sessionId:replyTarget.value;
      if(dest==="__missing__")throw new Error("请重新选择原生会话");
      const kind=parent?"native":"say";
      const before=draft.value;
      const {job}=await tool<{job:Job}>(invited.length?"app_mention_send":"app_poly_send",{
        root,version:room?.version||0,project_id:parent?.project_id||from.projectId,engine,
        target:dest,...(invited.length?{invited,token:requestId()}:{kind}),prompt,include:!parent&&includeContext.checked,...choice
      });
      if(drafts.get(target.key)?.text===before)drafts.delete(target.key);
      if(current?.key===target.key){
        target=current;
        const unchanged=draft.value===before;
        if(unchanged)draft.value="";
        replySettings.open=false;
        if(parent){
          if(parent.poly)parent.poly.version++;
          target.continuation=job;
        }else{
          const base=target.session;
          const first:Room=room||{root,version:0,owner:root,members:[
            {key:root,engine:from.engine,label:from.title,ack:0,last:0}]};
          target.poly={...first,version:first.version+1,events:undefined};
          target.job=target.continuation=undefined;
          target.key=root;
          target.session=base?{...base,poly:target.poly}:({...data?.sessions.find(x=>x.key===root),
             key:root,id:from.sessionId,engine:from.engine,title:from.title,project_id:from.projectId,
             cwd:from.cwd,poly:target.poly} as Session);
          target.detail=undefined;
          if(unchanged){
            target.dest=undefined;
            includeContext.checked=true;
            setEngine(replyEngine,engine as Engine);
          }
          if(kind==="say")target.engine=engine as Engine;
        }
      }
      await refresh(true);
      return;
    } else {
      const result = await tool<{ job: Job }>("app_dispatch", {
        project_id: from.sessionId ? from.projectId : targetProject(data?.projects || [], from.projectId),
        engine, session_id: from.sessionId || undefined, cwd: from.cwd, extra_dirs: from.extra_dirs, prompt, ...choice,
      });
      started = result.job;
    }
    if(current?.key===target.key)target=current;
    if(current===target){
      if(draft.value===fd.get("prompt"))draft.value="";
      replySettings.open=false;
    }
    if (drafts.get(target.key)?.text === fd.get("prompt")) drafts.delete(target.key);
  } else if (form === newForm) {
    if (!prompt) throw new Error("请填写任务指令");
    const paths = directories(folders);
    const payload = { project_id, engine, prompt, ...choice, cwd: paths[0], extra_dirs: paths.slice(1) };
    if (run) {
      if(invited.length){
        const {job,root,room}=await tool<{job:Job;root:string;room:Room}>("app_mention_send",{
          ...payload,token:requestId(),invited
        });
        if(newPrompt.value===fd.get("prompt"))newPrompt.value="";
        at.sync(newPrompt,true);
        await refresh(false);
        if(current===target&&!newPrompt.value){
          const row=data?.sessions.find(s=>s.key===root);
          const session=row||{id:root.slice(root.indexOf(":")+1),key:root,engine:job.engine,project_id:project_id,
            title:prompt.slice(0,60),cwd:job.cwd,live_state:"running",poly:room} as Session;
          openSession({...session,poly:session.poly||room});
        }
        return;
      }
      started = (await tool<{ job: Job }>("app_dispatch", payload)).job;
    } else {
      await tool("app_create_task", { ...payload, title: prompt.split("\n")[0].slice(0, 48), run_immediately: false });
    }
    if (newPrompt.value === fd.get("prompt")) newPrompt.value = "";
    if (JSON.stringify(paths) === JSON.stringify(directories(folders)) && !newPrompt.value) {
      setDirectories(folders, [], projectFolders());
      showCwd(false);
    }
  } else return;
  if (started && form === continuation && target && target === current && !target.job && engine === target.engine) {
    target.continuation = started;
    if (target.detail) target.detail.log_tail = "";
    stream.scrollTop=stream.scrollHeight;
    drawConversation(target);
    await refresh(true);
    return;
  }
  if (started) {
    if (target === current && !modal.open && !drawer.open && (form!==newForm||!newPrompt.value))
      openJob(started,started.relay_mode==="handoff",true);
  } else notify("已存为待办");
  await refresh(!started && !!current);
  if (!started && target === current && !modal.open && !drawer.open && !newPrompt.value) {
    records.reset();
    openDrawer("records");
  }
}

const extras=byId<HTMLDetailsElement>("compose-extra");
function closeReplyOptions(target:Element){
  if(extras.open&&!extras.contains(target))extras.open=false;
  if(replySettings.open&&!replySettings.contains(target))replySettings.open=false;

}
listen(document,"focusin", event => {
  closeReplyOptions(event.target as Element);
  if (!maintenance.hidden && event.target !== maintenanceButton && !maintenance.contains(event.target as Node)) {
    showMaintenance(false);
  }
});
listen(document,"click", event => {
  const element = event.target as Element;
  closeReplyOptions(element);
  if (!maintenance.hidden && !maintenanceButton.contains(element)) {
    showMaintenance(false);
    if (maintenance.contains(element)) maintenanceButton.focus();
  }
  if (event.target === modal || event.target === drawer) {
    const rect = (event.target as HTMLDialogElement).getBoundingClientRect();
    if (event.clientX < rect.left || event.clientX > rect.right || event.clientY < rect.top || event.clientY > rect.bottom) {
      if (event.target===drawer)closeDrawer();
      else closeModal();
    }
    return;
  }
  const b = element.closest<HTMLButtonElement>("button[data-action]");
  if (!b || b.disabled) return;
  const { action = "", id = "" } = b.dataset;
  if(action==="more-session"){sessionMenu.toggle(b);return}
  const inMenu=sessionMenu.panel.contains(b);
  const item=inMenu?sessionMenu.target:current;
  if(inMenu){
    if(!item)return;
    sessionMenu.close(true);
  }

  if (b.closest(".folders")) {
    void once(`folder:${action}:${id}`, () => editFolders(action, id, b));
    return;
  }
  const key=action==="reuse-flow"?`preview:${modalVersion}`:
    ["run", "delete-task", "rework", "retry-fresh"].includes(action) ? `task:${id}` : `${action}:${id}`;
  void once(key, () => runAction(action, id, item));
});
listen(document,"submit", event => {
  const form = event.target as HTMLFormElement;
  if (confirmBox.contains(form)) return;
  event.preventDefault();
  extras.open=false;
  const run = (event.submitter as HTMLButtonElement | null)?.value === "run";
  if(form===continuation){
    const target=current;
    if(!target)return;
    const key=replyKey(target);
    if(pending.has(key))return;
    void once(key, async()=>{
      drawControls(target);
      await submit(form,run);
    }).finally(()=>{
      if(current)drawControls(current);
    });
    return;
  }
  void once(form.id==="reuse-flow-form"?`reuse:${modalVersion}`:form.id, async () => {
    form.setAttribute("aria-busy", "true");
    try { await submit(form, run); }
    finally { form.removeAttribute("aria-busy"); }
  });
});

listen(document,"change", event => {
  const el = event.target as HTMLSelectElement;
  if(current&&el===replyTarget){
    current.dest=el.value;
    if(!current.poly && el.value===current.engine+":"+sessionId(current)){
      current.dest=undefined;
      if(!mentions(draft.value).length)includeContext.checked=true;
    }
    setupChoices(replyEngine);
  }
  if(current&&(el===replyTarget||event.target===includeContext))drawControls(current);
  if(el.name==="replacement" && el.form?.id==="reroute-form"){
    const button=el.form.querySelector<HTMLButtonElement>('[value="run"]')!;
    const note=byId("replacement-note");
    note.hidden=!el.value;
    note.textContent="使用该助手的默认模型，在新会话中执行。";
    button.disabled=!el.value;
    button.textContent="换助手并执行";
    return;
  }
  if(el.id==="origin"){drawComposer();return}
  if(el.closest(".flow-step")){flow.changed(el);return}
  if(el.id==="recipe"){flow.load(el.value);return}
  if (el.name === "model" || el.name === "reasoning_effort") choiceChanged(el.form!, el.name);
  if (el === newProject) {
    setScope(el.value);
  }
  if (el === newEngine || el === replyEngine) {
    if(el===newEngine){setEngine(el,el.value as Engine);drawComposer()}
    if (el === replyEngine && current) {
      current.dest=undefined;
      setEngine(el,el.value as Engine);
      at.close();drawControls(current);
    }
  }
  if (el.id === "kind") {
    byId("modal-title").textContent = el.value === "group" ? "新建空间" : "新建项目";
    byId("parent-field").hidden = el.value === "group";
    modal.querySelector<HTMLSelectElement>('[name="parent_id"]')!.required = el.value === "project";
  }
  if (el === assign && sessionMenu.target) {
    const target=sessionMenu.target;
    sessionMenu.close(true);
    const project_id = el.value;
    void once("assign", async () => {
      assign.disabled = true;
      if(current)drawControls(current);
      try {
        await tool("app_assign_session", { engine: target.session?.engine||target.engine, session_id: sessionId(target), project_id });
        if (current === target) {
          detailVersion++;
          if (target.session) target.session.project_id = project_id;
          else if (target.job) target.job.project_id = project_id;
          state.expanded.add(project_id);
          setScope(project_id);
        }
        notify("已更新所属项目");
      } finally {
        assign.disabled = false;
        if (current) drawControls(current);
      }
      await refresh(true);
    });
  }
});

function queueSearch() {
  window.clearTimeout(searchTimer);
  searchTimer = window.setTimeout(() => filterTree(state.engineFilter, search.value.trim()), 230);
}
// Enter may arrive before debounce finishes or while another snapshot is in
// flight. Only act on the requested query while the search still owns focus.
function finishSearch(){
  const wanted=pendingResult;
  pendingResult=undefined;
  if(!wanted || wanted.query!==state.query || search.value.trim()!==wanted.query ||
    document.activeElement!==search || composing || drawer.open || modal.open || confirmBox.open)return;
  const tree=byId("tree");
  const sessions=[...tree.querySelectorAll<HTMLButtonElement>(".session")];
  const matched=new Set(data?.matched_projects);
  const projects=[...tree.querySelectorAll<HTMLButtonElement>(".project-link")];
  const direct=projects.filter(p=>matched.has(p.dataset.id!));
  const items=sessions.length?sessions:direct.length?direct:projects;
  const item=wanted.key==="ArrowUp"?items.at(-1):items[0];
  if(wanted.key!=="Enter")focusItem(item||tree.querySelector("button"));
  else if(item?.dataset.action==="session")item.click();
  else if(item && matched.has(item.dataset.id!))newTask(item.dataset.id);
}
function searchKey(key:string){
  window.clearTimeout(searchTimer);
  const query=search.value.trim();
  pendingResult={query,key};
  if(query!==state.query)filterTree(state.engineFilter,query);
  else if(displayedVersion===dashboardVersion)finishSearch();
  else if(refreshButton.getAttribute("aria-busy")!=="true")void refresh();
}
let composing = false;
search.addEventListener("blur",()=>{pendingResult=undefined});
search.addEventListener("input", event => {
  pendingResult=undefined;
  if (!composing && !(event as InputEvent).isComposing) queueSearch();
});
listen(document,"compositionstart", event => {
  composing = true;
  pendingResult=undefined;
  if (event.target === search) window.clearTimeout(searchTimer);
});
listen(document,"compositionend", event => {
  composing = false;
  if (event.target === search) queueSearch();
});

listen(document,"keydown", event => {
  if(byId<HTMLDialogElement>("studio").open)return;
  if (composing || event.isComposing || event.keyCode === 229 || event.defaultPrevented || confirmBox.open) return;
  const target=event.target;
  const step=target instanceof Element ? target.closest<HTMLElement>(".flow-step") : null;
  if (event.key === "Escape") {
    if(extras.open){event.preventDefault();extras.open=false;extras.querySelector("summary")?.focus();return}
    pendingResult=undefined;
    if(drawer.open && drawerTab==="handoff")closeDrawer();
    else if (modal.open) closeModal();
    else if (drawer.open) closeDrawer();
    else if (sessionMenu.target) sessionMenu.close(true);
    else if (replySettings.open) {
      replySettings.open=false;
      replySettings.querySelector("summary")?.focus();
    }
    else if (!maintenance.hidden) {
      showMaintenance(false);
      maintenanceButton.focus();
    } else if (event.target === cwd) {
      showCwd(false);
      cwdButton.focus();
    } else if (step?.querySelector(".step-panel:not([hidden])")) {
      flow.settings(Number(step.dataset.index));
    } else if (target instanceof Element && target.closest("#tree,#engines")) {
      search.focus();
      search.select();
    } else if (event.target === search && (search.value || state.query)) {
      search.value = "";
      filterTree(state.engineFilter, "");
    } else if (mobileOpen) closeMobile();
    else return;
    event.preventDefault();
    return;
  }
  if(!modal.open && !drawer.open && !event.ctrlKey && !event.metaKey && !event.shiftKey){
    if(step && target instanceof HTMLButtonElement && event.altKey && ["ArrowUp","ArrowDown"].includes(event.key)){
      event.preventDefault();
      flow.edit(event.key==="ArrowUp"?"move-step":"lower-step",Number(step.dataset.index));
      return;
    }
    if(!event.altKey && target===search && (event.key==="ArrowDown" || event.key==="ArrowUp" ||
        (event.key==="Enter" && search.value.trim()))){
      event.preventDefault();
      if(!event.repeat)searchKey(event.key);
      return;
    }
    if(!event.altKey && navigate(event,id=>{toggle(state.expanded,id);drawTree()})){
      event.preventDefault();
      return;
    }
  }
  if (event.key === "Enter" && event.target instanceof HTMLInputElement && event.target.closest(".folders")) {
    event.preventDefault();
    event.target.closest(".folders")!.querySelector<HTMLButtonElement>('[data-action="add-path"]')!.click();
    return;
  }
  if (event.key === "Enter" && !event.shiftKey && !event.altKey && (event.target === draft || event.target === newPrompt)) {
    event.preventDefault();
    const form = event.target === draft ? continuation : newForm;
    const run = form.querySelector<HTMLButtonElement>('[value="run"]')!;
    if (!event.repeat && !run.disabled) form.requestSubmit(run);
  }
  if (event.key === "/" && !modal.open && !drawer.open && !event.ctrlKey && !event.altKey && !event.metaKey &&
      !(event.target instanceof Element && event.target.closest("input,textarea,select,[contenteditable]"))) {
    event.preventDefault();
    sidebar(true);
    search.focus();
    search.select();
  }
});
for (const dialog of [modal, drawer]) {
  dialog.addEventListener("cancel", event => {
    event.preventDefault();
    if (dialog === modal) closeModal();
    else closeDrawer();
  });
}
listen(document,"visibilitychange", () => {
  if (document.hidden) window.clearTimeout(pollTimer);
  else if (auto) void refresh(true);
});
function tickTimer(el:HTMLElement){
  if(el.dataset.start){
    const value=elapsed(el.dataset.start);
    if(el.textContent!==value)el.textContent=value;
  }
}
const runningTimer=window.setInterval(() => {
  if (document.hidden) return;
  document.querySelectorAll<HTMLElement>('.timer[data-start]:not([data-start=""])').forEach(tickTimer);
}, 1000);

function initialize(scope: unknown, engine: unknown, tab: unknown, explicit=!!scope) {
  if (current || drawer.open || modal.open) return;
  const id = typeof scope === "string" && scope ? scope : ROOT;
  const filter = engineIds.find(e => e === engine) ?? "all";
  const pane = tab==="tasks" || tab==="records" ? "records" : tab==="handoff" ? tab : undefined;
  // open_hub sends the same launch options with its input and its slower result.
  const launch = JSON.stringify([id,filter,tab||"sessions"]);
  if (launch === lastLaunch) return;
  lastLaunch = launch;
  if(tab==="workflow")flow.setMode(true);
  initialScope=explicit?id:undefined;
  initialSessions=tab==="sessions" || (!tab && filter!=="all");
  initialTab = pane;
  state.activeProjectOrSpaceId = id;
  revealScope = true;
  if (id !== "all") state.expanded.add(id);
  state.engineFilter = filter;
  if(filter!=="all"){
    beforeSearch=new Set(state.expanded);
    activeBeforeSearch=true;
    state.activeOnly=false;
    revealMatches=true;
  }
  setEngine(newEngine, filter === "all" ? "codex" : filter);
  if (connected) void refresh();
}

function boot() {
  let received: (()=>void)|undefined;
  app.ontoolinput = ({ arguments: args }) => {
    initialize(args?.project_id, args?.engine, args?.tab);
    received?.();
  };
  app.ontoolresult = result => {
    const info = result.structuredContent as Record<string, unknown> | undefined;
    if (info && !result.isError) initialize(info.initial_project_id, info.initial_engine, info.initial_tab,info.project_specified!==false);
    received?.();
  };
  app.onhostcontextchanged = ctx => {
    applyTheme(ctx);
    if (connected && current) drawControls(current);
  };

  applyDocumentTheme(matchMedia("(prefers-color-scheme: dark)").matches ? "dark" : "light");
  if(restore){
    Object.assign(state,restore.state);
    restoreChoices(restore.choices);
    auto=restore.auto;
    sessionLimit=restore.sessionLimit;
    lastLaunch=restore.lastLaunch;
    beforeSearch=restore.limitExpanded;
    activeBeforeSearch=restore.activeBeforeSearch;
    search.value=state.query;
    setEngine(newEngine,restore.newEngine);
  }
  sidebar(!narrow.matches&&!restore?.collapsed);
  drawPoll();
  drawTree();
  if(restore)return connectedView();
  return connect();
  async function connect(){
    await app.connect();
    // Embedded hosts send the launch options by postMessage after the SDK's
    // initialized event. Let that turn run before requesting a default model
    // and project list that may immediately be superseded.
    if(window.parent!==window && !lastLaunch){
      await new Promise<void>(resolve=>{
        const timer=window.setTimeout(resolve,20);
        received=()=>{window.clearTimeout(timer);resolve()};
      });
      received=undefined;
    }
    connectedView();
    await refresh();
  }
}

function connectedView(){
  connected = true;
  setupChoices(newEngine);
  applyTheme(app.getHostContext());
  paint("tree", html`<p class="empty">正在读取会话…</p>`);
  if(restore){
    const saved=restore;
    restore=undefined;
    drawDashboard(saved.data);
    if(saved.conversation)switchView(saved.conversation);
    byId("tree").scrollTop=saved.treeTop;
    paint("engines",filters(state.engineFilter,data));
    schedulePoll();
  }
}

// Reconnect the data view in place. A lost mutation may already have completed
// on the other end, so never replay a command, submit a form or reload the page.
listen(window,"polyhub-service",event=>{
  if(document.documentElement.dataset.native!=="true")return;
  const wasOffline=serviceOffline;
  serviceOffline=!(event as CustomEvent<boolean>).detail;
  if(serviceOffline){
    window.clearTimeout(pollTimer);
    pendingResult=undefined;
    dashboardVersion++;
    detailVersion++;
    traceRevision++;
    refreshButton.setAttribute("aria-busy","false");
  }else if(wasOffline && connected){
    retryCatalogs();
    traceStamp="";
    void refresh(true);
  }
});

cleanup(()=>{
  connected=false;
  dashboardVersion++;
  detailVersion++;
  window.clearInterval(runningTimer);
  for(const id of [pollTimer,searchTimer,toastTimer])window.clearTimeout(id);
});
function readyForUpdate(){
  if(!connected||!data||pending.size||pendingForks.size||activeCalls||pendingResult||composing||
    serviceOffline||data.counts.active_jobs||flow.active||newPrompt.value||draft.value||
    replySettings.open||mobileOpen||!maintenance.hidden||search.value.trim()!==state.query||
    !byId("cwd-field").hidden||directories(folders).length||byId<HTMLDetailsElement>("history").open||byId<HTMLDetailsElement>("log-block").open||
    document.querySelector('[aria-expanded="true"][aria-haspopup="menu"],[aria-busy="true"]'))return false;
  if(current && (activeJob(current)||current.expanding||current.dest!==undefined||!includeContext.checked||
    replyEngine.value!==current.engine||!reading.view.atEnd))return false;
  return true;
}
const checkUpdate=sidebarUpdates(app,version,readyForUpdate,():Snapshot=>{
  // Keep drafts from other conversations only in memory. A visible draft
  // prevents the swap, including while the new resource is being verified.
  const keep=new Map(drafts);
  if(current)keep.delete(current.key);
  return {data:data!,state,auto,sessionLimit,lastLaunch,drafts:keep,choices:savedChoices(),
    newEngine:newEngine.value as Engine,treeTop:byId("tree").scrollTop,
    collapsed:desktopCollapsed,limitExpanded:beforeSearch,activeBeforeSearch,
    conversation:current?{...current,detail:undefined}:undefined};
},notify);
boot()?.catch(err => {
  paint("notice", html`<span class="error">Poly Hub 初始化失败 · ${message(err)}</span>`);
});

}
