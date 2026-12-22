"""Handle an interrupted, read-only Antigravity delegate without granting CLI permissions."""
from __future__ import annotations

from datetime import datetime
import fnmatch
import hashlib
import json
import os
from pathlib import Path
import re
import shlex
import stat
import unicodedata

import transcript
from workflow import NO_RESULT

DENIED = "Antigravity 拒绝了工具调用"
BLOCKED = DENIED + "，现有材料不足以确认本步完成。请查看权限并重试。"
FOLLOWUP = """【Poly Hub · 只读审核收尾】
本步的辅助查找未获授权。尊重拒绝，不重试或替代该操作，不再调用任何工具，只用本会话已经实际读取的内容回答上一步的任务。
如已能完成原要求，返回 complete=true，result 给出完整交付物，evidence 写明实际读过的文件及具体依据，limitations 写明未检查的范围。
如缺少必需资料、必须执行的验证尚未执行，或无法确认，返回 complete=false，在 limitations 说明缺口。不能假设查找结果，不能把静态阅读当成运行测试。只输出指定 JSON。"""
SCHEMA = json.dumps(dict(type="object",additionalProperties=False,
    properties={k:dict(type="boolean" if k=="complete" else "string") for k in ("complete","result","evidence","limitations")},
    required=["complete","result","evidence","limitations"]))


def envelope(raw):
    """Use the final CLI result, never infer a denial from free-form assistant text."""
    try:
        obj=json.loads(raw)
    except ValueError:
        for line in reversed(raw.splitlines()):
            if not line.lstrip().startswith("{"):continue
            try:obj=json.loads(line)
            except ValueError:continue
            if isinstance(obj,dict) and any(k in obj for k in ("status","response","result","denied_actions","error")):break
        else:return {}
    if not isinstance(obj,dict):return {}
    if obj.get("event")=="result" and isinstance(obj.get("result"),dict):
        return {**obj,**obj["result"],"result":obj["result"].get("result")}
    return obj


def auto_denial(raw,log,sid):
    obj=envelope(raw)
    actions=obj.get("denied_actions")
    if (not sid or obj.get("status")!="SUCCESS" or obj.get("error") or
        not isinstance(actions,list) or len(actions)!=1 or not isinstance(actions[0],dict)
        or actions[0].get("action")!="command"):return False
    return headless(log)


def headless(log):
    try:
        with log.open("rb") as f:
            return any(line.startswith(b"jetski:") and b"headless mode cannot prompt" in line
                       and b"auto-denied" in line for line in f.read(16384).splitlines())
    except OSError:return False


def events(sid):
    if not isinstance(sid,str) or not re.fullmatch(r"[A-Za-z0-9_-]{1,96}",sid):return []
    for store,root in transcript.ar.AGY_STORES:
        if store=="agy-cli":
            path=root/"brain"/sid/".system_generated/logs/transcript.jsonl"
            return list(transcript.read_events(path,2*1024*1024))
    return []


def denial_message(actions, *, background=False, progress=""):
    """Only render known tool categories. Never echo raw arguments or CLI suggestions."""
    labels={"command":"Bash 命令","mcp":"MCP 工具","read_file":"读取文件",
            "write_file":"写入文件","edit_file":"编辑文件"}
    kinds=[]
    for a in actions if isinstance(actions,list) else ():
        kind=labels.get(str(a.get("action"))) if isinstance(a,dict) else None
        if kind and kind not in kinds:kinds.append(kind)
    message=DENIED+("（"+"、".join(kinds)+"）" if kinds else "")+"。"
    if background:
        message+="后台模式无法弹出授权，已自动拒绝。"
    return message+progress+"请先核对已完成的部分，再在原会话继续。"


def turn_progress(sid,prompt,started):
    """Summarize only structured outcomes tied to this exact native turn."""
    rows=events(sid)
    start=next((i for i in reversed(range(len(rows))) if rows[i].get("type")=="USER_INPUT"),None)
    if start is None or not prompt.strip():return ""
    turn=rows[start]
    body=turn.get("content")
    if not isinstance(body,str) or not body.startswith("<USER_REQUEST>\n"+prompt+"\n</USER_REQUEST>"):return ""
    try:
        stamp=datetime.fromisoformat(turn["created_at"].replace("Z","+00:00"))
        if stamp.tzinfo is None or stamp.timestamp()<started-1:return ""
    except (AttributeError,KeyError,TypeError,ValueError,OverflowError,OSError):
        return ""
    edits=0
    outside=False
    editing=False
    for row in rows[start+1:]:
        if row.get("type")=="PLANNER_RESPONSE":
            calls=row.get("tool_calls")
            editing=isinstance(calls,list) and any(isinstance(c,dict) and c.get("name")=="edit_file" for c in calls)
        if not editing or row.get("type")!="GENERIC":continue
        text=row.get("content")
        if not isinstance(text,str):continue
        if row.get("status")=="DONE" and re.search(
                r"(?:^|\n)Applied [1-9]\d* edits? \([^)]+\) in ",text[:300]) and "Command output:" not in text:
            edits+=1
    if len(rows)>=start+3 and rows[-1].get("status")=="ERROR":
        calls=rows[-2].get("tool_calls")
        if (isinstance(calls,list) and len(calls)==1 and isinstance(calls[0],dict)
                and calls[0].get("name")=="run_command"):
            args=calls[0].get("args")
            if isinstance(args,dict) and args.get("BypassSandbox") in ("true",True):
                outside=True
    return (("本轮已有 "+str(edits)+" 次本地文件编辑回执。") if edits else "")+(
            "最后一次请求是沙箱外执行命令。" if outside else "")


