// DeepSeek Harness desktop client. Reuse the released Poly Hub MCP document.
window.__ModuleLoader__.load({
  id:'@local/poly-hub',
  factory(require){
    const React=require('react'), h=React.createElement;
    const id='poly-hub',title='Poly Hub';
    function Icon({size=20}){
      return h('svg',{viewBox:'0 0 24 24',width:size,height:size,fill:'none',stroke:'currentColor',strokeWidth:1.65,
        strokeLinecap:'round',strokeLinejoin:'round','aria-hidden':true},
        h('path',{d:'m12 3 10 5-10 5L2 8zM2 12l10 5 10-5M2 16l10 5 10-5'}));
    }
    const endpoint = 'polyhub/invoke';
    function apply(ctx){
      const invoke=async payload=>{
        const result=await ctx.connection.rpc.call('/api', endpoint, payload);
        if(!result.ok)throw Error(result.error.message);
        return result.value;
      };
      // A sandboxed app never receives the host's file, account or network access.
      // Only its own window can send the explicitly routed MCP app requests.
      let frame,ready=false,disposed=false,timeout;
      const park=document.createElement('div');
      park.hidden=true;
      const theme=()=>document.body.hasAttribute('data-ds-dark-theme')?'dark':'light';
      function context(){
        return {theme:theme(),displayMode:'fullscreen',availableDisplayModes:['fullscreen'],entrypoint:{type:'global'}};
      }
      function send(target,msg){
        if(!disposed && target && target===frame?.contentWindow)target.postMessage({jsonrpc:'2.0',...msg},'*');
      }
      async function receive(e){
        const target=frame?.contentWindow;
        const req=e.data;
        if(!target||e.source!==target||e.origin!=='null'||req?.jsonrpc!=='2.0'||req.id===undefined)return;
        const {id,method,params}=req;
        try{
          if(method==='ui/initialize'){
            ready=true;clearTimeout(timeout);
            send(target,{id,result:{protocolVersion:params.protocolVersion,hostInfo:{name:'DeepSeek Harness',version:'1'},
              hostCapabilities:{serverTools:{}},hostContext:context()}});
            return;
          }
          if(!ready||method!=='tools/call'||!/^app_[a-z_]+$/.test(params?.name)){
            send(target,{id,error:{code:-32601,message:'此面板不支持该请求'}});return;
          }
          const result=await invoke({op:'tool',name:params.name,args:params.arguments??{}});
          send(target,{id,result});
        }catch(error){
          send(target,{id,error:{code:-32603,message:String(error?.message||'本机连接中断，请先核对执行记录。')}});
        }
      }
      const themeObserver=new MutationObserver(()=>{
        if(ready)send(frame?.contentWindow,{method:'ui/notifications/host-context-changed',params:context()});
      });
      ctx.effect(()=>{
        document.body.append(park);
        window.addEventListener('message',receive);
        themeObserver.observe(document.body,{attributes:true,attributeFilter:['data-ds-dark-theme']});
        return ()=>{
          disposed=true;clearTimeout(timeout);
          window.removeEventListener('message',receive);
          themeObserver.disconnect();frame?.remove();park.remove();
        };
      },'poly-hub: panel lifetime');
      function Panel(){
        const box=React.useRef(null);
        const [attempt,reload]=React.useState(0);
        const [error,fail]=React.useState('');
        React.useLayoutEffect(()=>{
          const host=box.current;
          let alive=true;
          const attach=async()=>{
            if(frame&&ready&&host.moveBefore&&frame.isConnected){
              host.moveBefore(frame,null);
              return;
            }
            frame?.remove();ready=false;
            const {html}=await invoke({op:'page'});
            if(!alive||disposed)return;
            const child=document.createElement('iframe');
            child.title=title;
            child.setAttribute('sandbox','allow-scripts');
            child.referrerPolicy='no-referrer';
            child.style.cssText='display:block;width:100%;height:100%;border:0;background:transparent;app-region:no-drag';
            const policy="default-src 'none'; script-src 'unsafe-inline'; style-src 'unsafe-inline'; img-src data:; base-uri 'none'; form-action 'none'";
            child.srcdoc=html.replace('<head>','<head><meta http-equiv="Content-Security-Policy" content="'+policy+'"><style>[data-action="open-file"]{display:none!important}</style>');
            frame=child;
            timeout=setTimeout(()=>{if(alive&&!ready)fail('没有收到 Poly Hub 的连接响应')},12000);
            host.append(child);
          };
          void attach().catch(e=>{if(alive)fail(e.message||'无法连接本机服务')});
          return ()=>{
            alive=false;clearTimeout(timeout);
            if(ready&&frame?.parentNode===host&&park.moveBefore&&host.isConnected&&park.isConnected){
              park.moveBefore(frame,null);
            }else if(frame?.parentNode===host){
              frame.remove();frame=null;ready=false;
            }
          };
        },[attempt]);
        return h('section',{'aria-label':title,style:{display:'flex',flexDirection:'column',flex:'1 1 0',minHeight:0,minWidth:0,
          paddingTop:'min(48px, var(--dsh-frame-leading-clearance, 0px))',WebkitAppRegion:'drag'}},
          error&&h('div',{role:'alert',style:{padding:18,WebkitAppRegion:'no-drag'}},error,' ',
            h('button',{type:'button',onClick:()=>{fail('');reload(x=>x+1)}},'重新连接')),
          h('div',{ref:box,style:{flex:'1 1 0',minHeight:0,minWidth:0,WebkitAppRegion:'no-drag'}}));
      }
      ctx.slots.inject('main',()=>ctx.slots.register({name:'main',key:id},Panel));
      ctx.slots.inject('sidebar.panellist',()=>ctx.slots.register({name:'sidebar.panellist',id,order:15,label:title},Icon));
    }
    return {inject:['slots','connection'],apply};
  },
});
