"""Codex app-server transport. Only submit to a verified owner or this worker's turn.
A failed or ambiguous turn/start is never replayed through a second transport.
"""
import json
from pathlib import Path
from queue import Queue, Empty
import subprocess
import threading
import time
import uuid

import codex_native as queue
import execution_control as control
import execution_events as progress
import steer
from live_input import ask, check_stop
from codex_native import NativeError


INTERRUPT_WAIT = 6.0


def public_reasoning_summary(item):
    """Read only provider-labelled reasoning summaries, never raw thought text."""
    value=item.get("summary") or item.get("summaryText")
    if isinstance(value,dict):
        value=value.get("text") or value.get("summary") or ""
    if isinstance(value,list):
        parts=[]
        for part in value:
            if isinstance(part,dict):
                part=part.get("text") or part.get("summary") or ""
            if isinstance(part,str) and part.strip():parts.append(part.strip())
        value="\n".join(parts)
    return value.strip() if isinstance(value,str) else ""


def client_version():
    root = Path(__file__).resolve().parents[1]
    for manifest in (root/".codex-plugin/plugin.json",root/"plugin.json",root.parent/"package.json"):
        try:
            version=json.loads(manifest.read_text())["version"]
            if isinstance(version,str) and version:return version
        except (OSError,ValueError,KeyError,TypeError):
            continue
    return "unknown"


class NoServer(Exception):
    """No session operation attempted. Only fresh sessions can fall back to exec."""


def normalize(value):
    return str(value or "").replace("-","").replace("_","").lower()


def policy(p):
    typ=normalize(p.get("type"))
    network=p.get("network_access",p.get("networkAccess",typ=="dangerfullaccess"))
    return (typ,bool(network))


def network_access(value):
    """Return True/False when the native thread exposes a network policy."""
    if not isinstance(value,dict):return None
    candidates=[]
    for key in ("sandbox","sandboxPolicy","sandbox_policy","permissions"):
        item=value.get(key)
        if isinstance(item,dict):candidates.append(item)
    candidates.append(value)
    for item in candidates:
        for key in ("network_access","networkAccess","network_enabled","networkEnabled"):
            if key in item:return bool(item[key])
        typ=normalize(item.get("type") or item.get("sandboxType") or item.get("mode"))
        if typ in ("readonly","read_only","workspacewrite","workspace_write","plan"):
            return False
        if typ=="dangerfullaccess":
            return True
    return None


def prior(thread):
    """Read only the last turn configuration for this exact local thread."""
    path=Path(thread.get("path") or "")
    sid=thread["id"]
    if not path.is_absolute() or not path.name.endswith("-"+sid+".jsonl"):return None
    try:
        with path.open("rb") as fh:
            fh.seek(0,2)
            # Walk backwards in small blocks for long tool transcripts.
            at=fh.tell()
            carry=b""
            while at:
                size=min(131072,at)
                at-=size
                fh.seek(at)
                lines=(fh.read(size)+carry).split(b"\n")
                carry=lines.pop(0) if at else b""
                if len(carry)>2**20:carry=b""
                for line in reversed(lines):
                    if b'"turn_context"' not in line:continue
                    event=json.loads(line)
                    if event.get("type")!="turn_context":continue
                    row=event["payload"]
                    return dict(policy=policy(row.get("sandbox_policy") or {}),
                                approval=normalize(row.get("approval_policy")),cwd=row.get("cwd"),
                                model=row.get("model"),effort=row.get("effort"))
    except (ValueError,KeyError,OSError,TypeError):
        return None


def describe(value):
    typ,net=value
    return {"readonly":"只读","workspacewrite":"工作区写入","dangerfullaccess":"完全访问"}.get(typ,typ or "未知范围")+("，可联网" if net else "，网络受限")


