"""Run-scoped controls. Every dispatch gate and state transition shares SQLite's writer lock.

A pause leaves existing workers alone. A stop first closes the dispatch gate and
then requests interruption of the exact workers in the run. No UI status infers a
successful interruption from the presence of that gate.
"""
from __future__ import annotations

import json
import os

import hub_store as hs

ACTIVE = ("queued", "running", "waiting")


def init(db):
    db.execute("""CREATE TABLE IF NOT EXISTS group_dispatch(
        run TEXT PRIMARY KEY, mode TEXT NOT NULL CHECK(mode IN ('paused','stopped')))""")


def gate(db, run):
    row = db.execute("SELECT mode FROM group_dispatch WHERE run=?", (run,)).fetchone()
    return row[0] if row else ""


def hold(db, run, mode):
    if mode:
        db.execute("INSERT OR REPLACE INTO group_dispatch VALUES(?,?)", (run, mode))
    else:
        db.execute("DELETE FROM group_dispatch WHERE run=?", (run,))


def for_job(db, jid):
    row = db.execute("""SELECT run FROM studio_parts WHERE job=?
        UNION ALL SELECT r.id FROM studio_runs r JOIN tasks t ON t.id=r.task WHERE t.job_id=?""",
        (jid, jid)).fetchone()
    return row[0] if row else None


def _run(db, run_id):
    row = db.execute("SELECT * FROM studio_runs WHERE id=?", (run_id,)).fetchone()
    if not row:
        raise ValueError("未找到协作记录")
    return row


def public_job(row):
    result = dict(row)
    native = result.pop("native_json", "")
    if native and result.get("status",result.get("stage")) == "running" and json.loads(native).get("phase") == "active":
        result["stop_state"] = "external"
    return result


def _rows(db, run):
    # A serial task only owns the current attempt. Historical attempts never
    # participate in a subsequent stop or get replayed by an obsolete button.
    if run["task"]:
        return list(map(public_job, db.execute("""SELECT j.id,j.status,j.stop_state,j.native_json,'step' role,j.step_index position,
            t.status stage,json_array_length(t.workflow_json) length
            FROM tasks t JOIN jobs j ON j.id=t.job_id WHERE t.id=? AND j.task_id=t.id""",
            (run["task"],))))
    return list(map(public_job, db.execute("""SELECT j.id,j.status,j.stop_state,j.native_json,p.role,p.position
        FROM studio_parts p JOIN jobs j ON j.id=p.job
        WHERE p.run=? AND p.position>=-2 ORDER BY p.position""",(run["id"],))))


def describe(db, run):
    """Only advertise operations that can be performed on this exact run."""
    import mentions
    import poly
    rows = _rows(db, run)
    mode = gate(db, run["id"])
    live = [j for j in rows if j["status"] in ACTIVE]
    lead = next((j for j in rows if j["role"] == "lead"), None)
    uncertain = any(j["stop_state"] == "unconfirmed" for j in rows) or (
        mode == "stopped" and any(j["stop_state"] == "external" for j in live))
    cancelled = [j for j in rows if j["status"] == "cancelled"]
    failed = any(j["status"] == "failed" for j in rows)
    blocked = bool(cancelled)
    can_pause = can_resume = retry = False
    if lead:
        # A previous retry can only be continued once. The new run owns the
        # remaining steps, never the original row.
        used = db.execute("SELECT 1 FROM studio_runs WHERE token=?",
                          (mentions.retry_key(lead["id"]),)).fetchone()
        coordinating = lead["status"] in ACTIVE and poly.coordinating(db, lead["id"])
        blocked = coordinating and any(j["role"] == "delegate" for j in cancelled)
        can_pause = coordinating
        retry = blocked and lead["status"] == "waiting" and not _questions(db, lead["id"])
        can_resume = (mode == "paused" and coordinating or
                      mode == "stopped" and lead["status"] == "cancelled"
                      and not live and not used and not failed)
        # The lead is a scheduler, not another active model, until summary.
        if coordinating:
            live = [j for j in live if j["id"] != lead["id"]]
    elif run["kind"] == "flow" and rows:
        current = rows[0]
        can_pause = bool(live) and current["position"]+1 < current["length"]
        can_resume = (current["stage"] == "todo" and (bool(mode) or blocked) or
                      mode == "paused" and can_pause)
    elif run["kind"] == "parallel":
        can_pause = bool(live and run["summary"]) and all(j["role"]=="answer" for j in rows)
        retry = blocked
        can_resume = (mode == "paused" or mode == "stopped" and not live and
                      (blocked or bool(run["summary"] and rows and not failed and
                                       all(j["role"]=="answer" for j in rows))))
    busy = bool(live or lead and lead["status"] in ACTIVE)
    # An interruption raced by a normal completion must not be presented as
    # a cancellation. A skipped automatic summary is still a stopped run.
    completed = bool(rows and all(j["status"]=="done" for j in rows))
    if run["kind"] == "flow":
        completed = completed and rows[0]["stage"] == "done"
    if run["kind"] == "parallel" and run["summary"]:
        completed = completed and any(j["role"]=="summary" for j in rows)
    if uncertain:
        state = "unconfirmed"
    elif completed:
        state = "done"
    elif mode == "stopped":
        state = "stopping" if busy else "stopped"
    elif lead and lead["status"]=="cancelled":
        state = "stopped"
    elif mode == "paused":
        state = "paused"
    elif blocked:
        state = "blocked"
    elif busy:
        state = "running"
    else:
        state = "failed" if failed else "done"
    return dict(state=state, remaining=len(live),
                can_pause=bool(can_pause and not mode and not uncertain),
                can_resume=bool(can_resume and not uncertain),
                can_stop=bool(mode!="stopped" and (busy or mode=="paused" or blocked)),
                can_retry=bool(retry and not mode and not uncertain))


