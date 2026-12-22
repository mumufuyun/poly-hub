/** Build the local Codex package without copying dependencies, logs or any user data. */
import { buildWindow } from "./app.mjs";
import { build } from "esbuild";
import { readFile, writeFile, mkdir, copyFile, readdir, chmod } from "node:fs/promises";
import { resolve, join, dirname } from "node:path";
import { fileURLToPath } from "node:url";
if (!process.argv[2]) throw new Error("Pass the local marketplace root");
const source = resolve(dirname(fileURLToPath(import.meta.url)), "..");
const root = resolve(process.argv[2]);
const plugin = join(root, "plugins/agent-hub");
const info = JSON.parse(await readFile(join(source,"plugin.json"),"utf8"));
for (const name of [".codex-plugin","skills/agent-hub","assets","server","ui/dist","bin"])
  await mkdir(join(plugin,name),{ recursive:true });
await mkdir(join(root,".agents/plugins"),{recursive:true});
const json = (name,value)=>writeFile(name, JSON.stringify(value,null,2)+"\n");
await json(join(root,".agents/plugins/marketplace.json"),{
  name: "poly-hub-market",
  interface: {displayName:"Poly Hub"},
  plugins:[{
    name:"agent-hub",source:{source:"local",path:"./plugins/agent-hub"},
    policy:{installation:"AVAILABLE",authentication:"ON_INSTALL"},category:"Productivity"
  }]
});
await json(join(plugin,".codex-plugin/plugin.json"),{
  name:"agent-hub",version:info.version,description:info.description,
  author:{name:"Poly Hub contributors"},skills:"./skills/",mcpServers:"./.mcp.json",
  interface:{displayName:"Poly Hub",shortDescription:"管理项目会话、切换助手、编排多个步骤",
    longDescription:info.description,category:"Productivity",capabilities:["Interactive","Read","Write"],
    logo:"./assets/logo.svg",composerIcon:"./assets/logo.svg",brandColor:"#5058E5",
    defaultPrompt:["打开 Poly Hub","查看 Poly Hub 当前运行的任务","打开 Poly Hub 多步编排"]}
});
await json(join(plugin,".mcp.json"),{
  mcpServers:{"agent-hub":{command:"./bin/agent-hub",args:[],cwd:".",startup_timeout_sec:30}}
});
const launcher=join(plugin,"bin/agent-hub");
await writeFile(launcher,["#!/bin/sh","set -eu",'umask 077','export POLY_HUB_CODEX=1 PYTHONDONTWRITEBYTECODE=1','cd "$(dirname "$0")/.."',
  'export PATH="$HOME/.local/bin:$HOME/.kimi-code/bin:/usr/local/bin:/opt/homebrew/bin:$PATH"',
  'exec node server/index.mjs --data-dir="${AGENT_HUB_DATA_DIR:-$HOME/.gemini/antigravity/plugin_data/agent-hub}"',
  ""].join("\n"));
await chmod(launcher,0o755);
for(const name of ["LICENSE","ui/dist/app.html","assets/logo.svg","server/mention-plan.schema.json","server/kimi-readonly.md",
    ...(await readdir(join(source,"server"))).filter(x=>/\.(py|tsv|swift)$/.test(x)).map(x=>"server/"+x)])
  await copyFile(join(source,name),join(plugin,name));
await copyFile(join(source,"codex/SKILL.md"),join(plugin,"skills/agent-hub/SKILL.md"));
await build({absWorkingDir:source,entryPoints:[join(source,"server/index.mjs")],bundle:true,format:"esm",platform:"node",
  banner:{js:'import {createRequire as __createRequire} from "node:module"; const require = __createRequire(import.meta.url);'},
  target:"node22",outfile:join(plugin,"server/index.mjs")});
if (process.env.POLY_HUB_NATIVE_WINDOW==="1") await buildWindow(source,plugin,info.version,process.argv[3]);
console.log("Codex marketplace built:",root);
