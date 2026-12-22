"""Turn-specific input and receipts. Only the worker holding a live session writes to it."""
import os
import time


def init(db):
    db.execute("""CREATE TABLE IF NOT EXISTS steer_live(
      job_id TEXT PRIMARY KEY,engine TEXT NOT NULL,sid TEXT NOT NULL,turn_id TEXT NOT NULL,
      pid INTEGER NOT NULL,seen REAL NOT NULL)""")
    db.execute("""CREATE TABLE IF NOT EXISTS steer_receipts(
      token TEXT PRIMARY KEY,job_id TEXT NOT NULL,turn_id TEXT NOT NULL,prompt TEXT NOT NULL,
      status TEXT NOT NULL,error TEXT NOT NULL DEFAULT '',expires REAL NOT NULL)""")
    db.execute("CREATE INDEX IF NOT EXISTS steer_receipts_job ON steer_receipts(job_id,turn_id,status)")


# A fresh pulse belongs to the connection, not merely to a 'running' job.
# Approval prompts independently set native_json; never turn a conversational
# correction into an approval, or inject into a later turn on the same SID.
STALE = "本轮已结束、正在等待授权或不支持中途补充，未发送。"
UNKNOWN = "尚未核实本轮补充的接收状态，请先查看原会话，避免重复发送。"
TIMEOUT = 5.0
LEASE = 5.0
LIVE = """FROM steer_live l JOIN jobs j ON j.id=l.job_id
    WHERE j.status='running' AND j.stop_state='' AND j.engine=l.engine AND j.resolved_session_id=l.sid
    AND COALESCE(j.native_json,'')='' AND l.seen>=?
    AND (COALESCE(j.worker_pid,0)=0 OR j.worker_pid=l.pid)
    AND NOT EXISTS(SELECT 1 FROM studio_parts p WHERE p.job=j.id AND p.role IN ('planner','internal_summary'))"""


def _select(db,sql,job_ids,*args):
    ids=tuple(dict.fromkeys(job_ids))
    for pos in range(0,len(ids),300):
        batch=ids[pos:pos+300]
        yield from db.execute(sql.format(','.join('?' for _ in batch)),args+batch)


def capabilities(db,job_ids):
    sql="SELECT l.job_id,l.turn_id,l.engine "+LIVE+""" AND l.job_id IN ({})
        AND NOT EXISTS(SELECT 1 FROM steer_receipts r WHERE r.job_id=l.job_id AND r.turn_id=l.turn_id
            AND r.status IN ('sending','unknown'))"""
    return [dict(job_id=job,turn_id=turn,engine=engine)
            for job,turn,engine in _select(db,sql,job_ids,time.time()-LEASE)]


def history(db,job_ids):
    sql="""SELECT job_id,prompt,status,token,expires FROM steer_receipts
        WHERE job_id IN ({}) ORDER BY rowid"""
    def status_of(status,expires):
        if expires<time.time():
            if status=='pending':return 'rejected'
            if status=='sending':return 'unknown'
        return status
    return [dict(job_id=job,prompt=prompt,status=status_of(status,expires),token=token)
            for job,prompt,status,token,expires in _select(db,sql,job_ids)]


def _receipt(status,error=""):
    result=dict(ok=status=="accepted",status=status)
    if not result["ok"]:result["error"]=error or (UNKNOWN if status=="unknown" else STALE)
    return result


def enqueue(db,job_id,turn_id,prompt,token):
    """Called under BEGIN IMMEDIATE. A follow-up can reserve its queue row
    and this worker inbox together, without polling while holding the lock."""
    if not all(isinstance(s,str) and s.strip() and len(s)<=limit for s,limit in (
        (job_id,256),(turn_id,256),(prompt,24000),(token,160))):
        return _receipt("rejected","请检查补充内容和目标轮次")
    old=db.execute("SELECT job_id,turn_id,prompt FROM steer_receipts WHERE token=?",(token,)).fetchone()
    if old:
        if tuple(old)!=(job_id,turn_id,prompt):
            return _receipt("rejected","请求标识已使用，未重复提交")
        return
    now=time.time()
    if not db.execute("SELECT 1 "+LIVE+" AND l.job_id=? AND l.turn_id=?",
                      (now-LEASE,job_id,turn_id)).fetchone():
        return _receipt("rejected")
    if db.execute("""SELECT 1 FROM steer_receipts WHERE job_id=? AND turn_id=?
            AND (status IN ('sending','unknown') OR (status='pending' AND expires>?))""",
                  (job_id,turn_id,now)).fetchone():
        return _receipt("rejected","正在核对上一次补充，暂未发送")
    db.execute("""INSERT INTO steer_receipts(token,job_id,turn_id,prompt,status,expires)
        VALUES(?,?,?,?,'pending',?)""",(token,job_id,turn_id,prompt,now+TIMEOUT))