def interrupted(job,sid):
    """Bind the native failure to this user turn. Ignore tool suggestions in text or files."""
    entries=events(sid)
    if not entries or entries[0].get("type")!="USER_INPUT":return
    body=entries[0].get("content","")
    if not isinstance(body,str) or not body.startswith("<USER_REQUEST>\n"):return
    # Long CLI transcripts preserve only the tail of the original task.
    tail=job["prompt"].rsplit("【本轮用户指令】\n",1)[-1][-400:]
    if not tail or tail+"\n</USER_REQUEST>" not in body:return
    read=False
    for n,e in enumerate(entries[1:],1):
        prev=entries[n-1]
        if e.get("type")=="USER_INPUT":return
        if e.get("type")!="GENERIC" or prev.get("type")!="PLANNER_RESPONSE":continue
        calls=prev.get("tool_calls")
        if not isinstance(calls,list) or not all(isinstance(c,dict) for c in calls):continue
        if e.get("status")=="DONE" and calls and calls[0].get("name")=="read_file":read=True
        if (e.get("status")!="ERROR" or not isinstance(e.get("error"),str) or not e["error"].startswith("permission check failed for command ")
            or len(calls)!=1 or calls[0].get("name")!="run_command"):continue
        try:command=json.loads(calls[0]["args"]["CommandLine"])
        except (KeyError,TypeError,ValueError):return
        if not isinstance(command,str) or "\n"+command+"\n" not in e["error"]:return
        return dict(command=command,read=read,last=n==len(entries)-1)


def runtime_denial(job):
    """Recognize a known optional diagnostic. Never execute or replay the command."""
    if job["engine"]!="agy" or not job["resolved_session_id"] or not headless(Path(job["log_path"])):
        return False
    info=interrupted(job,job["resolved_session_id"])
    return bool(info and info["read"] and info["last"] and
                info["command"].strip()=="which node python3; node -v; python3 --version")


RUNTIME_ERROR="Antigravity 未获准查询 Node 和 Python 版本，未完成本步。"

def search_request(job,info):
    """Only describe a bounded filename lookup. Never execute a shell or accept client paths."""
    if not info:return
    try:args=shlex.split(info["command"])
    except ValueError:return
    if (len(args)!=6 or args[0] not in ("find","/usr/bin/find") or args[1] not in (job["cwd"],".","./")
        or args[2]!="-maxdepth" or args[3] not in ("1","2","3","4") or args[4] not in ("-name","-iname")
        or not re.fullmatch(r"[\w .?*-]{1,90}",args[5]) or not re.search(r"\w",args[5])):return
    root=Path(job["cwd"])
    try:
        if not root.is_absolute() or root.parent==root or root.resolve(strict=True)!=root:return
        st=root.stat()
    except (OSError,RuntimeError):return
    request=dict(folder=str(root),pattern=args[5],depth=int(args[3]),ignore_case=args[4]=="-iname",
                 device=st.st_dev,inode=st.st_ino)
    key=json.dumps([job["id"],request],sort_keys=True).encode()
    return dict(**request,signature=hashlib.sha256(key).hexdigest())


def approved_names(request):
    """Once, after explicit UI consent. No hidden files, links, contents or shell commands."""
    pattern=request["pattern"]
    def fold(s):
        text=unicodedata.normalize("NFC",s)
        return text.casefold() if request["ignore_case"] else text
    found=[]
    count=0
    root=os.open(request["folder"],os.O_RDONLY|os.O_DIRECTORY|os.O_NOFOLLOW)
    try:
        st=os.fstat(root)
        if (st.st_dev,st.st_ino)!=(request["device"],request["inode"]):raise ValueError("目录已变化，请重新确认")
        for folder,dirs,files,fd in os.fwalk(".",dir_fd=root,follow_symlinks=False):
            depth=len(Path(folder).parts)+1
            names=sorted(dirs+files)
            dirs.clear()
            for name in names:
                count+=1
                if count>20000 or len(found)>=40:return dict(matches=found,partial=True)
                if name.startswith(".") or not name.isprintable():continue
                try:entry=os.stat(name,dir_fd=fd,follow_symlinks=False)
                except OSError:continue
                if entry.st_dev!=st.st_dev:continue
                if stat.S_ISDIR(entry.st_mode):
                    if depth<request["depth"]:dirs.append(name)
                elif not stat.S_ISREG(entry.st_mode):continue
                if fnmatch.fnmatchcase(fold(name),fold(pattern)):
                    found.append(str(Path(folder)/name))
    finally:os.close(root)
    return dict(matches=found,partial=False)


def verdict(text):
    try:doc=json.loads(text)
    except (ValueError,TypeError):return ""
    if (not isinstance(doc,dict) or doc.get("complete") is not True or
        set(doc)!={"complete","result","evidence","limitations"}):return ""
    for key in ("result","evidence","limitations"):
        if not isinstance(doc.get(key),str) or not doc[key].strip():return ""
    if doc["result"].strip() in NO_RESULT or doc["result"].strip().startswith("HUB_BLOCKED"):return ""
    return ("补充查找未获授权，本次仅依据已读材料。\n\n"+doc["result"].strip()+
            "\n\n依据："+doc["evidence"].strip()+"\n\n未核验："+doc["limitations"].strip())


def clean_finish(sid):
    """Reject a continuation that attempted a tool or did not append the expected turn."""
    rows=events(sid)
    turns=[i for i,r in enumerate(rows) if r.get("type")=="USER_INPUT"]
    if len(turns)!=2 or turns[0]!=0:return False
    start=turns[1]
    if FOLLOWUP not in str(rows[start].get("content")):return False
    tail=rows[start+1:]
    return (any(r.get("type")=="PLANNER_RESPONSE" for r in tail)
            and not any(r.get("tool_calls") or r.get("status")=="ERROR" for r in tail))
