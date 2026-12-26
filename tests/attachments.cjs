const assert=require("node:assert/strict");
const {JSDOM,VirtualConsole}=require("jsdom");
const {readFileSync}=require("node:fs");
const failures=[];
const log=new VirtualConsole();
log.on("jsdomError",e=>{if(!e.message.includes("Could not parse CSS"))failures.push(e.message)});
const {window:w}=new JSDOM(readFileSync("preview.html","utf8"),{
  virtualConsole:log,runScripts:"dangerously",pretendToBeVisual:true,
  beforeParse(w){
    Object.assign(w,{TextDecoder,TextEncoder,structuredClone,previewGroups:[],calls:[],matchMedia:()=>({matches:false,addEventListener(){}})});
    Object.assign(w.HTMLDialogElement.prototype,{showModal(){this.setAttribute("open","")},close(){this.removeAttribute("open")}});
  }
});
const d=w.document,$=s=>d.querySelector(s),tick=()=>new Promise(r=>setTimeout(r,20));
const drop=(target,files=[],uri="")=>{
  const event=new w.Event("drop",{bubbles:true,cancelable:true});
  Object.defineProperty(event,"dataTransfer",{value:{types:files.length?["Files"]:["text/uri-list"],files,getData:()=>uri,dropEffect:"copy"}});
  target.dispatchEvent(event);
};
(async()=>{
  for(let i=0;i<10;i++)await tick();
  const input=$("#new-form textarea");
  input.value="请查看附件";input.dispatchEvent(new w.Event("input",{bubbles:true}));
  drop($("#new-form .composer"),[new w.File(["hello"],"notes.txt",{type:"text/plain"})]);
  for(let i=0;i<20;i++)await tick();
  assert.equal($("#new-form .attachment-chip .attachment-name").textContent,"notes.txt");
  assert.match($("#new-form .attachment-chip small").textContent,/KB|B/);
  $("#start").click();
  for(let i=0;i<20;i++)await tick();
  const dispatch=w.calls.filter(c=>c.name==="app_dispatch").at(-1);
  assert.match(dispatch.a.prompt,/\[用户附加材料\]|【用户附加材料】/);
  assert.match(dispatch.a.prompt,/\/fixture\/attachments\/notes\.txt/);
  assert.ok(dispatch.a.extra_dirs.includes("/fixture/attachments"));
  assert.equal($("#new-form .attachment-chips").hidden,true);

  const pixel=new Uint8Array([137,80,78,71,13,10,26,10]);
  drop($("#new-form .composer"),[new w.File([pixel],"pixel.png",{type:"image/png"})]);
  for(let i=0;i<20;i++)await tick();
  assert.ok($("#new-form .attachment-chip img"));
  $("#new-form [data-attachment-remove]").click();

  drop($("#new-form .composer"),[],"file:///fixture/report%20draft.pdf\n");
  assert.equal($("#new-form .attachment-chip .attachment-name").textContent,"report draft.pdf");
  const remove=$("#new-form [data-attachment-remove]");remove.click();
  assert.equal($("#new-form .attachment-chips").hidden,true);
  assert.deepEqual(failures,[]);
  console.log("PASS file picker/drop attachments, imported paths, thumbnails and removal");
})().catch(error=>{console.error(error,failures);process.exitCode=1}).finally(()=>w.close());
