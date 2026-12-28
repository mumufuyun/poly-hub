#!/usr/bin/env node
/**
 * Poly Hub MCP Server (stdio).
 * Serves the versioned Poly Hub MCP App resource and bridges all UI/model
 * tool calls to the isolated Python backend (server/bridge.py).
 */
import { execFile } from "node:child_process";
import fs from "node:fs/promises";
import { existsSync } from "node:fs";
import os from "node:os";
import path from "node:path";
import { fileURLToPath } from "node:url";
import { promisify } from "node:util";

import {
  RESOURCE_MIME_TYPE,
  registerAppResource,
  registerAppTool,
} from "@modelcontextprotocol/ext-apps/server";
import { createHash, randomUUID } from "node:crypto";
import { McpServer, ResourceTemplate } from "@modelcontextprotocol/sdk/server/mcp.js";
import { StdioServerTransport } from "@modelcontextprotocol/sdk/server/stdio.js";
import { z } from "zod";
import {installedSidebar} from "./installed-sidebar.mjs";
import {openReference} from "./references.mjs";
import { windowArguments, windowSchema } from "./window.mjs";

const execFileAsync = promisify(execFile);
const __dirname = path.dirname(fileURLToPath(import.meta.url));
const BRIDGE_PY = path.join(__dirname, "bridge.py");
const DEFAULT_HTML_PATH = path.join(__dirname, "..", "ui", "dist", "app.html");
const html = await fs.readFile(process.env.AGENT_HUB_APP_HTML || DEFAULT_HTML_PATH, "utf-8");
// Read the installed package identity. UI releases do not change executable server bytes.
const manifest=[".codex-plugin/plugin.json","plugin.json","../package.json"]
  .map(name=>path.resolve(__dirname,"..",name)).find(p=>existsSync(p));
if(!manifest)throw Error("找不到 Poly Hub 版本信息");
const APP_VERSION = JSON.parse(await fs.readFile(manifest,"utf8")).version;
if(!/^\d{1,6}\.\d{1,6}\.\d{1,6}$/.test(APP_VERSION))throw Error("无效的 Poly Hub 版本信息");
const APP_SHA = createHash("sha256").update(html).digest("hex");
const APP_URI = `ui://agent-hub/app-${APP_VERSION}-${APP_SHA.slice(0,12)}.html`;
// Build identity comes only from this installed Codex package. Never resolve
// paths or accept markup from a client, a dashboard record or a conversation.
const sidebarRelease = process.env.POLY_HUB_CODEX==="1" ? Object.freeze({
  version:APP_VERSION,format:1,sha256:APP_SHA
}) : undefined;
// Keep the optional approval token so already-open 1.6.x sidebars can route
// requests to the new handler. Removing it changes the MCP contract hash.
const skillPicks=z.array(z.object({
  seat:z.number().int().min(0).max(8),engine:z.enum(["codex","agy","kimi","deepseek"]),
  name:z.string().min(1).max(96),id:z.string().regex(/^[a-f0-9]{64}$/)
}).strict()).max(8).optional();
const legacyWorkspaceApproval = z.string().regex(/^[a-f0-9]{64}$/).optional();
const APP_ONLY_META = { ui: { visibility: ["app"] } };

function resolveDataDir(argv) {
  for (let i = 0; i < argv.length; i += 1) {
    const arg = argv[i];
    if (arg.startsWith("--data-dir=")) {
      const val = arg.slice("--data-dir=".length).trim();
      if (val) return val;
    }
    if (arg === "--data-dir" && argv[i + 1]) {
      return argv[i + 1].trim();
    }
  }
  return (
    process.env.AGENT_HUB_DATA_DIR ||
    path.join(os.homedir(), ".gemini", "antigravity", "plugin_data", "agent-hub")
  );
}

// The CLI and GUI supply different PLUGIN_DATA defaults on the same Mac.
const requestedDir = resolveDataDir(process.argv.slice(2));
const cliDefault = path.join(os.homedir(), ".gemini", "antigravity-cli", "plugin_data", "agent-hub");
const desktopDefault = path.join(os.homedir(), ".gemini", "antigravity", "plugin_data", "agent-hub");
const DATA_DIR = path.resolve(requestedDir) === cliDefault &&
  !existsSync(path.join(cliDefault,"agent_hub.sqlite3"))
    ? desktopDefault : requestedDir;

