import {SkillMenu,type PickedSkill} from "./skills";
import {firstRun} from "./first-run";
import {accessPicker,accessChoice,markSessions,renderInputs,renderDecision,pruneInputs,type NativeInput} from "./interactions";
import {controlGroup,openOwner,stopping,type StopState} from "./execution";
import {RunProgress} from "./run-progress";
import {TurnControls,type Intent} from "./turns";
import {showDecisions,replyArgs,sharedView,savedResponses,restoreResponses} from "./dialogue";
import {SessionLibrary} from "./library";
import {listen,cleanup} from "./lifetime";
import {attachReferences} from "./open-reference";
import {Mentions,mentions,requestId,retryDialog} from "./mentions";
import { Studio } from "./studio";
import {forkLink,indexSessions} from "./forks";
import {deliveryCaptions,nativeRow,owner,targetPicker,type Room,type RoomResponse} from "./poly";
import {changeQuote,renderQuotes,showSource,sourceThread,updatePressed,visibleReply,type ReplyDraft} from "./replies";
import { savedChoices, restoreChoices, choiceChanged, consumeChoice, configure, directories, keepTarget, retryCatalogs, selection, setDirectories, type Catalog, type Choice } from "./controls";
import { App, applyDocumentTheme, applyHostStyleVariables } from "@modelcontextprotocol/ext-apps";
import { byId, engineIcon, html, icon, paint } from "./markup";
import {
  ROOT, PERSONAL, PRODUCT, UNASSIGNED, foldKey, projectFolds, revealBucket, sessionBuckets, sessionKinds, recentSession, elapsed, engineIds, engines, isActive, promptText, targetProject,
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
import {installChoiceMenu} from "./choice-menu";
import { SessionMenu } from "./session-menu";
import { SessionProgress, matchesRoute, progressLinks } from "./session-progress";
import { TaskHistory, type RecordPage } from "./records";
import { type Task, type Trace } from "./model";
import { Attachments, type Attachment } from "./attachments";
import {watchOverflow} from "./overflow";
import { aliasForm, rerouteForm, reuseForm, documents, projectForm, setupBindings, projectBindingsPayload, scanView, type FlowPreview, type Source } from "./panels";

import {sidebarUpdates,start,type Build} from "./sidebar-update";

type Conversation = {
  reference?:ReplyDraft;
  anchor?:number;
  intent?:Intent;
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
  // A worker is a navigation child, never an owner or shared-context member.
  executionRoot?:Session;
  dest?:string;
  poly?:Room;
  continuation?: JobSummary;
  // Open a session at its latest visible question once. A saved viewport
  // marker still wins when the user returns to a manually scrolled session.
  focusLatest?: boolean;
};
type Cursor={range?:[number,number];direction?:"forward"|"backward"|"none";scroll?:number;left?:number};
type Draft=Cursor & {intent?:Intent;text:string;routes?:string[];skills?:PickedSkill[];engine:Engine;dest?:string;share?:boolean;reference?:ReplyDraft;anchor?:number;attachments?:Attachment[];sent?:boolean};
type NativeSnapshot={
  fresh:Draft;search:Cursor & {text:string};filtersOpen:boolean;focus?:"reply"|"new"|"search"|"stream";
  viewport:ReturnType<ReadingPane["view"]["snapshot"]>;
  progress:ReturnType<SessionProgress["snapshot"]>;pendingForks:Set<string>;
  responses:ReturnType<typeof savedResponses>;
};
type Snapshot = {
  state:TreeState;sessionLimit:number;auto:boolean;collapsed:boolean;treeTop:number;
  newEngine:Engine;limitExpanded?:Set<string>;activeBeforeSearch:boolean;
  lastLaunch:string;drafts:Map<string,Draft>;conversation?:Conversation;
  data:Dashboard;choices:Map<string,Choice>;native?:NativeSnapshot;
};
const version="2.12.0";
start(version,()=>new App({ name:"Poly Hub",version },{}),mount);

function mount(app:App,restore?:Snapshot){
const state: TreeState = {
  activeProjectOrSpaceId: ROOT, engineFilter: "all", kindFilter: "all", query: "", includePings: false, activeOnly: true, pinnedOnly: false,
  polyOpen:new Set(), closedForks:new Set(), expanded: new Set([ROOT, PRODUCT]), expandedSessions: new Set(), history: new Set(),
};
const sessionPageSize = 250;
let loadedProjectFolds=false;
let saveFold=Promise.resolve();
function changeFold(id:string,select=false){
  toggle(state.expanded,id);
  if(select)setScope(id);
  else drawTree();
  if(beforeSearch)return;
  const pref={action:"native-fold",group:foldKey(id),open:state.expanded.has(id)};
  // Persist only deliberate clicks, never the temporary expansion of search hits.
  saveFold=saveFold.then(async()=>{
    await tool("app_dispatch",{engine:"poly",prompt:"",session_id:JSON.stringify(pref)});
  }).catch(()=>notify("分组展开状态未保存"));
}
function revealRow(row:Session){
  if(!data)return;
  const entry=[...sessionBuckets(data,state.kindFilter)].find(([,items])=>items.some(s=>s.key===row.key));
  if(!entry)return;
  const [id,items]=entry;
  revealBucket(state.expanded,data.projects,id);
  if(!recentSession(row))state.history.add(id);
  if(items.findIndex(s=>s.key===row.key)>=5)state.expandedSessions.add(id);
}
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
let primed=false;
const welcome=firstRun(tool,receipt=>{
  if(receipt?.lead && primed && !current && !hasDraft(newPrompt) && !data?.setup?.lead)
    setEngine(newEngine,receipt.lead);
  if(receipt?.added.length && !current && !hasDraft(newPrompt)){
    state.activeProjectOrSpaceId=receipt.added[0];
    state.expanded.add(receipt.added[0]);
    state.activeOnly=false;
    revealScope=true;
  }
  void refresh();
});
installChoiceMenu();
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
const at=new Mentions(tool,notify,()=>{if(current)drawControls(current);else drawComposer()},(field,goal)=>{
  if(field===draft)return studio.available&&(goal===undefined||studio.show("flow",goal));
  if(field!==newPrompt||current||flow.active)return false;
  if(goal!==undefined){
    if(newPrompt.value!==goal)newPrompt.value=goal;
    flow.setMode(true);
    newPrompt.focus({preventScroll:true});
  }
  return true;
},()=>{void refresh()});
at.connect(draft,"ask-once");
at.connect(newPrompt,"ask-new");
const assistantButton=replySettings.querySelector("summary")!;
const assistantMenu=byId("assistant-options");
const separate=byId<HTMLButtonElement>("run-separately");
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
  if(engine!==replyEngine.value||replyTarget.value==="__missing__"){
    replyEngine.value=engine;
    replyEngine.dispatchEvent(new Event("change",{bubbles:true}));
  }
  if(byId("route-tools").hidden){replySettings.open=false;draft.focus()}
  else placeMenus();
});
replySettings.addEventListener("keydown",event=>{
  if(replyEngine.disabled || !["ArrowUp","ArrowDown","Home","End"].includes(event.key))return;
  if(event.target!==assistantButton&&event.target!==separate&&!assistantMenu.contains(event.target as Node))return;
  event.preventDefault();
  const options=[...assistantMenu.querySelectorAll("button")];
  if(!separate.hidden&&!separate.disabled)options.push(separate);
  const index=options.indexOf(event.target as HTMLButtonElement);
  replySettings.open=true;
  const next=event.key==="Home"?0:event.key==="End"?options.length-1:
    index<0?engineIds.indexOf(replyEngine.value as Engine):(index+(event.key==="ArrowUp"?-1:1)+options.length)%options.length;
  options[next]?.focus();
});
replySettings.addEventListener("toggle",()=>{
  if(replySettings.open){turns.close();slash.close();at.close();placeMenus()}
});
replySettings.addEventListener("focusout",event=>{
  if(event.relatedTarget && !replySettings.contains(event.relatedTarget as Node))replySettings.open=false;
});
listen(window,"resize",placeMenus);
function roomBusy(r?:Room){
  return r?.events?.find(e=>["queued","running","waiting"].includes(e.status));
}
const replyTarget = byId<HTMLSelectElement>("reply-target");
const folders = byId("new-folders");
const cwd = folders.querySelector("input")!;
let folderScope = "";
const runProgress=new RunProgress(tool);
const turns=new TurnControls(tool,()=>{if(current)drawControls(current)},notify);
const progressView=new SessionProgress(()=>{if(current)drawControls(current)});
let documentScope: string | undefined;
const flow=new FlowEditor(e=>tool<Catalog>("app_list_models",{engine:e}),drawComposer);
function formFor(field:HTMLTextAreaElement){return field.closest<HTMLFormElement>("form")!}
function normalizeDraftText(value:string){return value.replace(/\r\n?/g,"\n").trim()}
function sameDraftText(a:string,b:string){return normalizeDraftText(a)===normalizeDraftText(b)}
function hasDraft(field:HTMLTextAreaElement){return !!field.value||!!at.skills(field).length||attachments.has(formFor(field))}
function extraDirectories(form:HTMLFormElement,base:string[]=[]){
  return [...new Set([...base,...attachments.directories(form)])];
}
const slash=new SkillMenu(at,(engine,cwd)=>tool("app_list_skills",{engine,cwd}),field=>{
  if(!data)return;
  if(field===newPrompt&&!current&&!flow.active)
    return {engine:newEngine.value as Engine,cwd:directories(folders)[0]||projectFolders()[0]||"",key:"new:"+newProject.value};
  if(field===draft&&current&&current.intent?.kind!=="steer"&&!(current.executionRoot&&!sessionId(current)))
    return {engine:replyEngine.value as Engine,cwd:current.job?.cwd||current.session?.cwd||current.detail?.session.cwd||"",key:current.key};
});
slash.connect(draft);
slash.connect(newPrompt);
const records=new TaskHistory(args=>tool<RecordPage>("app_task_records",args));


