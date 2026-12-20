// App-only fallback when the embedding host cannot show a file. No HTTP
// listener, arbitrary file URLs, model tool, temporary document, or write API.
import {constants} from "node:fs";
import {open,realpath} from "node:fs/promises";
import {execFile} from "node:child_process";
import {fileURLToPath} from "node:url";
import path from "node:path";
import os from "node:os";

const formats={png:"image/png",jpg:"image/jpeg",jpeg:"image/jpeg",gif:"image/gif",webp:"image/webp"};
const absolute=file=>fileURLToPath(new URL(file,import.meta.url));
function convert(command,args,data){
  return new Promise((accept,reject)=>{
    const proc=execFile(command,args,{timeout:14000,maxBuffer:3*1024*1024,encoding:"utf8"},
      (err,value)=>err?reject(err):accept(value));
    proc.stdin.on("error",()=>{});
    proc.stdin.end(data);
  });
}

export async function previewFile(file,cwd,page,mode){
  // Opening a path through the host and returning bytes are distinct permissions.
  // Only disclose bytes under this click's working directory, never a whole home.
  const unavailable={kind:"external"};
  if(!cwd||!path.isAbsolute(cwd))return unavailable;
  const base=await realpath(cwd).catch(()=>null);
  if(!base||[os.homedir(),"/Users","/Users/Shared","/","/private/tmp"].includes(base)||
    !file.startsWith(base+"/")||/(?:^|\/)\.(?!agent-context\/)/.test(file))return unavailable;
  const ext=path.extname(file).slice(1).toLowerCase();
  const text=mode==="text"||/^(md|markdown|txt|html?|csv|tsv)$/.test(ext);
  const office=/^(docx|pptx|xlsx)$/.test(ext);
  const raster=Object.hasOwn(formats,ext);
  if(!text&&!office&&!raster&&ext!=="pdf")return unavailable;
  const limit=text?768*1024:raster?2*1024*1024:16*1024*1024;
  const input=await open(file,constants.O_RDONLY|constants.O_NOFOLLOW|constants.O_NONBLOCK);
  let bytes;
  try{
    const info=await input.stat();
    if(!info.isFile()||(info.mode&0o111)||info.size>limit||await realpath(file)!==file)return unavailable;
    bytes=Buffer.alloc(info.size);
    let offset=0;
    while(offset<bytes.length){
      const {bytesRead}=await input.read(bytes,offset,bytes.length-offset,offset);
      if(!bytesRead)throw Error("文件已变化，请重新打开");
      offset+=bytesRead;
    }
  }finally{await input.close()}
  if(raster)return {kind:"image",mime:formats[ext],data:bytes.toString("base64")};
  if(office||ext==="pdf"||ext==="csv"||ext==="tsv"){
    try{
      const out=ext==="pdf"
        ?await convert("/usr/bin/swift",[absolute("./PreviewPDF.swift"),String(page)],bytes)
        :await convert("/usr/bin/python3",["-I","-B",absolute("./preview_office.py"),ext,String(page)],bytes);
      return JSON.parse(out);
    }catch{return unavailable}
  }
  if(bytes.includes(0))return unavailable;
  let data;
  try{data=new TextDecoder("utf-8",{fatal:true}).decode(bytes)}catch{return unavailable}
  if(/^(md|markdown)$/.test(ext))return {kind:"markdown",data};
  if(/^html?$/.test(ext))return {kind:"html",data};
  return {kind:mode==="text"?"code":"text",data,language:ext};
}