async function importAttachment({name,mime,data}) {
  const encoded=String(data||"").replace(/^data:[^;]+;base64,/i,"");
  if(!encoded||encoded.length>32_000_000||!/^[A-Za-z0-9+/]*={0,2}$/.test(encoded) || encoded.length%4===1)
    throw new Error("附件数据无效或超过 20 MB");
  const bytes=Buffer.from(encoded,"base64");
  if(!bytes.length||bytes.length>20*1024*1024)throw new Error("附件为空或超过 20 MB");
  const safe=path.basename(String(name||"附件")).replace(/[^\p{L}\p{N}._-]+/gu,"_").slice(0,120)||"附件";
  const dir=path.join(DATA_DIR,"attachments");
  await fs.mkdir(dir,{recursive:true,mode:0o700});
  const target=path.join(dir,`${Date.now()}-${randomUUID()}-${safe}`);
  await fs.writeFile(target,bytes,{mode:0o600});
  return {ok:true,path:target,name:String(name||safe),mime:String(mime||"application/octet-stream"),size:bytes.length};
}

async function callBridge(subcmd, args = []) {
  // Send large or private payloads through stdin, never as command line arguments.
  const input = args[0] === "--payload" ? args[1] : undefined;
  const fullArgs = [BRIDGE_PY, "--data-dir", DATA_DIR, subcmd,
    ...(input === undefined ? args : ["--payload", "-"])];
  const request = execFileAsync("python3", fullArgs, {
    maxBuffer: 12 * 1024 * 1024,
    timeout: 30000,
    env: { ...process.env, PYTHONIOENCODING: "utf-8" },
  });
  request.child.stdin.on("error", () => {}); // Errors are reported on the awaited process.
  request.child.stdin.end(input);
  try {
    const {stdout} = await request;
    return JSON.parse(stdout);
  } catch (error) {
    const reason = error.killed ? "读取超时" : error.code === "ERR_CHILD_PROCESS_STDIO_MAXBUFFER" ?
      "返回内容过大" : "本地服务未正常响应";
    throw new Error(`${reason}（${subcmd}）`);
  }
}

function appResult(data, text = "") {
  return {
    content: [{ type: "text", text: text || JSON.stringify(data) }],
    structuredContent: data,
  };
}

function appError(err) {
  const msg = err instanceof Error ? err.message : String(err);
  return {
    isError: true,
    content: [{ type: "text", text: `Poly Hub 调用失败：${msg}` }],
    structuredContent: { ok: false, error: msg },
  };
}

// A retained thread keeps its one SDK connection and tool list. A compatible
// local update swaps the UI and its handlers together, never repeating an action.
const appHandlers=new Map();
export const sidebarApi={
  release:sidebarRelease,page:html,bridge:callBridge,
  contract(){
    const schemas=[...appHandlers].map(([key,{inputSchema}])=>[key,z.toJSONSchema(inputSchema,{io:"input"})]);
    return createHash("sha256").update(JSON.stringify(schemas)).digest("hex");
  },
  async invoke(name,args){
    const {inputSchema,handler}=appHandlers.get(name);
    return handler(await inputSchema.parseAsync(args));
  }
};
const sidebar=installedSidebar(path.join(__dirname,".."),sidebarApi);

function registerAppOnlyTool(server, name, description, inputSchema, handler) {
  appHandlers.set(name,{inputSchema,handler});
  server.registerTool(
    name,
    {
      description,
      inputSchema,
      _meta: APP_ONLY_META,
    },
    async (args = {}) => {
      try {
        const api=name==="app_get_dashboard" ? await sidebar.latest() : sidebar.current;
        const res = api===sidebarApi ? await handler(args || {}) : await api.invoke(name,args||{});
        return appResult(res, "ok");
      } catch (err) {
        return appError(err);
      }
    }
  );
}

// Desktop uses the local server icon for static MCP entrypoints.
const logo = await fs.readFile(path.join(__dirname,"..","assets","logo.svg"),"base64");
const server = new McpServer(
  { name: "agent-hub", version: APP_VERSION, title:"Poly Hub",
    icons:[{src:`data:image/svg+xml;base64,${logo}`,mimeType:"image/svg+xml",sizes:["any"]}] },
  { capabilities: { tools: {}, resources: {} } }
);

if(process.env.POLY_HUB_CODEX==="1"){
  registerAppOnlyTool(server,"app_sidebar_bundle","Read this release's bundled Poly Hub interface",
    z.object({sha256:z.string().regex(/^[a-f0-9]{64}$/)}).strict(),({sha256})=>{
      if(sha256!==sidebarRelease.sha256)throw new Error("安装版本已变化，请重新同步");
      return {page:html};
    });
  if (existsSync(path.join(__dirname,"..","Poly Hub.app","Contents","MacOS","PolyHub"))) server.registerTool("open_hub_window",{
    title:"在本机窗口打开 Poly Hub",
    description:"Open the installed macOS Poly Hub console. Without arguments activate the existing window. A tab, project_id or engine opens a separate view without replacing drafts. No job is launched.",
    inputSchema:windowSchema, annotations:{destructiveHint:false,openWorldHint:false}
  },async(args={})=>{
    try{
      const launch=windowArguments(path.join(__dirname,"..","Poly Hub.app"),args);
      await execFileAsync("/usr/bin/open",launch,{timeout:9000});
      return appResult({ok:true,requested:args,separate:launch[0]==="-n"},"已请求打开本机 Poly Hub 窗口。");
    }catch{return appError("无法打开本机窗口，请改用内嵌面板。")}
  });
}

