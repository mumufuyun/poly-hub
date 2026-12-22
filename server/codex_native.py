"""Deliver a rejected resume to the *owner* via Codex's cross-process queue.

Never resume, fork, interrupt or acquire a writer from this RPC client. Its only
mutations are adding our own message once and withdrawing that same pending item.
"""
from __future__ import annotations

from contextlib import contextmanager
import json
from pathlib import Path
from queue import Queue, Empty
import re
import subprocess
import threading
import time
import uuid
import execution_control as control

UUID = re.compile(r"[0-9a-f]{8}(?:-[0-9a-f]{4}){3}-[0-9a-f]{12}")
CONFIRM_SECONDS = 300
PICKUP_SECONDS = 45
UNCERTAIN = "未能确认原会话的接收状态。请先在 Codex 核对，避免重复发送。"
BUSY = "Codex 原会话仍有任务或排队消息。本次未发送，请等它结束。"


class NativeError(Exception):
    pass


class RpcError(Exception):
    pass


@contextmanager
def server(exe, cwd):
    # No listener, no remote URL, no credentials on the command line.
    proc = subprocess.Popen([exe, "app-server", "--stdio"], cwd=cwd, stdin=subprocess.PIPE,
                            stdout=subprocess.PIPE, stderr=subprocess.DEVNULL, text=True,
                            encoding="utf-8", start_new_session=True)
    replies = Queue()
    def receive():
        try:
            for line in proc.stdout:
                msg = json.loads(line)
                if "id" in msg and "method" not in msg:
                    replies.put(msg)
        except (OSError, ValueError):
            pass
        finally:
            replies.put(None)
    reader = threading.Thread(target=receive, daemon=True)
    reader.start()
    def rpc(method, **params):
        token = str(uuid.uuid4())
        proc.stdin.write(json.dumps(dict(id=token, method=method, params=params))+"\n")
        proc.stdin.flush()
        msg = replies.get(timeout=15)
        if not msg or msg.get("id") != token or not isinstance(msg.get("result"), dict):
            raise RpcError
        return msg["result"]
    try:
        rpc("initialize", clientInfo=dict(name="poly_hub_queue",version="1.0"),
            capabilities=dict(experimentalApi=True))
        proc.stdin.write('{"method":"initialized"}\n')
        proc.stdin.flush()
        yield rpc
    finally:
        try:
            proc.stdin.close()
        except OSError:
            pass
        try:
            proc.wait(timeout=2)
        except subprocess.TimeoutExpired:
            proc.kill()
            proc.wait()
        reader.join(timeout=1)
        proc.stdout.close()


def read(db, jid):
    row = db.execute("SELECT status,native_json FROM jobs WHERE id=?", (jid,)).fetchone()
    if row and row[0] == "running":
        return json.loads(row[1] or "{}")
    return None


def change(db, jid, expected, state):
    """Compare and swap with cancel/approve, never hold a DB lock during RPC."""
    with db:
        db.execute("BEGIN IMMEDIATE")
        if read(db, jid) != expected:
            return False
        if state.get("phase") in ("confirm","approved","submitting") and control.requested(db,jid):
            raise control.Interrupted("已撤回，尚未投递到原会话")
        if state.get("phase")=="active" and expected.get("phase")=="withdraw":
            db.execute("UPDATE jobs SET stop_state='external' WHERE id=?",(jid,))
        db.execute("UPDATE jobs SET pid=NULL,native_json=? WHERE id=?",
                   (json.dumps(state, ensure_ascii=False), jid))
        return True


def approve(db, request):
    jid = request["job_id"]
    state = read(db, jid)
    if (not state or state.get("phase") != "confirm" or not request.get("token")
            or state.get("token") != request["token"]
            or not change(db, jid, state, dict(state, phase="approved"))):
        raise ValueError("这次确认已失效，请刷新会话。")
    return {"ok":True}


