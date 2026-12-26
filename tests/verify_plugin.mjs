import {createHash} from "node:crypto";
import assert from "node:assert/strict";
import { execFile } from "node:child_process";
import fs from "node:fs/promises";
import os from "node:os";
import path from "node:path";
import { fileURLToPath } from "node:url";
import { promisify } from "node:util";

import { Client } from "@modelcontextprotocol/sdk/client/index.js";
import { StdioClientTransport } from "@modelcontextprotocol/sdk/client/stdio.js";

const execFileAsync = promisify(execFile);
const __dirname = path.dirname(fileURLToPath(import.meta.url));
const PLUGIN_ROOT = path.resolve(__dirname, "..");
const SERVER_JS = path.join(PLUGIN_ROOT, "server", "index.mjs");
const BRIDGE_PY = path.join(PLUGIN_ROOT, "server", "bridge.py");
const APP_HTML = path.join(PLUGIN_ROOT, "ui", "dist", "app.html");
const appUri=`ui://agent-hub/app-2.12.0-${createHash("sha256").update(await (await import("node:fs/promises")).readFile(APP_HTML)).digest("hex").slice(0,12)}.html`;
async function runBridge(dataDir, subcmd, args = []) {
  const { stdout } = await execFileAsync(
    "python3",
    [BRIDGE_PY, "--data-dir", dataDir, subcmd, ...args],
    { maxBuffer: 8 * 1024 * 1024 }
  );
  return JSON.parse(stdout);
}