server.registerTool("hub_health", {
  title:"Poly Hub 连接状态", description:"Check local Poly Hub and its four adapters. No transcript, title or path is returned.",
  inputSchema:z.object({}), annotations:{readOnlyHint:true,destructiveHint:false,openWorldHint:false},
}, async()=>{
  try{
    const api=await sidebar.latest();
    const dash=await api.bridge("dashboard", ["--compact","--project-id","all","--limit","1"]);
    const engines=Object.values(dash.engines).map(e=>({id:e.id,name:e.label,installed:e.available,mode:e.mode||"cli",
      read_error:!!dash.engine_errors?.[e.id]}));
    return appResult({ok:true,version:api.release?.version||APP_VERSION,engines,active_jobs:dash.counts.active_jobs});
  }catch(error){return appError(error)}
});

const viewMeta = { ui: { prefersBorder: false } };
async function readConsole(uri) {
  const api=await sidebar.latest();
  return { contents: [{
    uri: uri.toString(), mimeType: RESOURCE_MIME_TYPE, text: api.page, _meta: viewMeta,
  }] };
}
registerAppResource(server, "Poly Hub Console", APP_URI, {
  description: "Unified multi-harness session & task control plane UI",
  _meta: viewMeta,
}, readConsole);

// A desktop window can retain the previous open_hub URI after the global
// server has switched packages. Only serve the bundled UI, never a path
// supplied by the client. Keep exactly one advertised page and entrypoint.
if (process.env.POLY_HUB_CODEX === "1") {
  server.registerResource("Poly Hub previous sidebar links",
    new ResourceTemplate("ui://agent-hub/{page}", {list: undefined}),
    {mimeType: RESOURCE_MIME_TYPE, _meta: viewMeta},
    (uri) => {
      if (!/^ui:\/\/agent-hub\/app(?:-\d+\.\d+\.\d+-[0-9a-f]{12})?\.html$/.test(uri.href))
        throw new Error("Unknown Poly Hub page");
      return readConsole(uri);
    });
}

registerAppTool(
  server,
  "open_hub",
  {
    title: "Poly Hub",
    description:
      "Open the Poly Hub (Agent Hub) unified control plane to monitor Antigravity, Codex, Kimi Code and DeepSeek Harness sessions, manage projects, and dispatch or hand off tasks.",
    inputSchema: z.object({
      project_id: z.string().optional().describe("Initial project ID (default: group-workspace)"),
      engine: z.string().optional().describe("Initial engine filter: all|agy|codex|kimi|deepseek"),
      tab: z.enum(["sessions", "tasks", "handoff", "workflow", "records"]).optional().describe("Initial tab view"),
    }),
    _meta: {
      ui: { resourceUri: APP_URI },
      "openai/ui": {
        entrypoints: [{ type:"global" }, { type:"thread" }],
      },
      "com.google.antigravity/ui": {
        entrypoints: [
          { type: "global", title: "Poly Hub" },
          { type: "aux_pane", title: "Poly Hub", hideFloatingComposer: true },
        ],
      },
    },
  },
  async (args = {}) => {
    try {
      const projectId = args?.project_id || "group-workspace";
      const engine = args?.engine || "all";
      const tab = args?.tab || "sessions";
      const api=await sidebar.latest();
      const dash = await api.bridge("dashboard", [
        "--compact",
        "--project-id="+projectId,
        "--engine="+engine,
        "--limit",
        "40",
      ]);
      const bootstrap = {
        version: api.release?.version||APP_VERSION,
        initial_project_id: projectId,
        project_specified: !!args?.project_id,
        initial_engine: engine,
        initial_tab: tab,
        counts: dash.counts,
        engines: dash.engines,
        projects: dash.projects,
      };
      const counts = dash.counts || {};
      const summary =
        `Poly Hub 已打开：共 ${counts.total_sessions || 0} 条会话，` +
        `${counts.running_sessions || 0} 个运行中，${counts.open_tasks || 0} 个待推进任务。`;
      return appResult(bootstrap, summary);
    } catch (err) {
      return appError(err);
    }
  }
);

