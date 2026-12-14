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
const state={activeProjectOrSpaceId:"one",query:"",engineFilter:"all",activeOnly:true,pinnedOnly:false,includePings:false,
  expanded:new Set(["root","one","two"]),expandedSessions:new Set(["one"]),history:new Set(),polyOpen:new Set()};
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
  const op=i<14?i%4:dice(27);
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
  }
  compare(i,op);
}
dom.window.close();
console.log("PASS sidebar incremental vs fresh render, "+loops+" deterministic transitions");
