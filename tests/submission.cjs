// Delayed replies are simulated before the offline adapter. No harness runs.
const assert = require("node:assert/strict");
const { JSDOM, VirtualConsole } = require("jsdom");
const { readFileSync } = require("node:fs");
const failures = [];
const log = new VirtualConsole();
log.on("jsdomError", e => { if(!e.message.includes("Could not parse CSS")) failures.push(e.message); });
const { window:w } = new JSDOM(readFileSync("preview.html","utf8"),{
  virtualConsole:log, runScripts:"dangerously", pretendToBeVisual:true,
  beforeParse(w) {
    Object.assign(w,{TextDecoder,TextEncoder,structuredClone,previewGroups:[],calls:[],
      matchMedia:()=>({matches:false,addEventListener(){}})});
    Object.assign(w.HTMLDialogElement.prototype,{
      showModal(){this.setAttribute("open","")}, close(){this.removeAttribute("open")}
    });
  }
});

async function delayed(w,ok){
  const d=w.document,$=s=>d.querySelector(s);
  const tick=async()=>{for(let i=0;i<90;i++)await Promise.resolve()};
  const click=async s=>{$(s).click();await tick()};
  const visit=engine=>click('button[data-action=session][data-id="'+engine+':'+engine+'"]');
  const change=async(s,value)=>{
    const el=$(s);el.value=value;el.dispatchEvent(new w.Event("change",{bubbles:true}));await tick();
  };
  const form=$('#continue-form'),draft=form.querySelector('textarea'),send=$('#send');
  const type=async(text,field=draft)=>{
    field.value=text;
    field.dispatchEvent(new w.Event("input",{bubbles:true}));
    await tick();
  };
  const api=w.previewApp,original=api.callServerTool.bind(api);
  const requests=[],release=[];
  api.callServerTool=async req=>{
    if(req.arguments?.engine!=='poly'&&['app_dispatch','app_poly_send','app_workflow','app_mention_send'].includes(req.name)){
      requests.push(req);
      const good=await new Promise(resolve=>release.push(resolve));
      if(!good)return {isError:true,structuredContent:{error:"本次模拟失败"}};
    }
    return original(req);
  };
  const finish=async(i,result=true)=>{release[i](result);await tick()};
  await visit('codex');
  await type('第一条指令');
  await click('#send');
  await click('#send');
  ok(requests.length===1,'one dispatch per click sequence');
  ok(send.disabled&&form.getAttribute('aria-busy')==='true','first session pending');
  await visit('agy');
  ok(!send.disabled&&!form.hasAttribute('aria-busy'),'another session is free');
  await type('另一会话的指令');
  await click('#send');
  ok(requests.length===2&&requests[1].arguments.engine==='agy','second request independent');
  await finish(1);
  ok(!draft.value&&!send.disabled,'second completes first');
  await visit('codex');
  ok(draft.value==='第一条指令'&&send.disabled,'reopen pending native');
  await click('#send');
  ok(requests.length===2,'no duplicate after return');
  await finish(0);
  ok(!draft.value&&!send.disabled,'ack clears only sent text after return');
  await type('再次发送');
  await click('#send');
  await type('后续草稿');
  await visit('agy');await visit('codex');
  await finish(2);
  ok(draft.value==='后续草稿'&&!send.disabled,'preserve edited draft');
  await click('#send');
  await visit('agy');
  await type('写了一半');
  await finish(3,false);
  ok(draft.value==='写了一半'&&!send.disabled,'failed send leaves other session alone');
  await visit('codex');
  ok(draft.value==='后续草稿'&&!send.disabled,'failed draft available');
  await change('#reply-engine','agy');
  await click('#send');
  const dialog=$('#confirm');dialog.returnValue="ok";dialog.close();dialog.dispatchEvent(new w.Event("close"));await tick();
  ok(requests[4]?.name==='app_poly_send','cross-assistant request');
  await visit('kimi');await visit('codex');
  ok(send.disabled&&draft.value==='后续草稿','reopen pending handoff');
  await finish(4);
  ok(!draft.value&&!send.disabled&&$('#reply-engine').value==='agy','handoff keeps destination and clears sent text');
  await visit('kimi');
  await type('原来的会话还在');
  await click('[data-action=new-task]');
  const entry=$('#new-form textarea');
  await type('新任务',entry);
  await click('#start');
  ok(requests[5]?.name==="app_dispatch"&&!requests[5].arguments.session_id,'new request');
  await type('下一份任务草稿',entry);
  await finish(5);
  ok(!$('#new-task').hidden&&entry.value==='下一份任务草稿','do not navigate away from new draft');
  await click('#ask-new');
  await click('#manual-flow');
  ok(!$('#workflow').hidden,'manual workflow enabled from @');
  await click('#start');
  ok(requests[6]?.name==='app_workflow','workflow request');
  await visit('kimi');
  await finish(6);
  ok(!$('#drawer').open&&draft.value==='原来的会话还在','late workflow cannot open over a different conversation');
  ok(requests.length===7,'exact receipt count');
}

setTimeout(()=>delayed(w,assert.ok).then(()=>{
  assert.deepEqual(failures,[]);
  console.log('PASS independent pending submissions, out-of-order receipts and draft ownership');
}).catch(error=>{console.error(error,failures);process.exitCode=1}).finally(()=>w.close()),20);