async function main() {
  const tmpDataDir = await fs.mkdtemp(path.join(os.tmpdir(), "agent-hub-test-"));

  try {
    // 1. Verify bundled UI HTML is self-contained and under 1 MiB.
    const html = await fs.readFile(APP_HTML, "utf-8");
    const htmlBytes = Buffer.byteLength(html, "utf-8");
    assert.ok(htmlBytes > 10000 && htmlBytes < 1024 * 1024, `Unexpected HTML size: ${htmlBytes}`);
    assert.ok(!/<script[^>]+src=/i.test(html), "Bundle must not contain external script src");
    assert.ok(!/<link[^>]+rel=["']stylesheet["']/i.test(html), "Bundle must not contain external stylesheet link");
    assert.ok(html.includes('<script type="module">'), "Bundle must contain inline module script");
    console.log(`[PASS] UI singlefile bundle verified (${htmlBytes} bytes)`);

    // 2. Bridge v4 2-level taxonomy & classification tests in isolated data dir.
    const dashAll = await runBridge(tmpDataDir, "dashboard", ["--project-id", "all", "--limit", "250"]);
    assert.deepEqual(new Set(dashAll.projects.map(x=>x.id)),new Set(["group-workspace","group-personal","inbox","scheduled"]));
    assert.ok(dashAll.projects.every(x=>!x.handoff_path && !x.cwds.length));
    const codexSess = dashAll.sessions.find(s => s.engine === "codex");

    // Group protection & 2-level project/task CRUD
    const delProtected = await runBridge(tmpDataDir, "delete-project", ["--project-id", "group-workspace"]);
    assert.equal(delProtected.ok, false, "Deleting preset group-workspace must be rejected");
    const delPersonal = await runBridge(tmpDataDir, "delete-project", ["--project-id", "group-personal"]);
    assert.equal(delPersonal.ok, false, "Deleting preset group-personal must be rejected");

    const customGroup = await runBridge(tmpDataDir, "upsert-project", [
      "--payload",
      JSON.stringify({ name: "临时测试分组", kind: "group", description: "test group" }),
    ]);
    assert.equal(customGroup.ok, true);
    assert.equal(customGroup.project.kind, "group");

    const customChild = await runBridge(tmpDataDir, "upsert-project", [
      "--payload",
      JSON.stringify({ name: "临时测试子项目", kind: "project", parent_id: customGroup.project.id, cwds: [], keywords: ["测试关键词"] }),
    ]);
    assert.equal(customChild.ok, true);
    assert.equal(customChild.project.parent_id, customGroup.project.id);

    const createdTask = await runBridge(tmpDataDir, "create-task", [
      "--payload",
      JSON.stringify({ project_id: customChild.project.id, title: "测试任务", engine: "codex" }),
    ]);
    assert.equal(createdTask.ok, true);
    const updatedTask = await runBridge(tmpDataDir, "update-task", [
      "--payload",
      JSON.stringify({ id: createdTask.task.id, status: "done" }),
    ]);
    assert.equal(updatedTask.task.status, "done");
    await runBridge(tmpDataDir, "delete-task", ["--task-id", createdTask.task.id]);
    await runBridge(tmpDataDir, "delete-project", ["--project-id", customChild.project.id]);
    await runBridge(tmpDataDir, "delete-project", ["--project-id", customGroup.project.id]);
    console.log("[PASS] 2-level group/project protection & task CRUD round-trip ok");

    // 3. Live MCP stdio server verification.
    const transport = new StdioClientTransport({
      command: "node",
      args: [SERVER_JS, `--data-dir=${tmpDataDir}`],
      stderr: "pipe",
    });
    const client = new Client({ name: "agent-hub-verifier", version: "1.0.0" }, { capabilities: {} });
    await client.connect(transport);

    const toolsRes = await client.listTools();
    const toolsByName = new Map(toolsRes.tools.map((t) => [t.name, t]));
    const openHub = toolsByName.get("open_hub");
    assert.ok(openHub, "open_hub tool missing");
    assert.equal(openHub._meta?.ui?.resourceUri, appUri);
    assert.equal(openHub.title,"Poly Hub");
    assert.deepEqual(openHub._meta?.["openai/ui"]?.entrypoints,[{type:"global"},{type:"thread"}]);
    assert.deepEqual(openHub.inputSchema.required || [],[]);
    const entrypoints = openHub._meta?.["com.google.antigravity/ui"]?.entrypoints || [];
    assert.equal(entrypoints.length, 2, "Expected global and aux_pane entrypoints on open_hub");
    assert.ok(toolsByName.has("hub_overview"), "hub_overview missing");
    for (const appTool of [
      "app_rework","app_reroute_step","app_workflow","app_workflow_template","app_task_detail","app_handoff_context","app_session_library","app_session_preference","app_retry_fresh",
      "app_poly_detail","app_poly_send","app_open_reference","app_mention_send","app_mention_retry","app_mention_preferences",
      "app_get_dashboard","app_task_records",
      "app_dispatch","app_fork_codex",
      "app_import_attachment",
      "app_pick_folders",
      "app_list_models","app_list_skills",
      "app_create_task",
      "app_handoff",
      "app_reset_taxonomy",
    ]) {
      const t = toolsByName.get(appTool);
      assert.ok(t, `${appTool} missing`);
      assert.deepEqual(t._meta?.ui?.visibility, ["app"], `${appTool} must be app-only`);
    }
    for (const removed of ["app_open_desktop","app_desktop_replies","app_desktop_import","app_desktop_return","app_doubao_titles"]) {
      assert.ok(!toolsByName.has(removed), `${removed} must be removed`);
    }
    const checkNoEmptyEnum = (node, loc) => {
      if (!node || typeof node !== "object") return;
      if (Array.isArray(node.enum)) {
        assert.ok(!node.enum.includes(""), `Empty string in enum breaks Gemini API (400 INVALID_ARGUMENT): ${loc}`);
      }
      for (const [k, v] of Object.entries(node)) checkNoEmptyEnum(v, `${loc}.${k}`);
    };
    for (const t of toolsRes.tools) checkNoEmptyEnum(t.inputSchema, t.name);
    console.log(`[PASS] MCP listTools verified (${toolsRes.tools.length} tools, zero empty enums)`);

    for (const name of ["app_create_task", "app_dispatch", "app_handoff"]) {
      const schema = toolsByName.get(name).inputSchema.properties;
      for (const key of ["cwd", "extra_dirs", "model", "reasoning_effort"]) assert.ok(schema[key], name + " " + key);
    }
    const invoke = async(name,args) => {
      const answer = await client.callTool({name,arguments:args});
      assert.ok(!answer.isError && answer.structuredContent?.ok!==false, name + " " + answer.structuredContent?.error);
      return answer.structuredContent;
    };
    const health=await invoke("hub_health",{});
    assert.equal(health.engines.length,4);
    assert.deepEqual(health.engines.map(e=>e.id).sort(), ["agy","codex","deepseek","kimi"]);
    assert.ok(!JSON.stringify(health).includes("/Users/"));
    const flow = await invoke("app_workflow",{project_id:"unassigned",prompt:"离线四端编排",cwd:tmpDataDir,
      steps:[{role:"plan",engine:"agy"},{role:"summary",engine:"codex"}],run_immediately:false});
    assert.equal(flow.task.status,"todo");
    const trace = await invoke("app_task_detail",{task_id:flow.task.id});
    assert.equal(trace.task.id,flow.task.id);
    await invoke("app_delete_task",{task_id:flow.task.id});
    if (codexSess) {
      await invoke("app_session_preference",{engine:"codex",session_id:codexSess.id,alias:"--检索测试",pinned:true});
      const keywords={query:"--检索测试 ＣＯＤＥＸ",project_id:"all",pinned_only:true};
      const pins=await invoke("app_get_dashboard",keywords);
      assert.ok(pins.sessions.some(s=>s.id===codexSess.id));
      assert.equal((await invoke("hub_overview",keywords)).sessions[0].id,codexSess.id);
      const ctx=await invoke("app_handoff_context",{project_id:"unassigned",source_engine:"codex",source_session_id:codexSess.id});
      assert.equal(typeof ctx.history,"string");
      await invoke("app_session_preference",{engine:"codex",session_id:codexSess.id,alias:"",pinned:false});
      console.log("[PASS] MCP exact pins, multi-term search and handoff preview");
    }
    const skill=path.join(tmpDataDir,".agents","skills","sample","SKILL.md");
    await fs.mkdir(path.dirname(skill),{recursive:true});
    await fs.writeFile(skill,"---\nname: sample\ndescription: Sample skill\n---\nHidden instructions");
    for(const engine of ["codex","agy","kimi","deepseek"]){
      const catalog=await invoke("app_list_skills",{engine,cwd:tmpDataDir});
      assert.ok(catalog.items.some(i=>i.name==="sample"&&i.scope==="项目"));
      assert.ok(!JSON.stringify(catalog).includes("Hidden instructions"));
    }
    console.log("[PASS] App-only skill discovery for four engines");
    const models = await client.callTool({ name: "app_list_models", arguments: { engine: "codex" } });
    assert.ok(!models.isError && Array.isArray(models.structuredContent.models));
    const args = { engine: "codex", title: "目录保存测试", cwd: tmpDataDir, extra_dirs: [PLUGIN_ROOT], run_immediately: false };
    const saved = (await client.callTool({ name: "app_create_task", arguments: args })).structuredContent.task;
    assert.deepEqual(saved.extra_dirs, [PLUGIN_ROOT]);
    assert.equal(saved.cwd, tmpDataDir);
    await client.callTool({ name: "app_delete_task", arguments: { task_id: saved.id } });
    console.log("[PASS] MCP directory round-trip and model schema");
    const resourcesRes = await client.listResources();
    assert.ok(resourcesRes.resources.some((r) => r.uri === appUri), "UI resource missing");
    const readRes = await client.readResource({ uri: appUri });
    assert.equal(readRes.contents[0].mimeType, "text/html;profile=mcp-app");
    assert.ok(readRes.contents[0].text.length > 10000);
    console.log("[PASS] MCP versioned app resource verified");

    const openRes = await client.callTool({ name: "open_hub", arguments: {} });
    assert.ok(!openRes.isError, "open_hub({}) should succeed");
    assert.equal(openRes.structuredContent?.initial_project_id, "group-workspace");
    const openSize = Buffer.byteLength(JSON.stringify(openRes), "utf-8");
    assert.ok(openSize < 1024 * 1024, `open_hub result too large: ${openSize}`);
    console.log(`[PASS] MCP open_hub({}) verified (${openSize} bytes)`);

    const appDashRes = await client.callTool({
      name: "app_get_dashboard",
      arguments: { project_id: "all", handoff_project_id: "group-workspace", limit: 180 },
    });
    assert.ok(!appDashRes.isError, "app_get_dashboard failed");
    assert.ok(Array.isArray(appDashRes.structuredContent?.sessions));
    assert.ok(!appDashRes.structuredContent?.handoff?.path);
    console.log("[PASS] MCP app_get_dashboard verified");

    const attachment=await invoke("app_import_attachment",{
      name:"验收材料.txt",mime:"text/plain",data:Buffer.from("Poly Hub attachment test").toString("base64")
    });
    assert.ok(attachment.path.startsWith(path.join(tmpDataDir,"attachments")));
    assert.equal(await fs.readFile(attachment.path,"utf8"),"Poly Hub attachment test");
    console.log("[PASS] MCP attachment import saved a private local file");

    await client.close();

  } finally {
    await fs.rm(tmpDataDir, { recursive: true, force: true });
  }
}

main().catch((err) => {
  console.error("[FAIL]", err);
  process.exit(1);
});