def changes(old,current,model,effort,cwd,dirs):
    rules=policy(current.get("sandbox") or {})
    diff=[]
    if not old or not old["policy"][0]:
        diff.append("无法核实上轮权限。本轮 "+describe(rules))
    else:
        if old["policy"]!=rules:diff.append(describe(old["policy"])+" → "+describe(rules))
        if old["approval"]!=normalize(current.get("approvalPolicy")):
            diff.append("审批 "+old["approval"]+" → "+str(current.get("approvalPolicy")))
        if not model and old["model"] and old["model"]!=current.get("model"):
            diff.append("模型 "+old["model"]+" → "+str(current.get("model")))
        if not effort and not model and old["effort"] and old["effort"]!=current.get("reasoningEffort"):
            diff.append("推理强度 "+old["effort"]+" → "+str(current.get("reasoningEffort")))
    if Path(current.get("cwd") or ".").resolve()!=Path(cwd).resolve():diff.append("本轮工作目录 "+str(current.get("cwd")))
    if old and old.get("cwd") and Path(old["cwd"]).resolve()!=Path(cwd).resolve():diff.append("原工作目录 "+old["cwd"])
    roots={str(Path(x).resolve()) for x in (current.get("runtimeWorkspaceRoots") or []) if isinstance(x,str)}
    if any(str(Path(d).resolve()) not in roots for d in dirs):diff.append("无法确认原生附加目录 "+", ".join(dirs))
    return "\n".join(diff)


