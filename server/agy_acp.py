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
import re
import subprocess
import threading
import time
import uuid

import live_input
import agy_policy
import steer
import execution_control as control
import execution_events as progress

CANCEL_WAIT=6.0

# Basic approval cards use the negotiated ACP protocol. An ACP handshake
# does not prove support for live prompt handoff or elevated launch flags.
HANDOFF_VERSIONS={"1.6.1","1.6.2"}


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
    return True


def permission_options(engine,offered):
    """Return once decisions and an opaque map of distinct, named ACP rules.

    Rule scope belongs to the native server. Never build a policy from tool
    arguments, a model reply, or a previous decision on a similar command.
    """
    if not isinstance(offered,list) or not all(isinstance(o,dict) and
            isinstance(o.get("kind"),str) and isinstance(o.get("optionId"),str)
            and o["optionId"].strip() for o in offered):
        return {},{}
    if len({o["optionId"] for o in offered})!=len(offered):
        return {},{}
    kinds=[o["kind"] for o in offered]
    persistent=("allow_always","reject_always")
    if any(kinds.count(k)>1 and (engine!="agy" or k not in persistent) for k in kinds):
        return {},{}
    once={o["kind"]:o["optionId"] for o in offered if o["kind"] in ("allow_once","reject_once")}
    if engine!="agy" or not once.get("allow_once"):
        return once,{}
    rules={}
    names=set()
    for o in offered:
        if o["kind"] not in persistent:continue
        name=o.get("name")
        if not (isinstance(name,str) and 0<len(name)<=512 and name.isprintable()):continue
        label=" ".join(name.casefold().split())
        if not label or label in ("allow","reject","deny","always","always allow","allow always",
                "always deny","always reject","reject always","deny always",
                "允许","拒绝","始终允许","始终拒绝","总是允许","总是拒绝","一直允许","一直拒绝"):continue
        if label in names:return once,{}
        names.add(label)
        rules[uuid.uuid4().hex]=o
    return once,rules


