"""Interactive Antigravity over the CLI's stdio Agent Client Protocol.

The print-mode NDJSON transport starts a separate turn for every line. On
verified ACP releases an in-progress tool survives a prompt handoff in the
same session: the previous request completes, the ongoing operation reports
its result and generation resumes under the replacement request. Only expose
that narrow interaction while the original tool is observably running.
"""
from __future__ import annotations

import json
from pathlib import Path
import queue
import subprocess
import threading
import time
import uuid

import live_input
import steer

# An ACP session alone does not imply this behavior. Gate it by tested native
# builds, then check the negotiated protocol, actual model and session identity.
HANDOFF_VERSIONS={"1.6.1"}


class ConnectionError(Exception):
    pass


def compatible(cmd,sid,prompt,cwd):
    if (Path(cmd[0]).name!="agy" or cmd[1:2]!=["-p"] or prompt.lstrip().startswith("/")
            or any(f in cmd[3:] for f in ("--sandbox","--mode","--project","--json-schema"))):
        return False
    if sid:
        # ACP must attach to the exact idle CLI conversation, never to an
        # inferred desktop bridge or a conversation in a different workspace.
        from hub_store import ar
        try:
            matches=ar.find_session_by_ref(sid,"agy")
        except Exception:return False
        item=next((m for m in matches if m.get("id")==sid),None)
        if not item or item.get("store")!="agy-cli" or item.get("busy"):return False
        roots=[Path(p.strip()).resolve() for p in item.get("workspace","").split(", ") if p.strip()]
        if Path(cwd).resolve() not in roots:return False
    try:
        version=subprocess.run([cmd[0],"--version"],stdin=subprocess.DEVNULL,cwd=cwd,
            stdout=subprocess.PIPE,stderr=subprocess.DEVNULL,text=True,check=True,timeout=3).stdout.strip()
        return version in HANDOFF_VERSIONS
    except (OSError,subprocess.SubprocessError):return False


