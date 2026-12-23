"""Turn-scoped ACP adapters. A lost connection never falls back to auto-executing print mode."""
import re
import live_input
from pathlib import Path
from agy_acp import Session,ConnectionError

class Interactive(Session):
    def __init__(self,db,job,cmd):
        self.engine=job["engine"]
        self.label="Kimi Code" if self.engine=="kimi" else "DeepSeek Harness"
        super().__init__(db,job["id"],cmd,job["cwd"],[])

    def attach_job(self,job,sid,model,dirs):
        kimi=self.engine=="kimi"
        if dirs and (not kimi or sid):
            raise ConnectionError("交互连接不能核对附加目录，请从原助手继续")
        if sid and not re.fullmatch(r"session_[a-f0-9-]{36}" if kimi else r"session-[a-zA-Z0-9_-]{1,160}",sid):
            raise ConnectionError("无法核对原生会话标识")
        meta=self.rpc("initialize",protocolVersion=1,clientCapabilities={"elicitation":{"form":{}}},
                      clientInfo={"name":"Poly Hub","version":"2.10.0"})
        expected="Kimi Code CLI" if kimi else "deepseek-harness-acp"
        if meta.get("protocolVersion")!=1 or meta.get("agentInfo",{}).get("name")!=expected:
            raise ConnectionError("未核实原生连接")
        caps=meta.get("agentCapabilities",{}).get("sessionCapabilities",{})
        args=dict(cwd=str(Path(job["cwd"]).resolve()),mcpServers=[])
        if dirs:
            if "additionalDirectories" not in caps:raise ConnectionError("不支持附加目录")
            args["additionalDirectories"]=dirs
        if sid:
            if "resume" not in caps:raise ConnectionError("不支持续聊")
            args["sessionId"]=sid
        info=self.rpc("session/resume" if sid else "session/new",**args)
        self.sid=info.get("sessionId",sid)
        if (not self.sid or (sid and self.sid!=sid) or not re.fullmatch(
                r"session_[a-f0-9-]{36}" if kimi else r"session-[a-zA-Z0-9_-]{1,160}",self.sid)):
            raise ConnectionError("原生会话标识不符")
        if kimi:
            current=(info.get("modes") or {}).get("currentModeId")
            if current not in ("default","plan","auto","yolo"):
                raise ConnectionError("无法核实 Kimi 权限")
            if job["permission_mode"]=="manual" and current!="default":
                if sid:raise ConnectionError("原会话并非手动审批，请在 Kimi 调整或另开会话")
                self.rpc("session/set_mode",sessionId=self.sid,modeId="default")
            if current in ("auto","yolo") and not job["permission_mode"]:
                if not live_input.ask(self.db,self.jid,"沿用 Kimi 的自动执行模式？",
                        "Kimi 当前模式为 "+current+"，部分操作可能无需确认。拒绝后可选择手动审批并另开会话。"):
                    raise ConnectionError("未同意自动执行")
            if model:self.rpc("session/set_model",sessionId=self.sid,modelId=model)

def execute(db,job,cmd,sid,prompt,model,dirs):
    session=None
    live_input.check_stop(db,job["id"])
    label="Kimi Code" if job["engine"]=="kimi" else "DeepSeek Harness"
    try:
        session=Interactive(db,job,cmd)
        session.attach_job(job,sid,model,dirs)
        answer=session.run(prompt)
        return "",0,(True,session.sid,answer,"")
    except (OSError,ConnectionError,ValueError,KeyError,TypeError,AttributeError) as exc:
        sent=session and session.sent
        if not sent:live_input.check_stop(db,job["id"])
        state="请在原助手核对本轮，未重发" if sent else "未发送，请核对原助手 ACP 配置与登录"
        detail=str(exc)[:400] if isinstance(exc,(ConnectionError,ValueError)) else "原生交互连接异常"
        return "",1,(False,(session.sid if sent else sid),"",f"{label} · {detail}。{state}")
    finally:
        if session:session.close()