def _questions(db, lead):
    return db.execute("SELECT 1 FROM poly_requests WHERE lead=? AND state IN ('open','executing')",
                      (lead,)).fetchone()


def park(db, lead):
    """Caller holds BEGIN IMMEDIATE and has no running child workers."""
    db.execute("""UPDATE jobs SET status='waiting',pid=NULL,worker_pid=NULL,dispatch_state='waiting'
        WHERE id=? AND status='running'""", (lead,))


def stop_all(db, run_id):
    """Called under BEGIN IMMEDIATE. No synchronous waiting on a child here."""
    import execution_control
    run = _run(db, run_id)
    if not describe(db, run)["can_stop"]:
        return dict(ok=True, message="协作状态已变化，请查看当前进度")
    hold(db, run_id, "stopped")
    rows = [r for r in _rows(db, run) if r["status"] in ACTIVE]
    for row in sorted(rows, key=lambda r: r["role"] == "lead"):
        result = execution_control.stop(db, row["id"])
        if not result.get("ok"):
            raise ValueError(result.get("error") or "无法停止此步骤")
    current = describe(db, run)
    if current["state"] == "unconfirmed":
        message = "已停止后续派发，仍有执行状态需要核对"
    elif current["state"] == "stopping":
        message = "正在停止本组协作"
    else:
        message = "已停止本组协作"
    return dict(ok=True, message=message, control=current)


def stop_job(db, jid):
    """The existing cancel-job entry point is also used by older clients."""
    import execution_control
    row = db.execute("SELECT run FROM studio_parts WHERE job=? AND role='lead'", (jid,)).fetchone()
    if not row:
        return execution_control.stop(db, jid)
    result = stop_all(db, row[0])
    result["job"] = hs.row_to_job(db.execute("SELECT * FROM jobs WHERE id=?", (jid,)).fetchone())
    return result


def archive_attempt(db, run_id, jid):
    # Preserve both the original native session link and every attempt's receipt.
    # Positions -1/-2 already belong to planning and internal summaries.
    db.execute("""UPDATE studio_parts SET position=(
        SELECT min(-3,coalesce(min(position),0)-1) FROM studio_parts WHERE run=?)
        WHERE run=? AND job=?""", (run_id, run_id, jid))


def _wake(db, lead):
    if _questions(db, lead):
        return []
    if db.execute("""UPDATE jobs SET status='queued',worker_pid=?,dispatch_state='created'
                  WHERE id=? AND status='waiting'""", (os.getpid(), lead)).rowcount:
        return [lead]
    return []


