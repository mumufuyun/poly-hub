import assert from 'node:assert/strict';
import {randomUUID} from 'node:crypto';
import {mkdtemp,realpath,mkdir,symlink,rm} from 'node:fs/promises';
import {tmpdir,homedir} from 'node:os';
import {join} from 'node:path';
import {execFileSync} from 'node:child_process';
const temp=await realpath(await mkdtemp(join(tmpdir(),'poly-independent-')));
const clean=[];
try{
  await mkdir(join(temp,'.local/bin'),{recursive:true});
  await symlink(process.execPath,join(temp,'.local/bin/node'));
  process.env.HOME=temp;
  assert.equal(homedir(),temp);
  const {apply}=await import('../poly-hub/index.js');
  let handler;
  apply({effect:f=>clean.push(f()),connection:{fetch:{register:r=>{handler=r;return ()=>{handler=null}}}}});
  async function rpc(payload){
    const rpcId=randomUUID();
    const res=await handler.fetch(new Request('http://localhost'+handler.path,{method:'POST',headers:{'content-type':'application/json'},body:JSON.stringify({type:'client-request',method:'polyhub/invoke',payload,rpcId})}));
    const v=await res.json();
    assert.equal(v.rpcId,rpcId);
    assert.ok(v.result.ok,v.result.error?.message);
    return v.result.value;
  }
  async function call(name,args){
    const reply=await rpc({op:'tool',name,args});
    assert.ok(!reply.isError,reply.content?.[0]?.text);
    assert.notEqual(reply.structuredContent?.ok,false,reply.structuredContent?.error);
    return reply.structuredContent;
  }
  const page=await rpc({op:'page'});
  assert.ok(page.html.includes("2.11.0"));
  assert.ok(page.html.includes('id="collapse-sidebar"')&&page.html.includes('id="toggle"'));
  const {readFile,writeFile}=await import("node:fs/promises");
  assert.ok(page.html===await readFile(new URL("../poly-hub/runtime/ui/dist/app.html",import.meta.url),"utf8"));
  console.log("PASS exact UI and both sidebar controls",Buffer.byteLength(page.html));
  const cwd=join(temp,"preview");
  await mkdir(cwd);
  await writeFile(join(cwd,"笔记 1.md"),"# 预览\n示例");
  const doc=await call("app_open_reference",{target:"poly-hub:preview/1/笔记%201.md",cwd});
  assert.equal(doc.mode,"panel");assert.equal(doc.kind,"markdown");assert.equal(doc.data,"# 预览\n示例");
  console.log("PASS DeepSeek global page, workspace preview through packaged RPC and MCP");
  const d=await call('app_get_dashboard',{project_id:'all',limit:1});
  assert.equal(d.sidebarRelease,undefined);
  const db=join(temp,'.gemini/antigravity/plugin_data/agent-hub/agent_hub.sqlite3');
  const count=()=>execFileSync('/usr/bin/sqlite3',['-readonly',db,'select (select count(*) from jobs),(select count(*) from tasks);'],{encoding:'utf8'}).trim();
  assert.equal(count(),'0|0');
  const {task}=await call('app_create_task',{project_id:'unassigned',engine:'deepseek',title:'本机验证',prompt:'仅保存',cwd:temp,run_immediately:false});
  assert.equal(task.engine,'deepseek');
  assert.equal(count(),'0|1');
  const read=()=>call('app_task_detail',{task_id:task.id});
  assert.equal((await read()).task.status,'todo');
  await assert.rejects(call('app_update_task',{id:task.id,engine:'codex',expected_job_id:''}),/跨引擎/);
  assert.equal((await read()).task.engine,'deepseek');
  await call('app_update_task',{id:task.id,title:'更新草稿',expected_job_id:''});
  assert.equal((await read()).task.title,'更新草稿');
  const {task:next}=await call('app_handoff',{project_id:'unassigned',source_engine:'deepseek',parent_task_id:task.id,
    target_engine:'codex',context:'离线记录',prompt:'仅保存交接草稿',cwd:temp,run_immediately:false});
  const linked=(await call('app_task_detail',{task_id:next.id})).task;
  assert.equal(linked.engine,'codex');
  assert.equal(linked.parent_task_id,task.id);
  assert.equal(count(),'0|2');
  await call('app_delete_task',{task_id:next.id,expected_job_id:''});
  await call('app_delete_task',{task_id:task.id,expected_job_id:''});
  assert.equal(count(),'0|0');
  console.log('PASS packaged fallback without Codex cache, isolated saved task, cross-engine edit rejected, linked handoff, readback and cleanup, zero jobs');
}finally{
  for(const stop of clean.reverse())await stop();
  await rm(temp,{recursive:true,force:true});
}