def snapshot(rpc, sid):
    thread = rpc("thread/read",threadId=sid)["thread"]
    if (thread["id"] != sid or thread.get("ephemeral") or thread.get("canAcceptDirectInput") is False
            or thread.get("parentThreadId") or thread.get("attachedToThreadId")):
        raise NativeError("目标不是可直接续聊的原生会话。本次未发送。")
    if rpc("thread/queue/list",threadId=sid,limit=1)["data"]:
        raise NativeError(BUSY)
    recent = rpc("thread/turns/list",threadId=sid,limit=1,sortDirection="desc",itemsView="summary")["data"]
    # An observer reconstructs a live, interrupted-looking turn until the
    # owner commits a completion timestamp. Only a committed stop is reusable.
    stopped=bool(recent and recent[0]["status"]=="interrupted" and recent[0].get("completedAt") is not None)
    if not recent or (not stopped and recent[0]["status"] not in ("completed","failed")):
        raise NativeError("请先在 Codex 核对上一轮状态。本次未发送。")
    return dict(model=thread.get("model") or "", effort=thread.get("reasoningEffort") or "",
                cwd=str(Path(thread["cwd"]).resolve()), previous=recent[0]["id"],
                provider=thread.get("modelProvider") or "")


def differences(settings, model, effort, cwd, extra):
    reasons = []
    if not settings["model"] or model and model != settings["model"]:
        reasons.append(f'模型 {model or "默认"} → {settings["model"] or "原会话默认"}')
    if effort and settings["effort"] != effort:
        reasons.append(f'推理强度 {effort} → {settings["effort"] or "原会话默认"}')
    if str(Path(cwd).resolve()) != settings["cwd"]:
        reasons.append("工作目录将使用 "+settings["cwd"])
    if extra:
        reasons.append("本次额外目录无法传给原会话")
    return "，".join(reasons)


def find_turn(rpc, sid, previous, cid, known=""):
    # Ignore intervening turns, even when their prompts are identical.
    cursor = None
    for _ in range(6):
        page = rpc("thread/turns/list", threadId=sid, limit=1, cursor=cursor,
                   sortDirection="desc", itemsView="full")
        for turn in page["data"]:
            if turn["id"] == previous:
                return None
            if known and turn["id"] != known:
                continue
            if any(i.get("type")=="userMessage" and i.get("clientId")==cid for i in turn["items"]):
                return turn
        cursor = page.get("nextCursor")
        if not cursor:
            break
    return None


def final_answer(turn):
    if turn["status"] != "completed":
        raise NativeError("Codex 原会话已中断或执行失败，请在原会话查看。")
    for item in reversed(turn["items"]):
        if item.get("type")=="agentMessage" and item.get("phase") in ("final_answer",None):
            if (item.get("text") or "").strip():
                return item["text"]
    raise NativeError("原会话已执行，未找到本轮最终回复。请在 Codex 查看。")


def owner_status(rpc,db,jid,sid,current):
    """Only the process owning the thread can answer its server requests."""
    if current.get("phase")!="active":return
    try:
        thread=rpc("thread/read",threadId=sid)["thread"]
        if thread.get("id")!=sid:return
        status=thread.get("status") or {}
        flags=(status.get("activeFlags") or []) if status.get("type")=="active" else []
    except (RpcError,KeyError,TypeError,AttributeError):
        return
    reason=("等待你在 Codex 中批准" if "waitingOnApproval" in flags else
            "等待你在 Codex 中回答" if "waitingOnUserInput" in flags else "")
    if current.get("waiting","")==reason:return
    state=dict(current)
    state.pop("ticket",None)
    state.pop("waiting",None)
    if reason:state.update(waiting=reason,ticket=uuid.uuid4().hex)
    change(db,jid,current,state)


def open_owner(db,req):
    row=db.execute("""SELECT coalesce(nullif(resolved_session_id,''),session_id),native_json FROM jobs
        WHERE id=? AND status='running' AND engine='codex'""",(req.get("job"),)).fetchone()
    state=json.loads(row[1] or "{}") if row else {}
    stop_link=req.get("for_stop") is True and bool(state.get("turn"))
    valid_ticket=state.get("waiting") and state.get("ticket") and state["ticket"]==req.get("token")
    if (not row or not UUID.fullmatch(row[0]) or state.get("phase")!="active" or
            not (stop_link or valid_ticket)):
        raise ValueError("原会话已变化，请刷新")
    return open_thread(row[0])


def open_thread(sid):
    if not UUID.fullmatch(sid):raise ValueError("Codex 会话标识无效")
    subprocess.run(["/usr/bin/open","codex://threads/"+sid],check=True,timeout=5)
    return {"ok":True}


