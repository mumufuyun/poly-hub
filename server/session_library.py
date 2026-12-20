"""Archive and trash are shared visibility states, independent of assistants' transcripts."""
from __future__ import annotations
import json
import uuid
import sqlite3
import hub_store as hs
import poly
import session_native as native
import studio

STALE="会话状态已改变，请刷新后重试。"


def hidden(db):
    return {r[0][len(hs.LIBRARY):] for r in db.execute(
        "SELECT key FROM meta WHERE key GLOB ?",(hs.LIBRARY+"*",))}


def visible(db,items,overrides):
    # A natively archived root may have disappeared from the index. Do not then
    # promote its handoffs or its execution steps into independent sidebar rows.
    removed=hidden(db)
    indexed={s["key"] for s in items}
    grouped=studio.group_executions(poly.decorate(db,items),{
        **overrides,**{k:{"hidden":1} for k in removed}})
    for s in grouped:
        s["library_scope"]=native.scope(s) if s["key"] in indexed else ""
    return [s for s in grouped if not any(s.get(k) in removed for k in
            ("key","derived_from","poly_parent","execution_root"))]


def public(row):
    return {k:row[k] for k in ("key","engine","title","project","state","revision",
                              "native","synced","changed","incomplete")}


def listing(db):
    rows=[json.loads(x[0]) for x in db.execute("SELECT value FROM meta WHERE key GLOB ?",(hs.LIBRARY+"*",))]
    return dict(ok=True,items=[public(r) for r in sorted(rows,key=lambda r:r.get("changed",""),reverse=True)
                               if r["state"]!="deleted"])


def idle(db,key):
    # Include work attached to the conversation, never unrelated jobs in the same directory.
    if (poly.active(db,key) or db.execute("""
        SELECT 1 FROM jobs j WHERE j.status IN ('running','queued','waiting') AND (
          j.engine||':'||j.session_id=? OR j.engine||':'||j.resolved_session_id=?
          OR EXISTS(SELECT 1 FROM poly_members m WHERE m.root=? AND m.native IN
            (j.engine||':'||j.session_id,j.engine||':'||j.resolved_session_id))
          OR EXISTS(SELECT 1 FROM studio_runs r LEFT JOIN studio_parts p ON p.run=r.id
                    WHERE r.root=? AND (p.job=j.id OR (r.task!='' AND r.task=j.task_id)))) LIMIT 1
        """,(key,)*4).fetchone()):
        raise ValueError(native.BUSY)


def save(db,row):
    db.execute("INSERT OR REPLACE INTO meta(key,value) VALUES(?,?)",
               (hs.LIBRARY+row["key"],json.dumps(row,ensure_ascii=False)))


def change(api,db,directory,p):
    if p["action"]=="list":return listing(db)
    key=p.get("key","")
    engine,sid=poly.split(key)
    if len(sid)>180 or "\0" in sid:raise ValueError(STALE)
    try:
        with hs.acquire_hub_lock(directory,engine,sid):
            return locked(api,db,p,key)
    except hs.HubLockBusyError as e:
        raise ValueError(native.BUSY) from e


def locked(api,db,p,key):
    action=p["action"]
    version=p.get("revision","")
    selected=None
    if not version:
        if action not in ("archive","trash"):raise ValueError(STALE)
        # Names, engine, type and eligibility are determined by the current server-side tree.
        candidates=api.sidebar_sessions(db,True)[0]
        selected=next((s for s in candidates if s["key"]==key),None)
        if not selected or selected["library_scope"]!=p.get("scope"):raise ValueError(STALE)
        if selected.get("live_state")=="running" or selected.get("active_job"):raise ValueError(native.BUSY)
    operation=""
    with db:
        db.execute("BEGIN IMMEDIATE")
        prior=db.execute("SELECT value FROM meta WHERE key=?",(hs.LIBRARY+key,)).fetchone()
        old=json.loads(prior[0]) if prior else None
        if old:
            if (old["state"]=="deleted" or version!=old["revision"] or p.get("scope")!=old["native"]):
                raise ValueError(STALE)
            row=old.copy()
        elif not selected or version:
            raise ValueError(STALE)
        else:
            row={k:selected[k] for k in ("key","id","engine","store","title")}
            row.update(project=selected.get("project_name") or selected["project_id"],
                       native=selected["library_scope"],synced=False,state="active")
        state=row["state"]
        target=row["native"]
        idle(db,key)
        if action=="restore":
            if row["synced"] or (row.get("incomplete") and target in ("kimi","codex")):
                operation="restore"
        elif action=="purge":
            if (state!="trash" or not target or not row.get("fingerprint") or row.get("incomplete")
                or p.get("confirm")!=key):
                raise ValueError("请在回收站核对原生会话并再次确认。")
            operation="delete"
        elif (action in ("archive","trash") and state=="active") or (action=="trash" and state=="archived"):
            row["state"]="archived" if action=="archive" else "trash"
            if target in ("codex","kimi") and not row["synced"]:operation="archive"
            if target=="agy" and action=="trash":operation="snapshot"
        elif action=="retry" and row.get("incomplete"):
            operation="snapshot" if target=="agy" else "archive"
        else:raise ValueError(STALE)
        row.update(revision=uuid.uuid4().hex,changed=hs.now_iso(),incomplete=False)
        if operation in ("archive","snapshot"):
            # Commit the receipt first so a crash after native mutation cannot orphan the archive.
            row["incomplete"]=True
            save(db,row)
        elif not operation:
            if action=="restore":db.execute("DELETE FROM meta WHERE key=?",(hs.LIBRARY+key,))
            else:save(db,row)
    if operation:
        try:
            fingerprint=native.apply(api,row,operation)
        except (ValueError,sqlite3.Error) as exc:
            # A definite preflight refusal is safe to roll back. Ambiguous native results
            # stay recoverable in the library. Never acknowledge a failed permanent delete.
            if operation in ("archive","snapshot") and str(exc) in (native.BUSY,native.CHANGED):
                with db:
                    if old:save(db,old)
                    else:db.execute("DELETE FROM meta WHERE key=?",(hs.LIBRARY+key,))
                raise
            if operation not in ("archive","snapshot"):raise
            return dict(ok=True,item=public(row),warning="仅在 Poly Hub 生效。原生同步未完成，可在归档与回收站重试。")
        with db:
            if operation=="restore":
                db.execute("DELETE FROM meta WHERE key=?",(hs.LIBRARY+key,))
            elif operation=="delete":
                # Only a tombstone remains, so synthetic rooms and children stay grouped.
                save(db,dict(state="deleted",key=key))
            else:
                row.update(fingerprint=fingerprint,synced=operation=="archive",incomplete=False,revision=uuid.uuid4().hex)
                save(db,row)
    return dict(ok=True,item=public(row))
