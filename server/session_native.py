"""Native operations use CLI/API identifiers only. Never unlink a transcript or edit an index."""
from __future__ import annotations
from contextlib import contextmanager
from hashlib import sha256
from pathlib import Path
from urllib.parse import urlsplit
import http.client
import json
import os
import re
import selectors
import subprocess as sp
import time
from hub_store import ar
import transcript

UUID = r"[0-9a-f]{8}-(?:[0-9a-f]{4}-){3}[0-9a-f]{12}"
CHANGED = "原生会话已变化，请先恢复并核对最新内容。"
BUSY = "会话仍在执行，请等任务结束后再操作。"
ERROR = "未能核实原生助手的操作结果，请检查助手后重试。"


def scope(session):
    """Auto jobs, managed chat integrations, virtual IDs and shared children are Hub-only."""
    if (session.get("session_kind","interactive") != "interactive" or session.get("is_sidecar")
            or session.get("poly_parent") or session.get("execution_root")):
        return ""
    engine, sid, store = session["engine"], session["id"], session["store"]
    if engine=="kimi" and store=="kimi-code" and re.fullmatch("session_"+UUID,sid):
        return "kimi"
    if re.fullmatch(UUID,sid):
        if engine=="codex" and store=="codex":
            return "codex"
        if engine=="agy" and store=="agy-cli":
            return "agy"
    return ""


def binary(engine):
    name = ar.find_bin(engine,getattr(ar,engine.upper()+"_BIN_CANDIDATES"))
    if not name or not os.path.isabs(name):
        raise ValueError("未找到原生助手，请检查本机安装。")
    return name


def run(cmd,home=None):
    env=os.environ.copy()
    if home:env["CODEX_HOME"]=str(home)
    proc=sp.run(cmd,stdin=sp.DEVNULL,cwd=Path.home(),env=env,timeout=6,
                text=True,errors="replace",capture_output=True)
    if proc.returncode:
        raise ValueError(ERROR)
    return proc.stdout+"\n"+proc.stderr


def stamp(*fields):
    return sha256(json.dumps(fields,sort_keys=True).encode()).hexdigest()


def file_stamp(path):
    stat=path.stat()
    return [stat.st_ino,stat.st_size,stat.st_mtime_ns]


def codex(api,sid,operation,expected):
    db=ar.CODEX_STATE_DB
    def read():
        rows=api._index_rows(db,"SELECT archived,rollout_path,updated_at FROM threads WHERE id=?",(sid,))
        if not rows:return None
        archived,path,updated=rows[0]
        path=Path(path)
        folder=db.parent/("archived_sessions" if archived else "sessions")
        if (not path.is_file() or path.is_symlink() or folder.resolve() not in path.resolve().parents
                or not path.name.endswith("-"+sid+".jsonl")):
            raise ValueError(CHANGED)
        if transcript.codex_running(str(path),time.time()):
            raise ValueError(BUSY)
        return bool(archived),stamp(updated,file_stamp(path))
    before=read()
    if not before:raise ValueError(CHANGED)
    archived,version=before
    if operation=="delete" and (not archived or version!=expected):
        raise ValueError(CHANGED)
    if operation!="delete" and archived==(operation=="archive"):
        return version
    cmd=[binary("codex"),{"restore":"unarchive"}.get(operation,operation),sid]
    if operation=="delete":cmd.append("--force")
    result=run(cmd,db.parent)
    try:after=read()
    except ValueError as e:raise ValueError(ERROR) from e
    if operation=="delete":
        if after is not None or sid not in result:raise ValueError(ERROR)
        return ""
    if not after or after[0]!=(operation=="archive"):raise ValueError(ERROR)
    return after[1]


