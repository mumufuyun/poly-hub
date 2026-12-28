import {html,icon} from "./markup";

export type Attachment = {
  id:string;
  name:string;
  mime:string;
  size:number;
  path:string;
  preview?:string;
  pending?:boolean;
  error?:string;
};

type Tool = <T=unknown>(name:string,args?:Record<string,unknown>)=>Promise<T>;
type NativeFile = File & {path?:string;webkitRelativePath?:string};

const MAX_BYTES=20*1024*1024;
const imageMime=/^image\/(?:png|jpe?g|gif|webp|bmp|avif|svg\+xml)$/i;

function id(){
  try{return crypto.randomUUID()}
  catch{return "attachment-"+Date.now().toString(36)+"-"+Math.random().toString(36).slice(2)}
}
function localPath(file:NativeFile){
  const path=typeof file.path==="string"?file.path.trim():"";
  return path.startsWith("/")&&!path.startsWith("//")?path:"";
}
function fileName(path:string){
  const name=decodeURIComponent(path.split("/").pop()||"").trim();
  return name||"附件";
}
function uriPath(value:string){
  const first=value.split(/\r?\n/).map(s=>s.trim()).find(s=>s&&!s.startsWith("#"));
  if(!first)return "";
  if(first.startsWith("/")&&!first.startsWith("//"))return first;
  try{
    const uri=new URL(first);
    if(uri.protocol!=="file:")return "";
    const path=decodeURIComponent(uri.pathname);
    return path.startsWith("/")&&!path.startsWith("//")?path:"";
  }catch{return ""}
}
function size(value:number){
  if(!value)return "";
  if(value<1024)return `${value} B`;
  if(value<1024*1024)return `${Math.round(value/102.4)/10} KB`;
  return `${Math.round(value/104857.6)/10} MB`;
}
function ext(name:string){
  const value=name.split(".").pop()?.trim().toUpperCase()||"FILE";
  return value.length>5?value.slice(0,5):value;
}
function readData(file:File){
  return new Promise<string>((resolve,reject)=>{
    const reader=new FileReader();
    reader.onerror=()=>reject(reader.error||new Error("无法读取文件"));
    reader.onload=()=>typeof reader.result==="string"?resolve(reader.result):reject(new Error("无法读取文件"));
    reader.readAsDataURL(file);
  });
}
function isFileDrag(event:DragEvent){
  const types=Array.from(event.dataTransfer?.types||[]);
  return types.includes("Files")||types.includes("text/uri-list")||types.includes("application/x-moz-file")||types.includes("text/plain");
}

export class Attachments {
  private lists=new WeakMap<HTMLFormElement,Attachment[]>();
  private roots=new WeakMap<HTMLFormElement,HTMLElement>();

