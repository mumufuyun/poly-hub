// Run against the bundled offline client with synthetic catalogs only.
const assert=require("node:assert/strict");
const {readFileSync}=require("node:fs");
const {JSDOM,VirtualConsole}=require("jsdom");
const errors=[],log=new VirtualConsole();
log.on("jsdomError",e=>{if(!e.message.includes("Could not parse CSS"))errors.push(e.message)});
const {window:w}=new JSDOM(readFileSync("preview.html","utf8"),{
  runScripts:"dangerously",pretendToBeVisual:true,virtualConsole:log,
  beforeParse(w){
    Object.assign(w,{TextEncoder,TextDecoder,structuredClone,calls:[],previewGroups:[],
      matchMedia:()=>({matches:false,addEventListener(){},removeEventListener(){}})});
    Object.assign(w.HTMLDialogElement.prototype,{showModal(){this.open=true},close(){this.open=false}});
  }
});
const d=w.document,$=s=>d.querySelector(s),tick=()=>new Promise(r=>setTimeout(r,15));
const last=name=>w.calls.filter(c=>c.name===name).at(-1)?.a;
const click=async s=>{assert.ok($(s),s);$(s).click();await tick()};
const change=async(s,v)=>{const f=$(s);f.value=v;f.dispatchEvent(new w.Event("change",{bubbles:true}));await tick()};
const type=async(f,text)=>{f.focus();f.value=text;f.setSelectionRange(text.length,text.length);
  f.dispatchEvent(new w.Event("input",{bubbles:true}));await tick()};
const key=async(f,key)=>{f.dispatchEvent(new w.KeyboardEvent("keydown",{key,bubbles:true,cancelable:true}));await tick()};
(async()=>{
  await tick();
  const f=$("#new-form textarea"),menu=$("#skill-list"),chip="#new-form .skill-chip";
  for(const text of ["https://example.org/file","~/src/","/usr/bin/","\\/","\u0060/notes","~~~\n/review","\u0060\u0060\u0060js\n/","a/b"]){
    await type(f,text);assert.ok(menu.hidden,text);
  }
  await change("#new-engine","codex");
  await type(f,"/");assert.ok(!menu.hidden);assert.equal(last("app_list_skills").engine,"codex");
  await key(f,"ArrowDown");await key(f,"Tab");
  assert.equal(f.value,"");assert.match($(chip).textContent,/notes/);assert.ok(!f.required);
  assert.ok(!last("app_dispatch"));
  await click(chip);assert.ok(!$(chip));assert.ok(f.required);
  await type(f,"正文 /review");await key(f,"Escape");assert.equal(f.value,"正文 /review");
  await type(f,"正文 /回归");await key(f,"Enter");assert.equal(f.value,"正文 ");
  assert.match($(chip).textContent,/review/);
  await change("#new-engine","kimi");await click("#start");
  assert.ok(!last("app_dispatch"));assert.match($("#toast").textContent,/不匹配/);
  await click(chip);
  await type(f,"@Codex /rev");await key(f,"Tab");
  await type(f,f.value+"一 @Codex /notes");await key(f,"Enter");
  await click('#new-form .mention-chip button[data-index="0"]');
  assert.equal(d.querySelectorAll(chip).length,1);
  assert.equal($(chip).dataset.skill,"1");assert.match($(chip).textContent,/notes/);
  await type(f,"");assert.ok(!$(chip));
  await type(f,"/mention");await key(f,"Enter");assert.ok(!$("#mention-list").hidden);
  await click("#mention-list [data-id=codex]");assert.match(f.value,/@Codex/);
  await type(f,"@Codex /rev");await key(f,"Enter");assert.equal(last("app_list_skills").engine,"codex");
  await type(f,f.value+"检查 @Kimi /kim");await click("#skill-option-0");
  await type(f,f.value+"复核 @Codex /notes");await key(f,"Tab");
  await type(f,f.value+"记录");
  assert.equal(d.querySelectorAll(chip).length,3);
  await change("#new-form .at-route","[新建]");
  await click("#start");
  const sent=last("app_mention_send");
  assert.equal(sent.permission_mode,undefined,"delegated steps use their own assistant defaults");
  assert.equal(sent.prompt,"@Codex[新建]【技能 review】 检查 @Kimi【技能 kimi-guide】 复核 @Codex【技能 notes】 记录");
  assert.equal(JSON.stringify(sent.skills.map(s=>[s.engine,s.seat])),JSON.stringify([["codex",1],["kimi",2],["codex",3]]));
  assert.ok(!$(chip));
  const visit=engine=>click('[data-action=session][data-id="'+engine+':'+engine+'"]');
  await visit("codex");
  const reply=$("#continue-form textarea");
  await type(reply,"/notes");await key(reply,"Enter");
  await visit("agy");assert.ok(!$("#continue-form .skill-chip"));
  await visit("codex");assert.match($("#continue-form .skill-chip").textContent,/notes/);
  await click("#send");
  const turn=w.calls.filter(c=>["app_poly_send","app_dispatch"].includes(c.name)&&c.a.engine==="codex").at(-1);
  assert.equal(turn.a.prompt,"【技能 notes】");assert.equal(turn.a.skills[0].seat,0);
  assert.ok(!$("#continue-form .skill-chip"));
  const original=w.previewApp.callServerTool.bind(w.previewApp);
  let release;
  w.previewApp.callServerTool=req=>req.name==="app_list_skills"?new Promise(r=>{release=r}):original(req);
  await type(reply,"/");await key(reply,"Enter");assert.equal(reply.value,"/");
  await visit("agy");
  release({structuredContent:{items:[{name:"late",id:"x",scope:"",description:""}]}});
  await tick();assert.ok(menu.hidden);
  assert.deepEqual(errors,[]);
  console.log("PASS skill menu, filters, path/code exclusions, keyboard, commands, chips, per-seat routes, drafts, skill-only send and stale results");
})().catch(e=>{console.error(e,errors,$("#toast")?.textContent);process.exitCode=1}).finally(()=>w.close());