function drawComposer(){
  if(!data)return;
  at.sync(newPrompt,!flow.active);
  newForm.querySelector<HTMLButtonElement>('[data-action="mode"]')!.hidden=!flow.active;
  const hint=flow.active?"输入编排目标…":"输入任务，@ 助手，/ 技能…";
  if(newPrompt.placeholder!==hint)newPrompt.placeholder=hint;
  const pid=newProject.value;
  const paths=directories(folders);
  accessPicker(newForm,newEngine.value as Engine,pid,data.interaction_version===1&&!flow.active&&!mentions(newPrompt.value).length,
    data.agy_access,paths[0]||projectFolders()[0],paths.length>1,data.permission_defaults);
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
function requestAway(){
  const card=stream.querySelector<HTMLElement>(".decision");
  const area=stream.getBoundingClientRect(), box=card?.getBoundingClientRect();
  byId("jump-request").hidden=!box||box.top<area.bottom-60&&box.bottom>area.top+60;
}
listen(stream,"scroll",requestAway);
listen(window,"resize",requestAway);
const reading=new ReadingPane();
const attachments=new Attachments(tool,notify,()=>{
  markCurrentDraftEdited();
  reading.view.reflow();
  if(current)drawControls(current);
});
// Embedded WebKit can defer ResizeObserver while the host is backgrounded.
// Keep the last reply in sight as the draft gains or loses a line.
draft.addEventListener("input",()=>{
  // A submitted snapshot is only eligible for active-echo suppression until
  // the user edits it. This keeps an intentionally repeated prompt as a real
  // draft even when it matches the currently running turn.
  markCurrentDraftEdited();
  if(current?.poly)current.anchor=draft.value.trim()?current.anchor??visibleReply(current.poly):undefined;
  reading.view.reflow();
});
const refreshButton = document.querySelector<HTMLButtonElement>('[data-action="refresh"]')!;
const pollButton = byId("poll");
const toast = byId("toast");
let toastTimer: number | undefined;
// These jobs were already accepted. Wait for their session IDs by polling only.
const pendingForks=new Set<string>(restore?.native?.pendingForks);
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
  // A disconnected WebKit bridge can throw before it returns a promise.
  let result;
  try { result = await app.callServerTool({name,arguments:args}); }
  finally { activeCalls--; }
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
  if (connected&&primed) setupChoices(select);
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
  void configure(form, engine, key, () => tool<Catalog>("app_list_models", { engine }), original ? {} : undefined,
    data?.assistant_defaults?.[engine]);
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
  more.hidden=!current || (current.parent
    ? !current.detail||!!current.executionRoot||!!current.session?.is_sidecar||current.session?.session_kind==="feishu"
    : replyEngine.value!==current.engine||onRail);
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
  for(const button of byId("session-kinds").querySelectorAll<HTMLButtonElement>("button")){
    const selected=button.dataset.id===state.kindFilter;
    button.setAttribute("aria-pressed",String(selected));
    button.tabIndex=selected?0:-1;
  }
  const session=current?.session;
  if(data){
    const key=current?.executionRoot?.key||current?.parent?.key||
      (session?.derived_from&&!data.sessions.some(s=>s.key===session.key)?session.derived_from:session?.key);
    const row=session?.fork_parent;
    sessionTree.render(data,state,row&&state.closedForks?.has(row)&&!state.query?row:key);
    const child=(current?.parent||current?.executionRoot)&&session?.key;
    for(const button of byId("tree").querySelectorAll<HTMLButtonElement>(".poly-children button[data-root]")){
      const selected=String(button.dataset.id===child);
      if(button.getAttribute("aria-current")!==selected)button.setAttribute("aria-current",selected);
    }
  }
  updateMenuAccess();
  const eng=state.engineFilter;
  const filter=byId("session-filters");
  filter.classList.toggle("filtered",state.kindFilter!=="all" || eng!=="all" || state.pinnedOnly || !state.activeOnly);
  filter.title = ["筛选会话",state.kindFilter==="all"?"":sessionKinds[state.kindFilter],eng==="all"?"":engines[eng],state.pinnedOnly?"只看置顶":state.activeOnly?"仅活跃":""].filter(Boolean).join(" · ");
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

function setScope(id: string, revealParent=true) {
  const changed = state.activeProjectOrSpaceId !== id;
  state.activeProjectOrSpaceId = id;
  if (changed && revealParent) {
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
  if (welcome.open || !auto || !connected || serviceOffline || document.hidden) return;
  const busy = turns.active || data?.counts.active_jobs || data?.counts.running_sessions || (current && activeJob(current));
  pollTimer = window.setTimeout(() => refresh(true), busy ? 3000 : 10000);
}

function showNotice() {
  const errors = engineIds.filter(e => data?.engine_errors?.[e]);
  const warning = errors.length ? html`<span title="${errors.map(e => data?.engine_errors?.[e]).join("\n")}">
    ${errors.map(e => engines[e]).join("、")} 会话读取失败</span>` : "";
  paint("notice", html`${fetchError ? html`<span class="clip" title="${fetchError}">${fetchError}</span><button data-action="refresh">重试</button>` : warning}`);
}

let pendingNative:NativeInput[]=[];
function drawInputs(){
  const c=current;
  renderInputs(pendingNative,c?.poly?.root||"",c?.session?.key||"",c?.job?.id||"",respond);
  if(c)drawCanvasContext(c);
  drawWaitStates();
}
function drawWaitStates(){
  const jobs=new Map(pendingNative.map(p=>[p.id,p]));
  for(const el of byId("transcript").querySelectorAll<HTMLElement>(".run-toggle[data-id]")){
    const x=jobs.get(el.dataset.id||"");
    if(x)el.dataset.waiting=x.kind==="external"?x.question:x.kind==="ask"?"等待回答":"等待确认";
    else delete el.dataset.waiting;
  }
}
function nativeInputs(snapshot: {pending_inputs?:NativeInput[]}){
  const box=byId<HTMLDialogElement>("native-decision");
  pendingNative=snapshot.pending_inputs||[];
  if(box.open&&!pendingNative.some(x=>x.token===box.dataset.token))box.close();
  pruneInputs(pendingNative);
  drawInputs();
}
async function respond(x:NativeInput,yes:boolean,text:string){
  if(!pendingNative.some(p=>p.id===x.id&&p.token===x.token))throw Error("请求已变化，请刷新");
  const external=x.kind==="external";
  await tool("app_dispatch",{engine:"poly",prompt:"",session_id:JSON.stringify({
    action:external?"open_owner":"answer_native",job:x.id,token:x.token,...external?{}:{choice:yes?"yes":"no",text}
  })});
  const box=byId<HTMLDialogElement>("native-decision");
  if(box.open&&box.dataset.token===x.token)box.close();
  if(!external)nativeInputs({pending_inputs:pendingNative.filter(p=>p.token!==x.token)});
  await refresh(true);
}
function reviewNative(id:string){
  const x=pendingNative.find(x=>x.id===id);
  if(!x)throw Error("请求已变化，请刷新");
  const box=byId<HTMLDialogElement>("native-decision");
  renderDecision(box,x,respond,true);
  box.showModal();
}
function drawDashboard(d: Dashboard) {
  nativeInputs(d as Dashboard & {pending_inputs?:NativeInput[]});
  markSessions(d,pendingNative);
  const previous=data?.assistant_defaults;
  data = d;
  for(const select of current?[newEngine,replyEngine]:[newEngine]){
    const id=select.value as Engine;
    if(JSON.stringify(previous?.[id])!==JSON.stringify(d.assistant_defaults?.[id]))setupChoices(select);
  }
  byId("maintenance").querySelector<HTMLElement>('[data-action="scan"]')!.hidden=!!d.setup&&d.setup.revision>=0;
  byId("missing-assistant").hidden=!d.setup||!engineIds.every(e=>d.engines[e]?.available===false);
  indexSessions(d.sessions);
  if(!loadedProjectFolds){
    loadedProjectFolds=true;
    for(const key of projectFolds(d.native_expanded||[]))if(key===UNASSIGNED||d.projects.some(p=>p.id===key)){
      state.expanded.add(key);
      beforeSearch?.add(key);
    }
  }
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
    const hits = new Set([...sessionBuckets(d,state.kindFilter).keys(), ...(state.kindFilter==="all"?d.matched_projects||[]:[])]);
    for(const id of hits)revealBucket(state.expanded,d.projects,id);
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
  const hidden=(d as Dashboard&{library_hidden?:string[]}).library_hidden;
  if(current?.session && !pending.has(replyKey(current)) && hidden?.some(viewing))newTask(undefined,false);
  // Another host can turn the selected thread into a Poly conversation.
  // Keep typed text and the intended recipient while adopting the new timeline.
  const c=current;
  if(c?.session&&!c.job&&!pending.has(replyKey(c))){
    const key=c.session.key;
    const latest=d.sessions.find(s=>s.key===key);
    if(c.executionRoot){
      c.executionRoot=d.sessions.find(s=>s.key===c.executionRoot?.key)||c.executionRoot;
      if(c.executionRoot.poly?.members.some(m=>m.key===c.session?.key&&!m.viewOnly)){
        c.parent=c.executionRoot;
        c.executionRoot=undefined;
        c.key="native/"+key;
      }
    }else if(c.parent){
      const parent=d.sessions.find(s=>s.key===c.parent?.key);
      if(parent?.poly&&(parent.poly.version>=(c.parent.poly?.version||0)))c.parent=parent;
    }else if(latest?.poly){
      c.session=latest;
      if(!c.poly){
        c.poly=latest.poly;
        c.detail=undefined;
        void loadConversation();
      }
    }else if(!c.poly&&!hasDraft(draft)&&replyEngine.value===c.engine){
      const parent=d.sessions.find(s=>s.poly?.members.some(m=>m.key===key));
      if(parent){
        c.parent=parent;
        c.key="native/"+key;
        state.polyOpen!.add(parent.key);
      }
    }
  }
  if(c?.parent||c?.executionRoot){showDecisions((c.parent||c.executionRoot)?.poly,c.session?.key);requestAway()}
  drawTree();
  syncComposerScope();
  drawDrawer();
  for (const node of document.querySelectorAll<HTMLButtonElement>("[data-ready]")) node.disabled = false;
  loadTurns(current);
  if (current){drawControls(current);drawCanvasContext(current)}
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
  if (welcome.open || !connected || serviceOffline) return;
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
    if(d.setup?.revision===0){
      welcome.show(true);
      return;
    }
    if(!primed){
      primed=true;
      const lead=d.setup?.lead;
      const fallback=d.setup&&d.setup.revision>0 ? engineIds.find(e=>d.engines[e]?.available) : undefined;
      if(!current&&!hasDraft(newPrompt)&&state.engineFilter==="all"&&(lead||fallback)){
        setEngine(newEngine,lead&&d.engines[lead]?.available ? lead : fallback||lead!);
      }else setupChoices(newEngine);
    }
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

function filterTree(engine: TreeState["engineFilter"], query: string, reload=true) {
  window.clearTimeout(searchTimer);
  // The host filters keywords and assistants before paging. Kind is a view
  // filter, so fetch the full searchable window for that case only.
  sessionLimit = state.kindFilter==="all"?sessionPageSize:data?.session_page?.max||1200;
  state.engineFilter = engine;
  state.query = query;
  if (query || engine !== "all" || state.pinnedOnly || state.kindFilter!=="all") {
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
  if(reload)void refresh();
}

function clearFilters(reload=true){
  state.kindFilter="all";
  state.pinnedOnly=false;
  search.value="";
  filterTree("all","",reload);
}

// The textarea is shared by all conversations. Reserve the destination,
// including a linked parent's native view, only until its receipt arrives.
function replyKey(c:Conversation) {
  return "reply:"+(c.parent?.key||c.poly?.root||c.session?.key||c.key);
}
let current: Conversation | undefined;
const files=attachReferences(app,tool,()=>current?.job?.cwd||current?.session?.cwd||current?.detail?.session.cwd,notify);
const studio = new Studio({
  tool,refresh:()=>refresh(true),notice:notify,trace:showTrace,confirm:confirmAction,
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
function viewing(key:string) {
  return !!current && [current.session?.key,current.parent?.key,current.executionRoot?.key].includes(key);
}
const library=new SessionLibrary({
  call:args=>tool("app_session_library",args),confirm:confirmAction,notify,
  async changed(key,hide) {
    if(hide && viewing(key))newTask(undefined,false);
    await refresh();
  }
});
// A menu can be opened for a row other than the displayed conversation.
let management:{view:Conversation;mode:"notes"|"list"}|undefined;
const sessionMenu = new SessionMenu<Conversation>(button=>{
  const key=button.dataset.id;
  const row=key && data?.sessions.find(s=>s.key===key);
  // The menu belongs to the clicked row, even when another thread is open.
  const item:Conversation|undefined=!key || current?.key===key ? current :
    row ? {key:row.key,engine:row.engine,session:row} : undefined;
  if(!item)return;
  const session=item.session;
  byId("assignment").hidden=!!item.parent||!sessionId(item);
  if(!assign.disabled)updateSelect(assign,conversationScope(item));
  byId("pin-session").hidden=byId("rename-session").hidden=!!item.parent||!session;
  const cached=data?.sessions.find(s=>s.key===session?.key);
  const manageable=!!session&&!item.job&&!item.executionRoot&&!session.execution_root&&!session.is_sidecar&&session.session_kind!=="feishu";
  for(const name of ["session-memory","session-records"])
    byId("session-options").querySelector<HTMLButtonElement>('[data-action="'+name+'"]')!.hidden=!manageable;
  byId("room-attach").hidden=!cached||!!cached.poly||!!item.parent||!!item.executionRoot||!!cached.is_sidecar||cached.session_kind==="feishu"||cached.session_kind==="scheduled"||cached.live_state==="running";
  byId("archive-session").hidden=byId("trash-session").hidden=!cached||!!item.parent||!!item.executionRoot;
  for(const [id,op] of [["archive-session","归档"],["trash-session","移入回收站"]]){
    const button=byId<HTMLButtonElement>(id);
    const target=cached?.library_scope;
    button.disabled=cached?.live_state==="running"||!!cached?.active_job;
    button.title=button.disabled?"会话仍在执行":target==="codex"||target==="kimi"?
      op+"并同步归档到 "+engines[target]:"仅在 Poly Hub "+op;
  }
  byId("pin-session").querySelector("span")!.textContent=session?.pinned?"取消置顶":"置顶";
  byId("quick-new").hidden=!!item.parent||!byId("sidebar").hidden;
  byId("session-options").setAttribute("aria-label",titleFor(item)+" · 会话操作");
  return item;
});
let detailVersion = 0;
const drafts = new Map<string,Draft>(restore?.drafts);
function markCurrentDraftEdited(){
  if(!current)return;
  const saved=drafts.get(current.key);
  if(saved?.sent)saved.sent=false;
}

function titleFor(c: Conversation) {
  return c.session?.title || (c.job && promptText(c.job.prompt).split("\n")[0].slice(0, 72)) || "执行日志";
}
function drawCanvasContext(c: Conversation) {
  const bar = byId("canvas-context");
  const detail = byId("canvas-context-detail");
  const project = byId<HTMLSpanElement>("canvas-context-project");
  const state = byId<HTMLSpanElement>("canvas-context-state");
  const back = byId<HTMLButtonElement>("canvas-context-back");
  const linked = c.parent || c.executionRoot;
  const contextSession = c.session || linked;
  const projectId = contextSession?.project_id || c.job?.project_id;
  const projectName = data?.projects.find(p => p.id === projectId)?.name;
  const ask=!byId("live-questions").hidden||c.poly?.requests?.some(x=>x.state==="open"||x.state==="executing");
  const active=activeJob(c);
  const live=c.poly?.events?.filter(e=>["queued","running","waiting"].includes(e.status));
  const studioBusy=c.poly?.studio?.runs.some(r=>r.stage==="running"||r.parts.some(p=>isActive(p)));
  const stoppedRoom=!!live&&!live.length&&!studioBusy&&c.poly?.events?.at(-1)?.status==="cancelled"&&
    !c.poly.more&&!c.session?.busy_natives?.length;
  const running=active||studioBusy||!stoppedRoom&&contextSession?.live_state==="running";
  const status=ask?"需要你":running?"运行中":!stoppedRoom&&contextSession?.live_state==="attention"?"需要你":"可继续";
  const statusClass = status === "运行中" ? "running" : status === "需要你" ? "attention" : "idle";
  bar.hidden = false;
  bar.dataset.kind = c.poly ? "main" : c.executionRoot ? "execution" : linked ? "native-child" : "native";
  project.hidden = !projectName;
  project.textContent = projectName || "";
  project.title = projectName || "";
  state.className = `canvas-context-state ${statusClass}`;
  state.innerHTML = `<i class="status ${statusClass}" aria-hidden="true"></i>${status}`;
  if (c.poly) {
    paint("canvas-context-kind",html`${icon("layers",16)}<b>主会话</b>`);
    detail.textContent = "";
    back.hidden = true;
  } else if (linked) {
    const execution=!!c.executionRoot;
    paint("canvas-context-kind", html`${engineIcon(c.engine,16)}<b>${engines[c.engine]} ${execution?"执行会话":"原生会话"}</b>`);
    detail.textContent = linked.title||"";
    back.hidden = false;
  } else {
    paint("canvas-context-kind", html`${engineIcon(c.engine,16)}<b>${engines[c.engine]} 原生会话</b>`);
    detail.textContent = "";
    back.hidden = true;
  }
}
function loadTurns(c?:Conversation) {
  if(!c||data?.turns_version!==1){turns.load();return}
  const root=c.poly?.root||c.parent?.key||c.executionRoot?.key;
  const sid=sessionId(c);
  const target=!c.poly&&sid?c.engine+":"+sid:undefined;
  const job_id=!root&&!target?c.job?.id:undefined;
  turns.load(root||target||job_id?{root,target,job_id}:undefined);
}
function isCoordinator(job:{id:string;coordinating?:boolean}){
  return job.coordinating||data?.jobs.some(j=>j.id===job.id&&j.coordinating);
}
function nativeActive(job:{id:string;status:string;coordinating?:boolean}){
  return ["queued","running","waiting"].includes(job.status)&&!isCoordinator(job);
}
function conversationScope(c: Conversation) {
  const id = c.executionRoot?.project_id || c.session?.project_id || c.job?.project_id;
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
  if (c.job && nativeActive(c.job)) return c.job;
  if (c.continuation && nativeActive(c.continuation)) return c.continuation;
  const sid = sessionId(c);
  if (!sid) return;
  const live=c.detail?.jobs.find(nativeActive);
  if(live)return live;
  // A fresher session response can close a job while the sidebar snapshot
  // still lists it as running. Do not bring back its Stop button.
  const finished=(id:string)=>c.detail?.jobs.some(j=>j.id===id&&!isActive(j));
  const listed=data?.jobs.find(j=>j.engine===c.engine && nativeActive(j) &&
    (j.session_id===sid || j.resolved_session_id===sid) && !finished(j.id));
  if(listed)return listed;
  const active=c.session?.active_job;
  if(active&&nativeActive(active)&&!finished(active.id))return active;
}

function nativeRun(c: Conversation,id?:string) {
  const room=id?c.poly?.events?.find(e=>e.job===id):roomBusy(c.poly);
  if(room?.job)return {id:room.job,delivery:room.native_delivery,prompt:room.prompt};
  const run=c.job||c.detail?.jobs.find(nativeActive)||c.continuation;
  if(run && nativeActive(run))return {id:run.id,delivery:run.native_delivery,prompt:run.prompt};
}

function drawControls(c: Conversation) {
  const sid = sessionId(c);
  const job = activeJob(c);
  // Detail and dashboard responses may complete in either order. Update the
  // indicator and the stop control together from the same job snapshot.
  const links=progressLinks(c.detail,c.job);
  const covered=progressView.render(c.session?.key||c.key,links,c.job?.task_id,job);
  const delivery=nativeRun(c)?.delivery;
  const activeDecision=pendingNative.find(x=>x.id===job?.id);
  const last=c.job||c.detail?.jobs[0];
  // Imported desktop work has a native conversation but no Hub job. Opening
  // that session is the only action we can offer without owning its turn.
  const imported=!c.poly&&!job&&!c.job&&c.engine==="codex"&&!!sid&&c.detail?.session.id===sid&&
    c.detail.session.live_state==="running"&&!c.detail.session.active_job&&!c.detail.jobs.some(nativeActive);
  const state=imported?"external":(job as {stop_state?:StopState}|undefined)?.stop_state||
    data?.jobs.find(j=>j.id===job?.id)?.stop_state||(!job&&last?.stop_state==="unconfirmed"?"unconfirmed":"");
  const stopped=!imported&&!job&&!c.poly&&last?.status==="cancelled"&&last.engine===c.engine&&
    !!sid&&(last.resolved_session_id||last.session_id)===sid;
  const caption=stopping(state)||(activeDecision?(activeDecision.kind==="external"?activeDecision.question:activeDecision.kind==="ask"?"等待回答":"等待确认"):delivery?.waiting||(delivery&&deliveryCaptions[delivery.phase]));
  const liveText=c.detail?.turns?.slice().reverse().find(t=>t.role==="assistant"&&t.text.trim())?.text.trim()||"";
  const liveTools=c.detail?.live_activity?.tools||[];
  const progress=liveText||liveTools.slice(-4).join(" · ")||caption||"";
  paint("run-status",c.poly||covered&&!stopping(state)?html``:caption?html`<span class="job-state" role="status">${engines[activeDecision?.engine||job?.engine||c.engine]} · ${caption}</span>`:runStatus(stopped?last:c.job||job,c.session,progress));
  const timer=byId(covered?"session-route":"run-status").querySelector<HTMLElement>("time:empty");
  if(timer)tickTimer(timer);
  const stop = byId("native-turn");
  const send = byId<HTMLButtonElement>("send");
  const phase=delivery?.phase;
  stop.toggleAttribute("data-turn-active",(!!job||imported)&&!c.poly);
  stop.dataset.ownerSid=imported?sid:"";
  const stopLabel=phase==="pending"||phase==="submitting"?"撤回":phase==="confirm"?"取消发送":"停止";
  stop.dataset.stopLabel=stopLabel;
  stop.dataset.stopState=state||"";
  stop.dataset.resume=stopped?last.id:"";
  stop.dataset.nativeStop=String(phase==="active");
  stop.dataset.turnJob=c.poly?"":job?.id||"";
  stop.dataset.turnStop=phase==="withdraw"?"":stop.dataset.turnJob;
  stop.hidden=!!c.poly;
  const room=c.poly;
  const native=!!(c.parent||c.executionRoot);
  const withTeam=!!sid&&!native&&mentions(draft.value).length>0;
  // @ appoints collaborators. The quoted answer supplies evidence, and
  // only an explicit assistant selection should change who coordinates.
  if(room&&c.reference&&!c.reference.manual&&!!c.reference.team!==withTeam){
    c.reference.team=withTeam;
    c.dest=withTeam?undefined:resumeDestination(c);
    setEngine(replyEngine,!withTeam&&c.reference.sources.length===1?c.reference.sources[0].engine:c.engine);
  }
  const engine = replyEngine.value as Engine;
  const transfer=engine!==c.engine;
  const enhanced=!!sid && !native && (!!room||transfer||withTeam||(!c.session?.is_sidecar && c.session?.session_kind!=="feishu"));
  const busy=roomBusy(room);
  const modern=data?.turns_version===1;
  const steer=c.intent?.kind==="steer";
  accessPicker(continuation,engine,JSON.stringify([c.key,c.dest,c.reference?.sources.map(x=>x.seq)]),
    data?.interaction_version===1&&!withTeam&&!steer,data?.agy_access,
    c.job?.cwd||c.session?.cwd||c.detail?.session.cwd,!!(c.job?.extra_dirs||c.detail?.jobs[0]?.extra_dirs)?.length,data?.permission_defaults);
  // @ has its own per-assistant routing. Never fork the summary thread
  // because a previous single-assistant draft requested a separate turn.
  if(withTeam&&room&&c.dest===""){c.dest=undefined;setupChoices(replyEngine)}
  separate.hidden=!modern||!room||!enhanced||withTeam||!!c.intent;
  separate.setAttribute("aria-pressed",String(c.dest===""));
  separate.disabled=pending.has(replyKey(c));
  byId("route-tools").hidden=!enhanced;
  at.sync(draft,!!sid&&!native&&!steer,room?.members.filter(m=>!m.unavailable&&!room.missing?.includes(m.key)
    &&(modern||!c.session?.busy_natives?.includes(m.key))&&!/:poly-[a-f0-9]{32}$/.test(m.key))||[],
    !!c.parent&&!c.executionRoot&&!steer&&!!c.detail&&!c.session?.is_sidecar&&c.session?.session_kind!=="feishu");
  replyEngine.disabled=native;
  assistantButton.tabIndex=native?-1:0;
  assistantButton.setAttribute("aria-disabled",String(native));
  assistantButton.setAttribute("aria-label",native?engines[engine]:"选择助手，当前为 "+engines[engine]);
  assistantButton.title=engines[engine];
  if(native)replySettings.open=false;
  if(!enhanced)replySettings.classList.remove("custom");
  byId("back-poly").hidden=!native;
  updateMenuAccess();
  continuation.querySelector<HTMLElement>(".options")!.hidden=false;
  const pid=conversationScope(c);
  if(data&&enhanced){
    const root=room?.root||c.engine+":"+sid;
    targetPicker(data,room,root,pid,engine,c.dest,c.detail?.turns,withTeam,!!busy,!!c.reference);
    const share=!!room||transfer||withTeam||replyTarget.value!==root;
    includeContext.parentElement!.hidden=!share||!!c.reference;
    if(c.reference)byId("shared-preview").hidden=true;
    byId("route-tools").hidden=!share&&byId("reply-target-field").hidden;
    if(!share){byId("shared-preview").hidden=true;replySettings.classList.remove("custom")}
    placeMenus();
  }
  renderReturn(links,c.engine+":"+sid,pid);
  const readOnly=modern&&!!c.executionRoot&&!sid;
  const target=room?replyTarget.value:sid?c.engine+":"+sid:"";
  const invalidQuote=!!c.reference&&(!room?.events||room.reply_version!==1||target==="__missing__");
  renderQuotes(c.reference,!!room?.events&&target==="__missing__");
  const waitingOwner=room&&c.dest===undefined&&!target&&engine===c.engine&&
    /:poly-[a-f0-9]{32}$/.test(room.owner)&&room.events?.some(e=>
      e.kind==="say"&&e.engine===engine&&["queued","running","waiting"].includes(e.status));
  const occupied=!!(room?waitingOwner||target&&c.session?.busy_natives?.includes(target):job);
  const mode=turns.render({target:withTeam?"":target,intent:c.intent,independent:!!room&&c.dest==="",
    busy:!withTeam&&occupied});
  const placeholder=steer?"补充当前任务的要求…":readOnly?"执行记录，返回主会话继续…":native?"继续这个原生会话…":sid?"继续对话，@ 助手，/ 技能…":"输入下一步指令…";
  if(draft.placeholder!==placeholder)draft.placeholder=placeholder;
  const sending=pending.has(replyKey(c));
  if(sending)continuation.setAttribute("aria-busy","true");
  else continuation.removeAttribute("aria-busy");
  const legacyBusy=!modern&&(!!(c.parent||c.executionRoot)?.poly?.pending||!!busy||!!job);
  send.disabled=sending||assign.disabled||legacyBusy||mode.stale||invalidQuote||(!steer&&readOnly)||!!(room&&!room.events)||(!sid&&transfer);
  send.title=sending?"正在发送":assign.disabled?"正在更新所属项目":mode.stale?"此轮暂不可追加，草稿已保留":
    readOnly&&!steer?"请在主会话下指令":send.disabled?"等待当前会话就绪":"";
  const label=mode.label!=="发送"?mode.label:withTeam?"由 "+engines[engine]+" 编排并汇总":sid?"发送":"执行";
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
  drawCanvasContext(c);
  drawControls(c);
  syncComposerScope();
  const parent=c.parent||c.executionRoot;
  drawInputs();
  showDecisions(c.poly||parent?.poly,parent?c.session?.key:undefined);
  reading.render(detail,job,c.continuation,first,atEnd,expanding);
  updatePressed(c.reference);
  turns.mount();
  drawWaitStates();
  requestAway();
  studio.render(!job?detail:undefined,c.turnCount||16,c.engine,!!c.executionRoot);
  if(management?.view===c&&current===c&&detail){
    const {mode}=management;
    management=undefined;
    if(!studio.show(mode))notify("当前会话暂不可用");
  }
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
  }else if(nativeNotice(nativeRun(c))){
    // This action belongs to the currently displayed job only.
  }else if(last?.writer_conflict && last.can_fork && !last.fork_job_id &&
    (job || (detail?.session ?? session)?.live_state==="attention")){
    paint("detail-error",html`<span>${last.error}</span>
      <button data-action="fork-codex" data-id="${last.id}">在新会话继续</button>`);
  }else if (!job && !last?.fork_job_id && (detail?.session ?? session)?.live_state === "attention") {
    paint("detail-error",html`<span>上次派发失败 · ${(detail?.session ?? session)?.live_detail || "后台执行异常"}</span>`);
  } else if(detail?.session.engine==="agy" && (detail.session as {store?:string}).store==="agy-app"){
    paint("detail-error",html`<span>桌面会话由 Antigravity CLI 接续 · 最近 48 条公开消息，长内容会摘录</span>`);
  } else if (detail || job) {
    paint("detail-error",html``);
  }
  const restored=!job&&reading.view.restore(c.key,detail);
  if(restored)c.focusLatest=false;
  else if(c.focusLatest&&detail){
    reading.toLatestQuestion();
    c.focusLatest=false;
  }else if(atEnd) stream.scrollTop = stream.scrollHeight;
  reading.view.sync();
}

function nativeNotice(run?:ReturnType<typeof nativeRun>) {
  const request=run?.delivery;
  if(!run || request?.phase!=="confirm" || !request.token)return false;
  paint("detail-error",html`<span>${request.reason}</span>
    <button data-action="native-confirm" data-id="${run.id}">在原会话继续</button>`);
  return true;
}
function roomNotice(room:Room) {
  paint("detail-error",room.missing?.length?html`部分原生会话暂未同步，已保留历史记录`:html``);
}

function readFailure(c:Conversation,err:unknown){
  if(management?.view===c)management=undefined;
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
      const follow=replyEngine.value===c.engine&&c.dest===undefined&&!hasDraft(draft)&&!c.reference;
      // Keep a draft addressed to its original thread while concurrent
      // completions update the room's default owner.
      if(c.dest===undefined&&hasDraft(draft)&&replyTarget.value&&replyTarget.value!=="__missing__"&&
          c.poly.owner!==poly.owner&&c.poly.events)c.dest=replyTarget.value;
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
      if(c===current&&version===detailVersion&&c.poly?.events)runProgress.sync(c.poly.events,data?.jobs||[]);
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
        }else if(!hasDraft(draft)){
          openSession(detail.session,detail);
          return;
        }
      }
      if(c.followHandoff && c.job && !drawer.open && !modal.open && !hasDraft(draft) && replyEngine.value===c.engine &&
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
          if (!hasDraft(draft) && run.prompt && !["active","pending","submitting","withdraw"].includes(run.native_delivery?.phase||"")) {
            const skill=run.skill;
            const label=skill?"【技能 "+skill.name+"】":"";
            if(skill&&skill.seat===0&&run.prompt.startsWith(label)){
              draft.value=run.prompt.slice(label.length).replace(/^ /,"");
              at.restoreRoutes(draft,[],[skill]);
            }else draft.value=promptText(run.prompt);
            drafts.set(c.key,replyDraft(c));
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

function cursor(field:HTMLInputElement|HTMLTextAreaElement):Cursor{
  return {range:[field.selectionStart??0,field.selectionEnd??0],direction:field.selectionDirection??"none",
    scroll:field.scrollTop,left:field.scrollLeft};
}
function restoreCursor(field:HTMLInputElement|HTMLTextAreaElement,saved?:Cursor){
  if(saved?.range)field.setSelectionRange(...saved.range,saved.direction);
  field.scrollTop=saved?.scroll||0;
  field.scrollLeft=saved?.left||0;
}
function replyDraft(c:Conversation):Draft{
  return {intent:c.intent,text:draft.value,routes:at.routes(draft),skills:at.skills(draft),engine:replyEngine.value as Engine,
    dest:c.dest,share:includeContext.checked,reference:c.reference,anchor:c.anchor,
    attachments:attachments.snapshot(continuation),...cursor(draft)};
}
function markDraftSent(c:Conversation,text:string,intent?:Intent,skills:PickedSkill[]=[]){
  const saved=drafts.get(c.key);
  const snapshot=saved?.text!==undefined&&sameDraftText(saved.text,text)?saved:replyDraft(c);
  drafts.set(c.key,{...snapshot,text, intent, skills, sent:true});
}
function switchView(c?: Conversation,resuming=false) {
  management=undefined;
  if(current?.key!==c?.key)files.close();
  if (current) {
    if(!current.job)reading.view.leave(current.key,current.detail,current.turnCount);
    if (hasDraft(draft) || current.intent || current.reference || !includeContext.checked || current.dest!==undefined || replyEngine.value!==current.engine){
      const sent=drafts.get(current.key)?.sent===true;
      drafts.set(current.key,{...replyDraft(current),...(sent?{sent:true}:{})});
    } else drafts.delete(current.key);
  }
  detailVersion++;
  studio.leave();
  slash.close();at.close();
  current = c;
  drawInputs();
  loadTurns(current);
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
  // A Poly main room already renders the submitted prompt as a user bubble.
  // Do not restore that same prompt into the composer while its turn is still
  // active. Native-session views keep their pending draft until the receipt.
  const activeEcho=!!(c.poly&&saved?.sent&&saved.text&&c.poly.events?.some(e=>
    ["queued","running","waiting"].includes(e.status)&&sameDraftText(saved.text,e.prompt)));
  if(activeEcho)drafts.delete(c.key);
  const visibleSaved=activeEcho?undefined:saved;
  c.dest=visibleSaved?.dest;
  c.intent=visibleSaved?.intent;
  c.reference=visibleSaved?.reference;
  c.anchor=visibleSaved?.anchor;
  includeContext.checked=visibleSaved?.share??true;
  draft.value = visibleSaved?.text ?? "";
  attachments.restore(continuation,visibleSaved?.attachments);
  at.restoreRoutes(draft,visibleSaved?.routes,visibleSaved?.skills);
  setEngine(replyEngine, visibleSaved?.engine ?? c.engine);
  paint("detail-error",html``);
  byId<HTMLDetailsElement>("history").open = false;
  byId<HTMLDetailsElement>("log-block").open = false;
  terminal("log", "");
  if(resuming)drawTree();
  else setScope(conversationScope(c),!!(c.poly||c.parent||c.executionRoot));
  c.focusLatest=!resuming&&!c.job;
  drawConversation(c, true);
  // Repaint the exact frame we had. The normal poll will advance it without
  // re-opening a job, changing the project or starting another detail read.
  if(resuming)return;
  restoreCursor(draft,visibleSaved);
  reading.focusForReading();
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
  revealRow(session);
  if(session.fork_parent)state.closedForks?.delete(session.fork_parent);
  const execution=session.execution_root;
  const origin=execution && (data?.sessions.find(s=>s.key===execution) ||
    (current?.session?.key===execution ? current.session :
      current?.executionRoot?.key===execution ? current.executionRoot : undefined));
  if(origin && execution!==session.key){
    state.polyOpen!.add(origin.key);
    switchView({key:session.key,engine:session.engine,session,detail,executionRoot:origin});
    drawDrawer();
    return;
  }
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
  if(focus&&!hasDraft(newPrompt) && flow.active)flow.setMode(false);
  const scope = id || state.activeProjectOrSpaceId;
  const target = data ? targetProject(data.projects, scope) : scope;
  if (id) state.expanded.add(target);
  if (state.engineFilter !== "all") setEngine(newEngine, state.engineFilter);
  setScope(target);
  if (focus) newPrompt.focus();
}

async function openFile(button:HTMLElement) {
  const path = data?.handoff.path;
  if (!path?.startsWith("/") || path.startsWith("//") || displayedScope !== (documentScope ?? state.activeProjectOrSpaceId)) return;
  const cwd=path.replace(/\/\.agent-context\/HANDOFF\.md$/i,"");
  await files.open(button,"file://"+path.split("/").map(encodeURIComponent).join("/"),cwd!==path?cwd:undefined);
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
  paint("modal", projectForm(data.projects, parentId || state.activeProjectOrSpaceId, !parentId, p),true);
  setupBindings(modal);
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

// Attaching is an explicit decision. Ordinary same-session replies never open this dialog.
async function attachNative(item:Conversation,sendAfter=false,lockProject=false){
  const source=item.session;
  if(!data||!source||source.poly||confirmBox.open)return;
  if(source.is_sidecar||["feishu","scheduled"].includes(source.session_kind||""))throw Error("托管会话不能接入主会话");
  const project=conversationScope(item);
  const defaultProject=targetProject(data.projects,project);
  const rooms=sendAfter?[]:data.sessions.filter(s=>s.poly&&s.project_id===project&&s.live_state!=="running"&&!roomBusy(s.poly));
  const original=draft.value;
  const share=includeContext.checked;
  paint("confirm",html`<form method="dialog" class="context-view attach-native">
    <h2 id="confirm-title">接入主会话</h2>
    <p class="clip" title="${source.title}">${source.title}</p>
    <label>所属项目<select id="attach-project" ${lockProject&&"disabled"}>${projectOptions(data.projects)}</select></label>
    <label id="attach-existing" hidden>主会话<select id="attach-room">
      <option value="">新建主会话</option>
      ${rooms.map(s=>html`<option value="${s.key}">${s.title}</option>`)}
    </select></label>
    <label>带入历史<select id="import-count">
      <option value="0">仅同步后续</option><option value="1">最近一轮</option>
      <option value="3">最近三轮</option><option value="60">当前可读历史（最多 60 条消息）</option>
    </select></label>
    <small>原生会话保留完整历史，后续对话同步到主会话。</small>
    <footer><button value="cancel">取消</button><button value="ok" class="primary">${sendAfter?"接入并发送":"接入"}</button></footer>
  </form>`,true);
  const group=byId<HTMLSelectElement>("attach-project");
  const room=byId<HTMLSelectElement>("attach-room");
  const count=byId<HTMLSelectElement>("import-count");
  group.value=defaultProject;
  if(sendAfter&&share)count.value="3";
  const choices=()=>{
    byId("attach-existing").hidden=!rooms.length||group.value!==project;
    room.value="";
  };
  group.onchange=choices;
  choices();
  confirmBox.returnValue="cancel";
  confirmBox.showModal();
  if(!await new Promise<boolean>(resolve=>confirmBox.addEventListener("close",()=>resolve(confirmBox.returnValue==="ok"),{once:true})))return;
  if(sendAfter&&(current!==item||draft.value!==original||item.poly||item.parent))throw Error("会话或草稿已变化，请重新确认");
  const existing=rooms.find(s=>s.key===room.value);
  const destination=group.value;
  const result=await tool<{root:string;room:Room}>("app_dispatch",{engine:"poly",prompt:"",
    session_id:JSON.stringify({action:"attach",root:source.key,project,destination,room:existing?.key,version:existing?.poly?.version,count:Number(count.value)})});
  if(!result.room||!result.root)throw Error("请刷新查看主会话，未发送指令");
  const root=result.root;
  const created=existing?{...existing,poly:result.room}:{...source,project_id:destination,poly:result.room,key:root,
    id:root.slice(root.indexOf(":")+1),pinned:false,library_scope:"" as const,fork_parent:undefined};
  state.expanded.add(destination);
  const space=data.projects.find(p=>p.id===destination)?.parent_id;
  if(space)state.expanded.add(space);
  if(!sendAfter)state.polyOpen!.add(root);
  if(state.pinnedOnly||state.query||state.engineFilter!=="all"||state.kindFilter!=="all"){
    clearFilters();
    state.expanded.add(destination);
    if(space)state.expanded.add(space);
  }
  return {created,root,existing};
}

function resumeDestination(c:Conversation){
  if(!c.poly||c.reference?.sources.length!==1||c.reference.manual)return;
  return sourceThread(c.poly,c.reference.sources[0]);
}
async function visitSource(c:Conversation,seq:number){
  const preview=c.reference?.sources.find(q=>q.seq===seq)||
    c.poly?.events?.flatMap(e=>e.reply_sources||[]).find(q=>q.seq===seq);
  while(current===c){
    if(showSource(seq))return;
    if(c.expanding||!c.detail?.turn_page?.more)break;
    const previous=c.turnCount;
    await loadConversation(true);
    if(previous===c.turnCount)break;
  }
  if(current!==c)return;
  if(!preview||confirmBox.open)throw Error("原回复不在当前记录中");
  paint("confirm",html`<form method="dialog"><h2 id="confirm-title">${engines[preview.engine]} · 回复摘录</h2>
    <p>${preview.prompt}</p><pre>${preview.reply}</pre><footer><button autofocus>关闭</button></footer></form>`);
  confirmBox.showModal();
}
// Continue in the stopped native thread. This prepares a new, editable
// message only. Never resubmit the original instruction or replace a draft.
function draftContinue(c:Conversation,id:string) {
  if(pending.has(replyKey(c))||hasDraft(draft)||c.reference||c.intent)
    throw Error("请先处理输入框中的草稿或引用");
  if(c.poly){
    const e=c.poly.events?.find(e=>e.job===id&&e.status==="cancelled"&&!e.coordination);
    if(!e?.native||!c.poly.members.some(m=>m.key===e.native&&!m.unavailable&&m.engine===e.engine)||
       c.poly.missing?.includes(e.native))throw Error("原会话暂时不可用，请先刷新");
    c.dest=e.native;
    // Keep an unrelated, later answer out of this continuation.
    includeContext.checked=false;
    setEngine(replyEngine,e.engine);
    drawControls(c);
    if(replyTarget.value!==e.native)throw Error("原会话暂时不可用，请先刷新");
  }else{
    const j=c.job||c.detail?.jobs[0];
    if(!j||j.id!==id||j.status!=="cancelled"||activeJob(c)||j.engine!==c.engine||
       !(j.resolved_session_id||j.session_id)||(j.resolved_session_id||j.session_id)!==sessionId(c))
      throw Error("执行记录已更新，请刷新会话");
    c.dest=undefined;
    setEngine(replyEngine,c.engine);
  }
  draft.value="继续";
  draft.dispatchEvent(new Event("input",{bubbles:true}));
  drawControls(c);
  draft.focus({preventScroll:true});
  draft.select();
}
async function runAction(action: string, id: string, item=current,jobId="") {
  const task = drawerTab==="records"?records.find(id):
    (drawerTab==="trace"&&traceInfo?.task.id===id?traceInfo.task:undefined) || data?.tasks.find(t => t.id === id);
  const project = data?.projects.find(p => p.id === id);
  const s = data?.sessions.find(item => item.key === id);
  const room=item?.poly||item?.parent?.poly||item?.executionRoot?.poly;
  const control=(args:Record<string,unknown>)=>tool<{root?:string}>("app_dispatch",{
    engine:"poly",prompt:"",session_id:JSON.stringify({root:room?.root,...args})});
  if(action==="open-codex"){
    if(!item||item!==current||item.poly||item.engine!=="codex"||!id||sessionId(item)!==id||
       activeJob(item)||item.detail?.session.live_state!=="running")throw Error("会话已变化，请刷新");
    await tool("app_dispatch",{engine:"poly",prompt:"",session_id:JSON.stringify({action:"open-owner",sid:id,for_stop:true})});
    return;
  }
  if(action==="open-owner"){await openOwner(tool,id);return}
  if(action==="draft-continue"){
    if(item&&current===item)draftContinue(item,id);
    return;
  }
  if(action.startsWith("group-")){
    const group=item?.poly?.events?.find(e=>e.coordination?.run===id)?.coordination;
    const op=action.slice(6);
    if(item!==current||!group||jobId&&!group.steps.some(s=>s.job===jobId&&
       (op==="retry_step"?s.can_retry:["queued","running","waiting"].includes(s.status))))
      throw Error("执行记录已变化，请刷新");
    try{
      const response=await controlGroup(tool,confirmAction,group,op,jobId);
      if(response?.message)notify(response.message);
    }finally{await refresh(true)}
    return;
  }
  if(action.startsWith("quote-")){
    if(!item?.poly||current!==item)return;
    if(action==="quote-source")return visitSource(item,Number(id));
    if(action==="quote-choose"){
      replySettings.open=true;placeMenus();
      (byId("reply-target-field").hidden?separate:replyTarget).focus();
      return;
    }
    if(pending.has(replyKey(item)))return;
    if(item.intent?.kind==="steer")throw Error("正在补充本轮。请先取消补充，再选择要回复的消息");
    const previous=item.reference;
    const ref=changeQuote(item.poly,previous,Number(id),action==="quote-remove",replyEngine.value as Engine,item.dest);
    item.reference=ref;
    if(ref&&previous?.manual){
      item.reference={...ref,manual:true};
    }else if(ref){
      item.dest=resumeDestination(item);
      setEngine(replyEngine,ref.sources.length===1?ref.sources[0].engine:item.engine);
    }else if(previous){
      item.dest=previous.initial.dest;
      setEngine(replyEngine,previous.initial.engine);
    }
    replySettings.open=false;
    drawControls(item);
    updatePressed(ref);
    reading.view.reflow();
    draft.focus({preventScroll:true});
    return;
  }
  if(action==="session-memory"||action==="session-records"){
    if(!item?.session)return;
    const key=item.key;
    const mode=action==="session-memory"?"notes":"list";
    if(current?.key!==key){
      const row=data?.sessions.find(s=>s.key===key);
      if(!row)throw Error("会话已变化，请重新打开");
      openSession(row);
    }else closeMobile();
    if(!current||current.key!==key||current.job||current.executionRoot)throw Error("会话已变化，请重新打开");
    if(current.detail){
      if(!studio.show(mode))throw Error("当前会话暂不可用");
    }else{
      management={view:current,mode};
      if(item===current)await loadConversation();
    }
    return;
  }
  if(action.startsWith("queue-")){
    try{await turns.change(action.slice(6),id)}
    finally{if(action!=="queue-expand")loadTurns(current)}
    return;
  }
  if(action.startsWith("turn-")){
    if(!item||item!==current||pending.has(replyKey(item)))return;
    turns.close();
    replySettings.open=false;
    if(action==="turn-new"){
      if(!item.poly||separate.hidden||item.intent||mentions(draft.value).length)return;
      item.dest=item.dest===""?resumeDestination(item):"";
      setupChoices(replyEngine);
    }else if(action==="turn-clear"){
      if(item.intent)item.intent=undefined;
      else{item.dest=resumeDestination(item);setupChoices(replyEngine)}
    }else if(action==="turn-steer"||action==="turn-after"){
      if(item.reference&&action==="turn-steer")throw Error("引用将作为下一轮发送。如需补充本轮，请先取消引用");
      markCurrentDraftEdited();
      item.intent=turns.bind(action==="turn-steer"?"steer":"after",id);
    }
    drawControls(item);
    draft.focus({preventScroll:true});
    return;
  }
  if(action==="native-review"){reviewNative(id);return}
  if(action.startsWith("decision-")){
    if(action==="decision-link"){await tool("app_open_reference",{target:id});return}
    if(!room)throw Error("请先打开主会话");
    const card=byId("req-"+id);
    const args=replyArgs(id,action.slice(9));
    const buttons=card.querySelectorAll("button");
    buttons.forEach(b=>b.disabled=true);
    try{await control(args)}
    finally{buttons.forEach(b=>b.disabled=false);await refresh(true)}
    return;
  }
  switch (action) {
    case "continue-stopped":{
      if(!room||roomBusy(room)||!room.events?.some(e=>e.can_continue&&e.job===id))throw new Error("请刷新会话");
      try{await control({action:"continue-stopped",job:id,version:room.version})}
      finally{await refresh(true)}
      break;
    }
    case "jump-request":document.querySelector(".decision")?.scrollIntoView({block:"center",behavior:"smooth"});break;
    case "context-view":
      if(room){paint("confirm",sharedView(room,replyTarget.value,includeContext.checked,!!mentions(draft.value).length),true);confirmBox.showModal()}
      break;
    case "exclude-turns":{
      if(!room)break;
      const seqs=id.split(",").map(Number);
      await control({action:"exclude",seqs,exclude:!room.events?.find(e=>e.seq===seqs[0])?.excluded,version:room.version});
      await refresh(true);break;
    }
    case "room-attach":{
      if(!item?.session||item.session.poly)break;
      const old=item.session.key;
      const attached=await attachNative(item);
      if(!attached)break;
      const {root,created,existing}=attached;
      await refresh(false);
      const row=data?.sessions.find(s=>s.key===root)||created;
      const saved=current?.key===old?replyDraft(current):drafts.get(old);
      const carry=saved?.text||saved?.skills?.length||saved?.attachments?.length;
      const dest=existing?"native/"+old:root;
      if(saved&&carry)drafts.set(dest,{text:saved.text,engine:item.session.engine,share:saved.share,skills:saved.skills,routes:saved.routes,attachments:saved.attachments});
      openSession(row);
      if(existing&&carry)await runAction("poly-native",old);
      drafts.delete(old);
      break;
    }
    case "mode":flow.setMode(!flow.active);newPrompt.focus({preventScroll:true});break;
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
    case "at-retry":{
      const room=item?.poly;
      if(!item||!room||roomBusy(room)||confirmBox.open)throw new Error("请等待当前协作完成后再试");
      const [lead,number]=id.split(":");
      const c=room.events?.find(e=>e.job===lead)?.coordination;
      const step=c?.steps.find(s=>s.step===Number(number));
      if(!c||!step?.retry?.length)throw new Error("步骤已更新，请刷新");
      const args={root:room.root,project_id:conversationScope(item),version:room.version,
        lead,step:step.step,expected_job_id:step.job||""};
      paint("confirm",retryDialog(c,step),true);
      confirmBox.returnValue="cancel";
      confirmBox.showModal();
      const proceed=await new Promise<boolean>(resolve=>confirmBox.addEventListener("close",
        ()=>resolve(confirmBox.returnValue==="ok"),{once:true}));
      if(!proceed)break;
      if(current?.poly?.root!==args.root||current.poly.version!==args.version)throw new Error("会话已更新，请重新确认");
      const form=new FormData(byId<HTMLFormElement>("retry-step"));
      try{
        await tool("app_mention_retry",{...args,downstream:form.has("downstream"),
          ...(form.has("lookup")&&step.search?{search:step.search.signature}:{})});
        notify("已提交第 "+step.step+" 步，已完成的步骤不会重复执行");
      }finally{await refresh(true)}
      break;
    }
    case "at-visit":{
      const [engine,...parts]=id.split(":");
      const before=current;
      const response=await tool<Detail>("app_get_session_detail",{engine,session_id:parts.join(":"),turns:16});
      if(current===before&&response.session.key===id)openSession(response.session,response);
      break;
    }
    case "fork-fold":toggle(state.closedForks!,id);drawTree();break;
    case "poly-fold":toggle(state.polyOpen!,id);drawTree();break;
    case "poly-native":{
      const parent=(current?.poly?.members.some(m=>m.key===id)?current.session:undefined)||
        data?.sessions.find(x=>x.poly?.members.some(m=>m.key===id))||
        (current?.poly?current.session:current?.parent);
      const member=parent?.poly?.members.find(m=>m.key===id);
      if(!member||!parent)throw new Error("请刷新会话");
      state.polyOpen!.add(parent.key);
      switchView({key:"native/"+id,engine:member.engine,session:nativeRow(parent,member),parent});
      break;
    }
    case "back-poly":{
      const parent=current?.executionRoot||current?.parent;
      if(parent)openSession(data?.sessions.find(s=>s.key===parent.key)||parent);
      break;
    }
    case "library":await library.open();break;
    case "archive-session":case "trash-session":{
      const row=data?.sessions.find(s=>s.key===item?.session?.key);
      if(row)await library.remove(row,action==="archive-session"?"archive":"trash");
      break;
    }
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
    case "scope":changeFold(id,true);break;
    case "kind":
      if(Object.hasOwn(sessionKinds,id)&&id!==state.kindFilter){
        state.kindFilter=id as TreeState["kindFilter"];
        filterTree(state.engineFilter,search.value.trim());
      }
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
      clearFilters();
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
    case "close-modal": closeModal(); break;
    case "session": if (s) openSession(s); break;
    case "older-turns":if(current?.session?.key===id)await loadConversation(true);break;
    case "jump-latest":reading.toEnd();break;
    case "native-confirm":{
      const source=current,run=source && nativeRun(source,id);
      const request=run?.delivery;
      if(!source || !run || id!==run.id || request?.phase!=="confirm" || !request.token || confirmBox.open)return;
      if(!await confirmAction("沿用 Codex 原会话设置？",(request.reason||"")+"。本轮沿用原会话权限。","确认发送",promptText(run.prompt)))return;
      if(current!==source || nativeRun(source,id)?.delivery?.token!==request.token)return;
      await tool("app_dispatch",{engine:"codex",prompt:"",return_job_id:id,workspace_approval:request.token});
      await refresh(true);
      break;
    }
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
      const run=current && nativeRun(current,id);
      const phase=run?.id===id && run.delivery?.phase;
      if(phase==="active"){notify("请在 Codex 原会话停止");return}
      if (!id || !await (phase ? confirmAction("取消本次发送？","若 Codex 已接收，请在原会话中停止。","取消发送"):
          confirmAction("停止执行？", "将请求中断当前任务。已完成的操作不会撤销。", "停止"))) return;
      const res = await tool<{ message?: string;stop_state?:StopState }>("app_cancel_job", { job_id: id });
      // An in-line status stays current across polls. Avoid a stale "stopping"
      // toast covering the composer after the request has already finished.
      if(!res.stop_state||res.stop_state==="external"||res.stop_state==="unconfirmed")
        notify(res.message||stopping(res.stop_state)||(res.stop_state==="external"?"请在原会话中停止":"已发送停止请求"));
      await refresh(true);
      break;
    }
    case "maintenance": showMaintenance(maintenance.hidden); break;
    case "assistant-setup": showMaintenance(false);welcome.show(false);break;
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
    case "scan": if(data?.setup&&data.setup.revision>=0)welcome.show(false);else await scan();break;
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

function finishDraft(c:Conversation,text:string,intent?:Intent,resetRoute=false,skills:PickedSkill[]=[]){
  const saved=drafts.get(c.key);
  if(saved?.text!==undefined&&sameDraftText(saved.text,text)&&saved.intent===intent&&JSON.stringify(saved.skills||[])===JSON.stringify(skills))drafts.delete(c.key);
  else if(saved?.intent===intent&&saved)saved.intent=undefined;
  if(current?.key!==c.key||current.intent!==intent)return;
  current.intent=undefined;
  if(sameDraftText(draft.value,text)&&JSON.stringify(at.skills(draft))===JSON.stringify(skills)){
    draft.value="";at.restoreRoutes(draft);
    attachments.clear(continuation);
    current.anchor=undefined;
    if(resetRoute){
      current.dest=undefined;includeContext.checked=true;
      if(current.reference){
        current.reference=undefined;
        updatePressed();
        setEngine(replyEngine,current.engine);
      }
    }
  }
  replySettings.open=false;
  drawControls(current);
}
function showQueued(item:{status:string;error?:string}){
  notify(item.error||(item.status==="failed"?"未发送，请查看待发消息":"已加入待发队列"));
  loadTurns(current);
  schedulePoll();
}
async function submit(form: HTMLFormElement, run: boolean) {
  if (form.dataset.loading && !(form===newForm&&flow.active)) throw new Error("正在读取模型，请稍后再试");
  if (form.querySelector('[data-action="pick"]:disabled')) throw new Error("请先完成文件夹选择");
  const fd = new FormData(form);
  const value = (key: string) => String(fd.get(key) || "").trim();
  const list = (key: string) => value(key).split(key === "keywords" ? /[\n,，]+/ : /\n+/).map(s => s.trim()).filter(Boolean);
  const project_id = value("project_id");
  const engine = form===continuation?replyEngine.value:value("engine");
  if(form===newForm&&run&&data?.setup&&!flow.active&&data.engines[engine as Engine]?.available===false){
    welcome.show(false);
    throw new Error("未检测到所选助手，已保留草稿");
  }
  const prompt = String(fd.get("prompt") || "");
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
  const field=form===newForm?newPrompt:draft;
  const skills=form===newForm||form===continuation?at.skills(field):[];
  if(skills.length&&(!run||(form===newForm?flow.active:current?.intent?.kind==="steer")))
    throw Error("技能请随常规消息发送，或先移除技能标签");
  if(form===newForm&&flow.active){
    const origin=current;
    const paths=directories(folders);
    const extra=extraDirectories(newForm,paths.slice(1));
    const selected=paths.length?[paths[0],...extra]:[];
    if(flow.origin==="__missing__")throw new Error("请重新选择首步会话");
    const steps=flow.read();
    const flowPrompt=attachments.withPrompt(newForm,prompt);
    const r=await tool<{task:Task;run?:{ok:boolean;error?:string}}>("app_workflow",{
      project_id,prompt:flowPrompt,steps,session_id:flow.origin||undefined,cwd:selected[0],extra_dirs:paths.length?selected.slice(1):extra,
      idempotency_key:requestId(),run_immediately:run});
    if(sameDraftText(newPrompt.value,String(fd.get("prompt")||""))){newPrompt.value="";attachments.clear(newForm)}
    if(r.run?.ok===false)notify(r.run.error||"启动失败");
    if(current===origin&&!hasDraft(newPrompt)&&flow.active&&!drawer.open&&!modal.open)showTrace(r.task.id);
    await refresh();return;
  }
  if (form.id === "modal-project-form") {
    const creating = !editing;
    const kind = editing?.kind || value("kind");
    if (!value("name")) throw new Error("请填写名称");
    if(data?.harness_projects_version!==1)throw new Error("项目设置服务版本较旧，请重新打开 Poly Hub 后再保存");
    const { project } = await tool<{ project: Project }>("app_upsert_project", {
      id: editing?.id, name: value("name"), kind,
      parent_id: kind === "group" ? "" : value("parent_id"),
      description: value("description"), cwds: directories(byId("project-folders")), keywords: list("keywords"),
      agy_projects: projectBindingsPayload(form), handoff_path: value("handoff_path"),
    });
    if (project.parent_id) state.expanded.add(project.parent_id);
    if (version === modalVersion) closeModal();
    state.expanded.add(project.id);
    if (creating && !current) state.activeProjectOrSpaceId = project.id;
    await refresh(true);
    notify(kind === "group" ? "空间已保存" : "项目已保存");
    return;
  }

  // Steer the exact acknowledged native turn. Treat @ tokens as literal
  // user input and never fall through to a new turn on failure.
  if(form===continuation&&current?.intent?.kind==="steer"){
    if(current.reference)throw Error("请先取消引用或取消补充本轮");
    if(!prompt.trim())throw Error("请填写补充内容");
    if(data?.turns_version!==1)throw Error("补充通道暂不可用，草稿已保留");
    const source=current;
    const steering=current.intent;
    const steered=attachments.withPrompt(form,prompt);
    try{
      await turns.supplement(steering,steered);
      finishDraft(source,prompt,steering);
      notify("原生助手已接收补充");
    }finally{loadTurns(current)}
    return;
  }
  // Linked native views do not offer @ delegation. The text belongs to
  // their original recipient even when it names another assistant.
  const nativeOnly=form===continuation&&!!(current?.parent||current?.executionRoot);
  const invited=nativeOnly?[]:mentions(prompt);
  const routed=attachments.withPrompt(form,at.encode(field,prompt,engine as Engine,invited));
  const sameSkills=(other:PickedSkill[]=[])=>JSON.stringify(other)===JSON.stringify(skills);
  const unchangedDraft=()=>sameDraftText(field.value,prompt)&&sameSkills(at.skills(field));
  const clearSent=()=>{
    field.value="";
    at.restoreRoutes(field);
    attachments.clear(formFor(field));
    if(field===newPrompt)at.sync(field,!flow.active);
  };
  if(invited.length&&data?.mention_routing!==1)throw new Error("协作服务还未更新，请重新进入 Poly Hub。草稿已保留。");
  if(invited.length>8)throw new Error("一轮最多 @ 助手 8 次");
  if(invited.length&&!run)throw new Error("@ 编排请直接发送，或在助手名前加反斜杠作为普通文字保存");
  if(invited.length&&form===continuation&&(!current||!sessionId(current)))
    throw new Error("请在主会话中使用 @ 编排");
  slash.close();at.close();
  // Only single-agent dispatch accepts a turn-level permission. A saved
  // task does not run and @ delegates use their own configured defaults.
  const access=invited.length?undefined:accessChoice(form,engine as Engine);
  const permissions=form===newForm&&!run?undefined:access?.args;
  if(permissions?.permission_mode&&data?.interaction_version!==1)
    throw Error("当前发送方式不能应用所选权限，请核对后重新选择");
  const resetChoice=consumeChoice(form);
  const commitChoices=()=>{
    access?.commit();
    if(resetChoice()&&(form===newForm||current))setupChoices(form===newForm?newEngine:replyEngine);
  };
  const choice = {...selection(form),...permissions,...(skills.length?{skills}:{})};
  let started: Job | undefined;
  let target = current;
  if (form === continuation && target) {
    if (!routed.trim()) throw new Error("请填写执行指令");
    const from = sourceFor(target);
    const modern=data?.turns_version===1;
    const intent=target.intent;
    if(assign.disabled||(!modern&&activeJob(target)))return;
    if(!modern&&intent)throw Error("服务暂不支持此发送方式，草稿已保留");
    turns.close();
    const customTarget=target.dest!==undefined && target.dest!==from.engine+":"+from.sessionId;
    if(target.executionRoot && (engine!==from.engine || customTarget))
      throw new Error("请返回主会话切换助手");
    if(target.poly||target.parent||engine!==from.engine||invited.length||customTarget){
      if(!from.sessionId||(!modern&&roomBusy(target.poly)))throw new Error("请等待当前会话就绪");
      const parent=target.parent;
      let room=target.poly||parent?.poly;
      let root=room?.root||from.engine+":"+from.sessionId;
      if(!parent&&byId("route-tools").hidden)throw new Error("该会话不支持切换助手");
      const dest=parent?target.engine+":"+from.sessionId:replyTarget.value;
      if(dest==="__missing__")throw new Error(byId("reply-target-field").hidden?
        "原生会话已不可用，请重新选择助手后再发送":"请重新选择原生会话");
      const quoted=!parent&&target.reference?.sources.length?target.reference.sources.map(q=>q.seq):undefined;
      if(quoted&&(!modern||room?.reply_version!==1))throw Error("当前服务无法发送引用，请刷新。草稿已保留");
      const anchor=modern&&!parent&&!quoted&&!intent&&includeContext.checked&&room?.reply_version===1?
        target.anchor??visibleReply(room):undefined;
      const kind=parent?"native":quoted||modern&&target.dest===""&&!invited.length?"call":"say";
      const attachmentDirs=extraDirectories(form);
      const before=draft.value;
      let newLock="";
      const share=!parent&&includeContext.checked;
      if(!room&&target.session){
        const old=target.key;
        const attached=await attachNative(target,true,!!dest&&dest!==root);
        if(!attached)return;
        root=attached.root;
        room=attached.created.poly!;
        if(current!==target||!unchangedDraft()){
          await refresh(false);
          throw Error("已接入主会话，草稿已变化，未发送指令");
        }
        target.key=root;
        target.session=attached.created;
        target.poly=room;
        target.detail=undefined;
        drafts.delete(old);
        newLock=replyKey(target);
        pending.add(newLock);
        setScope(attached.created.project_id);
        drawControls(target);
      }
      let job:Job;
      try{
        const method=invited.length?"app_mention_send":"app_poly_send";
        const args={
          root,version:room?.version||0,project_id:parent?.project_id||target.session?.project_id||from.projectId,engine,
          target:dest,...(modern&&!dest&&(target.dest===""||engine!==from.engine)?{continuation_mode:"new"}:{}),
          ...(invited.length?{invited,token:requestId()}:{kind}),prompt:routed,include:share,...choice,
          ...(attachmentDirs.length?{extra_dirs:attachmentDirs}:{}),
          ...(quoted?{kind,reply_to:quoted}:anchor?{anchor_seq:anchor}:{})
        };
        if(modern){
          markDraftSent(target,before,intent,skills);
          const result=await turns.submit(method,args,intent);
          commitChoices();
          if(result.queued){
            finishDraft(target,before,intent,true,skills);
            showQueued(result.queued);
            return;
          }
          job=result.job!;
        }else {
          markDraftSent(target,before,intent,skills);
          ({job}=await tool<{job:Job}>(method,args));
          commitChoices();
        }
      }catch(err){
        if(newLock)await refresh(true);
        throw err;
      }finally{if(newLock)pending.delete(newLock)}
      if(drafts.get(target.key)?.text!==undefined&&sameDraftText(drafts.get(target.key)!.text,before)&&sameSkills(drafts.get(target.key)?.skills))drafts.delete(target.key);
      if(current?.key===target.key){
        target=current;
        const unchanged=unchangedDraft();
        if(unchanged){clearSent();target.anchor=undefined;target.reference=undefined;updatePressed()}
        if(target.intent===intent)target.intent=undefined;
        replySettings.open=false;
        if(parent){
          if(parent.poly)parent.poly.version++;
          target.continuation=job;
        }else{
          const base=target.session;
          const first:Room=room||{root,version:0,owner:root,members:[
            {key:root,engine:from.engine,label:from.title,ack:0,last:0}]};
          target.poly={...first,version:first.version+1,events:modern?first.events:undefined};
          target.job=target.continuation=undefined;
          target.key=root;
          target.session=base?{...base,poly:target.poly}:({...data?.sessions.find(x=>x.key===root),
             key:root,id:from.sessionId,engine:from.engine,title:from.title,project_id:from.projectId,
             cwd:from.cwd,poly:target.poly} as Session);
          if(!modern)target.detail=undefined;
          if(unchanged){
            target.dest=undefined;
            includeContext.checked=true;
            setEngine(replyEngine,kind==="call"?target.engine:engine as Engine);
          }
          if(kind==="say")target.engine=engine as Engine;
        }
      }
      await refresh(true);
      return;
    } else {
      const args={
        project_id: from.sessionId||target.job ? from.projectId : targetProject(data?.projects || [], from.projectId),
        engine, session_id: from.sessionId || undefined, cwd: from.cwd,
        extra_dirs: extraDirectories(form,from.extra_dirs||[]), prompt:routed,
        idempotency_key:requestId(), ...choice,
      };
      if(modern){
        markDraftSent(target,prompt,intent,skills);
        const result=await turns.submit("app_dispatch",args,intent,from.sessionId?undefined:target.job?.id);
        commitChoices();
        if(result.queued){
          finishDraft(target,prompt,intent,false,skills);
          showQueued(result.queued);
          return;
        }
        started=result.job;
        if(current?.key===target.key&&current.intent===intent)current.intent=undefined;
      }else {
        markDraftSent(target,prompt,intent,skills);
        started=(await tool<{job:Job}>("app_dispatch",args)).job;
        commitChoices();
      }
    }
    if(current?.key===target.key)target=current;
    if(current===target){
      if(unchangedDraft())clearSent();
      replySettings.open=false;
    }
    if (drafts.get(target.key)?.text === fd.get("prompt")&&sameSkills(drafts.get(target.key)?.skills)) drafts.delete(target.key);
  } else if (form === newForm) {
    if (!routed.trim()) throw new Error("请填写任务指令");
    const paths = directories(folders);
    const extra=extraDirectories(newForm,paths.slice(1));
    const selected=paths.length?[paths[0],...extra]:[];
    const payload = { project_id, engine, prompt:routed, idempotency_key:requestId(), ...choice,
      cwd: selected[0], extra_dirs: paths.length?selected.slice(1):extra };
    if (run) {
      const result=await tool<{job:Job;root?:string;room?:Room}>(invited.length?"app_mention_send":"app_dispatch",
        invited.length?{...payload,token:requestId(),invited}:payload);
      commitChoices();
      if(result.root&&result.room){
        const {job,root,room}=result;
        // Only a successful creation can take us out of an incompatible
        // filter. Do not disturb a different view while a send is in flight.
        if(current===target && unchangedDraft() &&
            (state.kindFilter==="native" || state.pinnedOnly || state.query ||
             state.engineFilter!=="all" && state.engineFilter!==engine))clearFilters(false);
        state.expanded.add(project_id);
        const space=data?.projects.find(row=>row.id===project_id)?.parent_id;
        if(space)state.expanded.add(space);
        if(form===newForm&&unchangedDraft()){setDirectories(folders, [], projectFolders());showCwd(false)}
        if(unchangedDraft())clearSent();
        at.sync(newPrompt,true);
        await refresh(false);
        if(current===target&&!hasDraft(newPrompt)){
          const row=data?.sessions.find(s=>s.key===root);
          const session=row||{id:root.slice(root.indexOf(":")+1),key:root,engine:job.engine,project_id:project_id,
            title:routed.trim().slice(0,60),cwd:job.cwd,live_state:"running",poly:room} as Session;
          openSession({...session,poly:session.poly||room});
        }
        return;
      }
      started=result.job;
    } else {
      await tool("app_create_task", { ...payload, title: prompt.trim().split("\n")[0].slice(0, 48), run_immediately: false });
      commitChoices();
    }
    if(unchangedDraft())clearSent();
    if (JSON.stringify(paths) === JSON.stringify(directories(folders)) && !hasDraft(newPrompt)) {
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
    if (target === current && !modal.open && !drawer.open && (form!==newForm||!hasDraft(newPrompt)))
      openJob(started,started.relay_mode==="handoff",true);
  } else notify("已存为待办");
  await refresh(!started && !!current);
  if (!started && target === current && !modal.open && !drawer.open && !hasDraft(newPrompt)) {
    records.reset();
    openDrawer("records");
  }
}

const extras=byId<HTMLDetailsElement>("compose-extra");
function closeReplyOptions(target:Element){
  if(!target.closest("#turn-options"))turns.close();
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
  if(action.startsWith("group-"))event.preventDefault();
  if(action==="run-toggle"||action==="native-stop"){
    const box=b.closest(".run-shell");
    const toggle=box?.querySelector<HTMLButtonElement>(".run-toggle");
    const details=box?.querySelector<HTMLElement>(".run-details");
    if(!toggle||!details){
      if(action==="native-stop")notify("这轮由 Codex 控制，请在 Codex 客户端的对应会话中停止。");
      return;
    }
    const explain=action==="native-stop";
    const expand=explain||details.hidden;
    const help=details.querySelector<HTMLElement>(".run-help");
    if(help)help.hidden=!explain;
    toggle.setAttribute("aria-expanded",String(expand));
    toggle.title=expand?"收起执行详情":"展开执行详情";
    details.hidden=!expand;
    if(expand){
      const caption=toggle.querySelector<HTMLElement>(".run-caption")!;
      const update=details.querySelector<HTMLElement>(".run-update")!;
      update.hidden=false;
      const start=data?.jobs.find(j=>j.id===toggle.dataset.id)?.started_at;
      const timer=details.querySelector<HTMLElement>("time")!;
      if(start&&Number.isFinite(Date.parse(start))){
        timer.dataset.start=start;
        timer.hidden=false;
        tickTimer(timer);
      }
    }
    if(expand&&details.getBoundingClientRect().bottom>stream.getBoundingClientRect().bottom)
      details.scrollIntoView({block:"nearest"});
    return;
  }
  if(action==="open-file"){void openFile(b);return}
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
  void once(action.startsWith("group-")?"group:"+id:key, () => runAction(action, id, item,b.dataset.job));
});
listen(document,"submit", event => {
  const form = event.target as HTMLFormElement;
  if (confirmBox.contains(form)||byId("queue-edit").contains(form)) return;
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
  if(current&&(el===replyTarget||event.target===includeContext||el===replyEngine||el.name==="model"||el.name==="reasoning_effort"))
    markCurrentDraftEdited();
  if(current&&el===replyTarget){
    current.dest=el.value;
    if(current.reference)current.reference.manual=true;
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
    slash.close();
    if(el===newEngine){setEngine(el,el.value as Engine);drawComposer()}
    if (el === replyEngine && current) {
      if(current.reference)current.reference.manual=true;
      if(!current.poly||current.dest!=="")current.dest=undefined;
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
  if(welcome.open||library.dialog.open||byId<HTMLDialogElement>("studio").open)return;
  if (composing || event.isComposing || event.keyCode === 229 || event.defaultPrevented || confirmBox.open || byId<HTMLDialogElement>("queue-edit").open) return;
  const target=event.target;
  const step=target instanceof Element ? target.closest<HTMLElement>(".flow-step") : null;
  if (event.key === "Escape") {
    if(turns.dismiss()){event.preventDefault();return}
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
    } else if (target instanceof Element && target.closest("#tree,#engines,#session-kinds")) {
      search.focus();
      search.select();
    } else if (event.target === search && (search.value || state.query)) {
      search.value = "";
      filterTree(state.engineFilter, "");
    } else if (mobileOpen) closeMobile();
    else if(files.active)files.close();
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
    if(!event.altKey && navigate(event,changeFold)){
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
  if (welcome.open || current || drawer.open || modal.open) return;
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
  setEngine(newEngine, filter === "all" ? data?.setup?.lead||"codex" : filter);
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
    Reflect.deleteProperty(state,"agentOpen");
    // Merge both 2.4.0 trees in memory, including a temporary search view.
    // Copy the sets: a failed mount must not mutate the outgoing UI.
    state.expanded=projectFolds(state.expanded);
    state.history=projectFolds(state.history);
    state.expandedSessions=projectFolds(state.expandedSessions);
    restoreChoices(restore.choices);
    auto=restore.auto;
    sessionLimit=restore.sessionLimit;
    lastLaunch=restore.lastLaunch;
    beforeSearch=restore.limitExpanded&&projectFolds(restore.limitExpanded);
    activeBeforeSearch=restore.activeBeforeSearch;
    const native=restore.native;
    search.value=native?.search.text??state.query;
    if(native){
      loadedProjectFolds=true;
      revealScope=false;
      byId("filter-options").hidden=!native.filtersOpen;
      byId("session-filters").setAttribute("aria-expanded",String(native.filtersOpen));
      newPrompt.value=native.fresh.text;
      attachments.restore(newForm,native.fresh.attachments);
      at.restoreRoutes(newPrompt,native.fresh.routes,native.fresh.skills);
      progressView.resume(native.progress);
      restoreResponses(native.responses);
    }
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
  if(restore){primed=true;setupChoices(newEngine)}
  applyTheme(app.getHostContext());
  paint("tree", html`<p class="empty">正在读取会话…</p>`);
  if(restore){
    const saved=restore;
    restore=undefined;
    drawDashboard(saved.data);
    const native=saved.native;
    if(saved.conversation){
      const c=saved.conversation;
      if(!saved.state.kindFilter){
        const selected=c.executionRoot||c.parent||c.session;
        if(selected)revealRow(selected);
      }
      switchView(c,!!native);
    }
    if(native){
      displayedVersion=dashboardVersion;
      showNotice();
      if(native.focus==="stream")reading.focusForReading();
      else if(native.focus)({reply:draft,new:newPrompt,search})[native.focus].focus({preventScroll:true});
      restoreCursor(search,native.search);
      restoreCursor(newPrompt,native.fresh);
      if(current)restoreCursor(draft,drafts.get(current.key));
      reading.view.resume(native.viewport);
      requestAway();
    }
    const tree=byId("tree");
    tree.scrollTop=saved.treeTop;
    if(saved.conversation&&(!saved.state.kindFilter||"agentOpen" in saved.state)){
      // Older snapshots had separate projects or per-assistant folders.
      const selected=tree.querySelector<HTMLElement>('.poly-children [aria-current=true]')||
        tree.querySelector<HTMLElement>('.session[aria-current=true]');
      selected?.scrollIntoView?.({block:"nearest",inline:"nearest"});
    }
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
// The first WebKit view is marked by App.connect(), after mount begins.
function isStandalone(){return document.documentElement.dataset.native==="true"}
function readyForUpdate(){
  if(!connected||!data||files.active||pending.size||activeCalls||pendingResult||composing||
    serviceOffline||flow.active||
    library.dialog.open||replySettings.open||byId<HTMLDetailsElement>("turn-options").open||byId<HTMLDialogElement>("queue-edit").open||mobileOpen||!maintenance.hidden||search.value.trim()!==state.query||
    !byId("cwd-field").hidden||directories(folders).length||byId<HTMLDetailsElement>("history").open||byId<HTMLDetailsElement>("log-block").open||
    document.querySelector('#choice-menu,[aria-expanded="true"][aria-haspopup="menu"],[aria-busy="true"]'))return false;
  if(isStandalone()){
    // An active Harness can outlive this view. Only wait for partial edits,
    // uncommitted actions or a frame that cannot be reconstructed faithfully.
    return !assign.disabled&&!current?.expanding&&(!current||!!current.detail||!!current.job)&&
      !document.querySelector('dialog[open],#mention-list:not([hidden]),#skill-list:not([hidden]),#message-menu:not([hidden]),#compose-extra[open],.decision :focus');
  }
  if(pendingForks.size||data.counts.active_jobs||hasDraft(draft)||hasDraft(newPrompt))return false;
  if(current && (current.intent||activeJob(current)||current.expanding||current.dest!==undefined||!includeContext.checked||
    replyEngine.value!==current.engine||!reading.view.atEnd))return false;
  return true;
}
const checkUpdate=sidebarUpdates(app,version,readyForUpdate,():Snapshot=>{
  // Only pass plain state within this window. Never write a transcript,
  // pending answer, routing choice or draft to the host or browser storage.
  const standalone=isStandalone();
  const keep=new Map(drafts);
  if(current){
    if(standalone)keep.set(current.key,replyDraft(current));
    else keep.delete(current.key);
  }
  const focused=document.activeElement;
  const native:NativeSnapshot|undefined=standalone?{
    fresh:{text:newPrompt.value,routes:at.routes(newPrompt),skills:at.skills(newPrompt),engine:newEngine.value as Engine,
      attachments:attachments.snapshot(newForm),...cursor(newPrompt)},
    search:{text:search.value,...cursor(search)},filtersOpen:!byId("filter-options").hidden,
    focus:focused===draft?"reply":focused===newPrompt?"new":focused===search?"search":focused===stream?"stream":undefined,
    viewport:reading.view.snapshot(),progress:progressView.snapshot(),responses:savedResponses(),
    pendingForks:new Set(pendingForks),
  }:undefined;
  return {data:data!,state,auto,sessionLimit,lastLaunch,drafts:keep,choices:savedChoices(),
    newEngine:newEngine.value as Engine,treeTop:byId("tree").scrollTop,
    collapsed:desktopCollapsed,limitExpanded:beforeSearch,activeBeforeSearch,
    native,conversation:current?{...current,detail:native?current.detail:undefined}:undefined};
},notify,()=>{
  // CSS can move the paragraph without resizing its scroll container.
  const bottom=stream.scrollHeight-stream.clientHeight-stream.scrollTop<2;
  const align=bottom?undefined:reading.view.pin();
  return ()=>{
    if(bottom)stream.scrollTop=stream.scrollHeight;
    else align?.();
    reading.view.sync();
  };
});
boot()?.catch(err => {
  paint("notice", html`<span class="error">Poly Hub 初始化失败 · ${message(err)}</span>`);
});

}