def track(rpc, db, jid, sid, cid, qid, previous):
    start = time.monotonic()
    turn_id = ""
    missing = None
    while True:
        current = read(db, jid)
        if current is None:
            raise NativeError(UNCERTAIN)
        elapsed = time.monotonic()-start
        if elapsed > 6 * 3600:
            raise NativeError(UNCERTAIN)
        if not turn_id:
            pending = rpc("thread/queue/list",threadId=sid,limit=100)["data"]
            ours = next((q for q in pending if q["id"]==qid and q.get("clientUserMessageId")==cid),None)
            if ours:
                if current["phase"] == "withdraw" or elapsed >= PICKUP_SECONDS:
                    if rpc("thread/queue/delete",threadId=sid,queuedSubmissionId=qid)["deleted"]:
                        if current["phase"]=="withdraw":
                            return None
                        raise NativeError("原会话未及时接收，已撤回本次指令。")
                    # A pickup raced deletion. Only the matching turn can prove execution.
                else:
                    time.sleep(.6)
                    continue
        # Once bound, poll just the turn header. Full tool histories can be large.
        if turn_id:
            heads = rpc("thread/turns/list",threadId=sid,limit=1,sortDirection="desc",itemsView="notLoaded")["data"]
            if heads and heads[0]["id"] == turn_id and heads[0].get("completedAt") is None:
                owner_status(rpc,db,jid,sid,current)
                time.sleep(2)
                continue
        turn = find_turn(rpc,sid,previous,cid,turn_id)
        if turn:
            missing = None
            if not turn_id:
                turn_id = turn["id"]
                bound = dict(phase="active",client=cid,turn=turn_id)
                if not change(db, jid, current, bound):
                    newer = read(db, jid)
                    if newer and newer.get("phase")=="withdraw":
                        change(db, jid, newer, bound)
            # A second process reconstructs an unfinished live turn as
            # "interrupted" with no completedAt until the owner commits it.
            if turn["status"] != "inProgress" and turn.get("completedAt") is not None:
                if turn["status"]=="interrupted":
                    raise control.Interrupted("Codex 原会话已停止")
                return final_answer(turn)
        elif missing is None:
            missing = time.monotonic()
        elif time.monotonic()-missing > 30:
            raise NativeError(UNCERTAIN)
        time.sleep(2 if turn_id else .7)


def deliver(db, job, exe, prompt, model, effort, extra, *, inline=False):
    sid, jid = job["session_id"],job["id"]
    if not UUID.fullmatch(sid):
        return None
    sent = False
    try:
        with server(exe,job["cwd"]) as rpc:
            settings = snapshot(rpc,sid)
            reason = differences(settings,model,effort,job["cwd"],extra)
            state = {}
            if reason and inline:
                import live_input
                if not live_input.ask(db,jid,"沿用持有会话的 Codex 客户端配置？",reason):
                    raise NativeError("已取消，本次未发送。")
            elif reason:
                state = dict(phase="confirm",token=uuid.uuid4().hex+uuid.uuid4().hex,reason=reason)
                if not change(db,jid,{},state):
                    raise NativeError("本次发送已取消。")
                end = time.monotonic()+CONFIRM_SECONDS
                while time.monotonic() < end:
                    latest = read(db,jid)
                    if not latest:
                        raise NativeError("本次发送已取消。")
                    if latest == dict(state,phase="approved"):
                        state = latest
                        break
                    time.sleep(.4)
                else:
                    raise NativeError("确认已超时，本次未发送。")
            if snapshot(rpc,sid) != settings:
                raise NativeError("原会话已更新，请重新核对后发送。")
            cid = str(uuid.uuid4())
            submission = dict(phase="submitting",client=cid)
            if not change(db,jid,state,submission):
                raise NativeError("本次发送已取消。")
            sent = True
            q = rpc("thread/queue/add",threadId=sid,clientUserMessageId=cid,
                    input=[dict(type="text",text=prompt)])["queuedSubmission"]
            if q["clientUserMessageId"] != cid or not q["id"]:
                raise NativeError(UNCERTAIN)
            change(db,jid,submission,dict(phase="pending",client=cid,queue=q["id"]))
            reply=track(rpc,db,jid,sid,cid,q["id"],settings["previous"])
            # Release this completed turn only. Standalone workflows can now ask
            # a question and enqueue a follow-up in the same job and thread.
            if reply is not None:
                latest=read(db,jid)
                if latest and latest.get("phase")=="active" and latest.get("client")==cid:
                    change(db,jid,latest,{})
            return reply
    except (RpcError, OSError, KeyError, ValueError, TypeError, Empty, subprocess.SubprocessError) as exc:
        raise NativeError(UNCERTAIN if sent else "无法读取 Codex 的原会话设置，本次未发送。") from exc