server.registerTool(
  "hub_overview",
  {
    title: "Poly Hub Overview",
    description:
      "Return a concise text and structured overview of recent sessions, running jobs, and open tasks across Antigravity, Codex, Kimi Code and DeepSeek Harness.",
    inputSchema: z.object({
      project_id: z.string().optional().describe("Filter by project ID (e.g. group-workspace or all)"),
      engine: z.string().optional().describe("Filter by engine (all|agy|codex|kimi|deepseek)"),
      query: z.string().optional().describe("Search sessions by space, project, assistant, title, ID or directory. Combine terms with spaces. Search omits task and job lists."),
      pinned_only: z.boolean().optional().describe("Only return pinned sessions"),
    }),
  },
  async (args = {}) => {
    try {
      const api=await sidebar.latest();
      const dash = await api.bridge("dashboard", [
        "--project-id",
        args?.project_id || "group-workspace",
        "--engine",
        args?.engine || "all",
        "--query=" + (args?.query || ""),
        ...(args?.pinned_only ? ["--pinned-only"] : []),
        "--limit",
        "20",
      ]);
      const lines = [
        `Poly Hub 状态（${dash.fetched_at}）：总会话 ${dash.counts?.total_sessions || 0}，运行中 ${dash.counts?.running_sessions || 0}，活跃作业 ${dash.counts?.active_jobs || 0}，待处理任务 ${dash.counts?.open_tasks || 0}`,
      ];
      const searching = Boolean(args.query?.trim() || args.pinned_only);
      let projects = dash.projects;
      if (searching) {
        const hits = new Set(dash.matched_projects);
        const names = dash.projects.filter(p=>hits.has(p.id)).map(p=>p.name);
        if (hits.has("unassigned")) names.push("未归类");
        const visible = new Set([...hits, ...dash.sessions.slice(0,15).map(s=>s.project_id)]);
        for (const p of dash.projects) if (visible.has(p.id) && p.parent_id) visible.add(p.parent_id);
        projects = dash.projects.filter(p=>visible.has(p.id)).map(({id,name,parent_id,kind})=>({id,name,parent_id,kind}));
        lines.push(`匹配 ${dash.session_page.matched} 条会话`);
        if (names.length) lines.push("匹配项目与空间 · " + names.slice(0, 10).join("、"));
      }
      for (const s of (dash.sessions || []).slice(0, 10)) {
        lines.push(`- [${s.engine_label}][${s.live_state}] ${s.title} (${s.short_id}) · ${s.updated}`);
      }
      return appResult(
        {
          counts: dash.counts, engines: dash.engines,
          projects, matched_projects: dash.matched_projects, session_page: dash.session_page,
          sessions: (dash.sessions || []).slice(0, 15),
          tasks: searching ? [] : (dash.tasks || []).slice(0, 15),
          jobs: searching ? [] : (dash.jobs || []).slice(0, 10),
        },
        lines.join("\n")
      );
    } catch (err) {
      return appError(err);
    }
  }
);

registerAppOnlyTool(
  server,
  "app_get_dashboard",
  "Fetch dashboard snapshot for Poly Hub UI",
  z.object({
    project_id: z.string().optional(),
    handoff_project_id: z.string().optional(),
    engine: z.string().optional(),
    query: z.string().optional(),
    limit: z.number().int().optional(),
    include_pings: z.boolean().optional(),
    pinned_only: z.boolean().optional(),
    all_task_engines: z.boolean().optional(),
  }),
  async (args) => {
    const cmdArgs = [
      "--compact",
      "--project-id",
      args.project_id ?? "group-workspace",
      "--engine",
      args.engine ?? "all",
      "--query=" + (args.query ?? ""),
      "--limit",
      String(args.limit ?? 90),
    ];
    if (args.handoff_project_id) {
      cmdArgs.push("--handoff-project-id", args.handoff_project_id);
    }
    if (args.pinned_only) cmdArgs.push("--pinned-only");
    if (args.all_task_engines) cmdArgs.push("--all-task-engines");
    if (args.include_pings) {
      cmdArgs.push("--include-pings");
    }
    const snapshot=await callBridge("dashboard", cmdArgs);
    if(sidebarRelease)snapshot.sidebarRelease=sidebarRelease;
    return snapshot;
  }
);

// A webview directory input only returns relative filenames and omits empty
// folders. Ask macOS for the selected folder URLs, without reading any files.
const chooseFolders = `
  const app = Application.currentApplication();
  app.includeStandardAdditions = true;
  function pick() {
    try {
      const folders = app.chooseFolder({ withPrompt: "选择工作目录（可多选）", multipleSelectionsAllowed: true });
      return JSON.stringify([].concat(folders).map(folder => folder.toString()));
    } catch (error) {
      if (error.errorNumber === -128 || String(error).includes("(-128)")) return "[]";
      throw error;
    }
  }
  pick();
`;