def wait(db,token):
    deadline=time.monotonic()+TIMEOUT
    while True:
        row=db.execute("SELECT status,error,expires FROM steer_receipts WHERE token=?",(token,)).fetchone()
        if not row:return _receipt("unknown")
        if row[0] not in ("pending","sending"):return _receipt(*row[:2])
        if row[2]<=time.time() or time.monotonic()>=deadline:
            with db:
                db.execute("""UPDATE steer_receipts SET status='rejected',error=?
                    WHERE token=? AND status='pending'""",(STALE,token))
                row=db.execute("SELECT status,error FROM steer_receipts WHERE token=?",(token,)).fetchone()
            if not row or row[0]=="sending":return _receipt("unknown")
            return _receipt(*row)
        time.sleep(.05)


def send(db,job_id,turn_id,prompt,token):
    """Insert once. Only the registered worker can claim, transmit and acknowledge."""
    with db:
        db.execute("BEGIN IMMEDIATE")
        error=enqueue(db,job_id,turn_id,prompt,token)
    return error or wait(db,token)


class Channel:
    """The owning worker polls this inbox from its existing protocol event loop."""
    def __init__(self,db,job_id,engine,sid,turn_id):
        self.db,self.job,self.sid,self.turn=db,job_id,sid,turn_id
        self.scope=(job_id,turn_id)
        self.pid=os.getpid()
        self.next_pulse=time.monotonic()+1
        self.inflight=None
        with db:
            db.execute("""INSERT INTO steer_live(job_id,engine,sid,turn_id,pid,seen)
                VALUES(?,?,?,?,?,?) ON CONFLICT(job_id) DO UPDATE SET
                engine=excluded.engine,sid=excluded.sid,turn_id=excluded.turn_id,
                pid=excluded.pid,seen=excluded.seen""",
                (job_id,engine,sid,turn_id,self.pid,time.time()))

    def claim(self):
        if time.monotonic()>=self.next_pulse:
            with self.db:
                self.db.execute("UPDATE steer_live SET seen=? WHERE job_id=? AND turn_id=? AND pid=?",
                                (time.time(),*self.scope,self.pid))
            self.next_pulse=time.monotonic()+1
        if self.inflight:return
        pending=self.db.execute("""SELECT token,prompt FROM steer_receipts
            WHERE job_id=? AND turn_id=? AND status='pending' AND expires>? ORDER BY rowid LIMIT 1""",
            (*self.scope,time.time())).fetchone()
        if not pending:return
        token,prompt=pending
        # Re-check cancellation, authorization and expiry under the write lock.
        with self.db:
            self.db.execute("BEGIN IMMEDIATE")
            now=time.time()
            if not self.db.execute("SELECT 1 "+LIVE+" AND l.job_id=? AND l.turn_id=? AND l.pid=? AND l.sid=?",
                                    (now-LEASE,*self.scope,self.pid,self.sid)).fetchone():return
            changed=self.db.execute("""UPDATE steer_receipts SET status='sending'
                WHERE token=? AND status='pending' AND expires>?""",(token,now)).rowcount
            if not changed:return
        self.inflight=token
        return prompt

    def finish(self,status,error=""):
        if not self.inflight:return
        with self.db:
            self.db.execute("""UPDATE steer_receipts SET status=?,error=?
                WHERE token=? AND status='sending' AND job_id=? AND turn_id=?""",
                (status,error,self.inflight,*self.scope))
        self.inflight=None

    def close(self):
        with self.db:
            self.db.execute("DELETE FROM steer_live WHERE job_id=? AND turn_id=? AND pid=?",
                            (*self.scope,self.pid))
            self.db.execute("""UPDATE steer_receipts SET status=CASE WHEN status='pending'
                THEN 'rejected' ELSE 'unknown' END WHERE job_id=? AND turn_id=?
                AND status IN ('pending','sending')""",self.scope)
