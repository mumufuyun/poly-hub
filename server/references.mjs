/** App-only click actions. No shell, dynamic program names, or automatic fetches. */
import {execFile} from "node:child_process";
import {promisify} from "node:util";
import {realpath,stat} from "node:fs/promises";
import {fileURLToPath,pathToFileURL} from "node:url";
import {previewFile} from "./file-preview.mjs";
import path from "node:path";
import os from "node:os";

const run=promisify(execFile);
const unsafe=/[\x00-\x1f\x7f\\\u202a-\u202e\u2066-\u2069]/;
const inside=(base,file)=>file===base||file.startsWith(base+path.sep);
const docs=/\.(?:pdf|txt|md|markdown|csv|tsv|rtf|docx?|xls[xb]?|pptx?|key|pages|numbers|html?|png|jpe?g|gif|webp|heic|mov|mp4|mp3|wav|m4a)$/i;
const code=/\.(?:py|ts|tsx|js|jsx|mjs|cjs|jsonl?|swift|go|rs|c|cc|cpp|h|java|css|toml|ya?ml|log|sql|xml|vue|tex|sh|bash|zsh|rb|php|kt|dart|scala|ini|mdx|svg|ipynb)$/i;
const location=/(?:#L\d+(?:C\d+)?(?:-L?\d+(?:C\d+)?)?|:\d+(?::\d+)?)$/i;
function localPath(raw){
  const input=raw.replace(location,"");
  if(/^file:/i.test(input)){
    if(!/^file:\/\/(?:localhost)?\/(?!\/)/i.test(input))throw Error();
    return fileURLToPath(new URL(input));
  }
  if(/^[a-z][\w+.-]*:/i.test(input)||input.startsWith("//"))throw Error();
  return input.replace(/(?:%[\da-f]{2})+/gi,part=>decodeURIComponent(part));
}
export async function referenceAction({target,cwd}){
  if(!target||target.length>8192||target!==target.trim()||unsafe.test(target))throw Error("链接格式有误");
  if(/^https?:\/\//i.test(target)){
    let url;
    try{url=new URL(target)}catch{}
    if(!url||!url.hostname||url.username||url.password)throw Error("网址无效");
    return {args:[url.href],mode:"web"};
  }
  let file;
  try{file=localPath(target)}catch{throw Error("文件地址无效")}
  if(!file||unsafe.test(file)||file.startsWith("//"))throw Error("文件地址无效");
  if(file.startsWith("~/"))file=path.join(os.homedir(),file.slice(2));
  const relative=!path.isAbsolute(file);
  if(relative&&(!cwd||!path.isAbsolute(cwd)||unsafe.test(cwd)))throw Error("缺少该会话的工作目录");
  const base=relative?path.resolve(cwd):"";
  file=path.resolve(base,file);
  const roots=[os.homedir(),"/Users/Shared","/tmp","/private/tmp",os.tmpdir().replace(/\/$/,"")];
  roots.push(await realpath(os.tmpdir()));
  if(cwd&&/^\/Volumes\/[^/]+\//.test(cwd))roots.push(path.resolve(cwd));
  const permitted=p=>roots.some(root=>inside(root,p));
  if(!permitted(file)||(relative&&!inside(base,file)))throw Error("文件不在允许打开的目录内");
  let info;
  try{
    const canonical=await realpath(file);
    if(!permitted(canonical)||(relative&&!inside(await realpath(base),canonical)))throw Error("outside");
    file=canonical;
    info=await stat(file);
  }catch(e){
    if(e.message==="outside")throw Error("文件指向了其他目录");
    throw Error("未找到文件，可能已移动或无权访问");
  }
  if(!info.isFile()&&!info.isDirectory())throw Error("不支持此文件类型");
  // Reveal applications, scripts, executable files and unknown formats without launching them.
  if(/\.(?:app|bundle|plugin|pkg|workflow|action|framework)(?:\/|$)/i.test(file)||
     /\/(?!\.agent-context(?:\/|$))\.[^/]/.test(file)||info.isFile()&&(info.mode&0o111))
    return {args:["-R",file],mode:"reveal"};
  if(info.isDirectory()||docs.test(file))return {args:[file],mode:"file"};
  if(code.test(file))return {args:["-b","com.apple.TextEdit",file],mode:"text"};
  return {args:["-R",file],mode:"reveal"};
}
// Internal addresses keep the 1.6.x app-only tool contract stable. The link
// parser accepts neither scheme from Markdown. Neither request launches an app.
async function prepare(input,request){
  const target=input.target.slice(request[0].length);
  const {mode,args}=await referenceAction({target,cwd:input.cwd});
  if(mode==="web")throw Error("需要本地文件");
  const file=args.at(-1);
  if(mode==="reveal"||!(await stat(file)).isFile())return {ok:true,mode:"system"};
  const n=Number(target.match(/(?:#L|:)(\d+)(?:C\d+|:\d+|-L?\d+(?:C\d+)?)?$/i)?.[1]);
  const line=Number.isSafeInteger(n)&&n>0?n:undefined;
  if(request[1]==="resolve")return {ok:true,mode:"host",path:file,uri:pathToFileURL(file).href,line};
  const name=path.basename(file);
  const view=await previewFile(file,input.cwd,Number(request[2]),mode);
  return {ok:true,mode:"panel",name,line,dir:path.dirname(file),...view};
}
export async function openReference(input,launch=run){
  const request=input.target?.match(/^poly-hub:(resolve|preview\/([1-9]\d{0,5}))\//);
  if(request)return prepare(input,request);
  const {args,mode}=await referenceAction(input);
  try{
    await launch("/usr/bin/open",args,{timeout:8000});
    return {ok:true,mode};
  }catch{
    if(mode!=="web"&&mode!=="reveal"){
      try{await launch("/usr/bin/open",["-R",args.at(-1)],{timeout:8000});return {ok:true,mode:"reveal"}}catch{}
    }
    throw Error(mode==="web"?"系统无法打开网页":"系统无法打开文件");
  }
}
