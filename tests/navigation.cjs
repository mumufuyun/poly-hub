// Verify that incremental sidebar updates show the same actions, order and
// accessibility state as a fresh render after each transition.
const {buildSync}=require("esbuild");
const {JSDOM}=require("jsdom");
const {mkdtempSync,rmSync}=require("node:fs");
const {tmpdir}=require("node:os");
const {join}=require("node:path");
const assert=require("node:assert/strict");
const dir=mkdtempSync(join(tmpdir(),"poly-tree-"));
let SessionTree;
try {
  const outfile=join(dir,"tree.cjs");
  buildSync({entryPoints:[join(__dirname,"../ui/src/session-tree.ts")],bundle:true,platform:"node",outfile});
  ({SessionTree}=require(outfile));
}finally{rmSync(dir,{recursive:true,force:true})}
const dom=new JSDOM('<section id="tree"></section><section id="cold"></section>');
const {window:w}=dom,{document}=w;
Object.assign(global,{document,HTMLButtonElement:w.HTMLButtonElement});
const tree=document.querySelector("#tree"),cold=document.querySelector("#cold");
const active=new SessionTree();
const now=Date.now();
Date.now=()=>now;
const id=n=>"codex:row-"+n;
let serial=77,seed=67;
const dice=n=>{seed=seed*48271%2147483647;return seed%n};
const make=n=>({id:"row-"+n,key:id(n),title:"会话 "+n,engine:"codex",kind_badge:"",project_id:n%5?"one":"two",
  live_state:"idle",live_detail:"",is_active:n%7!==0,updated_epoch:now-n*60000,updated:new Date(now-n*60000).toISOString()});
const state={activeProjectOrSpaceId:"one",query:"",engineFilter:"all",kindFilter:"all",activeOnly:true,pinnedOnly:false,includePings:false,
  expanded:new Set(["root","one","two"]),expandedSessions:new Set(["one","two"]),history:new Set(),polyOpen:new Set()};
const projects=[{name:"团队",id:"root",kind:"group"},{id:"one",kind:"project",name:"项目一",parent_id:"root"},{id:"two",kind:"project",name:"项目二",parent_id:"root"}];
let data={projects,sessions:Array.from({length:22},(_,i)=>make(i+1)),tasks:[]},selected=id(2);
const toggle=(map,key)=>map.has(key)?map.delete(key):map.add(key);
const loops=Number(process.env.POLY_TEST_ROUNDS||110);
const compare=(i,operation)=>{
  active.render(data,state,selected);
  tree.id="live";cold.id="tree";
  new SessionTree().render(data,state,selected);
  tree.id="tree";cold.id="cold";
  const left=Array.from(tree.childNodes),right=Array.from(cold.childNodes);
  if(left.length!==right.length||!left.every((node,j)=>node.isEqualNode(right[j]))){
    const x=tree.innerHTML,y=cold.innerHTML;
    let k=0;while(k<x.length&&x[k]===y[k])k++;
    throw new Error("sidebar mismatch at frame "+i+" move "+operation+" byte "+k+"\n"+[x,y].map(s=>s.slice(Math.max(0,k-55),k+110)).join("\n"));
  }
  const items=tree.querySelectorAll(".session");
  assert.equal(new Set([...items].map(b=>b.dataset.id)).size,items.length);
  assert.ok(tree.querySelectorAll('[aria-current=true]').length<=1);
};
compare(0,"start");
for(let i=1;i<=loops;i++){
  data=structuredClone(data);
  const entries=data.sessions,s=entries[dice(entries.length)];
  const op=i<14?i%4:dice(31);
  switch(op){
    case 0: case 15:s.live_state=["running","idle","attention"][dice(3)];break;
    case 1: case 14: s.updated_epoch=now+i*100;s.updated=new Date(s.updated_epoch).toISOString();break;
    case 2:s.title="新标题 "+i;break;
    case 3:selected=s.key;break;
    case 4:s.kind_badge="验证";break;
    case 5:s.pinned=!s.pinned;break;
    case 6:s.is_active=!s.is_active;break;
    case 7:toggle(state.history,s.project_id);break;
    case 8:toggle(state.expandedSessions,s.project_id);break;
    case 9:state.activeOnly=!state.activeOnly;break;
    case 10:entries.reverse();break;
    case 11:s.project_id=s.project_id==="one"?"two":"one";break;
    case 12:toggle(state.expanded,s.project_id);break;
    case 13:s.live_detail="正在执行 "+i;break;
    case 16:if(entries.length<34)entries.splice(dice(entries.length),0,make(++serial));break;
    case 17:if(entries.length>15)entries.splice(entries.indexOf(s),1);break;
    case 18:s.fork_parent=entries[0].key!==s.key?entries[0].key:undefined;break;
    case 19:delete s.fork_parent;break;
    case 20:s.poly={owner:s.key,members:[{engine:s.engine,key:s.key,label:s.title},{engine:"agy",key:"agy:"+s.id,label:"协作"}]};state.polyOpen.add(s.key);break;
    case 21:delete s.poly;break;
    case 22:state.activeProjectOrSpaceId=s.project_id;break;
    case 23:state.query=state.query?"":"会话";break;
    case 24:if(s.poly)selected="native/agy:"+s.id;break;
    case 25:toggle(state.polyOpen,s.key);break;
    case 26:data.projects[1].name="项目一"+i;break;
    case 27:state.kindFilter=["all","poly","native"][dice(3)];break;
    case 28:state.kindFilter="all";break;
    case 29:state.engineFilter=state.engineFilter==="all"?"codex":"all";break;
    case 30:toggle(state.expanded,"root");break;
  }
  compare(i,op);
}
// A space may own sessions directly. Missing projects fall back, and attached
// sessions must never appear again as independent rows, even across assistants.
const standalone={name:"独立项目",kind:"project",id:"outside",parent_id:"deleted"};
const sample={projects:[...projects,standalone],tasks:[],matched_projects:[],sessions:[
  {...make(1),poly:{conversation_id:"sample",owner:id(1),members:[{key:"agy:linked",engine:"agy",label:"关联"}]}},
  {...make(2),key:"agy:linked",engine:"agy",poly_parent:id(1)},
  make(3),{...make(4),key:"agy:other",engine:"agy"},
  {...make(5),project_id:"root"},{...make(6),project_id:"deleted"},
  {...make(7),project_id:"outside"},{...make(8),project_id:"one",is_sidecar:true,session_kind:"scheduled",kind_badge:"定时"}
]};
const full={...state,activeOnly:false,kindFilter:"all",engineFilter:"all",query:"",
  expanded:new Set(["root","one","outside","unassigned"]),polyOpen:new Set([id(1)])};
