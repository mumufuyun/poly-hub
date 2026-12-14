import {Client} from '@modelcontextprotocol/sdk/client/index.js';
import {StdioClientTransport} from '@modelcontextprotocol/sdk/client/stdio.js';
import {readFile,realpath,access,constants} from 'node:fs/promises';
import path from 'node:path';
import os from 'node:os';
import {fileURLToPath} from 'node:url';
import {createHash} from 'node:crypto';

const build=POLY_BUILD;
const endpoint='polyhub/invoke';
const home=os.homedir();
const own=fileURLToPath(new URL('./runtime/',import.meta.url));
const cache=path.join(home,'.codex/plugins/cache/poly-hub-market/agent-hub',build.version);
const sha=value=>createHash('sha256').update(value).digest('hex');
const store=path.join(home,'.gemini/antigravity/plugin_data/agent-hub');

async function verify(dir){
  if(await realpath(dir)!==path.resolve(dir))return false;
  for(const [name,expected] of [['server/index.mjs',build.server],['ui/dist/app.html',build.ui]]){
    const p=path.join(dir,name);
    if(await realpath(p)!==p||sha(await readFile(p))!==expected)return false;
  }
  return true;
}
// Use the verified installed build for compatible live updates. The package
// also ships its own complete UI and local service for independent startup.
async function runtime(){
  if(await verify(cache).catch(()=>false))return cache;
  if(await verify(own))return own;
  throw Error('Poly Hub 文件校验失败');
}
async function findNode(){
  for(const bin of ['.local/bin/node','.local/opt/node/bin/node','/opt/homebrew/bin/node','/usr/local/bin/node']){
    const file=path.resolve(home,bin);
    try{await access(file,constants.X_OK);return await realpath(file)}catch{}
  }
  throw Error('未找到本机 Node.js');
}

function service(){
  let running,closed=false;
  async function start(){
    const cwd=await runtime();
    const command=await findNode();
    const env={HOME:home,LANG:'zh_CN.UTF-8',PYTHONDONTWRITEBYTECODE:'1',
      PATH:[home+'/.local/bin',home+'/.kimi-code/bin','/usr/local/bin','/opt/homebrew/bin','/usr/bin','/bin','/usr/sbin','/sbin'].join(':'),
      POLY_HUB_CODEX:cwd===cache?'1':'0', AGENT_HUB_DATA_DIR:store};
    const mcp=new Client({name:'poly-hub-deepseek',version:build.version},{capabilities:{}});
    const transport=new StdioClientTransport({command,args:['server/index.mjs','--data-dir='+store],cwd,env,stderr:'ignore'});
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
      if(request.method!=='POST'||request.headers.get('content-type')?.split(';')[0]!=='application/json')return new Response(null,{status:415});
      const req=await request.json().catch(()=>null);
      if(req?.type!=='client-request'||req.method!==endpoint||typeof req.rpcId!=='string'||req.rpcId.length>128)return new Response(null,{status:400});
      let result;
      try{result={ok:true,value:await backend.invoke(req.payload)}}
      catch(e){result={ok:false,error:{code:'poly-hub/error',message:String(e?.message||'本机连接失败').slice(0,220),details:{}}}}
      return Response.json({type:'server-response',rpcId:req.rpcId,result},{headers:{'cache-control':'no-store'}});
    }
  }),'poly-hub: owner panel');
}
