// Exercise the same interaction sequence as WebKit, using synthetic sessions only.
const assert=require("node:assert/strict");
const {JSDOM,VirtualConsole}=require("jsdom");
const {readFileSync}=require("node:fs");
const errors=[],vc=new VirtualConsole();
vc.on("jsdomError",e=>{if(!e.message.includes("Could not parse CSS"))errors.push(e.message)});
const dom=new JSDOM(readFileSync("preview.html","utf8"),{
  virtualConsole:vc,runScripts:"dangerously",pretendToBeVisual:true,
  beforeParse(w){
    Object.assign(w,{TextDecoder,TextEncoder,structuredClone,matchMedia:()=>({matches:false,addEventListener(){},removeEventListener(){}}),previewGroups:[],calls:[]});
    Object.assign(w.HTMLDialogElement.prototype,{
      showModal(){this.setAttribute("open","")},
      close(){this.removeAttribute("open");this.dispatchEvent(new w.Event("close"))}
    });
    w.document.addEventListener("click",e=>{
      if(e.target.matches("#confirm button")){
        const box=e.target.closest("dialog");
        box.returnValue=e.target.value;box.close();e.preventDefault()
      }
    });
  }
});
const {document,Event,innerWidth}=dom.window;
(async()=>{
const delay = ms=>new Promise(r=>setTimeout(r,ms))
const $=s=>document.querySelector(s),all=s=>[...document.querySelectorAll(s)]
function ok(v,desc){if(!v)throw Error(desc)}
async function waitFor(fn,desc){for(let n=0;n<90;n++){if(fn())return;await delay(32)}throw Error(desc+' '+document.body.innerText.slice(-145))}
await waitFor(()=>$('.session-more[data-id="codex:codex"]'),'boot')
function check(){
 for(const p of all('body,#sidebar,#tree,#session-options,dialog[open],#library-rows,#library-rows article')){
  if(p.clientWidth)ok(p.scrollWidth<=p.clientWidth+2,p.tagName+' '+p.id+' '+p.scrollWidth+' > '+p.clientWidth)
 }
}
const click=async sel=>{const el=$(sel);ok(el&&!el.disabled,'missing '+sel);el.click();await delay(12)}
const show=async()=>{if($('#sidebar').hidden)await click('#toggle')}
const open=async()=>{
 await show();await click('[data-action=maintenance]');await click('[data-action=library]');
 await waitFor(()=>$('#session-library[open]'),'dialog');check()
}
const close=()=>click('#library-close')
const menu=async key=>{await show();await click('.session-more[data-id="'+key+'"]');ok(!$('#session-options').hidden,'menu');check()}
const codex='.session[data-id="codex:codex"]'
await click(codex)
const draft=$('#continue-form textarea')
draft.value="保留这段文字";draft.dispatchEvent(new Event("input",{bubbles:true}))
await menu('kimi:kimi')
await click('#archive-session')
ok(!$('.session[data-id="kimi:kimi"]'),'archived in tree')
ok(draft.value==="保留这段文字"&&!$('#conversation').hidden,'unrelated view changed')
await open()
ok($('#library-rows [data-op=restore]')&&$('#library-rows').textContent.includes('Kimi'),'library entry')
const search=$('#library-search')
search.value="不存在的内容";search.dispatchEvent(new Event('input'))
ok(!$('#library-rows article'),'search')
search.value="";search.dispatchEvent(new Event('input'))
await click('[data-op=restore]');await close()
ok($('.session[data-id="kimi:kimi"]'),'missing after restore')
await menu("codex:codex");await click('#trash-session')
ok($('#confirm[open]')&&$('#confirm').textContent.includes('Codex'),'confirmation')
await click('#confirm [value=cancel]');ok($(codex),'cancel')
await menu("codex:codex");await click('#trash-session')
await click('#confirm [value=ok]');ok(!$(codex)&&$('#conversation').hidden,'trash')
await open();await click('[data-tab=trash]');check()
await click('[data-op=purge]');ok($('#confirm[open]').textContent.includes('无法恢复'),'permanent warning')
await click('#confirm [value=cancel]');await click('[data-op=restore]');await close()
await click(codex);ok(draft.value==="保留这段文字",'draft lost')
await menu("deepseek:deepseek");await click('#trash-session')
ok($('#confirm').textContent.includes("原生会话保留"),"wrong scope")
await click('#confirm [value=ok]');await open();await click('[data-tab=trash]')
ok(!$('#library-rows [data-op=purge]')&&$('#library-rows [data-op=restore]'),'unsafe purge')
await click('[data-op=restore]');await close()
await menu("codex:codex");await click('#archive-session')
await open();await click('[data-tab=archived]');await click('[data-op=trash]')
await click('#confirm [value=ok]');await click('[data-tab=trash]');await click('[data-op=purge]')
await click('#confirm [value=ok]');ok(!$('#library-rows article'),'purge failed');check()
return 'PASS '+innerWidth+' px: contextual target, search, archive, trash, cancel, restore, draft, native warning, unsupported, purge'

})().then(result=>{
  console.log(result);
  assert.deepEqual(errors,[]);
  const mutations=dom.window.calls.filter(c=>c.name==="app_session_library"&&c.a.action!=="list").map(c=>c.a);
  assert.deepEqual(mutations.map(m=>m.action),["archive","restore","trash","restore","trash","restore","archive","trash","purge"]);
  assert.equal(mutations.at(-1).confirm,"codex:codex");
  assert.equal(mutations[0].key,"kimi:kimi");
}).catch(e=>{console.error(e,errors);process.exitCode=1}).finally(()=>dom.window.close());