@contextmanager
def kimi_client():
    # One ephemeral loopback server. Never persist the ready line or read desktop credentials.
    proc=sp.Popen([binary("kimi"),"web","--json","--host","127.0.0.1","--port","0"],
                  cwd=Path.home(),env={**os.environ,"KIMI_CODE_HOME":str(ar.KIMI_HOME)},
                  stdin=sp.DEVNULL,stdout=sp.PIPE,stderr=sp.DEVNULL)
    try:
        with selectors.DefaultSelector() as sel:
            sel.register(proc.stdout,selectors.EVENT_READ)
            if not sel.select(6):raise ValueError(ERROR)
            info=json.loads(proc.stdout.readline(8192))
        url=urlsplit(info["origin"])
        if url.scheme!="http" or url.hostname!="127.0.0.1" or not url.port or not info.get("token"):
            raise ValueError(ERROR)
        def request(sid,action=""):
            conn=http.client.HTTPConnection("127.0.0.1",url.port,timeout=3)
            try:
                route="/api/v1/sessions/"+sid+(":"+action if action else "")
                conn.request("POST" if action else "GET",route,"{}" if action else None,
                    {"Authorization":"Bearer "+info["token"],"Content-Type":"application/json"})
                reply=conn.getresponse()
                response=json.loads(reply.read(262144))
                if not action and response.get("code")==40401:return None
                if reply.status!=200 or response.get("code")!=0:raise ValueError(ERROR)
                return response["data"]
            finally:conn.close()
        yield request
    finally:
        if proc.poll() is None:proc.terminate()
        try:proc.wait(2)
        except sp.TimeoutExpired:proc.kill();proc.wait()
        proc.stdout.close()


def kimi(sid,operation,expected):
    with kimi_client() as request:
        def read():
            info=request(sid)
            if info is None:return None
            if info.get("id")!=sid or not isinstance(info.get("archived"),bool):raise ValueError(ERROR)
            if info.get("activity")!="idle" or info.get("pending_interaction") not in (None,"none",False):raise ValueError(BUSY)
            return info["archived"],stamp(info["created_at"],info["updated_at"],info.get("title"))
        before=read()
        if not before:raise ValueError(CHANGED)
        archived,version=before
        if operation=="delete" and (not archived or version!=expected):raise ValueError(CHANGED)
        if operation!="delete" and archived==(operation=="archive"):return version
        result=request(sid,operation)
        try:after=read()
        except ValueError as e:raise ValueError(ERROR) from e
        if operation=="delete":
            if not result.get("deleted") or after is not None:raise ValueError(ERROR)
            return ""
        if not after or after[0]!=(operation=="archive"):raise ValueError(ERROR)
        return after[1]


def agy(api,sid,operation,expected):
    stores=dict(ar.AGY_STORES)
    folder=stores["agy-cli"]
    path=folder/"conversations"/(sid+".db")
    def check():
        # clean matches CLI sessions only. Reject duplicate IDs and newly active threads.
        if (not path.is_file() or path.is_symlink() or
                (stores["agy-app"]/"conversations"/path.name).exists()):raise ValueError(CHANGED)
        rows=api._index_rows(folder/"conversation_summaries.db",
            """SELECT not_fully_idle,status,last_modified_time,step_count FROM conversation_summaries
               WHERE conversation_id=? AND killed=0 AND parent_conversation_id=''""",(sid,))
        if len(rows)!=1:raise ValueError(CHANGED)
        not_idle,status,updated,steps=rows[0]
        if not_idle or "RUNNING" in (status or ""):raise ValueError(BUSY)
        return stamp(updated,steps,file_stamp(path))
    if operation=="snapshot":return check()
    if operation!="delete" or not expected or check()!=expected:raise ValueError(CHANGED)
    cmd=[binary("agy"),"conversations","clean"]
    plan=run(cmd+["--dry-run",sid])
    matches=re.findall(r"(?m)^\s*("+UUID+r")\s+",plan)
    if matches!=[sid] or "Matched 1 conversation(s)" not in plan or check()!=expected:
        raise ValueError("原生清理范围不明确，已取消删除。")
    run(cmd+["--yes",sid])
    if path.exists():raise ValueError(ERROR)
    return ""


def apply(api,row,operation):
    engine=row["native"]
    sid=row["id"]
    if not engine or scope(row)!=engine or row["key"]!=engine+":"+sid:raise ValueError(CHANGED)
    expected=row.get("fingerprint","")
    if operation=="delete" and not expected:raise ValueError(CHANGED)
    try:
        if engine=="codex":return codex(api,sid,operation,expected)
        if engine=="kimi":return kimi(sid,operation,expected)
        if engine=="agy":return agy(api,sid,operation,expected)
    except (sp.SubprocessError, OSError, KeyError, TypeError, AttributeError,
            json.JSONDecodeError,http.client.HTTPException) as e:
        raise ValueError(ERROR) from e
    raise ValueError(CHANGED)