registerAppOnlyTool(server, "app_pick_folders", "Choose local directories in the macOS folder picker",
  z.object({}), async () => {
    try {
      const { stdout } = await execFileAsync("/usr/bin/osascript", ["-l", "JavaScript", "-e", chooseFolders],
        { timeout: 55000 });
      const directories = z.array(z.string().startsWith("/")).parse(JSON.parse(stdout));
      return { ok: true, directories: [...new Set(directories.map(d => path.resolve(d)))] };
    } catch {
      return { ok: false, error: "无法打开系统选择器，请用下方输入框添加路径。" };
    }
  }
);

registerAppOnlyTool(server, "app_list_models", "List models and supported reasoning levels for a CLI",
  z.object({ engine: z.enum(["codex", "agy", "kimi", "deepseek"]) }),
  ({ engine }) => callBridge("list-models", ["--engine", engine])
);

registerAppOnlyTool(
  server,
  "app_get_session_detail",
  "Fetch transcript turns, live activity, and logs for a session",
  z.object({
    engine: z.string(),
    session_id: z.string(),
    turns: z.number().int().optional(),
    known_revision: z.string().regex(/^[0-9a-f]{64}$/).optional(),
  }),
  async (args) =>
    callBridge("session-detail", [
      "--compact",
      "--engine",
      args.engine,
      "--session-id=" + args.session_id,
      "--turns",
      String(args.turns ?? 12),
      ...(args.known_revision ? ["--known-revision=" + args.known_revision] : []),
    ])
);

registerAppOnlyTool(
  server,
  "app_scan_projects",
  "Scan local workspaces across all harnesses and add newly discovered projects",
  z.object({ apply: z.boolean().optional() }),
  async (args) =>
    callBridge("scan-projects", args.apply === false ? [] : ["--apply"])
);

registerAppOnlyTool(
  server,
  "app_upsert_project",
  "Create or update a project or group binding",
  z.object({
    id: z.string().optional(),
    name: z.string(),
    parent_id: z.string().optional(),
    kind: z.enum(["group", "project"]).optional(),
    description: z.string().optional(),
    cwds: z.array(z.string()).optional(),
    agy_projects: z.array(z.string()).optional(),
    keywords: z.array(z.string()).optional(),
    handoff_path: z.string().optional(),
    color: z.string().optional(),
  }),
  async (args) => {
    // Retained sidebar connections validate the 2.0.2 string-array contract
    // before forwarding to this handler. Decode only the tagged v1 payload.
    const wire=args.agy_projects;
    if(wire?.[0]==="@poly/harness-projects/v1"){
      if(wire.length!==2)throw Error("Harness 项目名数据不完整");
      const {agy_projects,...project}=args;
      return callBridge("upsert-project",["--payload",JSON.stringify({...project,harness_projects:JSON.parse(wire[1])})]);
    }
    return callBridge("upsert-project", ["--payload", JSON.stringify(args)]);
  }
);

registerAppOnlyTool(
  server,
  "app_reset_taxonomy",
  "Reset project taxonomy back to the default 2-level hierarchy",
  z.object({}),
  async () => callBridge("reset-taxonomy", [])
);

registerAppOnlyTool(
  server,
  "app_delete_project",
  "Delete or hide a project",
  z.object({ project_id: z.string() }),
  async (args) => callBridge("delete-project", ["--project-id", args.project_id])
);

registerAppOnlyTool(
  server,
  "app_assign_session",
  "Reassign or hide a session under a project",
  z.object({
    engine: z.string(),
    session_id: z.string(),
    project_id: z.string().optional(),
    hidden: z.boolean().optional(),
    note: z.string().optional(),
  }),
  async (args) => {
    const cmdArgs = [
      "--engine",
      args.engine,
      "--session-id",
      args.session_id,
      "--project-id",
      args.project_id || "unassigned",
    ];
    if (args.hidden) cmdArgs.push("--hidden");
    if (args.note) cmdArgs.push("--note", args.note);
    return callBridge("assign-session", cmdArgs);
  }
);

registerAppOnlyTool(
  server,
  "app_import_attachment",
  "Save a user-selected local attachment for the current Poly Hub task",
  z.object({
    name:z.string().min(1).max(240),
    mime:z.string().max(160).optional(),
    data:z.string().min(1).max(32_000_000),
  }).strict(),
  async (args) => importAttachment(args)
);

