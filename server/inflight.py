"""Keep native sessions under their run before a CLI returns its final ID.

Correlation affects sidebar visibility only. Never use a preview as a resume
target, a membership record, or authority to operate on native history.
"""
from __future__ import annotations
from datetime import datetime
from hashlib import sha256
import json
import os
from pathlib import Path
import re
import time
from hub_store import ar
from poly_context import PREFIX

TAG=re.compile(r"^(?:(?:/skill:|[/$])[\w.-]{1,96} )?"+re.escape(PREFIX)+r"〔协作 ([0-9a-f]{16})〕")


def token(job):
    return sha256(("poly-inflight-1/"+job).encode()).hexdigest()[:16]


def mark(db,job,text):
    if job["session_id"] or not text.startswith(PREFIX):return text
    # Only Hub-generated envelopes for new orchestration sessions.
    run=db.execute("""SELECT 1 FROM studio_runs r LEFT JOIN studio_parts p ON p.run=r.id
        WHERE r.kind IN ('mention','flow','parallel') AND
          (p.job=? OR (r.task!='' AND r.task=?)) LIMIT 1""",(job["id"],job["task_id"])).fetchone()
    if not run and not db.execute("SELECT 1 FROM poly_events WHERE job=?",(job["id"],)).fetchone():return text
    return PREFIX+"〔协作 "+token(job["id"])+"〕"+text[len(PREFIX):]


def first_kimi(s,deadline=0):
    # A prompt-mode session may have only a synthetic title and no preview.
    folder=Path(s.get("session_dir") or "")
    if not folder.is_absolute() or folder.name!=s["id"]:return
    # Kimi indexes the session before writing its first turn. On a brand
    # new placeholder, allow one shared, bounded wait for the prompt. Never
    # hide an uncorrelated record on the basis of its path or creation time.
    wire=folder/"agents/main/wire.jsonl"
    while True:
        try:
            with wire.open("rb") as f:
                lines=f.read(256*1024).splitlines()[:32]
            for line in lines:
                if b'"turn.prompt"' not in line:continue
                event=json.loads(line)
                if not isinstance(event,dict) or event.get("type")!="turn.prompt":continue
                parts=event.get("input")
                if isinstance(parts,list) and parts and isinstance(parts[0],dict):
                    return TAG.match(parts[0].get("text") or "")
                return
        except (OSError,ValueError,RecursionError,TypeError):pass
        if not deadline or time.monotonic()>=deadline:return
        try:
            if abs(time.time()-(folder/"state.json").stat().st_mtime)>3:return
        except OSError:return
        time.sleep(0.04)


def first_agy(sid):
    if not re.fullmatch(r"[a-zA-Z0-9_-]{1,96}",sid):return
    folder=dict(ar.AGY_STORES).get("agy-cli")
    if not folder:return
    try:
        with (folder/"brain"/sid/".system_generated/logs/transcript.jsonl").open("rb") as f:
            event=json.loads(f.readline(64*1024))
        if not isinstance(event,dict) or event.get("type")!="USER_INPUT":return
        text=event.get("content")
        if not isinstance(text,str) or not text.startswith("<USER_REQUEST>\n"):return
        prompt,sep,_=text[len("<USER_REQUEST>\n"):].partition("\n</USER_REQUEST>")
        if sep:return prompt,ar.parse_timestamp(event.get("created_at")),bool(event.get("truncated_fields"))
    except (OSError,ValueError,RecursionError,TypeError):return


def legacy_match(first,job):
    # Older in-flight Antigravity requests have no tag. Match the original
    # request (both ends for a truncated transcript) and its actual start.
    prompt,created,truncated=first
    stamp=ar.parse_timestamp(job["started_at"])
    actual=job["prompt"]
    if not stamp or not -2<=created-stamp<=120 or not actual.startswith(PREFIX):return False
    return prompt==actual or (truncated and len(prompt)>=900 and len(actual)>len(prompt) and
        prompt.startswith(actual[:400]) and prompt.endswith(actual[-400:]))


def snapshot(db):
    return db.execute("""SELECT j.id,j.engine,j.resolved_session_id sid,j.status,j.started_at,
            CASE WHEN j.engine='agy' AND j.status='running' THEN j.prompt ELSE '' END prompt,
            r.root,r.kind,p.role,j.cwd
        FROM jobs j JOIN studio_parts p ON p.job=j.id JOIN studio_runs r ON p.run=r.id
        WHERE r.kind IN ('mention','parallel') AND j.session_id=''
          AND (j.resolved_session_id='' OR (p.role='lead' AND j.status!='done'))
        UNION ALL
        SELECT j.id,j.engine,'',j.status,j.started_at,'',r.root,r.kind,'step',j.cwd
        FROM studio_runs r JOIN jobs j ON r.task=j.task_id
        WHERE r.kind='flow' AND r.task!='' AND j.session_id='' AND j.resolved_session_id=''
        UNION ALL SELECT j.id,j.engine,j.resolved_session_id,j.status,j.started_at,
            CASE WHEN j.engine='agy' AND j.status='running' AND j.resolved_session_id=''
                      AND e.kind='say' AND e.native='' AND e.until_seq=0 THEN j.prompt ELSE '' END,
            e.root,'poly','lead',j.cwd
        FROM poly_events e JOIN jobs j ON j.id=e.job WHERE j.session_id='' AND j.status!='done'
        AND NOT EXISTS(SELECT 1 FROM studio_parts p WHERE p.job=j.id)""").fetchall()