def _restart_parallel(db, directory, run, ids):
    """Run only the explicitly selected interrupted attempts, never successes."""
    import studio
    import poly
    launch = []
    for jid in ids:
        old = db.execute("""SELECT p.position,p.role,p.selected,j.* FROM studio_parts p
            JOIN jobs j ON p.job=j.id WHERE p.run=? AND j.id=? AND p.position>=0
            AND j.status='cancelled'""", (run["id"], jid)).fetchone()
        if not old:
            raise ValueError("步骤状态已变化，请刷新")
        sid = old["resolved_session_id"] or old["session_id"]
        if sid:
            hs.assert_visible(db, old["engine"]+":"+sid)
            if poly.session_busy(db, old["engine"], sid):
                raise ValueError("该原生会话正在执行其他任务")
        archive_attempt(db, run["id"], jid)
        new = studio.add_job(db, directory, run, old["position"], old["role"], dict(old),
                             old["cwd"], json.loads(old["selected"]))
        db.execute("UPDATE jobs SET session_id=?,extra_dirs_json=? WHERE id=?",
                   (sid, old["extra_dirs_json"], new))
        launch.append(new)
    if not launch and run["summary"]:
        # The final answer may have committed during a pause. Recheck all
        # answers while holding the same lock as studio.advance.
        rows = _rows(db,run)
        if rows and all(r["role"]=="answer" and r["status"]=="done" for r in rows):
            new = studio.combine(db,directory,run,run["summary"],[],True)
            if new:
                db.execute("UPDATE jobs SET worker_pid=NULL WHERE id=?", (new,))
                launch.append(new)
    return launch


def handle(api, db, directory, p):
    """A resume never authorizes another retry of an already consumed attempt."""
    import mentions
    import workflow
    import execution_control
    import poly
    op, jid = p.get("op"), p.get("job_id")
    launch = []
    hs.reconcile_stale_jobs(db)
    with db:
        db.execute("BEGIN IMMEDIATE")
        run = _run(db, p.get("run"))
        gid = run["id"]
        if run["kind"] not in ("flow", "parallel", "mention"):
            raise ValueError("该任务不支持编排控制")
        hs.assert_visible(db, run["root"])
        room = poly.room(db, run["root"])
        if ((room and room["project"] != run["project"]) or
                p.get("root",run["root"]) != run["root"] or
                p.get("project_id",run["project"]) != run["project"]):
            raise ValueError("协作归属已变化，请刷新")
        rows = _rows(db, run)
        item = next((r for r in rows if r["id"] == jid), None)
        control = describe(db, run)
        if op == "stop_all":
            return stop_all(db,gid)
        if op == "stop_step":
            if not item or item["role"] not in ("delegate","answer","summary","step") or item["status"] not in ACTIVE:
                raise ValueError("当前协作中没有该执行步骤")
            return execution_control.stop(db, jid)
        if op == "pause" and control["can_pause"]:
            hold(db, gid, "paused")
            return dict(ok=True, message="已暂停后续派发", control=describe(db,run))
        retry = op == "retry_step" and control["can_retry"] and item and item["status"] == "cancelled"
        if not (retry or op == "resume" and control["can_resume"]):
            raise ValueError("协作状态已变化，请查看最新进度")
        mode = gate(db,gid)
        if run["kind"] == "mention":
            lead = next(r["id"] for r in rows if r["role"] == "lead")
            if mode == "stopped":
                return mentions.resume_stopped(api,db,directory,run,lead)
            if retry:
                if item["role"] != "delegate":
                    raise ValueError("只能继续已停止的执行步骤")
                archive_attempt(db,gid,jid)
                graph = json.loads(run["context"])
                if graph.get("search") and graph["todo"][0] == item["position"]:
                    graph.pop("search")
                    mentions.publish(db,run,graph)
            hold(db,gid,"")
            launch = _wake(db,lead)
        elif run["kind"] == "flow":
            hold(db,gid,"")
            task = db.execute("SELECT * FROM tasks WHERE id=?", (run["task"],)).fetchone()
            if task["status"] == "todo":
                launch = [workflow.queue(db,directory,task,task["active_step"])]
        else:
            hold(db,gid,"")
            ids = [jid] if retry else [r["id"] for r in rows if mode=="stopped" and r["status"]=="cancelled"]
            launch = _restart_parallel(db,directory,run,ids)
    for target in launch:
        folder = db.execute("SELECT cwd FROM jobs WHERE id=?", (target,)).fetchone()[0]
        result = api.launch(db,directory,target,folder)
        if result and not result.get("ok"):
            return result
    return dict(ok=True, message="已继续本次协作")
