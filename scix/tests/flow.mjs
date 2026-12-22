// Isolated SciX-host integration: real packaged MCP, bridge, DB, workers;
// no user data or live accounts. The host registration and ACP peers are fixtures.
import assert from 'node:assert/strict';
import {mkdtemp, realpath, writeFile, readFile, cp, chmod, symlink, mkdir, rm} from 'node:fs/promises';
import {join} from 'node:path';
import {execFileSync} from 'node:child_process';
import {homedir,tmpdir} from 'node:os';
import {randomUUID} from 'node:crypto';
import {setTimeout as delay} from 'node:timers/promises';
const home=await realpath(await mkdtemp(join(tmpdir(),'poly-scix-flow-')));
process.env.HOME=home;
assert.equal(homedir(),home);
const cwd=join(home,'work'),clean=[];
const events=async()=>(await readFile(join(home,'events'),'utf8')).trim().split('\n');
async function until(fn,cond){
  const end=Date.now()+13000;
  let val;
  while(Date.now()<end){val=await fn();if(cond(val))return val;await delay(120)}
  throw Error('Timed out: '+JSON.stringify(val).slice(0,1200));
}
try{
  const bin=join(home,'.local/bin'),cache=new URL('../poly-hub/runtime/',import.meta.url);
  for(const d of [cwd,bin])await mkdir(d,{recursive:true});
  await symlink(process.execPath,join(bin,'node'));
  await writeFile(join(home,'events'),'');
  for(const name of ['agy','kimi','dsh','codex']){
    const file=join(bin,name);
    await cp(new URL('flow-peer.py',import.meta.url),file);
    await chmod(file,0o700);
  }
  const {apply}=await import('../poly-hub/index.js');
  let route;
  apply({effect:f=>clean.push(f()),connection:{fetch:{register:r=>{route=r;return ()=>{route=null}}}}});
  assert.equal(route.path,'/api/polyhub/invoke');
  async function rpc(payload){
    const rpcId=randomUUID();
    const response=await route.fetch(new Request('http://localhost'+route.path,{method:'POST',
      headers:{'content-type':'application/json'},body:JSON.stringify({type:'client-request',method:'polyhub/invoke',rpcId,payload})}));
    const msg=await response.json();
    assert.equal(msg.rpcId,rpcId);assert.ok(msg.result.ok,msg.result.error?.message);
    return msg.result.value;
  }
  async function call(name,args){
    const out=await rpc({op:'tool',name,args});
    if(out.isError||out.structuredContent?.ok===false)throw Error(name+' '+(out.structuredContent?.error||out.content[0].text));
    return out.structuredContent;
  }
  assert.equal((await rpc({op:'page'})).html,await readFile(new URL('ui/dist/app.html',cache),'utf8'));
  const project_id='unassigned';
  const dashboard=()=>call('app_get_dashboard',{project_id:'all',limit:12});
  const start=(engine,prompt,permission_mode)=>call('app_dispatch',{engine,project_id,cwd,prompt,permission_mode});
  const packet=p=>call('app_dispatch',{engine:'poly',prompt:'',session_id:JSON.stringify(p)});
  const finish=job_id=>until(async()=>(await call('app_job_status',{job_id})).job,j=>['cancelled','failed','done'].includes(j.status));
  const answer=(card,choice,text='')=>packet({action:'answer_native',job:card.id,token:card.token,choice,text});
  const inputs=async()=>(await dashboard()).pending_inputs;
  assert.deepEqual(await inputs(),[]);
  console.log('PASS exact SciX-host page, isolated packaged MCP service and empty inbox');
  assert.equal((await dashboard()).setup.revision,0);
  await call('app_first_run',{action:'finish',revision:0,projects:[],engines:['kimi'],lead:'kimi'});
  const first=await start('kimi','QUESTION_CASE','manual');
  const second=await start('deepseek','PERM_CASE','interactive');
  const list=await until(inputs,cards=>cards.length===2);
  const q=list.find(c=>c.id===first.job.id),p=list.find(c=>c.id===second.job.id);
  assert.equal(q.root,first.root);assert.equal(p.root,second.root);assert.notEqual(q.root,p.root);
  assert.deepEqual(q.options,['日','周']);assert.equal(p.scope,'once');assert.match(p.detail,/sample.csv/);
  await assert.rejects(answer({...q,token:p.token},'yes','周'),/请求已变化/);
  await assert.rejects(answer(q,'yes','年'),/当前选项/);
  await assert.rejects(answer(p,'yes','allow_always'),/授权选项/);
  await answer(p,'no');
  assert.equal((await finish(p.id)).status,'failed');
  assert.deepEqual((await inputs()).map(x=>x.id),[q.id]);
  await answer(q,'yes','周');
  assert.equal((await finish(q.id)).output,'WEEK_OK');
  await assert.rejects(answer(q,'yes','周'),/未重复提交|已停止/);
  assert.deepEqual(await inputs(),[]);
  console.log('PASS simultaneous Kimi question and DeepSeek approval; rejection, targeted answer, wrong-token and replay checks');
  const root=first.root;
  const detail=await call('app_poly_detail',{root});
  const studio=(action,args)=>call('app_studio',{action,root,project_id,timeline:true,mode:'empty',...args});
  const seed={version:detail.poly.version,prompt:'GROUP_CASE',token:randomUUID(),choices:[{engine:'kimi'},{engine:'agy'}],summary:'kimi'};
  const {id:run}=await studio('parallel',seed);
  await assert.rejects(studio('parallel',seed),/此请求已提交/);
  const report=()=>studio('report',{run});
  const control=(op,job_id)=>packet({action:'group_control',op,run,job_id});
  const busy=await until(report,r=>r.jobs.length===2&&r.jobs.every(j=>j.status==='running'));
  await until(events,v=>v.includes('GROUP-AGY')&&v.includes('GROUP-KIMI'));
  const stop=busy.jobs.find(j=>j.engine==='kimi'), keep=busy.jobs.find(j=>j.engine==='agy');
  await control('stop_step',stop.id);
  assert.equal((await finish(stop.id)).status,'cancelled');
  assert.equal((await report()).jobs.find(j=>j.id===keep.id).status,'running');
  await writeFile(join(home,'release'),'');
  assert.equal((await finish(keep.id)).output,'B_RESULT_17');
  const blocked=await report();
  assert.equal(blocked.jobs.length,2);assert.equal(blocked.control.can_retry,true);
  await writeFile(join(home,'retry'),'');
  await control('retry_step',stop.id);
  const final=await until(report,r=>r.jobs.length===3&&r.jobs.every(j=>j.status==='done'));
  assert.equal(final.jobs.find(j=>j.role==='summary').output,'TOTAL_44');
  assert.equal(final.jobs.find(j=>j.engine==='agy').id,keep.id);
  console.log('PASS two-agent parallel group, duplicate guard, single-step cancel with receipt, other branch intact, retry and summary 27 + 17 = 44');
  const live=await start('agy','STEER_CASE','interactive');
  const turns=(op,args)=>packet({action:'turns',op,...args});
  const queue=()=>turns('list',{root:live.root});
  await until(queue,r=>r.live.length>0);
  const args={engine:'agy',project_id,root:live.root,target:'',kind:'say',version:live.room.version,permission_mode:'interactive',prompt:'ORIGINAL'};
  assert.ok((await turns('submit',{method:'app_poly_send',args,token:randomUUID()})).queued);
  const [item]=(await queue()).items;
  await turns('edit',{id:item.id,revision:item.revision,prompt:'CHANGE_15'});
  const [edit]=(await queue()).items;
  assert.ok(edit.now);assert.notEqual(edit.revision,item.revision);
  await assert.rejects(turns('send_now',{id:item.id,revision:item.revision,...edit.now}),/待发消息已变化/);
  const release={id:edit.id,revision:edit.revision,...edit.now};
  const receipt=await turns('send_now',release);
  assert.equal(receipt.status,'accepted');
  assert.equal((await finish(live.job.id)).output,'NEW_TOTAL_15');
  assert.deepEqual((await queue()).items,[]);
  assert.equal((await turns('send_now',release)).status,'accepted');
  const db=join(home,'.gemini/antigravity/plugin_data/agent-hub/agent_hub.sqlite3');
  const counts=execFileSync('/usr/bin/sqlite3',['-readonly',db,`
    SELECT count(*),sum(status='cancelled'),sum(status='done'),sum(status='failed'),
    (SELECT count(*) FROM steer_receipts WHERE status='accepted') FROM jobs;`],{encoding:'utf8'}).trim();
  assert.equal(counts,'7|1|5|1|1');
  assert.deepEqual((await events()).sort(),['DENIED','QUESTION','GROUP-KIMI','GROUP-AGY','CANCEL','GROUP-KIMI','SUMMARY','STEER-BEGIN','STEER-END'].sort());
  console.log('PASS Antigravity queued, edited and sent now to the original active ACP session; exactly one accepted delivery, no duplicate summary or retries');
}finally{
  for(const close of clean.reverse())await close();
  await rm(home,{recursive:true,force:true});
}