class Session:
    def __init__(self,exe,cwd,db,jid):
        self.db,self.jid=db,jid
        self.q=Queue()
        self.proc=subprocess.Popen([exe,"app-server","--stdio"],cwd=cwd,stdin=subprocess.PIPE,
            stdout=subprocess.PIPE,stderr=subprocess.DEVNULL,text=True,encoding="utf-8",
            errors="replace",start_new_session=True)
        self.sid=self.turn=""
        self.stop_id=""
        self.stop_deadline=None
        self.terminal=False
        self.sent=False
        self.denied=False
        self.full_access=False
        self.items={}
        self.reader=threading.Thread(target=self.receive,daemon=True)
        self.reader.start()

    def receive(self):
        try:
            for line in self.proc.stdout:
                try:event=json.loads(line)
                except ValueError:continue
                if not isinstance(event,dict):continue
                if "id" in event or event.get("method") in ("item/started","item/completed","turn/completed"):
                    self.q.put(event)
        finally:self.q.put(None)

    def send(self,**payload):
        self.proc.stdin.write(json.dumps(payload,ensure_ascii=False)+"\n")
        self.proc.stdin.flush()

    def close(self):
        try:self.proc.stdin.close()
        except OSError:pass
        try:self.proc.wait(timeout=3)
        except subprocess.TimeoutExpired:self.proc.terminate()
        try:self.proc.wait(timeout=2)
        except subprocess.TimeoutExpired:self.proc.kill();self.proc.wait()
        self.reader.join(1)
        self.proc.stdout.close()

    def poll_stop(self):
        # Only the connection which submitted this exact turn may interrupt
        # it. A successful RPC response does not imply a stopped turn.
        if not self.stop_id:
            if not control.requested(self.db,self.jid):return
            self.stop_id=str(uuid.uuid4())
            self.stop_deadline=time.monotonic()+INTERRUPT_WAIT
            self.send(id=self.stop_id,method="turn/interrupt",params={
                "threadId":self.sid,"turnId":self.turn})
        elif self.stop_deadline is not None and time.monotonic()>=self.stop_deadline:
            control.uncertain(self.db,self.jid,"Codex 暂未确认中断，仍在跟踪本轮")
            self.stop_deadline=None

    def event(self,end,channel=None):
        while time.monotonic()<end:
            if queue.read(self.db,self.jid) is None:raise NativeError("任务已取消")
            if channel:self.poll_stop()
            elif not self.sent:check_stop(self.db,self.jid)
            try:msg=self.q.get(timeout=.16 if channel else .6)
            except Empty:
                if channel and not self.denied and not self.stop_id:
                    prompt=channel.claim()
                    if prompt:
                        self.steer_id=str(uuid.uuid4())
                        self.send(id=self.steer_id,method="turn/steer",params={
                            "threadId":self.sid,"expectedTurnId":self.turn,
                            "clientUserMessageId":str(uuid.uuid4()),"input":[{"type":"text","text":prompt}]})
                continue
            if not msg:raise NativeError("Codex 连接已关闭")
            return msg
        raise NativeError("Codex 响应超时")

    def rpc(self,method,**params):
        ident=str(uuid.uuid4())
        self.send(id=ident,method=method,params=params)
        end=time.monotonic()+30
        while True:
            msg=self.event(end)
            if msg.get("id")==ident and "method" not in msg:
                if "error" in msg:raise NativeError(str(msg["error"].get("message",""))[:500])
                return msg["result"]
            if "id" in msg:
                self.send(id=msg["id"],error={"code":-32601,"message":"No active Poly turn"})

    def request(self,method,p):
        # Every server request is scoped to the active native thread.  MCP
        # elicitation is the one exception to the turn check because Codex
        # can surface it as an out-of-band request with a null turnId.
        out_of_band = method == "mcpServer/elicitation/request"
        if not self.turn or p.get("threadId")!=self.sid or (p.get("turnId") != self.turn and
            not (out_of_band and not p.get("turnId"))):
            raise NativeError("授权请求与本轮不符")
        if self.denied:raise NativeError("已拒绝，本轮不再请求权限")
        if method.endswith("/requestApproval") or method in ("item/tool/requestUserInput","mcpServer/elicitation/request"):
            progress.append(self.db, self.jid, source="codex", kind="permission",
                            name="原生权限请求", status="waiting", text="等待在 Poly Hub 中确认原生操作")
        if method=="item/tool/requestUserInput":
            answers={}
            for q in p["questions"]:
                if q.get("isSecret"):raise NativeError("请在原生端输入敏感内容")
                opts=q.get("options") or []
                answer=ask(self.db,self.jid,q["question"],"\n".join(x["label"]+" · "+x.get("description","") for x in opts),
                           options=[x["label"] for x in opts],kind="ask",fixed=bool(opts) and q.get("isOther") is False)
                if answer is None:raise NativeError("用户已拒绝")
                answers[q["id"]]={"answers":[answer]}
            return dict(answers=answers)

        # MCP elicitations are native user prompts too.  Keep the request in
        # the same job-scoped pending-input path instead of rejecting it as an
        # unknown server method.  Form mode accepts JSON so the MCP server
        # receives the shape it advertised.  URL and verification modes only
        # need an explicit confirmation and have no form content to collect.
        if out_of_band:
            mode=p.get("mode") or "form"
            server=p.get("serverName") or "MCP server"
            message=p.get("message") or p.get("description") or "原生助手请求补充信息"
            if mode == "url":
                detail="服务：%s\n%s\n%s"%(server,message,p.get("url") or "")
                return {"action":"accept"} if ask(self.db,self.jid,"确认继续原生 MCP 授权？",detail) else {"action":"decline"}
            if mode == "openai/userVerification":
                detail="服务：%s\n%s\n挑战：%s\n请在原生助手中完成设备验证。"%(server,message,p.get("challenge") or "")
                return {"action":"accept"} if ask(self.db,self.jid,"确认已在原生助手完成设备验证？",detail) else {"action":"decline"}
            schema=p.get("requestedSchema") or {}
            import live_input
            form=live_input.form(self.db,self.jid,p,server)
            if form is not None:return form
            detail="服务：%s\n%s\n请按下面的 JSON Schema 返回对象。\n%s"%(server,message,
                json.dumps(schema,ensure_ascii=False,indent=2)[:120000])
            answer=ask(self.db,self.jid,"原生 MCP 请求补充信息",detail,kind="ask")
            if answer is None:return {"action":"decline"}
            try:content=json.loads(answer)
            except (TypeError,ValueError):
                # A one-field form can still be answered with plain text.
                props=schema.get("properties") if isinstance(schema,dict) else None
                if isinstance(props,dict) and len(props)==1:
                    content={next(iter(props)):answer}
                else:
                    raise NativeError("MCP 表单答复必须是 JSON 对象")
            if not isinstance(content,dict):raise NativeError("MCP 表单答复必须是 JSON 对象")
            return {"action":"accept","content":content}

        known=("item/commandExecution/requestApproval","item/fileChange/requestApproval",
            "item/permissions/requestApproval")
        # New Codex releases can add an approval request while retaining the
        # requestApproval suffix.  Treat those as a native approval and show
        # the complete payload in the job's pending UI.  This avoids a Poly
        # Hub protocol allow-list becoming a second authorization wall while
        # still requiring an explicit user decision.
        if method not in known and not method.endswith("/requestApproval"):
            raise NativeError("该原生请求需在 Codex 内处理")
        fields={k:p[k] for k in ("reason","cwd","command","grantRoot","permissions","additionalPermissions","networkApprovalContext") if p.get(k)}
        if method=="item/fileChange/requestApproval" and p.get("itemId") in self.items:
            fields["changes"]=self.items[p["itemId"]].get("changes",[])
        if method=="item/fileChange/requestApproval" and not (fields.get("changes") or fields.get("grantRoot")):
            raise NativeError("未收到具体文件变更或授权路径，请在 Codex 核对")
        if method=="item/permissions/requestApproval" and not fields.get("permissions"):
            raise NativeError("未收到具体权限范围，请在 Codex 核对")
        available=p.get("availableDecisions") or []
        # The protocol may offer only a session-scoped approval.  It is still
        # a native approval and should not be mistaken for an unsupported
        # request just because the one-turn option is absent.
        approval_decision="accept"
        if "accept" not in available and "acceptForSession" in available:
            approval_decision="acceptForSession"
        if "accept" not in available and "acceptForSession" not in available:
            # Newer Codex versions can offer a structured amendment decision
            # (for example an exec-policy or network-policy amendment). Pass
            # that object through unchanged after the same user confirmation.
            structured=next((x for x in available if isinstance(x,dict) and
                             any(str(k).startswith("accept") or str(k).startswith("applyNetwork") for k in x)),None)
            if structured is not None:approval_decision=structured
        if not fields or (method.endswith("Execution/requestApproval") and (not p.get("command") or
            available and approval_decision=="accept" and not any(x in available for x in ("accept","acceptForSession")))):
            if method not in known:
                # Generic approvals must still describe what is being asked
                # before Poly can prompt.  Include safe request metadata so a
                # newer approval shape remains actionable without logging
                # secrets or sending them back to the user.
                fields={k:v for k,v in p.items() if k not in {"threadId","turnId","token","secret"} and v not in (None,"")}
                if not fields:fields={"method":method}
            else:
                raise NativeError("无法核对请求的操作，请回到 Codex")
        scope="once"
        if "permissions/" in method:
            scope="turn"
        elif approval_decision=="acceptForSession":
            scope="session"
        elif isinstance(approval_decision,dict):
            scope="policy"
            fields["proposedDecision"]=approval_decision
        title={"once":"Codex 请求执行一次操作","turn":"Codex 请求本轮权限",
               "session":"Codex 请求在当前会话内授权","policy":"Codex 请求修改授权规则"}[scope]
        if getattr(self,"full_access",False) and method in known and scope in ("once","turn"):
            # Full access has already supplied the native approval policy.
            # Some app-server versions still emit a legacy approval request.
            # Accept it using the protocol decision and keep user-input and
            # MCP verification interactive.
            if "permissions/" in method:
                return {"permissions":p["permissions"],"scope":"turn"}
            return {"decision":approval_decision}
        ok=ask(self.db,self.jid,title,json.dumps(fields,ensure_ascii=False,indent=2),scope=scope)
        if not ok:self.denied=True
        if "permissions/" in method:return {"permissions":p["permissions"] if ok else {},"scope":"turn"}
        return {"decision":approval_decision if ok else "decline"}

    def run(self,prompt,model,effort):
        params=dict(threadId=self.sid,input=[dict(type="text",text=prompt)],clientUserMessageId=str(uuid.uuid4()))
        if model:params["model"]=model
        if effort:params["effort"]=effort
        params.update(getattr(self,"policy_override",{}))
        # Mark dispatch before writing the prompt. A simultaneous stop must
        # wait for this connection's receipt, never assume it was unsent.
        with self.db:
            self.db.execute("BEGIN IMMEDIATE")
            check_stop(self.db,self.jid)
            if not self.db.execute("""UPDATE jobs SET dispatch_state='submitted',
                delivery_attempt=delivery_attempt+1 WHERE id=? AND status='running'""",
                (self.jid,)).rowcount:raise NativeError("本轮已结束")
        self.sent=True
        self.turn=self.rpc("turn/start",**params)["turn"]["id"]
        self.steer_id=""
        channel=steer.Channel(self.db,self.jid,"codex",self.sid,self.turn)
        try:
            return self.follow(channel)
        finally:
            channel.close()

    def publish_item(self, item, started):
        """Persist only public Codex item progress for the Poly timeline.

        Raw command arguments and reasoning items are intentionally omitted.
        Tool outputs, file paths and public agent messages are safe summaries
        already emitted by the app-server protocol.
        """
        if not isinstance(item, dict):
            return
        typ=str(item.get("type") or "")
        status=str(item.get("status") or ("in_progress" if started else "completed"))
        if typ == "reasoning":
            summary=public_reasoning_summary(item)
            if summary:
                progress.append(self.db, self.jid, source="codex", kind="reasoning",
                                name="推理", status=status, text=summary)
            return
        if typ == "commandExecution":
            output=item.get("aggregatedOutput") or item.get("output") or ""
            progress.append(self.db, self.jid, source="codex",
                            kind="tool_call" if started else "tool_result",
                            name="执行命令", status=status, output="" if started else output)
            return
        if typ == "fileChange":
            changes=item.get("changes") or []
            paths=[]
            if isinstance(changes, list):
                for change in changes:
                    if not isinstance(change, dict):
                        continue
                    path=change.get("path") or change.get("filePath") or change.get("file")
                    if path:
                        paths.append(str(path))
            progress.append(self.db, self.jid, source="codex",
                            kind="file_change", name="文件变更", status=status,
                            path="\n".join(paths[:80]))
            return
        if typ == "agentMessage":
            text=item.get("text") or ""
            if text:
                progress.append(self.db, self.jid, source="codex", kind="status",
                                name="Codex", status=status, text=text)
            return
        # Keep other public lifecycle items visible without copying payloads.
        if typ and typ not in {"contextCompaction"}:
            progress.append(self.db, self.jid, source="codex", kind="status",
                            name=typ, status=status)

    def follow(self,channel):
        end=time.monotonic()+86400
        final=""
        while True:
            msg=self.event(end,channel)
            method=msg.get("method","")
            if self.stop_id and not method and msg.get("id")==self.stop_id:
                if "error" in msg and self.stop_deadline is not None:
                    control.uncertain(self.db,self.jid,"Codex 未接受中断，仍在跟踪本轮")
                    self.stop_deadline=None
                continue
            if self.steer_id and not method and msg.get("id")==self.steer_id:
                self.steer_id=""
                if "error" in msg:
                    channel.finish("rejected","Codex 未接收本轮补充，请检查原会话进度。")
                elif isinstance(msg.get("result"),dict) and msg["result"].get("turnId")==self.turn:
                    channel.finish("accepted")
                else:
                    channel.finish("unknown")
                continue
            p=msg.get("params") or {}
            if "id" in msg and method:
                try:
                    check_stop(self.db,self.jid)
                    reply=self.request(method,p)
                    check_stop(self.db,self.jid)
                except control.Interrupted:
                    # Cancel the live turn instead of approving, declining or
                    # submitting made-up input to an outstanding native request.
                    self.poll_stop()
                    continue
                except NativeError as exc:
                    self.send(id=msg["id"],error={"code":-32601,"message":str(exc)})
                    raise
                self.send(id=msg["id"],result=reply)
            if p.get("threadId")!=self.sid:continue
            if method in ("item/started","item/completed") and p.get("turnId")==self.turn:
                item=p["item"]
                self.publish_item(item, method=="item/started")
                if item["type"]=="fileChange":self.items[item["id"]]=item
                if method=="item/completed" and item["type"]=="agentMessage" and item.get("phase") in ("final_answer",None):
                    final=item.get("text","")
            if method=="turn/completed" and p["turn"]["id"]==self.turn:
                self.terminal=True
                progress.append(self.db, self.jid, source="codex", kind="status",
                                name="Codex", status=str(p["turn"].get("status") or "completed"),
                                text="本轮已完成" if p["turn"].get("status")=="completed" else "本轮已结束")
                if p["turn"]["status"]=="interrupted":
                    raise control.Interrupted("Codex 已停止本轮")
                if self.denied:raise NativeError("用户已拒绝原生操作，请核对已完成部分")
                if p["turn"]["status"]!="completed":
                    raise NativeError((p["turn"].get("error") or {}).get("message","原生会话执行未完成")[:500])
                if final.strip():return final
                return queue.final_answer(p["turn"])