class Session:
    engine="agy"
    label="Antigravity"
    def __init__(self,db,jid,cmd,cwd,dirs,*,turbo=False,explicit_turbo=False):
        self.db,self.jid=db,jid
        self.turbo=turbo
        self.explicit_turbo=turbo and explicit_turbo
        self.sent=False
        self.sid=""
        self.inbox=queue.Queue()
        self.seq=0
        self.channel=None
        self.tools=set()
        self.denied=False
        self.handoff=False
        self.completed=set()
        self.denial_reason=""
        additions=[s for path in dirs for s in ("--add-dir",path)]
        argv={"agy":[cmd[0],"acp","--stdio",*additions],"kimi":[cmd[0],"acp"],
              "deepseek":[cmd[0],"--profile","acp"]}[self.engine]
        if turbo:
            if self.engine!="agy" or (dirs and not self.explicit_turbo):raise ValueError("极速权限范围不匹配")
            argv.append(agy_policy.SWITCH)
        self.proc=subprocess.Popen(argv,cwd=cwd,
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
        if time.monotonic()>=end:raise ConnectionError(self.label+" 响应超时")
        if not self.db.execute("SELECT 1 FROM jobs WHERE id=? AND status='running'",(self.jid,)).fetchone():
            raise ConnectionError("任务已停止")
        try:event=self.inbox.get(timeout=.14)
        except queue.Empty:return {}
        if event is None:raise ConnectionError(self.label+" 连接已关闭")
        return event

    def rpc(self,method,**params):
        live_input.check_stop(self.db,self.jid)
        ident=self.request(method,**params)
        end=time.monotonic()+20
        while True:
            live_input.check_stop(self.db,self.jid)
            msg=self.next_event(end)
            if "method" in msg and "id" in msg:
                raise ConnectionError("原生连接要求额外操作")
            if msg.get("id")!=ident:continue
            if "error" in msg:raise ConnectionError("原生连接不支持当前配置")
            return msg.get("result") or {}

    def attach(self,cwd,sid,model,effort):
        meta=self.rpc("initialize",protocolVersion=1,clientCapabilities={"elicitation":{"form":{}}},
                      clientInfo={"name":"Poly Hub","version":"2.12.0"})
        info=meta.get("agentInfo",{})
        version=info.get("version")
        if (type(meta.get("protocolVersion")) is not int or meta["protocolVersion"]!=1
                or info.get("name")!="Antigravity ACP Server" or not isinstance(version,str)
                or not re.fullmatch(r"[0-9]+[.][0-9]+[.][0-9]+",version)):
            raise ConnectionError("未核实 Antigravity 交互协议或服务身份")
        if self.turbo and version not in agy_policy.TURBO_VERSIONS:
            raise ConnectionError("原生连接版本未经极速权限验证")
        self.handoff=version in HANDOFF_VERSIONS
        caps=meta.get("agentCapabilities",{}).get("sessionCapabilities",{})
        config=dict(cwd=str(Path(cwd).resolve()),mcpServers=[])
        if sid:
            if not isinstance(caps.get("resume"),dict):
                raise ConnectionError("原生连接不支持继续会话")
            config["sessionId"]=sid
        session=self.rpc("session/resume" if sid else "session/new",**config)
        self.sid=session["sessionId"]
        if str(uuid.UUID(self.sid))!=self.sid or (sid and self.sid!=sid):
            raise ConnectionError("原生会话标识变化")
        current=session.get("modes",{}).get("currentModeId")
        if self.turbo and current!="default":
            raise ConnectionError("原生会话使用规划或其他执行模式，不能启用极速")
        if current not in ("default","plan"):
            raise ConnectionError("沿用当前执行模式")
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
        cached=getattr(self,"active_calls",{}).get(tool.get("toolCallId"),{})
        tool={**cached,**tool}
        if tool.get("title")=="AskUserQuestion":
            # Kimi's legacy single-choice transport uses permission-shaped packets.
            items=[o for o in p.get("options",[]) if isinstance(o.get("optionId"),str)
                   and o["optionId"].startswith("q0_opt_") and o.get("name")]
            names=[o["name"] for o in items]
            text="\n".join(c.get("content",{}).get("text","") for c in tool.get("content",[]))
            choice=None
            if p.get("sessionId")==self.sid and not self.denied and text and names and len(set(names))==len(names):
                value=live_input.ask(self.db,self.jid,text,self.label,options=names,kind="ask",fixed=True)
                if value in names:choice=items[names.index(value)]["optionId"]
            if not choice:self.denied=True
            answer={"outcome":"selected","optionId":choice} if choice else {"outcome":"cancelled"}
            live_input.check_stop(self.db,self.jid)
            self.write(id=msg["id"],result={"outcome":answer})
            return
        options,rules=permission_options(self.engine,p.get("options",[]))
        fields={k:tool[k] for k in ("name","title","kind","rawInput","locations","content") if tool.get(k)}
        allowed=False
        asked=False
        choice=options.get("reject_once")
        if (self.sid and p.get("sessionId")==self.sid and not self.denied and options.get("allow_once")
                and isinstance(tool.get("toolCallId"),str) and tool["toolCallId"].strip()
                and isinstance(fields.get("title"),str) and fields["title"].strip()):
            # Only an explicit Turbo choice can cover an ordinary tool call.
            # Never select a persistent rule or answer a user question here.
            ordinary=(fields.get("kind") in ("execute","read","edit","search","fetch","move","delete")
                      or (not fields.get("kind") and fields["title"] in ("Bash","run_command")))
            if self.engine=="agy" and getattr(self,"explicit_turbo",False) and ordinary:
                allowed=True
                choice=options["allow_once"]
            else:
                if self.engine=="deepseek" and not fields.get("rawInput"):
                    raise ConnectionError("缺少本次操作的具体参数，无法确认")
                offered=[dict(ref=ref,kind=o["kind"],name=o["name"]) for ref,o in rules.items()]
                asked=True
                progress.append(self.db, self.jid, source=self.engine, kind="permission",
                                name="原生权限请求", status="waiting", text="等待在 Poly Hub 中确认原生操作")
                decision=live_input.ask(self.db,self.jid,self.label+" 请求执行一次操作",
                    json.dumps(fields,ensure_ascii=False,indent=2),scope="once",rules=offered)
                if decision is True:
                    allowed=True
                    choice=options["allow_once"]
                elif isinstance(decision,str) and decision in rules:
                    option=rules[decision]
                    allowed=option["kind"]=="allow_always"
                    choice=option["optionId"]
        if not allowed and not self.denied:
            self.denied=True
            if self.engine=="agy":
                action={"execute":"命令执行","edit":"文件修改","read":"文件读取",
                        "delete":"文件删除","fetch":"网络访问"}.get(str(tool.get("kind")),"工具调用")
                if str(tool.get("title","")).lower() in ("bash","run_command"):
                    action="命令执行（Bash）"
                self.denial_reason=("已拒绝"+action if asked else
                    action+"缺少可核验的单次授权信息，未自动批准")
        answer={"outcome":"selected","optionId":choice} if choice else {"outcome":"cancelled"}
        live_input.check_stop(self.db,self.jid)
        self.write(id=msg["id"],result={"outcome":answer})

    def prompt(self,text):
        return self.request("session/prompt",sessionId=self.sid,prompt=[{"type":"text","text":text}])

    def poll_stop(self):
        # ACP cancellation is a notification. Only the matching prompt's
        # response can confirm that this running operation stopped.
        if not self.stopping:
            if not control.requested(self.db,self.jid):return
            self.stopping=True
            self.stop_deadline=time.monotonic()+CANCEL_WAIT
            self.write(method="session/cancel",params={"sessionId":self.sid})
        elif self.stop_deadline is not None and time.monotonic()>=self.stop_deadline:
            control.uncertain(self.db,self.jid,self.label+" 暂未确认中断，仍在跟踪本轮")
            self.stop_deadline=None

    def handle_request(self,msg):
        params=msg.get("params") or {}
        method=msg["method"]
        ident=msg["id"]
        if params.get("sessionId")!=self.sid or method not in ("elicitation/create","session/request_permission"):
            self.write(id=ident,error={"code":-32601,"message":"Unknown request"})
            return
        try:
            live_input.check_stop(self.db,self.jid)
            if method=="session/request_permission":
                self.permission(msg)
                return
            self.close_channel()
            answer=None if self.denied else live_input.form(self.db,self.jid,params,self.label,allow_text=True)
            if not answer or answer["action"]!="accept":self.denied=True
            live_input.check_stop(self.db,self.jid)
            self.write(id=ident,result=answer or {"action":"decline"})
        except control.Interrupted:
            self.poll_stop()
            # Cancel outstanding ACP prompts without selecting a permission
            # or supplying an answer. Keep reading the prompt result.
            reply=({"outcome":{"outcome":"cancelled"}} if method=="session/request_permission"
                   else {"action":"cancel"})
            self.write(id=ident,result=reply)

    def run(self,prompt):
        with self.db:
            self.db.execute("BEGIN IMMEDIATE")
            live_input.check_stop(self.db,self.jid)
            updated=self.db.execute("""UPDATE jobs SET pid=?,resolved_session_id=?,dispatch_state='submitted',
                delivery_attempt=delivery_attempt+1 WHERE id=? AND status='running' AND engine=?""",
                (self.proc.pid,self.sid,self.jid,self.engine)).rowcount
            if not updated:raise ConnectionError("任务已取消")
        self.sent=True
        self.stopping=False
        self.terminal=False
        try:
            return self.follow(prompt)
        except (OSError,ConnectionError,ValueError,KeyError,TypeError,AttributeError) as exc:
            if not self.terminal and control.requested(self.db,self.jid):
                raise control.Unconfirmed(self.label+" 未返回停止回执，请核对原会话") from exc
            raise

    @staticmethod
    def _public_content(value):
        """Extract displayable tool output without copying raw input or secrets."""
        if isinstance(value, str):
            return value
        if isinstance(value, list):
            parts=[]
            for item in value:
                if isinstance(item, dict):
                    if item.get("type") == "text" and item.get("text"):
                        parts.append(str(item["text"]))
                elif isinstance(item, str):
                    parts.append(item)
            return "\n".join(parts)
        if isinstance(value, dict) and value.get("text"):
            return str(value.get("text"))
        return ""

    def publish_update(self, data, kind):
        """Write public ACP progress and omit thought chunks and rawInput."""
        if not isinstance(data, dict):
            return
        name=data.get("title") or data.get("name") or data.get("kind") or "工具调用"
        status=str(data.get("status") or ("in_progress" if kind == "tool_call" else "completed"))
        if kind == "tool_call":
            progress.append(self.db, self.jid, source=self.engine, kind="tool_call",
                            name=name, status=status)
            return
        output=self._public_content(data.get("content")) or self._public_content(data.get("result"))
        progress.append(self.db, self.jid, source=self.engine, kind="tool_result",
                        name=name, status=status, output=output)

    def follow(self,prompt):
        self.active_calls={}
        active=self.prompt(prompt)
        pending=None
        stopped_prompt=False
        output=[]
        end=time.monotonic()+86400
        while True:
            self.poll_stop()
            msg=self.next_event(end)
            if not msg:
                # Drain all preceding completion and permission notifications
                # before admitting input. No second process and no idle prompt.
                if (self.engine=="agy" and self.handoff and self.tools and not self.denied
                        and not pending and not self.stopping):
                    if not self.channel:
                        self.channel=steer.Channel(self.db,self.jid,"agy",self.sid,"acp-"+uuid.uuid4().hex)
                    more=self.channel.claim()
                    if more:pending=self.prompt(more)
                continue
            params=msg.get("params") or {}
            method=msg.get("method")
            ident=msg.get("id")
            if method and ident is not None:
                self.handle_request(msg)
            elif method=="session/update" and params.get("sessionId")==self.sid:
                data=params.get("update",{})
                kind=data.get("sessionUpdate")
                if kind in ("tool_call","tool_call_update"):
                    key=data.get("toolCallId")
                    if kind=="tool_call":output.clear()
                    merged={**self.active_calls.get(key,{}),**data} if key else data
                    if kind=="tool_call":
                        self.publish_update(merged, "tool_call")
                    elif data.get("status") in ("completed","failed","cancelled"):
                        self.publish_update(merged, "tool_result")
                    if key:
                        if self.engine=="agy" and data.get("status")=="completed":
                            self.completed.add(key)
                        if data.get("status") in ("completed","failed","cancelled"):self.active_calls.pop(key,None)
                        else:self.active_calls[key]=merged
                    if key and data.get("status")=="in_progress":
                        self.tools.add(key)
                    elif key and data.get("status") in ("pending","completed","failed","cancelled"):
                        self.tools.discard(key)
                        if not self.tools:self.close_channel()
                elif kind=="agent_message_chunk" and (data.get("content") or {}).get("type")=="text":
                    text=data["content"].get("text","")
                    output.append(text)
                    if text:
                        progress.append(self.db, self.jid, source=self.engine, kind="status",
                                        name=self.label, status="in_progress", text=text)
            elif not method and ident==active:
                result=msg.get("result") or {}
                # During an Antigravity handoff two prompt IDs may still be
                # live. Do not declare success while one remains unaccounted.
                if "error" not in msg and result.get("stopReason")=="cancelled":
                    stopped_prompt=True
                    if pending:
                        self.close_channel()
                        active,pending=pending,None
                        continue
                    raise control.Interrupted(self.label+" 已停止本轮")
                if "error" not in msg and result.get("stopReason")=="end_turn" and not pending:
                    self.terminal=True
                    progress.append(self.db, self.jid, source=self.engine, kind="status",
                                    name=self.label, status="completed", text="本轮已完成")
                    if stopped_prompt:raise control.Interrupted(self.label+" 已停止本轮")
                if self.denied:
                    raise ConnectionError(getattr(self,"denial_reason","") or "已拒绝原生操作，请核对已完成部分")
                if "error" in msg or result.get("stopReason")!="end_turn":
                    raise ConnectionError((msg.get("error") or {}).get("message") or self.label+" 未完成本轮操作")
                if not pending:return "".join(output).strip()
                # Only a prompt handoff witnessed while the very same tool
                # remains active can be called accepted. A lost race is unknown.
                if self.tools and self.channel:
                    self.channel.finish("accepted")
                    self.close_channel()
                active,pending=pending,None
                output.clear()
            elif not method and pending and ident==pending:
                if "error" not in msg and (msg.get("result") or {}).get("stopReason")=="cancelled":
                    stopped_prompt=True
                if self.channel:
                    self.channel.finish("rejected" if "error" in msg else "unknown")
                pending=None


def execute(db,job,cmd,sid,prompt,model,effort,dirs,*,turbo=False):
    """Return None only if no prompt has been submitted. Never replay an ACP call."""
    cwd=job["cwd"]
    live_input.check_stop(db,job["id"])
    if not compatible(cmd,sid,prompt,cwd) or (effort and not model):
        # An ordinary CLI continuation must never silently switch transports
        # when the session is busy, unverifiable or in another workspace.
        if (sid and cmd and Path(cmd[0]).name=="agy" and cmd[1:2]==["-p"]
                and not prompt.lstrip().startswith("/")):
            return "",1,(False,sid,"","无法确认 Antigravity 原会话可交互续接，本轮未发送。请核对工作目录、模型和会话占用情况。")
        return None
    session=None
    try:
        session=Session(db,job["id"],cmd,cwd,dirs,turbo=turbo,
                        explicit_turbo=dict(job).get("permission_mode")=="turbo")
        session.attach(cwd,sid,model,effort)
        answer=session.run(prompt)
        return "",0,(True,session.sid,answer,"")
    except (OSError,ConnectionError,ValueError,KeyError,TypeError,AttributeError) as e:
        if not session or not session.sent:
            live_input.check_stop(db,job["id"])
            # Negotiation failed. A background retry cannot display approval cards.
            detail=str(e)[:240] if isinstance(e,ConnectionError) else "Antigravity 交互连接失败"
            return "",1,(False,sid,"",detail+"。本轮未发送，请在原助手核对连接和登录状态。")
        error=str(e)[:500] if isinstance(e,ConnectionError) else "原生连接异常"
        count=len(session.completed)
        progress=f"原助手报告已完成 {count} 次工具调用。" if count else ""
        return "",1,(False,session.sid,"",error+"。"+progress+"请在原会话核对已执行的操作，未重发。")
    finally:
        if session:session.close()