registerAppOnlyTool(
  server,
  "app_dispatch",
  "Dispatch a new task or continue an existing session in background",
  z.object({
    workspace_approval: legacyWorkspaceApproval,
    skills: skillPicks,
    return_job_id: z.string().optional(),
    permission_mode:z.string().optional(),
    engine: z.string(),
    prompt: z.string(),
    project_id: z.string().optional(),
    session_id: z.string().optional(),
    cwd: z.string().optional(),
    extra_dirs: z.array(z.string()).optional(),
    model: z.string().optional(),
    reasoning_effort: z.string().optional(),
    task_id: z.string().optional(),
    idempotency_key: z.string().min(8).max(240).optional(),
  }),
  async (args) => callBridge("dispatch", ["--payload", JSON.stringify(args)])
);

registerAppOnlyTool(
  server,
  "app_job_status",
  "Poll status of a background job and include diagnostics for a failure",
  z.object({
    job_id: z.string(),
    tail_lines: z.number().int().optional(),
  }),
  async (args) =>
    callBridge("job-status", [
      "--compact",
      "--job-id",
      args.job_id,
      "--tail-lines",
      String(args.tail_lines ?? 80),
    ])
);

registerAppOnlyTool(
  server,
  "app_cancel_job",
  "Cancel a running background job",
  z.object({ job_id: z.string() }),
  async (args) => callBridge("cancel-job", ["--job-id", args.job_id])
);

registerAppOnlyTool(
  server,
  "app_create_task",
  "Create a project task card assigned to a specific harness",
  z.object({
    project_id: z.string().optional(),
    title: z.string(),
    prompt: z.string().optional(),
    engine: z.string().optional(),
    model: z.string().optional(),
    reasoning_effort: z.string().optional(),
    session_id: z.string().optional(),
    cwd: z.string().optional(),
    extra_dirs: z.array(z.string()).optional(),
    run_immediately: z.boolean().optional(),
    idempotency_key: z.string().min(8).max(240).optional(),
  }),
  async (args) => callBridge("create-task", ["--payload", JSON.stringify(args)])
);

registerAppOnlyTool(
  server,
  "app_update_task",
  "Update a task card status, title, prompt, or assigned harness",
  z.object({
    id: z.string(),
    title: z.string().optional(),
    prompt: z.string().optional(),
    engine: z.string().optional(),
    status: z.enum(["todo","done","failed"]).optional(),
    expected_job_id: z.string().optional(),
    project_id: z.string().optional(),
  }),
  async (args) => callBridge("update-task", ["--payload", JSON.stringify(args)])
);

registerAppOnlyTool(
  server,
  "app_delete_task",
  "Delete a project task card",
  z.object({ task_id: z.string(), expected_job_id: z.string().optional() }),
  async (args) => callBridge("delete-task", ["--task-id", args.task_id,
    ...(args.expected_job_id != null ? ["--expected-job-id="+args.expected_job_id] : [])])
);

registerAppOnlyTool(
  server,
  "app_run_task",
  "Run an existing task card on its assigned harness",
  z.object({ task_id: z.string(), cwd: z.string().optional(), expected_job_id:z.string().optional(), workspace_approval: legacyWorkspaceApproval }),
  async (args) => {
    const cmdArgs = ["--task-id", args.task_id];
    if(args.expected_job_id != null)cmdArgs.push("--expected-job-id="+args.expected_job_id);
    if (args.cwd) cmdArgs.push("--cwd", args.cwd);
    return callBridge("run-task", cmdArgs);
  }
);

registerAppOnlyTool(
  server,
  "app_handoff",
  "Hand off context from one session/task to another harness",
  z.object({
    mode: z.enum(["call","handoff"]).optional(),
    continue_task_id: z.string().optional(),
    include_return: z.boolean().optional(),
    expected_job_id: z.string().optional(),
    project_id: z.string().optional(),
    source_engine: z.string(),
    context: z.string().max(12000).optional(),
    target_session_id: z.string().optional(),
    source_session_id: z.string().optional(),
    source_job_id: z.string().optional(),
    target_engine: z.string(),
    model: z.string().optional(),
    reasoning_effort: z.string().optional(),
    title: z.string().optional(),
    prompt: z.string(),
    parent_task_id: z.string().optional(),
    cwd: z.string().optional(),
    extra_dirs: z.array(z.string()).optional(),
    run_immediately: z.boolean().optional(),
    idempotency_key: z.string().min(8).max(240).optional(),
  }),
  async (args) => callBridge("handoff-task", ["--payload", JSON.stringify(args)])
);

const engineId = z.enum(["agy","codex","kimi","deepseek"]);
const taskRef = z.object({ task_id: z.string().min(1) });
function privateAction(name, description, schema, command) {
  registerAppOnlyTool(server, name, description, schema,
    args => callBridge(command, ["--payload", JSON.stringify(args)]));
}
registerAppOnlyTool(server,"app_open_reference","Open a link the user clicked in Poly Hub",z.object({
  target:z.string().min(1).max(8192),cwd:z.string().max(4096).optional()
}).strict(),args=>openReference(args));

