// Exercise the two AGY host defaults under a disposable HOME. Never touch production.
import {Client} from "@modelcontextprotocol/sdk/client/index.js";
import {StdioClientTransport,getDefaultEnvironment} from "@modelcontextprotocol/sdk/client/stdio.js";
import {mkdtemp,rm,mkdir,writeFile} from "node:fs/promises";
import {existsSync} from "node:fs";
import {tmpdir} from "node:os";
import {join} from "node:path";
import assert from "node:assert/strict";
const home=await mkdtemp(join(tmpdir(),"poly-home-"));
const desktop=join(home,".gemini/antigravity/plugin_data/agent-hub");
const cli=join(home,".gemini/antigravity-cli/plugin_data/agent-hub");
async function check(dir,match){
 const client=new Client({name:"hub-defaults",version:"1"},{capabilities:{}});
 try {
  await client.connect(new StdioClientTransport({command:process.execPath,args:["server/index.mjs","--data-dir="+dir],
    env:{...getDefaultEnvironment(),HOME:home},stderr:"pipe"}));
  const d=(await client.callTool({name:"app_task_records",arguments:{project_id:"all"}})).structuredContent;
  assert.equal(d.tasks.length,match);
  if(dir===desktop) {
   const v=await client.callTool({name:"app_create_task",arguments:{project_id:"unassigned",engine:"codex",title:"t",prompt:"test",cwd:home,run_immediately:false}});
   assert.equal(v.structuredContent.ok,true);
  }
 }finally{await client.close()}
}
try{
 await check(cli,0);
 assert.ok(existsSync(join(desktop,"agent_hub.sqlite3")));
 assert.ok(!existsSync(join(cli,"agent_hub.sqlite3")));
 await check(desktop,0);
 await check(cli,1);
 assert.ok(!existsSync(join(cli,"agent_hub.sqlite3")));
 await mkdir(cli,{recursive:true});
 await writeFile(join(cli,"agent_hub.sqlite3"),"");
 await check(cli,0);
 await check(join(home,"custom"),0);
 console.log("PASS Antigravity shared defaults, existing CLI and explicit data scopes preserved");
}finally{await rm(home,{recursive:true,force:true})}
