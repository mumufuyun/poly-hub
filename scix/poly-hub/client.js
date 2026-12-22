// A single opaque-origin document per enabled SciX plugin, shared by successive mounts.
window.__ModuleLoader__.load({
  id: '@local/poly-hub',
  factory(require) {
    const React = require('react'), h = React.createElement;
    const id = 'poly-hub', label = 'Poly Hub', method = 'polyhub/invoke';
    function Icon({size=20}) {
      return h('svg', {viewBox:'0 0 24 24',width:size,height:size,fill:'none',stroke:'currentColor',
        strokeWidth:1.7,strokeLinecap:'round',strokeLinejoin:'round','aria-hidden':true},
        h('path',{d:'m12 3 10 5-10 5L2 8zM2 12l10 5 10-5M2 16l10 5 10-5'}));
    }
    function apply(ctx) {
      let active, frame, pending, disposed=false, ready=false, timer, transport;
      const context=()=>({theme:ctx.theme.getTheme()==='dark'?'dark':'light',
        displayMode:'fullscreen',availableDisplayModes:['fullscreen'],entrypoint:{type:'global'}});
      async function exact(payload) {
        const rpcId = Array.from(crypto.getRandomValues(new Uint32Array(4))).join('-');
        const response = await fetch('/api/'+method, {method:'POST',headers:{'content-type':'application/json'},
          body:JSON.stringify({type:'client-request',method,payload,rpcId})});
        if (!response.ok) throw Error('科学空间连接失败 ('+response.status+')');
        const reply=await response.json();
        if (reply?.type!=='server-response'||reply.rpcId!==rpcId) throw Error('科学空间响应不匹配');
        return reply.result;
      }
      async function invoke(payload) {
        // Only the read-only page handshake may try another transport. Never replay a tool.
        let result;
        if (!transport && payload.op==='page') {
          try { result=await exact(payload); transport=exact; }
          catch (error) {
            if (!ctx.connection?.rpc?.call) throw error;
            const rpc=p=>ctx.connection.rpc.call('/api',method,p);
            result=await rpc(payload);
            transport=rpc;
          }
        } else {
          if (!transport) throw Error('Poly Hub 尚未连接');
          result=await transport(payload);
        }
        if (!result?.ok) throw Error(result?.error?.message||'本次操作未收到回执，请先核对任务记录');
        return result.value;
      }
      function send(target, data) {
        if (!disposed && target && target===frame?.contentWindow)
          target.postMessage({jsonrpc:'2.0',...data},'*');
      }
      async function receive(e) {
        const target=frame?.contentWindow, q=e.data;
        if (!target||target!==e.source||e.origin!=='null'||q?.jsonrpc!=='2.0'||q.id===undefined) return;
        const {id,method,params}=q;
        try {
          if (method==='ui/initialize' && typeof params?.protocolVersion==='string') {
            ready=true; clearTimeout(timer);
            send(target,{id,result:{protocolVersion:params.protocolVersion,hostInfo:{name:'玻尔·科学空间',version:'1'},
              hostCapabilities:{serverTools:{}},hostContext:context()}});
            active?.align();
            return;
          }
          if (!ready||method!=='tools/call'||!/^app_[a-z_]+$/.test(params?.name)) {
            send(target,{id,error:{code:-32601,message:'不支持此请求'}});return;
          }
          const result=await invoke({op:'tool',name:params.name,args:params.arguments??{}});
          send(target,{id,result});
        } catch (e) {
          send(target,{id,error:{code:-32603,message:e.message||'未收到回执，请先核对任务记录'}});
        }
      }
      function destroy() {
        clearTimeout(timer); ready=false; frame?.remove(); frame=null; transport=null;
      }
      ctx.on('theme/change',()=>{
        if (ready) send(frame?.contentWindow,{method:'ui/notifications/host-context-changed',params:context()});
      });
      ctx.effect(()=>{
        window.addEventListener('message',receive);
        return ()=>{disposed=true;window.removeEventListener('message',receive);destroy()};
      });
      async function open() {
        const {html}=await invoke({op:'page'});
        if (!active||disposed) return;
        if (typeof html!=='string'||!html.includes('<head>')) throw Error('无法读取本机 Poly Hub 界面');
        const child=document.createElement('iframe');
        child.title=label;
        child.setAttribute('sandbox','allow-scripts');
        child.referrerPolicy='no-referrer';
        child.style.cssText='position:fixed;display:none;z-index:1;border:0;background:transparent;app-region:no-drag';
        const policy="default-src 'none'; script-src 'unsafe-inline'; style-src 'unsafe-inline'; img-src data:; base-uri 'none'; form-action 'none'";
        child.srcdoc=html.replace('<head>','<head><meta http-equiv="Content-Security-Policy" content="'+policy+'">');
        frame=child;
        timer=setTimeout(()=>{
          if (!ready && frame===child) {destroy();active?.fail('未收到 Poly Hub 的连接响应')}
        },15000);
        // Reparenting an iframe reloads it in WebKit. Keep it mounted to preserve unsent drafts.
        document.body.append(child);
        active.align();
      }
      function Panel() {
        const ref=React.useRef(null);
        const [error,fail]=React.useState(''),[attempt,retry]=React.useState(0);
        React.useLayoutEffect(()=>{
          const el=ref.current;
          const owner={fail,align(){
            if (!frame||active!==owner) return;
            const b=el.getBoundingClientRect();
            Object.assign(frame.style,{top:b.top+'px',left:b.left+'px',width:b.width+'px',height:b.height+'px',
              display:ready&&el.isConnected&&b.width&&b.height?'block':'none'});
          }};
          active=owner;
          const observer=new ResizeObserver(owner.align);
          observer.observe(el);
          window.addEventListener('resize',owner.align);
          window.addEventListener('scroll',owner.align,true);
          if (!frame) {
            pending??=open().catch(e=>{destroy();active?.fail(e?.message||'本机连接失败')}).finally(()=>{pending=null});
          }
          owner.align();
          return ()=>{
            observer.disconnect();
            window.removeEventListener('resize',owner.align);
            window.removeEventListener('scroll',owner.align,true);
            if (active===owner) {active=null;if(frame)frame.style.display='none'}
          };
        },[attempt]);
        return h('section',{ref,'aria-label':label,style:{display:'grid',placeItems:'center',width:'100%',height:'100%',
          minHeight:0,minWidth:0,flex:'1 1 auto',overflow:'hidden',background:'var(--dsw-bg-base,transparent)'}},
          error && h('div',{role:'alert',style:{padding:20,fontSize:14}},error,' ',
            h('button',{type:'button',style:{cursor:'pointer',textDecoration:'underline'},onClick:()=>{fail('');retry(n=>n+1)}},'重新连接')));
      }
      ctx.slots.inject('main',()=>ctx.slots.register({name:'main',key:id},Panel));
      ctx.slots.inject('sidebar.panellist',()=>ctx.slots.register({name:'sidebar.panellist',id,label,order:45},Icon));
    }
    return {inject:['slots','connection','theme'],apply};
  },
});