privateAction("app_list_skills","List local skill metadata for this assistant and working directory",
  z.object({engine:engineId,cwd:z.string().max(4096).optional()}).strict(),"list-skills");
privateAction("app_first_run","Check native login or import chosen local projects",z.object({
  action:z.enum(["detect","preview","finish"]),revision:z.number().int().optional(),
  engines:z.array(engineId).max(4).optional(),lead:engineId.optional(),
  projects:z.array(z.string().regex(/^[0-9a-f]{64}$/)).max(2000).optional()
}).strict(),"first-run");

const replyFields={
  reply_to:z.array(z.number().int().positive()).min(1).max(8).optional(),
  anchor_seq:z.number().int().positive().optional()
};
const mentionChoice={engine:engineId,model:z.string().max(180).optional(),reasoning_effort:z.string().max(50).optional()};
privateAction("app_mention_preferences","Read or change per-agent defaults for mentions",z.object({
  action:z.enum(["get","save"]),revision:z.number().int().nonnegative().optional(),
  agents:z.array(z.object(mentionChoice).strict()).max(4).optional(),
  permissions:z.array(z.object({engine:engineId,permission_mode:z.string().max(30)}).strict()).max(4).optional()
}).strict(),"mention-settings");
privateAction("app_mention_retry","Retry one confirmed step and optionally its unstarted dependents",z.object({
  root:z.string().min(1).max(500),project_id:z.string().min(1),version:z.number().int().nonnegative(),
  lead:z.string().min(1).max(90),step:z.number().int().min(1).max(8),expected_job_id:z.string().max(90),
  downstream:z.boolean(),search:z.string().regex(/^[0-9a-f]{64}$/).optional()
}).strict(),"mention-retry");
privateAction("app_mention_send","Coordinate the agents named in a single message and return to the lead",z.object({
  workspace_approval: legacyWorkspaceApproval,
  skills:skillPicks,...replyFields,kind:z.enum(["say","call"]).optional(),
  continuation_mode:z.enum(["auto","reuse","new","fork"]).optional(),
  ...mentionChoice,root:z.string().min(1).max(500).optional(),project_id:z.string().min(1),target:z.string().default(""),
  version:z.number().int().nonnegative().default(0),include:z.boolean().default(true),
  cwd:z.string().optional(),extra_dirs:z.array(z.string()).max(16).optional(),
  token:z.string().min(8).max(100),invited:z.array(engineId).min(1).max(8),
  prompt:z.string().trim().min(1).max(24000)
}).strict(),"mention-send");
privateAction("app_studio","Start a linked workflow, branch or comparison, or maintain conversation decisions",z.object({
  workspace_approval: legacyWorkspaceApproval,
  action:z.enum(["flow","branch","parallel","notes","save","retire","list","report","combine"]),
  root:z.string().min(1).max(500), project_id:z.string().min(1), timeline:z.boolean().optional(),
  revision:z.string().max(100).optional(), version:z.number().int().nonnegative().optional(),
  limit:z.number().int().min(1).max(200).optional(),anchor:z.string().regex(/^(n:[0-9]{1,4}|p:[0-9]{1,18}:[qa])$/).optional(),
  prompt:z.string().trim().min(1).max(12000).optional(),token:z.string().min(8).max(100).optional(),
  mode:z.enum(["empty","copy","shared"]).default("empty"),summary:engineId.optional(),
  choices:z.array(z.object({engine:engineId,model:z.string().max(150).optional(),
    reasoning_effort:z.string().max(50).optional()}).strict()).min(1).max(4).optional(),
  steps:z.array(z.object({role:z.enum(["plan","execute","verify","summary"]),engine:engineId,
    resume:z.number().int().min(-1).max(6).optional(),instruction:z.string().max(1500).optional(),
    model:z.string().optional(),reasoning_effort:z.string().optional()}).strict()).min(2).max(8).optional(),
  note:z.number().int().positive().optional(),category:z.enum(["决定","要求","目标","产物","资料"]).optional(),
  content:z.string().max(2000).optional(),query:z.string().max(160).optional(),run:z.string().optional(),
  selected:z.array(z.string().max(90)).max(4).optional()
}).strict(),"studio");
privateAction("app_poly_detail", "Sync public turns of a linked Poly conversation", z.object({
  root:z.string().min(1),limit:z.number().int().min(1).max(200).optional(),
  known_revision:z.string().regex(/^[0-9a-f]{64}$/).optional()
}).strict(),"poly-detail");
privateAction("app_poly_send", "Send one turn, switch assistant or make a one-off call", z.object({
  workspace_approval: legacyWorkspaceApproval,
  skills:skillPicks,permission_mode:z.string().optional(),...replyFields,root:z.string().min(1),project_id:z.string(),engine:engineId,target:z.string(),
  version:z.number().int().nonnegative(),kind:z.enum(["say","call","native"]),
  continuation_mode:z.enum(["auto","reuse","new","fork"]).default("auto"),
  prompt:z.string().max(48000).regex(/\S/),include:z.boolean().optional(),
  model:z.string().optional(),reasoning_effort:z.string().optional(),extra_dirs:z.array(z.string()).max(16).optional()
}).strict(),"poly-send");
privateAction("app_fork_codex", "Fork a Codex conversation after a confirmed active-writer failure", z.object({
  job_id: z.string().min(1)
}).strict(), "fork-codex");
privateAction("app_workflow", "Save or launch a sequence of harness steps", z.object({
  workspace_approval: legacyWorkspaceApproval,
  project_id: z.string(), prompt: z.string().min(1).max(12000),
  idempotency_key: z.string().min(8).max(240).optional(),
  cwd: z.string().optional(), extra_dirs: z.array(z.string()).optional(),
  session_id: z.string().optional(), run_immediately: z.boolean(),
  steps: z.array(z.object({
    role: z.enum(["plan","execute","verify","summary"]), engine: engineId,
    resume: z.number().int().min(-1).max(6).optional(),
    instruction: z.string().max(1500).optional(), model: z.string().optional(),
    reasoning_effort: z.string().optional(),
  })).min(2).max(8),
}), "workflow");
privateAction("app_workflow_template", "Preview or resolve a reusable sequence without running it", taskRef.extend({
  expected_revision:z.string().regex(/^[a-f0-9]{64}$/).optional(),
  include_instructions:z.array(z.number().int().min(0).max(7)).max(8).optional(),
}).strict(), "workflow-template");
privateAction("app_task_detail", "Read a task, linked transfers and stage attempts", taskRef, "task-detail");
privateAction("app_task_records", "Search standalone executions and workflows together", z.object({
  project_id:z.string().optional(), query:z.string().max(240).optional(),
  engine:z.union([engineId,z.literal("all")]).optional(),
  status:z.enum(["all","todo","running","waiting","failed","done","cancelled"]).optional(),
  limit:z.number().int().min(1).max(30).optional(),
  before:z.object({updated_at:z.string().min(1),id:z.string().min(1)}).strict().optional(),
}).strict(), "task-records");
privateAction("app_rework","Return a failed verification to execution on explicit request",
  taskRef.extend({workspace_approval:legacyWorkspaceApproval,job_id:z.string().min(1)}),"rework");