class Session:
    def __init__(self,db,jid,cmd,cwd,dirs):
        self.db,self.jid=db,jid
        self.sent=False
        self.sid=""
        self.inbox=queue.Queue()
        self.seq=0
        self.channel=None
        self.tools=set()
        self.denied=False
        additions=[s for path in dirs for s in ("--add-dir",path)]
        self.proc=subprocess.Popen([cmd[0],"acp","--stdio",*additions],cwd=cwd,
            stdin=subprocess.PIPE,stdout=subprocess.PIPE,stderr=subprocess.DEVNULL,
            text=True,encoding="utf-8",errors="replace",start_new_session=True)
        self.reader=threading.Thread(target=self.read,daemon=True)
        self.reader.start()

    def read(self):
        try:
            for line in self.proc.stdout:
                try:event=json.loads(line)
                except ValueError:continue
                if not isinstance(event,dict):continue
                update=(event.get("params") or {}).get("update") or {}
                if update.get("sessionUpdate")=="agent_thought_chunk":continue
                self.inbox.put(event)
        finally:self.inbox.put(None)

    def write(self,**params):
        print(json.dumps(dict(jsonrpc="2.0",**params),ensure_ascii=False),file=self.proc.stdin,flush=True)

    def request(self,method,**params):
        self.seq+=1
        self.write(id=self.seq,method=method,params=params)
        return self.seq

    def next_event(self,end):
        if time.monotonic()>=end:raise ConnectionError("Antigravity 响应超时")
        if not self.db.execute("SELECT 1 FROM jobs WHERE id=? AND status='running'",(self.jid,)).fetchone():
            raise ConnectionError("任务已停止")
        try:event=self.inbox.get(timeout=.14)
        except queue.Empty:return {}
        if event is None:raise ConnectionError("Antigravity 连接已关闭")
        return event

    def rpc(self,method,**params):
        ident=self.request(method,**params)
        end=time.monotonic()+20
        while True:
            msg=self.next_event(end)
            if "method" in msg and "id" in msg:
                raise ConnectionError("原生连接要求额外操作")
            if msg.get("id")!=ident:continue
            if "error" in msg:raise ConnectionError("原生连接不支持当前配置")
            return msg.get("result") or {}

    def attach(self,cwd,sid,model,effort):
        meta=self.rpc("initialize",protocolVersion=1,clientCapabilities={},
                      clientInfo={"name":"Poly Hub","version":"2.6.0"})
        info=meta.get("agentInfo",{})
        if (meta.get("protocolVersion")!=1 or info.get("name")!="Antigravity ACP Server"
                or info.get("version") not in HANDOFF_VERSIONS):
            raise ConnectionError("未核实 Antigravity 连接")
        config=dict(cwd=str(Path(cwd).resolve()),mcpServers=[])
        if sid:
            if "resume" not in meta.get("agentCapabilities",{}).get("sessionCapabilities",{}):
                raise ConnectionError("原生连接不支持继续会话")
            config["sessionId"]=sid
        session=self.rpc("session/resume" if sid else "session/new",**config)
        self.sid=session["sessionId"]
        if str(uuid.UUID(self.sid))!=self.sid or (sid and self.sid!=sid):
            raise ConnectionError("原生会话标识变化")
        if session.get("modes",{}).get("currentModeId") not in ("default","plan"):
            raise ConnectionError("沿用原生执行模式")
        actual=session["models"]
        if model:
            if effort and not model.endswith("-"+effort):
                model+="-"+effort
            if model not in {m["modelId"] for m in actual["availableModels"]}:
                raise ConnectionError("当前模型或强度不支持互动连接")
            if model!=actual["currentModelId"]:
                self.rpc("session/set_model",sessionId=self.sid,modelId=model)

    def close_channel(self):
        if self.channel:
            self.channel.close()
            self.channel=None

    def close(self):
        try:self.close_channel()
        finally:
            try:self.proc.stdin.close()
            except OSError:pass
            try:self.proc.wait(timeout=3)
            except subprocess.TimeoutExpired:self.proc.terminate()
            try:self.proc.wait(timeout=2)
            except subprocess.TimeoutExpired:self.proc.kill();self.proc.wait()
            self.reader.join(1)
            self.proc.stdout.close()

    def permission(self,msg):
        p=msg["params"]
        tool=p.get("toolCall") or {}
        self.close_channel()
        options={o.get("kind"):o.get("optionId") for o in p.get("options",[])}
        fields={k:tool[k] for k in ("name","title","kind","rawInput","locations","content") if tool.get(k)}
        allowed=False
        if (p.get("sessionId")==self.sid and tool.get("toolCallId") and
                options.get("allow_once") and fields.get("title") and not self.denied):
            allowed=live_input.ask(self.db,self.jid,"Antigravity 请求执行一次操作",
                json.dumps(fields,ensure_ascii=False,indent=2),scope="once")
        choice=options.get("allow_once" if allowed else "reject_once")
        if not allowed:self.denied=True
        answer={"outcome":"selected","optionId":choice} if choice else {"outcome":"cancelled"}
        self.write(id=msg["id"],result={"outcome":answer})

    def prompt(self,text):
        return self.request("session/prompt",sessionId=self.sid,prompt=[{"type":"text","text":text}])

    def run(self,prompt):
        with self.db:
            updated=self.db.execute("""UPDATE jobs SET pid=?,resolved_session_id=?,dispatch_state='submitted',
                delivery_attempt=delivery_attempt+1 WHERE id=? AND status='running' AND engine='agy'""",
                (self.proc.pid,self.sid,self.jid)).rowcount
            if not updated:raise ConnectionError("任务已取消")
        self.sent=True
        active=self.prompt(prompt)
        pending=None
        output=[]
        end=time.monotonic()+86400
        while True:
            msg=self.next_event(end)
            if not msg:
                # Drain all preceding completion and permission notifications
                # before admitting input. No second process and no idle prompt.
                if self.tools and not self.denied and not pending:
                    if not self.channel:
                        self.channel=steer.Channel(self.db,self.jid,"agy",self.sid,"acp-"+uuid.uuid4().hex)
                    more=self.channel.claim()
                    if more:pending=self.prompt(more)
                continue
            params=msg.get("params") or {}
            method=msg.get("method")
            ident=msg.get("id")
            if method and ident is not None:
                if method!="session/request_permission" or params.get("sessionId")!=self.sid:
                    self.write(id=ident,error={"code":-32601,"message":"Unknown request"})
                    continue
                self.permission(msg)
            elif method=="session/update" and params.get("sessionId")==self.sid:
                data=params.get("update",{})
                kind=data.get("sessionUpdate")
                if kind in ("tool_call","tool_call_update"):
                    key=data.get("toolCallId")
                    if kind=="tool_call":output.clear()
                    if key and data.get("status")=="in_progress":
                        self.tools.add(key)
                    elif key and data.get("status") in ("pending","completed","failed","cancelled"):
                        self.tools.discard(key)
                        if not self.tools:self.close_channel()
                elif kind=="agent_message_chunk" and (data.get("content") or {}).get("type")=="text":
                    output.append(data["content"].get("text",""))
            elif not method and ident==active:
                result=msg.get("result") or {}
                if self.denied:raise ConnectionError("已拒绝原生操作，请核对已完成部分")
                if "error" in msg or result.get("stopReason")!="end_turn":
                    raise ConnectionError((msg.get("error") or {}).get("message") or "Antigravity 未完成本轮操作")
                if not pending:return "".join(output).strip()
                # Only a prompt handoff witnessed while the very same tool
                # remains active can be called accepted. A lost race is unknown.
                if self.tools and self.channel:
                    self.channel.finish("accepted")
                    self.close_channel()
                active,pending=pending,None
                output.clear()
            elif not method and pending and ident==pending:
                if self.channel:
                    self.channel.finish("rejected" if "error" in msg else "unknown")
                pending=None


def execute(db,job,cmd,sid,prompt,model,effort,dirs):
    """Return None only if no prompt has been submitted. Never replay an ACP call."""
    cwd=job["cwd"]
    if not compatible(cmd,sid,prompt,cwd) or (effort and not model):return None
    session=None
    try:
        session=Session(db,job["id"],cmd,cwd,dirs)
        session.attach(cwd,sid,model,effort)
        answer=session.run(prompt)
        return "",0,(True,session.sid,answer,"")
    except (OSError,ConnectionError,ValueError,KeyError,TypeError,AttributeError) as e:
        if not session or not session.sent:return None
        error=str(e)[:500] if isinstance(e,ConnectionError) else "原生连接异常"
        return "",1,(False,session.sid,"",error+"。已请求执行，请在原会话核对，未重发。")
    finally:
        if session:session.close()