active.render(sample,full,id(3));
const branch=k=>tree.querySelector('[data-action="scope"][data-id="'+k+'"]').closest(".node");
const keys=k=>[...branch(k).querySelectorAll(".session")].map(x=>x.dataset.id);
const count=k=>branch(k).querySelector(".count");
const scopes=expected=>{
  const ids=[...tree.querySelectorAll('[data-action="scope"]')].map(b=>b.dataset.id);
  assert.deepEqual(ids,expected);
  assert.equal(tree.querySelector('.native-section,.main-section,[data-action="native-group"]'),null);
};
assert.deepEqual(keys("one"),[id(1),id(3),"agy:other",id(8)]);
assert.deepEqual(keys("root"),[id(1),id(3),"agy:other",id(8),id(5)]);
assert.deepEqual(keys("unassigned"),[id(6)]);
assert.deepEqual(keys("outside"),[id(7)]);
assert.equal(tree.querySelectorAll('.native-row .session').length,6);
assert.equal(tree.querySelectorAll('.poly-row .session').length,1);
assert.equal(tree.querySelectorAll('[data-id="agy:linked"]').length,1);
assert.equal(branch("two").querySelector(".clip").textContent,projects[2].name);
assert.ok(count("two").hidden);
assert.equal(count("one").textContent,"4");
assert.equal(count("root").textContent,"5");
active.render(sample,{...full,kindFilter:"poly"},id(1));
scopes(["root","one"]);
assert.deepEqual(keys("one"),[id(1)]);
assert.equal(count("root").textContent,"1");
assert.equal(tree.querySelectorAll('.poly-children [data-id="agy:linked"]').length,1);
active.render(sample,{...full,kindFilter:"native"},id(3));
scopes(["root","one","outside","unassigned"]);
assert.deepEqual(keys("one"),[id(3),"agy:other",id(8)]);
assert.equal(count("root").textContent,"4");
assert.equal(tree.querySelector('[data-id="agy:linked"],.poly-row,.poly-mark'),null);
assert.equal(branch("one").querySelector('.native-row .session[data-id="'+id(8)+'"] .kind').textContent,"定时");
console.log("PASS mixed ordering, type filters, space-only and loose sessions, missing projects, linked and managed sessions");
// Pinned and running rows stay visible regardless of age. Main and native
// history share one disclosure, without changing the active count.
const recent={...sample,sessions:[
  {...make(1),is_active:false,poly:sample.sessions[0].poly},
  {...make(2),is_active:false},
  {...make(3),is_active:false,pinned:true},
  {...make(4),is_active:false,live_state:"running"},
]};
const collapsed={...full,activeOnly:true,history:new Set()};
active.render(recent,collapsed);
assert.deepEqual(keys("one"),[id(3),id(4)]);
assert.equal(count("one").textContent,"2");
assert.equal(branch("one").querySelectorAll('[data-action="history"]').length,1);
assert.match(branch("one").querySelector('[data-action="history"]').textContent,/历史会话.*2/);
active.render(recent,{...collapsed,history:new Set(["one"])});
assert.deepEqual(keys("one"),[id(3),id(4),id(1),id(2)]);
assert.equal(count("one").textContent,"2");
active.render(recent,full);
assert.equal(count("one").textContent,"4");
console.log("PASS combined history, active counts and pinned/running exceptions");
// A project only has one branch. It survives losing its last session, moving
// to an empty space, and gaining a main thread with linked native children.
const expanded=["root","one","two","empty","new","outside"];
const both={...full,pinnedOnly:false,expanded:new Set(expanded)};
const blank={...sample,projects:[...sample.projects,{name:"空空间",kind:"group",id:"empty"}],sessions:[]};
active.render(blank,both);
scopes(["root","one","two","empty","outside"]);
assert.ok(count("root").hidden&&count("empty").hidden);
assert.equal(branch("empty").querySelector(".none").textContent,"暂无会话");
assert.equal(tree.querySelectorAll(".session").length,0);
const fresh={...blank,projects:[...blank.projects,{name:"新项目",id:"new",kind:"project",parent_id:"root"}]};
active.render(fresh,both);
scopes(["root","one","two","new","empty","outside"]);
const moved={...fresh,projects:fresh.projects.map(p=>p.id==="new"?{...p,parent_id:"empty",name:"改名"}:p)};
active.render(moved,both);
scopes(["root","one","two","empty","new","outside"]);
assert.ok(branch("empty").contains(branch("new")));
assert.equal(branch("new").querySelector(".clip").textContent,"改名");
const independent={...make(20),project_id:"new"};
active.render({...moved,sessions:[independent]},both);
assert.deepEqual(keys("new"),[independent.key]);
const linked={...moved,sessions:[{...sample.sessions[0],project_id:"new"},{...sample.sessions[1],project_id:"new"}]};
active.render(linked,both);
scopes(["root","one","two","empty","new","outside"]);
assert.equal(tree.querySelectorAll('[data-id="agy:linked"]').length,1);
assert.deepEqual(keys("new"),[id(1)]);
assert.equal(tree.querySelector(".native-row"),null);
active.render(linked,{...both,kindFilter:"native"});
scopes([]);
assert.equal(tree.querySelector(".session"),null);
active.render({...moved,matched_projects:["new"]},{...both,query:"改名"});
scopes(["empty","new"]);
active.render({...moved,sessions:[independent]},{...both,engineFilter:"codex"});
scopes(["empty","new"]);
active.render(linked,{...both,pinnedOnly:true});
scopes(["empty","new"]);
active.render(blank,both);
scopes(["root","one","two","empty","outside"]);
active.render(blank,{...both,query:"不存在"});
scopes([]);
console.log("PASS empty spaces/projects, create, rename, move, deletion, filters and attached-only sessions");
// A native session can enter attention without moving within its own project.
// The shortcut ranking can also change while every project stays in place.
Object.assign(state,both,{activeOnly:false,query:""});
selected=id(1);
data={projects,tasks:[],sessions:[make(1),make(5)]};
compare("attention","idle");
const change=(index,patch)=>{
  data=structuredClone(data);
  Object.assign(data.sessions[index],patch);
  compare("attention",JSON.stringify(patch));
};
const shortcuts=()=>[...tree.querySelectorAll(".attention-item")].map(b=>b.dataset.id);
change(0,{live_state:"attention"});
assert.deepEqual(shortcuts(),[id(1)]);
assert.equal(tree.querySelector('[aria-current=true]').className,"session");
change(0,{title:"新提问"});
assert.equal(tree.querySelector(".attention-item .clip").textContent,"新提问");
change(1,{live_state:"attention"});
assert.deepEqual(shortcuts(),[id(1),id(5)]);
change(1,{updated_epoch:now+1,updated:new Date(now+1).toISOString()});
assert.deepEqual(shortcuts(),[id(5),id(1)]);
state.expanded.delete("one");
compare("attention","collapse selected project");
assert.equal(tree.querySelector('[aria-current=true]').className,"attention-item");
selected=id(5);
compare("attention","select visible session");
assert.equal(tree.querySelector('[aria-current=true]').className,"session");
change(0,{live_state:"idle"});
change(1,{live_state:"idle"});
assert.equal(tree.querySelector(".attention-strip"),null);
// Older responses may include the same child as a member and as a raw
// session without a poly_parent marker. The shortcut must follow ownership.
const owner={...sample.sessions[0],live_state:"attention"};
const child={...sample.sessions[1],poly_parent:undefined,live_state:"attention"};
const urgent={...make(3),live_state:"attention"};
const overlap={...sample,sessions:[owner,child,urgent,{...urgent}]};
active.render(overlap,both);
assert.deepEqual(shortcuts(),[owner.key,urgent.key]);
active.render(overlap,{...both,kindFilter:"native"});
assert.deepEqual(shortcuts(),[urgent.key]);
active.render(overlap,{...both,kindFilter:"poly"});
assert.deepEqual(shortcuts(),[owner.key]);
console.log("PASS attention shortcuts update, reorder, deduplicate and filter by the owning session");
dom.window.close();
console.log("PASS sidebar incremental vs fresh render, "+loops+" deterministic transitions");