  constructor(private tool:Tool,private notify:(text:string)=>void,private changed:()=>void){
    this.bind("new-form","new-attach","new-file-input");
    this.bind("continue-form","reply-attach","reply-file-input");
  }
  private bind(formId:string,buttonId:string,inputId:string){
    const form=document.getElementById(formId) as HTMLFormElement|null;
    const button=document.getElementById(buttonId) as HTMLButtonElement|null;
    const input=document.getElementById(inputId) as HTMLInputElement|null;
    const root=form?.matches(".composer") ? form : form?.querySelector<HTMLElement>(".composer");
    if(!form||!button||!input||!root)return;
    const chips=form.querySelector<HTMLElement>(".attachment-chips");
    if(!chips)return;
    this.roots.set(form,chips);
    this.lists.set(form,[]);
    button.onclick=()=>input.click();
    input.addEventListener("change",()=>{
      const files=Array.from(input.files||[]);
      input.value="";
      void this.addFiles(form,files);
    });
    root.addEventListener("dragenter",event=>{
      if(!isFileDrag(event))return;
      event.preventDefault();root.classList.add("drag-over");
    });
    root.addEventListener("dragover",event=>{
      if(!isFileDrag(event))return;
      event.preventDefault();
      if(event.dataTransfer)event.dataTransfer.dropEffect="copy";
      root.classList.add("drag-over");
    });
    root.addEventListener("dragleave",event=>{
      if(event.target===root||!root.contains(event.relatedTarget as Node|null))root.classList.remove("drag-over");
    });
    root.addEventListener("drop",event=>{
      if(!isFileDrag(event))return;
      event.preventDefault();root.classList.remove("drag-over");
      const files=Array.from(event.dataTransfer?.files||[]);
      const uri=event.dataTransfer?.getData("text/uri-list")||event.dataTransfer?.getData("text/plain")||"";
      if(files.length)void this.addFiles(form,files);
      else {
        const path=uriPath(uri);
        if(path)this.addPath(form,path);
      }
    });
    chips.addEventListener("click",event=>{
      const button=(event.target as Element).closest<HTMLButtonElement>("button[data-attachment-remove]");
      if(!button)return;
      this.remove(form,button.dataset.attachmentRemove||"");
    });
    this.render(form);
  }
  private list(form:HTMLFormElement){
    let value=this.lists.get(form);
    if(!value){value=[];this.lists.set(form,value)}
    return value;
  }
  private async addFiles(form:HTMLFormElement,files:File[]){
    for(const file of files){
      if(!file||file.size>MAX_BYTES){this.notify(`${file?.name||"文件"} 超过 20 MB，未添加`);continue}
      const native=file as NativeFile;
      const attachment:Attachment={id:id(),name:file.name||"附件",mime:file.type||"application/octet-stream",
        size:file.size,path:localPath(native),pending:!localPath(native)};
      this.list(form).push(attachment);this.render(form);this.changed();
      try{
        const preview=imageMime.test(attachment.mime)?await readData(file):"";
        if(preview&&this.list(form).includes(attachment)){attachment.preview=preview;this.render(form)}
        if(!attachment.path){
          const data=preview||await readData(file);
          const result=await this.tool<{path:string}>("app_import_attachment",{
            name:attachment.name,mime:attachment.mime,data,
          });
          if(!result?.path)throw new Error("服务未返回附件路径");
          attachment.path=result.path;
          attachment.pending=false;
          this.render(form);this.changed();
        }else {attachment.pending=false;this.render(form);this.changed()}
      }catch(error){
        if(!this.list(form).includes(attachment))continue;
        attachment.pending=false;
        attachment.error=error instanceof Error?error.message:"导入失败";
        this.render(form);this.changed();
        this.notify(`${attachment.name} 导入失败，请移除后重试`);
      }
    }
  }
  private addPath(form:HTMLFormElement,path:string){
    const attachment:Attachment={id:id(),name:fileName(path),mime:"",size:0,path};
    this.list(form).push(attachment);this.render(form);this.changed();
  }
  private remove(form:HTMLFormElement,attachmentId:string){
    const list=this.list(form),index=list.findIndex(item=>item.id===attachmentId);
    if(index<0)return;
    list.splice(index,1);this.render(form);this.changed();
  }
  private render(form:HTMLFormElement){
    const root=this.roots.get(form);if(!root)return;
    const list=this.list(form);
    root.hidden=!list.length;
    root.innerHTML=html`${list.map(item=>html`<div class="attachment-chip" data-attachment-id="${item.id}">
      ${item.preview&&imageMime.test(item.mime)?html`<img src="${item.preview}" alt="" aria-hidden="true">`:html`<span class="attachment-file" aria-hidden="true">${ext(item.name)}</span>`}
      <span class="attachment-copy"><span class="attachment-name" title="${item.name}">${item.name}</span>
        <small>${item.pending?"正在导入…":item.error?"导入失败":size(item.size)}</small></span>
      <button type="button" data-attachment-remove="${item.id}" aria-label="移除 ${item.name}" title="移除附件">${icon("close",13)}</button>
    </div>`)}`.value;
  }
  has(form:HTMLFormElement){return this.list(form).length>0}
  snapshot(form:HTMLFormElement):Attachment[]{
    return this.list(form).filter(item=>item.path&&!item.pending&&!item.error).map(item=>({...item,preview:""}));
  }
  restore(form:HTMLFormElement,items:Attachment[]|undefined){
    this.lists.set(form,(items||[]).map(item=>({...item,preview:"",pending:false})));
    this.render(form);
  }
  clear(form:HTMLFormElement){
    if(!this.list(form).length)return;
    this.lists.set(form,[]);this.render(form);this.changed();
  }
  withPrompt(form:HTMLFormElement,prompt:string){
    const list=this.list(form);
    if(list.some(item=>item.pending))throw new Error("附件仍在导入，请稍候再发送");
    if(list.some(item=>item.error||!item.path))throw new Error("有附件未能导入，请移除后重试");
    if(!list.length)return prompt;
    const lines=list.map(item=>`- ${item.name}: ${item.path}`).join("\n");
    return `${prompt}\n\n【用户附加材料】\n${lines}`;
  }
  directories(form:HTMLFormElement){
    const result:string[]=[];
    for(const item of this.list(form)){
      const path=item.path.trim();
      const slash=path.lastIndexOf("/");
      if(slash<=0)continue;
      const directory=path.slice(0,slash)||"/";
      if(!result.includes(directory))result.push(directory);
    }
    return result;
  }
}
