"""Stop a job by identity, through its owner. Never signal a PID from persisted data."""
from __future__ import annotations
import json
import os
import signal
import sqlite3
import threading
import time
from contextlib import closing,contextmanager

import hub_store as hs


class Interrupted(Exception):
    """The owner has observed a terminal cancellation or stopped before submission."""


class Unconfirmed(Exception):
    """The channel was lost without a terminal acknowledgement."""


def requested(db,jid):
    row=db.execute("SELECT status,stop_state FROM jobs WHERE id=?",(jid,)).fetchone()
    return bool(row and (row[0]=="cancelled" or row[1] in ("stopping","unconfirmed","external")))


def check(db,jid):
    if requested(db,jid):
        raise Interrupted("已停止，未派发下一条指令")


def uncertain(db,jid,reason="停止未确认，请核对原会话"):
    def mark():
        db.execute("""UPDATE jobs SET stop_state='unconfirmed',attention_kind='unknown_delivery',attention_message=?
                      WHERE id=? AND status='running' AND stop_state!='external'""",(str(reason)[:500],jid))
    if db.in_transaction:mark()
    else:
        with db:mark()


def close_requests(db,jid):
    db.execute("""UPDATE poly_requests SET state='cancelled',result='该步骤已停止'
                  WHERE (job=? OR lead=?) AND state='open'""",(jid,jid))


def finish(db,jid,reason="已停止",sid=""):
    """Commit only after the worker reports interruption, or before dispatch. Caller holds write lock."""
    import turns,poly
    row=db.execute("SELECT * FROM jobs WHERE id=?",(jid,)).fetchone()
    if not row or row["status"] not in ("queued","running","waiting"):return
    ts=hs.now_iso()
    db.execute("""UPDATE jobs SET status='cancelled',stop_state='stopped',error=?,finished_at=?,
                     native_json='',dispatch_state='cancelled',attention_kind='',attention_message='',
                     resolved_session_id=COALESCE(NULLIF(resolved_session_id,''),?)
                     WHERE id=?""",(reason,ts,sid or "",jid))
    if row["task_id"]:
        db.execute("""UPDATE tasks SET status='todo',result_summary='已停止',updated_at=?
            WHERE id=? AND job_id=? AND status IN ('running','waiting')""",(ts,row["task_id"],jid))
    close_requests(db,jid)
    turns.stopped(db,jid)
    poly.finish(db,jid)


def stop(db,jid):
    """Transactional, idempotent. Running calls consume this signal on their own connection."""
    import poly,turns
    if not db.in_transaction:raise RuntimeError("stop() requires the caller's write transaction")
    j=db.execute("SELECT * FROM jobs WHERE id=?",(jid,)).fetchone()
    if not j:raise ValueError("未找到任务作业")
    if j["status"] not in ("queued","running","waiting"):
        return dict(ok=True,stop_state=j["stop_state"],message="该步骤已结束，请检查最新进度")
    if db.execute("""SELECT 1 FROM poly_requests WHERE (job=? OR lead=?) AND state='executing'""",(jid,jid)).fetchone():
        raise ValueError("正在核对操作结果，请稍候")
    data=json.loads(j["native_json"] or "{}")
    phase=data.get("phase")
    current=j["stop_state"]
    if phase=="active":
        state,msg="external","请打开 Codex 原会话停止，Poly Hub 将继续跟踪"
    elif current in ("stopping","unconfirmed","external"):
        return dict(ok=True,stop_state=current,message={"stopping":"正在停止","unconfirmed":"停止未确认，请核对原会话","external":"请打开原会话停止"}[current])
    elif phase in ("pending","submitting","withdraw"):
        data["phase"]="withdraw"
        db.execute("UPDATE jobs SET native_json=? WHERE id=?",(json.dumps(data),jid))
        state,msg="stopping","正在撤回，若已接收请在原会话停止"
    elif (j["status"] in ("queued","waiting") or poly.coordinating(db,jid)
          or phase in ("confirm","approved") or
          (not phase and not j["pid"] and j["dispatch_state"] in ("created","queued")
           and not db.execute("SELECT 1 FROM steer_live WHERE job_id=?",(jid,)).fetchone())):
        finish(db,jid,"用户手动停止")
        return dict(ok=True,stop_state="stopped",message="已停止")
    else:
        state,msg="stopping","正在停止"
    # A queued followup must not run on the heels of an interrupted turn.
    if state!="external":
        turns.stopped(db,jid)
        close_requests(db,jid)
    db.execute("UPDATE jobs SET stop_state=?,stop_requested_at=? WHERE id=?",(state,time.time(),jid))
    return dict(ok=True,stop_state=state,message=msg)


@contextmanager
def local_process(directory,jid,proc):
    """Watch only our own still-live CLI child. RPC and ACP have separate cancellation protocols."""
    if type(proc.pid)!=int or proc.pid<=1:
        yield proc.wait
        return
    done=threading.Event()
    signalled=threading.Event()
    reap=threading.Lock()
    def wait_child():
        # No waitpid during the identity check and signal. Until reaped, a
        # dead child still owns its PID. Avoid holding the lock on a blocking wait.
        while True:
            with reap:
                rc=proc.poll()
                if rc is not None:return rc
            time.sleep(.02)
    def guard():
        with closing(hs.open_db(directory)) as db:
            while not done.wait(.10):
                try:
                    if not requested(db,jid):continue
                    with reap:
                        if proc.poll() is not None:return
                        # This Popen was started as a new session by this exact worker.
                        if os.getpgid(proc.pid)!=proc.pid:
                            uncertain(db,jid,"执行进程已变化，停止未确认")
                            return
                        os.killpg(proc.pid,signal.SIGTERM)
                        signalled.set()
                    if not done.wait(3) and proc.poll() is None:
                        uncertain(db,jid,"仍在等待执行进程退出")
                    return
                except ProcessLookupError:return
                except sqlite3.OperationalError:continue
                except (PermissionError,OSError):
                    uncertain(db,jid)
                    return
    t=threading.Thread(target=guard,daemon=True)
    t.start()
    try:
        yield wait_child
    finally:
        done.set()
        t.join(timeout=1)
    if signalled.is_set() and proc.returncode!=0:
        # An exited launcher alone does not prove that its process group exited.
        for i in range(20):
            try:os.killpg(proc.pid,0)
            except ProcessLookupError:raise Interrupted("执行进程已停止") from None
            except PermissionError:break
            time.sleep(.05)
        raise Unconfirmed("主进程已退出，仍未确认子进程全部停止")
