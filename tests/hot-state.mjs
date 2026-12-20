// Run from the project root. The preview adapter and both views are in-memory.
import assert from "node:assert/strict";
import {resolve} from "node:path";
import {build} from "esbuild";
import {JSDOM} from "jsdom";

const catalog={models:[{id:"fixture",name:"Fixture",levels:["low","high"],default:"low"}]};
const result=await build({
  entryPoints:["ui/src/main.ts"],bundle:true,format:"iife",write:false,
  alias:{"@modelcontextprotocol/ext-apps":resolve("tests/preview-host.ts")},
  define:{PREVIEW_MODELS:JSON.stringify({codex:catalog,agy:catalog})},
  // Exercise the real readiness, save, dispose and restore callbacks separately
  // from the host's bundle transport, which is not available in jsdom.
  plugins:[{name:"test-host",setup(build){
    build.onLoad({filter:/sidebar-update\.ts$/},()=>({contents:`
      import {dispose} from "./lifetime";
      export function start(version,create,mount){
        if(window.hot)window.next=mount;
        else mount(create());
      }
      export function sidebarUpdates(app,version,ready,save){
        window.hot={app,ready,save,dispose};
        return ()=>{};
      }
    `,loader:"ts"}));
  }}]
});
const script=result.outputFiles[0].text;
const tick=()=>new Promise(resolve=>setTimeout(resolve,10));
async function check(native,demoRoute=false){
  const dom=new JSDOM(`<html><body><div id="app"></div></body></html>`,
    {runScripts:"outside-only",pretendToBeVisual:true,url:"https://preview.invalid/"});
  const w=dom.window,d=w.document;
  try{
    Object.assign(w,{TextDecoder,TextEncoder,structuredClone,matchMedia:()=>({matches:false,addEventListener(){},removeEventListener(){}}),
      demoRoute,previewGroups:["@native","@native/project/group-workspace","@native/project/inbox"],calls:[]});
    Object.assign(w.HTMLDialogElement.prototype,{
      show(){this.open=true},showModal(){this.open=true},close(){this.open=false}
    });
    Object.defineProperty(w.HTMLElement.prototype,"scrollHeight",{get(){return this.id==="stream"?1400:0}});
    const q=sel=>{const el=d.querySelector(sel);assert.ok(el,sel);return el};
    const reply="#continue-form textarea",fresh="#new-form textarea",model="#continue-form [name=model]",level="#continue-form [name=reasoning_effort]";
    const edit=(selector,value,event="input")=>{
      const el=q(selector);el.value=value;
      assert.equal(el.value,value);
      el.dispatchEvent(new w.Event(event,{bubbles:true}));
    };
    const open=async key=>{q(`#tree [data-action=session][data-id="${key}:${key}"]`).click();await tick()};
    const swap=async prepare=>{
      const old=w.hot;
      const before=w.calls.length;
      w.eval(script);
      assert.equal(old.ready(),true,"native frame is ready");
      const saved=old.save();
      prepare?.(saved);
      const root=d.createElement("div");root.id="app";
      q("#app").replaceWith(root);
      d.querySelector("#message-menu")?.remove();
      w.next(old.app,saved);
      old.dispose();
      await tick();
      assert.equal(w.hot.app,old.app);
      assert.ok(w.calls.slice(before).every(x=>x.name==="app_list_models"),"restore only reads catalogs");
      assert.equal(w.localStorage.length+w.sessionStorage.length,0);
    };
    w.eval(script);
    // WebKitHost.connect sets this marker only after the first mount starts.
    if(native)d.documentElement.dataset.native="true";
    await tick();
    assert.equal(w.hot.ready(),true);
    const first=w.hot.save();
    assert.ok(first.state.expanded.has("inbox"));
    assert.ok(![...first.state.expanded].some(k=>k.startsWith("@native")),"the view only tracks real projects");
    assert.equal(d.querySelectorAll("#tree .project-tree").length,1);
    first.data.counts.active_jobs=1;
    assert.equal(w.hot.ready(),native,"only native permits active jobs");
    if(demoRoute){
      await open("agy");
      assert.equal(w.hot.save().conversation.session.active_job.status,"running");
      q("#session-route .route-toggle").click();
      assert.equal(q("#session-route .route-toggle").getAttribute("aria-expanded"),"false");
      q("#session-filters").click();
      q('#engines [data-id="agy"]').click();await tick();
      // 2.4.0 handed over two namespaces, plus a separate pre-search snapshot.
      // Merge both without mutating the outgoing view (needed for rollback).
      const product="inbox",growth="demo-team",space="group-workspace";
      const oldProject="@native/project/"+product;
      const oldOpen=new Set(["group-personal","@native","@native/project/"+space,oldProject]);
      await swap(saved=>{
        assert.ok(saved.limitExpanded);
        saved.state={...saved.state,expanded:oldOpen,expandedSessions:new Set([oldProject]),
          history:new Set(["@native/project/"+growth])};
        delete saved.state.kindFilter;
        saved.limitExpanded=new Set([product,"@native","@native/project/"+space,oldProject]);
      });
      const migrated=w.hot.save();
      assert.equal(migrated.state.kindFilter,"all");
      assert.deepEqual([...migrated.state.expanded].sort(),["group-personal",space,product].sort());
      assert.deepEqual([...migrated.state.expandedSessions],[product]);
      assert.deepEqual([...migrated.state.history],[growth]);
      assert.deepEqual([...migrated.limitExpanded].sort(),[product,space].sort());
      assert.ok(oldOpen.has(oldProject)&&!oldOpen.has(product),"old view remains usable");
      assert.equal(q('#tree .session[aria-current="true"]').dataset.id,"agy:agy");
      assert.equal(q("#session-route .route-toggle").getAttribute("aria-expanded"),"false");
      q('[data-action="kind"][data-id="native"]').click();await tick();
      q("#session-search").focus();
      edit("#session-search"," 访谈 ");
      assert.equal(w.hot.ready(),false,"unsettled search");
      await new Promise(resolve=>setTimeout(resolve,300));
      q("#session-search").setSelectionRange(1,2);
      q("#stream").scrollTop=240;
      const before=w.hot.save().state.activeProjectOrSpaceId;
      await swap();
      const state=w.hot.save().state;
      assert.equal(state.activeProjectOrSpaceId,before);
      assert.equal(state.engineFilter,"agy");
      assert.equal(state.kindFilter,"native");
      assert.equal(q('#session-kinds [aria-pressed="true"]').dataset.id,"native");
      assert.equal(d.querySelectorAll('#tree [data-action="scope"][data-id="inbox"]').length,1);
      assert.ok(q('#tree .native-row .session[data-id="agy:agy"]'));
      assert.equal(state.query,"访谈");
      assert.equal(d.activeElement,q("#session-search"));
      assert.equal(q("#session-search").value," 访谈 ");
      assert.equal(q("#session-search").selectionStart,1);
      assert.equal(q("#filter-options").hidden,false);
      assert.equal(q("#stream").scrollTop,240);
      assert.equal(q("#session-route .route-toggle").getAttribute("aria-expanded"),"false");
      return;
    }
    edit(fresh,"尚未发送的新任务");
    if(!native){
      w.hot.save().data.counts.active_jobs=0;
      assert.equal(w.hot.ready(),false,"sidebar still waits for drafts");
      return;
    }
    q(fresh).focus();q(fresh).setSelectionRange(2,4,"backward");
    await swap();
    assert.equal(q(fresh).value,"尚未发送的新任务");
    assert.equal(d.activeElement,q(fresh));
    assert.equal(q(fresh).selectionStart,2);
    assert.equal(q(fresh).selectionDirection,"backward");
    await open("agy");edit(reply,"保留另一条草稿");
    await open("codex");
    edit(model,"fixture","change");edit(level,"high","change");
    edit(reply,"当前指令\n有多行草稿");q(reply).focus();
    q(reply).setSelectionRange(2,5,"backward");
    q(reply).scrollTop=12;
    q("#stream").scrollTop=380;q("#tree").scrollTop=84;
    const details=q("#transcript").querySelector("details");
    if(details)details.open=true;
    const transcript=q("#transcript").textContent;
    assert.ok(transcript);
    q(reply).dispatchEvent(new w.CompositionEvent("compositionstart",{bubbles:true}));
    assert.equal(w.hot.ready(),false,"IME in progress");
    q(reply).dispatchEvent(new w.CompositionEvent("compositionend",{bubbles:true}));
    q("#native-decision").showModal();
    assert.equal(w.hot.ready(),false,"approval dialog");
    q("#native-decision").close();
    await swap();
    assert.equal(q("#transcript").textContent,transcript);
    if(details)assert.equal(q("#transcript details").open,true);
    assert.equal(q("#stream").scrollTop,380);
    assert.equal(q("#tree").scrollTop,84);
    assert.equal(q(fresh).value,"尚未发送的新任务");
    assert.equal(q(reply).value,"当前指令\n有多行草稿");
    assert.equal(d.activeElement,q(reply));
    assert.deepEqual([q(reply).selectionStart,q(reply).selectionEnd,q(reply).selectionDirection,q(reply).scrollTop],[2,5,"backward",12]);
    assert.equal(q(model).value,"fixture");assert.equal(q(level).value,"high");
    await open("agy");assert.equal(q(reply).value,"保留另一条草稿");
    await open("codex");assert.equal(q(reply).value,"当前指令\n有多行草稿");
    // Block a real form submission in the fake host. Never retry a write.
    let release,writes=0;
    const app=w.hot.app,original=app.callServerTool.bind(app);
    app.callServerTool=()=>{throw new Error("offline")};
    q('[data-action="refresh"]').click();await tick();
    app.callServerTool=original;
    w.dispatchEvent(new w.CustomEvent("polyhub-service",{detail:false}));
    assert.equal(w.hot.ready(),false,"offline");
    w.dispatchEvent(new w.CustomEvent("polyhub-service",{detail:true}));
    await tick();
    assert.equal(w.hot.ready(),true,"synchronous transport error does not lock future updates");
    app.callServerTool=async call=>{
      if(!["app_get_dashboard","app_list_models","app_get_session_detail"].includes(call.name)){
        writes++;
        await new Promise(resolve=>release=resolve);
      }
      return original(call);
    };
    q("#continue-form").dispatchEvent(new w.Event("submit",{bubbles:true,cancelable:true}));
    await tick();
    assert.equal(writes,1);
    assert.equal(w.hot.ready(),false,"pending submission");
    release();await tick();
    assert.equal(writes,1);
  }finally{w.hot?.dispose();w.close()}
}
await check(false);
await check(true);
await check(true,true);
console.log("PASS desktop hot state, legacy folds, kind filters, drafts, live jobs, no mutation replay, sidebar guards");