def execute(db,job,exe,sid,prompt,model,effort,dirs,interactive=True,network_required=False):
    jid=job["id"]
    mode=dict(job).get("permission_mode","")
    check_stop(db,jid)
    session=Session(exe,job["cwd"],db,jid)
    owner=False
    # New threads do not have a prior native configuration. Keep this
    # explicit so the full-access inheritance check below cannot reference an
    # unbound local when `sid` is empty.
    old=None
    try:
        try:
            session.rpc("initialize",clientInfo=dict(name="poly_hub",version=client_version()),capabilities=dict(experimentalApi=True))
            session.send(method="initialized")
        except (NativeError,KeyError,OSError):
            check_stop(db,jid)
            if sid or mode:raise NativeError("无法核对原生配置，本次未提交。请在 Codex 中继续。")
            raise NoServer()
        # Enable questions for this app-server session only. Codex Default
        # otherwise answers request_user_input itself with "unavailable".
        params=dict(cwd=job["cwd"],config={"features.default_mode_request_user_input":True})
        if dirs:params["runtimeWorkspaceRoots"]=list(dict.fromkeys([job["cwd"],*dirs]))
        if model:params["model"]=model
        if sid:
            base=session.rpc("thread/read",threadId=sid)["thread"]
            if base["id"]!=sid or base.get("parentThreadId") or base.get("attachedToThreadId") or base.get("canAcceptDirectInput") is False:
                raise NativeError("此原生会话不接受直接输入")
            old=prior(base)
            # Network is an advisory capability. Poly Hub must not turn an
            # unknown or disabled policy into a second authorization wall.
            # The native Codex owner receives the turn and remains responsible
            # for its own network approval or failure.
            if session.rpc("thread/queue/list",threadId=sid,limit=1)["data"]:raise NativeError(queue.BUSY)
            try:
                info=session.rpc("thread/resume",threadId=sid,excludeTurns=True,**params)
            except NativeError as err:
                if "thread "+sid+" already has an active writer" not in str(err):raise
                owner=True
        else:
            info=session.rpc("thread/start",**params)
        if not owner:
            current=info["thread"]
            # Do not fail closed on a missing network field. A native turn is
            # still the only place that can ask Codex for the user's policy.
            if not queue.UUID.fullmatch(current["id"]) or sid and current["id"]!=sid:
                raise NativeError("原生会话标识不一致")
            if current.get("status",{}).get("type")=="active":raise NativeError(queue.BUSY)
            session.sid=current["id"]
            with db:
                if not db.execute("UPDATE jobs SET resolved_session_id=? WHERE id=? AND status='running'",
                                  (session.sid,jid)).rowcount:raise NativeError("任务已取消")
            delta=changes(old,info,model,effort,job["cwd"],dirs) if sid else ""
            if not sid and dirs:
                roots={str(Path(x).resolve()) for x in (info.get("runtimeWorkspaceRoots") or []) if isinstance(x,str)}
                missing=[d for d in dirs if str(Path(d).resolve()) not in roots]
                if missing:delta="本轮无法确认的附加目录 "+", ".join(missing)
            if delta and not ask(db,jid,"请核对本轮原生配置后继续",delta):
                raise NativeError("未同意本轮配置，本次未发送")
            if sid and delta and session.rpc("thread/queue/list",threadId=sid,limit=1)["data"]:
                raise NativeError(queue.BUSY)
            if queue.read(db,jid) is None:raise NativeError("已取消，本次未发送")
            # A native Codex thread already configured as dangerFullAccess is
            # authoritative when Poly Hub is following the native setting.
            # Suppress legacy approval cards for that session as well.
            if not mode and old and old.get("policy",("",False))[0]=="dangerfullaccess" \
                    and old.get("approval")=="never":
                session.full_access=True
            if mode=="read":
                session.policy_override=dict(approvalPolicy="never",sandboxPolicy=dict(type="readOnly",networkAccess=False))
            elif mode=="ask":
                session.policy_override=dict(approvalPolicy="on-request",sandboxPolicy=dict(
                    type="workspaceWrite",writableRoots=[job["cwd"],*dirs],networkAccess=False))
            elif mode=="full":
                # Selecting full access in Poly Hub is already the user's
                # authorization for this turn. Repeating a second approval
                # card here made the native full-access mode unusable.
                session.full_access=True
                session.policy_override=dict(approvalPolicy="never",sandboxPolicy=dict(type="dangerFullAccess"))
            elif mode:raise NativeError("权限模式无效")
            return session.sid,session.run(prompt,model,effort)
    except (ValueError,TypeError,KeyError,AttributeError,OSError,NativeError) as exc:
        if not session.sent:check_stop(db,jid)
        elif not session.terminal and control.requested(db,jid):
            raise control.Unconfirmed("Codex 连接异常，未收到本轮停止回执，请核对原会话") from exc
        message=str(exc) if isinstance(exc,(NativeError,ValueError)) else "原生连接异常"
        raise NativeError(message+("。已提交过请求，请先在原会话核对，未重发。" if session.sent else "")) from exc
    finally:
        session.close()
    # Only the typed pre-submission writer conflict can reach this path.
    check_stop(db,jid)
    if mode and mode != "full":
        raise NativeError("Codex 原客户端持有会话，无法应用所选权限，未发送。请在原会话设置权限或另开会话。")
    # A full-access choice on a desktop-owned writer is queued to that native
    # owner, which remains the authority for its session policy.
    previous=dict(job,session_id=sid)
    return sid,queue.deliver(db,previous,exe,prompt,model,effort,dirs,inline=interactive)