privateAction("app_retry_fresh", "Retry the interrupted stage in a fresh session",
  taskRef.extend({workspace_approval:legacyWorkspaceApproval,expected_job_id:z.string().optional()}).strict(), "retry-fresh");
privateAction("app_reroute_step", "Change the assistant for an interrupted step of this workflow",
  taskRef.extend({workspace_approval:legacyWorkspaceApproval,expected_job_id:z.string().min(1),target_engine:engineId}).strict(), "reroute-step");
privateAction("app_handoff_context", "Preview source excerpts without dispatching", z.object({
  project_id: z.string(), source_engine: engineId, source_session_id: z.string().optional(),
  parent_task_id: z.string().optional(), source_job_id: z.string().optional(),
}), "handoff-context");
privateAction("app_session_library","Manage the selected conversation from the Poly Hub sidebar",z.object({
  action:z.enum(["list","archive","trash","restore","purge","retry"]),
  key:z.string().min(1).max(200).optional(),scope:z.string().max(16).refine((v)=>["","codex","kimi","agy"].includes(v),"invalid scope").optional(),
  revision:z.string().regex(/^[0-9a-f]{32}$/).optional(),confirm:z.string().max(200).optional(),
}).strict(),"session-library");
privateAction("app_session_preference", "Pin or rename a session only in Poly Hub", z.object({
  engine: engineId, session_id: z.string().min(1), alias: z.string().max(80).optional(),
  pinned: z.boolean().optional(),
}), "session-preference");

async function main() {
  const transport = new StdioServerTransport();
  await server.connect(transport);
  console.error(`[agent-hub] MCP stdio server ready (dataDir=${DATA_DIR})`);
}

if(!new URL(import.meta.url).searchParams.has("polyEmbedded"))main().catch((err) => {
  console.error("[agent-hub] fatal error:", err);
  process.exit(1);
});