def plain_agy_matches(raw, pending):
    # A new plain turn has no correlation tag. Require a one-to-one match
    # between the job and a complete first request in the same working tree.
    starts={}
    for r in pending:
        if r["kind"]!="poly" or r["engine"]!="agy" or r["status"]!="running" or not r["prompt"]:continue
        if not os.path.isabs(r["cwd"]) or "\0" in r["cwd"]:continue
        stamp=ar.parse_timestamp(r["started_at"])
        if stamp:starts.setdefault(os.path.realpath(r["cwd"]),[]).append((r["id"],stamp,r["prompt"]))
    if not starts:return set()
    by_job,by_session={},{}
    for s in raw:
        if s.get("store")!="agy-cli" or s["engine"]!="agy" or s.get("is_sidecar"):continue
        cwd=s.get("cwd") or s.get("workspace") or ""
        if not os.path.isabs(cwd) or "\0" in cwd:continue
        jobs=starts.get(os.path.realpath(cwd))
        if not jobs:continue
        # Index timestamps are local and rounded to minutes. Never use them
        # as evidence of a match; only skip older logs before reading.
        updated=s.get("updated")
        if isinstance(updated,str):
            try:
                if datetime.fromisoformat(updated).timestamp()+65<min(j[1] for j in jobs):continue
            except (ValueError,OverflowError,OSError):pass
        first=first_agy(s["id"])
        if not first or first[2]:continue
        key="agy:"+s["id"]
        for jid,stamp,prompt in jobs:
            if first[0]==prompt and 0<=first[1]-stamp<=30:
                by_job.setdefault(jid,set()).add(key)
                by_session.setdefault(key,set()).add(jid)
    return {key for key,ids in by_session.items() if len(ids)==1 and len(by_job[next(iter(ids))])==1}


def stale_kimi(s):
    """Kimi's append-only index can keep a placeholder after native deletion."""
    if s.get("engine")!="kimi" or s.get("store")!="kimi-code" or not s.get("session_dir"):return False
    sid=s.get("id") or ""
    if not re.fullmatch(r"session_[0-9a-f]{8}-(?:[0-9a-f]{4}-){3}[0-9a-f]{12}",sid):return False
    if s.get("preview") or s.get("title")!=sid[:16]:return False
    folder=Path(s["session_dir"])
    root=ar.KIMI_HOME/"sessions"
    if folder.name!=sid or folder.parent.parent!=root or not folder.parent.name.startswith("wd_"):return False
    try:
        folder.lstat()
    except FileNotFoundError:
        # Do not classify unavailable storage, dangling links or access errors
        # as deletion. The user's project directory may legitimately be gone.
        return root.is_dir() and not folder.parent.is_symlink()
    except OSError:pass
    return False


def sidebar(db,raw,items,overrides,rows):
    missing={"kimi:"+s["id"] for s in raw if stale_kimi(s)}
    if not rows and not missing:return items
    owners={r[0] for r in db.execute("SELECT root FROM poly_rooms")}
    by_key={s["key"]:s for s in items}
    accessible=owners|by_key.keys()
    protected=owners|set(overrides)|{r[0] for r in db.execute("SELECT native FROM poly_members")}
    protected.update(s["key"] for s in items if s.get("pinned") or s.get("alias") or s.get("fork_parent"))
    pending={}
    hidden=missing
    for row in rows:
        if row["root"] not in accessible:continue
        parent=by_key.get(row["root"])
        if parent and row["status"] in ("running","queued") and row["role"]!="planner":
            engines=parent.setdefault("execution_engines",[])
            if row["engine"] not in engines:engines.append(row["engine"])
        if row["sid"]:
            # A new Codex lead announces its thread before poly.finish links it.
            hidden.add(row["engine"]+":"+row["sid"])
        else:
            pending[row["engine"],token(row["id"])]=row
    legacy=[r for r in pending.values() if r["engine"]=="agy" and r["status"]=="running"
            and r["role"] in ("planner","delegate") and r["prompt"].startswith(PREFIX)]
    # Read a bounded first line only for plausible native records, never scan histories.
    if pending:
        hidden.update(plain_agy_matches(raw,pending.values()))
        kimi_dirs={os.path.realpath(r["cwd"]) for r in pending.values() if r["engine"]=="kimi" and r["cwd"]}
        deadline=time.monotonic()+0.45 if any(r["engine"]=="kimi" and r["status"]=="running" for r in pending.values()) else 0
        active_agy=any(r["engine"]=="agy" and r["status"]=="running" for r in pending.values())
        for s in raw:
            engine=s["engine"]
            key=engine+":"+s["id"]
            if key in protected:continue
            hints=[s.get(field) or "" for field in ("title","preview")]
            match=next((m for v in hints if (m:=TAG.match(v))),None)
            if (not match and engine=="kimi" and s.get("store")=="kimi-code"
                    and kimi_dirs and (not s.get("cwd") or s["cwd"] in kimi_dirs or os.path.realpath(s["cwd"]) in kimi_dirs)):
                match=first_kimi(s,deadline if not s.get("preview") and s.get("title")==s["id"][:16] else 0)
            if not match and s.get("store")=="agy-cli" and active_agy:
                if not any(v.startswith((PREFIX,"/plan "+PREFIX)) for v in hints) and not s.get("busy"):continue
                updated=ar.parse_timestamp(s.get("updated"))
                if updated and all(updated+65<ar.parse_timestamp(r["started_at"]) for r in pending.values() if r["engine"]=="agy"):continue
                first=first_agy(s["id"])
                if first:
                    match=TAG.match(first[0])
                    if not match and any(legacy_match(first,r) for r in legacy):hidden.add(key)
            if match and (engine,match[1]) in pending:hidden.add(key)
    return [s for s in items if s["key"] not in hidden or s["key"] in protected]
