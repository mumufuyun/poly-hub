import {fileURLToPath} from 'node:url';
import {execFile} from 'node:child_process';
import {promisify} from 'node:util';
import {Client} from '@modelcontextprotocol/sdk/client/index.js';
import {StdioClientTransport} from '@modelcontextprotocol/sdk/client/stdio.js';
import {readFile,realpath,access,constants,lstat,readdir} from 'node:fs/promises';
import path from 'node:path';
import os from 'node:os';
import {createHash} from 'node:crypto';

const build=POLY_BUILD;
const endpoint='polyhub/invoke';
const home=os.homedir();
const own=path.resolve(fileURLToPath(new URL('./runtime/',import.meta.url)));
const sha=value=>createHash('sha256').update(value).digest('hex');
const store=path.join(home,'.gemini/antigravity/plugin_data/agent-hub');

// Never run commands or resolve installation paths provided by a client.
async function verify(dir){
  if(await realpath(dir)!==dir)return false;
  const entries=await readdir(path.join(dir,'server'));
  if(entries.some(f=>f!=='.DS_Store'&&f!=='__pycache__'&&!Object.hasOwn(build.checksums,'server/'+f)))return false;
  const matches=await Promise.all(Object.entries(build.checksums).map(async ([name,expected])=>{
    const p=path.join(dir,name);
    const info=await lstat(p);
    return info.isFile()&&info.uid===process.getuid()&&!(info.mode&0o022)&&await realpath(p)===p&&sha(await readFile(p))===expected;
  }));
  return matches.every(Boolean);
}
async function runtime(){
  if(await verify(own).catch(()=>false))return own;
  throw Error('Poly Hub 文件校验失败，请重新安装完整插件');
}
async function findNode(){
  if(['brain-node','node'].includes(path.basename(process.execPath)) && parseInt(process.versions.node)>=22)return process.execPath;
  for(const bin of ['.local/bin/node','.local/opt/node/bin/node','/opt/homebrew/bin/node','/usr/local/bin/node']){
    const file=path.resolve(home,bin);
    try{
      await access(file,constants.X_OK);
      const full=await realpath(file);
      const version=await promisify(execFile)(full,['--version'],{timeout:2000});
      if(parseInt(version.stdout.trim().replace(/^v/,''))>=22)return full;
    }catch{}
  }
  throw Error('需要 Node.js 22 或以上版本，请安装后重新连接');
}

function service(){
  let running,closed=false;
  async function start(){
    const cwd=await runtime();
    const command=await findNode();
    const env={HOME:home,LANG:'zh_CN.UTF-8',PYTHONDONTWRITEBYTECODE:'1',
      PATH:[home+'/.local/bin',home+'/.kimi-code/bin','/usr/local/bin','/opt/homebrew/bin','/usr/bin','/bin','/usr/sbin','/sbin'].join(':'),
      POLY_HUB_CODEX:'0', AGENT_HUB_DATA_DIR:store};
    const check=promisify(execFile);
    env.PATH=path.dirname(command)+':'+env.PATH;
    const python=await check('python3',['-B','-c','import sys,sqlite3; print(int(sys.version_info >= (3,9)))'],{cwd,env,timeout:5000}).catch(()=>null);
    if(python?.stdout.trim()!=='1')throw Error('需要 Python 3.9 或以上版本。请安装 Python 3 并确认终端可运行 python3，然后重新连接。');
    const mcp=new Client({name:'poly-hub-scix',version:build.version},{capabilities:{}});
    const transport=new StdioClientTransport({command,args:['server/index.mjs','--data-dir='+store],cwd,env,stderr:'ignore'});
    if(closed)throw Error('Poly Hub 已停用');
    const instance=running;
    mcp.onclose=()=>{if(running===instance)running=undefined};
    try{
      await mcp.connect(transport);
      const {tools}=await mcp.listTools();
      const allowed=new Set(tools.filter(t=>t.name.startsWith('app_')&&t._meta?.ui?.visibility?.length===1&&t._meta.ui.visibility[0]==='app').map(t=>t.name));
      const uri=tools.find(t=>t.name==='open_hub')?._meta?.ui?.resourceUri;
      if(!allowed.has('app_get_dashboard')||!uri?.startsWith('ui://agent-hub/app-'+build.version+'-'+build.ui.slice(0,12)))throw Error('插件版本不一致');
      return {mcp,allowed,uri};
    }catch(e){await mcp.close().catch(()=>{});throw e}
  }
  return {
    async invoke(message){
      if(closed)throw Error('Poly Hub 已停用');
      if(!message||typeof message!=='object'||!['page','tool'].includes(message.op))throw Error('不支持此请求');
      if(!running)running=start().catch(e=>{running=undefined;throw e});
      const {mcp,allowed,uri}=await running;
      if(message.op==='page'){
        const page=(await mcp.readResource({uri})).contents[0];
        if(page?.uri!==uri||page.mimeType!=='text/html;profile=mcp-app'||typeof page.text!=='string'||page.text.length>4000000)throw Error('无法读取界面');
        // An existing compatible service may already have switched to a later UI.
        if(sha(page.text)!==build.ui){
          const d=await mcp.callTool({name:'app_get_dashboard',arguments:{project_id:'all',limit:1}});
          if(d.isError||d.structuredContent?.sidebarRelease?.sha256!==sha(page.text))throw Error('新版尚未就绪');
        }
        return {html:page.text};
      }
      const {name,args}=message;
      if(!allowed.has(name)||!args||Array.isArray(args)||typeof args!=='object')throw Error('不支持此操作');
      // Each action has one call and one result. Never repeat an uncertain submission.
      const r=await mcp.callTool({name,arguments:args});
      return {isError:!!r.isError,content:r.content,structuredContent:r.structuredContent};
    },
    async stop(){
      closed=true;
      const instance=await running?.catch(()=>null);
      if(instance)await instance.mcp.close();
    }
  };
}

export const inject=['connection'];
export function apply(ctx){
  const backend=service();
  ctx.effect(()=>()=>backend.stop(),'poly-hub: close stdio');
  ctx.effect(()=>ctx.connection.fetch.register({
    path:'/api/'+endpoint,methods:['POST'],requestBody:'buffered',
    async fetch(request){
      if(request.headers.get('sec-fetch-site')==='cross-site')return new Response(null,{status:403});
      if(request.method!=='POST'||request.headers.get('content-type')?.split(';')[0]!=='application/json')return new Response(null,{status:415});
      const req=await request.json().catch(()=>null);
      if(req?.type!=='client-request'||req.method!==endpoint||typeof req.rpcId!=='string'||!req.rpcId.length||req.rpcId.length>128)return new Response(null,{status:400});
      let result;
      try{result={ok:true,value:await backend.invoke(req.payload)}}
      catch(e){result={ok:false,error:{code:'poly-hub/error',message:String(e?.message||'本机连接失败').slice(0,220),details:{}}}}
      return Response.json({type:'server-response',rpcId:req.rpcId,result},{headers:{'cache-control':'no-store'}});
    }
  }),'poly-hub: owner panel');
}
