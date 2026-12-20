import assert from "node:assert/strict";
import {mkdtemp,writeFile,rm,symlink,mkdir,realpath} from "node:fs/promises";
import {tmpdir} from "node:os";
import {join} from "node:path";
import {pathToFileURL} from "node:url";
import {build} from "esbuild";
import {openReference,referenceAction} from "../server/references.mjs";

const temp=await mkdtemp(join(tmpdir(),"poly-ref-"));
try{
 const cwd=await realpath(temp);
 const src=join(cwd,"ui.mjs");
 await build({entryPoints:["ui/src/markup.ts"],bundle:true,format:"esm",outfile:src});
 const {html,markdown,userText}=await import(pathToFileURL(src));
 const read=s=>html`${markdown(s)}`.value;
 const web="https://tenant.feishu.cn/docx/Example?token=sample%2Fa&from=copy#heading";
 const file=join(cwd,"测试 版本 (1).md");
 const uri=pathToFileURL(file).href;
 await writeFile(file,"测试");
 const relative="测试 版本 (1).md";
 for(const target of [file,uri,uri+"#L15-L24",file+":28:4",relative,"./"+relative,encodeURIComponent(relative)]){
  const action=await referenceAction({target,cwd});
  assert.deepEqual(action,{args:[file],mode:"file"});
 }
 const calls=[];
 await openReference({target:web},async (bin,args)=>calls.push([bin,...args]));
 await openReference({target:file},async (bin,args)=>calls.push([bin,...args]));
 assert.deepEqual(calls,[["/usr/bin/open",web],["/usr/bin/open",file]]);
 const modes=[];
 assert.equal((await openReference({target:file},async(_cmd,args)=>{
   modes.push(args);if(args[0]!=="-R")throw Error("unsupported");
 })).mode,"reveal");
 assert.deepEqual(modes,[[file],["-R",file]]);
 const executable=join(cwd,"任务.command");
 await writeFile(executable,"do not launch",{mode:0o700});
 const pkg=join(cwd,"Example.app");await mkdir(pkg);
 for(const target of [executable,pkg])assert.deepEqual((await referenceAction({target})).args,["-R",target]);
 assert.equal((await referenceAction({target:cwd})).mode,"file");
 const code=join(cwd,"index.ts");await writeFile(code,"");
 assert.deepEqual((await referenceAction({target:code+":21"})).args,["-b","com.apple.TextEdit",code]);
 const preview=(name,op="preview/1",root=cwd)=>openReference({target:"poly-hub:"+op+"/"+name,cwd:root},
   async()=>assert.fail("preview launched a system app"));
 const req=await preview(encodeURIComponent(relative)+"#L3-L9","resolve");
 assert.equal(req.mode,"host");assert.equal(req.path,file);assert.equal(req.uri,uri);assert.equal(req.line,3);
 assert.equal(req.data,undefined);
 const doc=await preview(uri);
 assert.equal(doc.kind,"markdown");assert.equal(doc.data,"测试");
 assert.equal((await preview(code+":21:4")).line,21);
 assert.equal((await preview(executable)).mode,"system");
 assert.equal((await preview(pkg,"resolve")).mode,"system");
 assert.equal((await preview(cwd)).mode,"system");
 await mkdir(join(cwd,"other"));
 assert.equal((await preview(file,"preview/1",join(cwd,"other"))).kind,"external");
 await writeFile(join(cwd,"large.txt"),Buffer.alloc(800000));
 assert.equal((await preview("large.txt")).kind,"external");
 const csv=join(cwd,"data.csv");
 await writeFile(csv,'标题,内容\n示例,"a,b"\n');
 assert.deepEqual((await preview(csv)).rows,[["标题","内容"],["示例","a,b"]]);
 await assert.rejects(()=>preview(web));
 assert.doesNotMatch(read("[link](poly-hub:preview/1/report.md)"),/data-reference=/);
 await symlink("/etc/hosts",join(cwd,"outside.md"));
 for(const target of ["file://remote/share/report.pdf","file:////server/share","//example.org","/etc/hosts",
     "javascript:alert(1)","data:text/html,abc","ssh://host/","https://user:pass@host/","https://bad\\neighbor",
     "outside.md","../other","%2e%2e%2fother","missing.md","file:///tmp/%00.md","foo\nbar"]){
   await assert.rejects(()=>referenceAction({target,cwd}),undefined,target);
   await assert.rejects(()=>preview(target),undefined,target);
 }
 console.log("PASS native paths, bounded local previews, app/command reveal, code, fallback, URL and rejection checks");
 const beat="<heartbeat><automation_id>test</automation_id><decision>notify</decision><message>简报</message></heartbeat>";
 const report=read("正文部分\n\n"+beat+"\n附注");
 assert.ok(report.includes("正文部分")&&report.includes("简报")&&report.includes("附注")&&!report.includes("heartbeat"));
 assert.match(read("```xml\n"+beat+"\n```"),/&lt;heartbeat&gt;/);
 const examples=[
   ["`"+file+"`","测试 版本 (1).md"],
   ["**[飞书原文]("+web+")**","飞书原文"],
   ["[doc](<"+file+">)","doc"],
   ["[`report.md`]("+file+")","report.md"],
   ["[报告](项目/测试(2).md#L3)","报告"],
   ["![]("+uri+")","测试 版本 (1).md"],
   [web+"，请核对。","飞书文档"],
   ["查看 <"+web+">。","飞书文档"],
   ["[文件]("+uri+"#L7)","文件"],
   ["("+web+")","飞书文档"],
   ["<agent-embed src=\""+uri+"\"></agent-embed>","查看附件"],
   ["| 名称 | 内容 |\n|---|---|\n| 原文 | [飞书]("+web+") |","飞书"],
   ["<heartbeat><automation_id>internal</automation_id><decision>notify</decision><message>[查看]("+web+")</message></heartbeat>","查看"],
 ];
 for(const [s,label] of examples){
   const out=read(s);
   assert.equal(out.split("data-reference=").length,2,out);
   assert.ok(out.includes(">"+label+"<"),out);
   assert.ok(!out.includes("automation_id")&&!out.includes("agent-embed"));
 }
 assert.ok(read(web).includes('token=sample%2Fa&amp;from=copy#heading'));
 assert.ok(read('查看 '+web+'。').includes('copy#heading"'));
 assert.ok(read("```\n<truncated 30 bytes>\n"+web+"\n```").includes("&lt;truncated 30 bytes&gt;"));
 assert.ok(!read(":::writing{variant=\"email\"}\n正文\n:::").includes("writing"));
 assert.ok(read("\x1b[32m正常\x1b[0m\ue200cite\ue202turn3search2\ue201<truncated 33 bytes>").includes("<p>正常</p>"));
 assert.ok(read("回复\ue200entity\ue202[\"topic\",\"主题\"]\ue201").includes("回复主题"));
 assert.ok(read("<!doctype html>\n<script>alert(1)</script>").includes("HTML 源码"));
 assert.equal(html`${userText('<send_user_message_question_reply>[{"answer":"第一项"}]</send_user_message_question_reply>')}`.value,"第一项");
 for(const s of [ "```js\n"+web+"\n```","`"+web+"`","[bad](javascript:alert(1))","[bad](file://evil/path)",
  "[bad](data:text/html,hi)",'<script>alert(1)</script>','[bad](//example.org)','<img src=x onerror="alert(1)">']){
   assert.doesNotMatch(read(s),/<script|<img|data-reference=/i);
 }
 console.log("PASS markdown, user, table, embed, terminal noise, protected code, invalid destinations and escapes");
}finally{await rm(temp,{recursive:true,force:true})}
