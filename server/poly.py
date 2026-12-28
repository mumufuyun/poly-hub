"""A Poly conversation owns an ordered public timeline, never a native transcript."""
from __future__ import annotations
import hashlib,uuid,re
import dialogue
import json
import sqlite3
from pathlib import Path
import hub_store as hs
import poly_context as context
import transcript
import execution_events as execution_progress
from workflow import compact, session_links

ACTIVE=("queued","running","waiting")
CONTINUATION_MODES=("auto","reuse","new","fork")


def init_parallel(db):
    # Additive schema. A 2.4 worker has no marker and therefore keeps its
    # original reservation until it exits, even during a rolling upgrade.
    db.execute("""CREATE TABLE IF NOT EXISTS poly_leads(
        job TEXT PRIMARY KEY,phase TEXT NOT NULL)""")
    db.execute("""CREATE TABLE IF NOT EXISTS poly_turn_context(
        job TEXT PRIMARY KEY, skipped TEXT NOT NULL, notes TEXT NOT NULL,
        dependency INTEGER NOT NULL DEFAULT 0, delivered TEXT NOT NULL DEFAULT '[]')""")
    db.execute("""CREATE TABLE IF NOT EXISTS poly_reply_links(
        job TEXT PRIMARY KEY, reply_to TEXT NOT NULL, anchor_seq INTEGER NOT NULL)""")
    # A late @ summary can become the last write on a native thread without
    # being the last visible question. Update this pointer on actual writes.
    db.execute("""CREATE TABLE IF NOT EXISTS poly_native_heads(
        root TEXT NOT NULL,native TEXT NOT NULL,seq INTEGER NOT NULL,
        PRIMARY KEY(root,native))""")
    # A private @ delegate, cancellation or failed write can also move the
    # native head. Invalidate it in the completion transaction, even when the
    # job has no public event. finish() restores a known public head on success.
    db.execute("""CREATE TRIGGER IF NOT EXISTS poly_invalidate_head AFTER UPDATE OF status ON jobs
        WHEN old.status IN ('queued','running','waiting') AND new.status IN ('done','failed','cancelled')
         AND (new.session_id!='' OR new.resolved_session_id!='')
        BEGIN
            INSERT OR REPLACE INTO poly_native_heads(root,native,seq)
                SELECT root,native,0 FROM poly_members WHERE native IN (
                    new.engine||':'||new.session_id,new.engine||':'||new.resolved_session_id)
                OR (new.engine='agy' AND native IN (
                    SELECT source_key FROM session_bridges WHERE target_engine='agy'
                       AND target_session_id IN (new.session_id,new.resolved_session_id)
                    UNION SELECT 'agy:'||target_session_id FROM session_bridges WHERE target_engine='agy'
                       AND source_key IN ('agy:'||new.session_id,'agy:'||new.resolved_session_id)));
        END""")
    db.execute("""CREATE TABLE IF NOT EXISTS poly_gaps(
        root TEXT NOT NULL,native TEXT NOT NULL,seq INTEGER NOT NULL,
        PRIMARY KEY(root,native,seq))""")


def coordinating(db,jid):
    return db.execute("SELECT 1 FROM poly_leads WHERE job=? AND phase!='summary'",(jid,)).fetchone() is not None


def session_busy(db,engine,sid,exclude=""):
    """The physical writer for this native thread. Call under BEGIN IMMEDIATE before reserving."""
    if not sid:return None
    aliases={sid}
    if engine=="agy":
        # A desktop chat and its backing CLI thread use the same write slot.
        aliases.update(row[0] for row in db.execute("""SELECT target_session_id FROM session_bridges
                WHERE source_key=? AND target_engine='agy' AND target_session_id!=''""",("agy:"+sid,)))
        for target in tuple(aliases):
            aliases.update(row[0][4:] for row in db.execute("""SELECT source_key FROM session_bridges
                WHERE target_engine='agy' AND target_session_id=? AND source_key LIKE 'agy:%'""",(target,)))
    ids=tuple(aliases)
    fields=",".join("?" for _ in ids)
    return db.execute(f"""SELECT j.* FROM jobs j WHERE j.engine=? AND j.id!=?
            AND j.status IN ('queued','running','waiting')
            AND (j.session_id IN ({fields}) OR j.resolved_session_id IN ({fields}))
            AND NOT EXISTS(SELECT 1 FROM poly_leads l WHERE l.job=j.id AND l.phase!='summary')
            ORDER BY j.rowid LIMIT 1""",(engine,exclude,*ids,*ids)).fetchone()


def virtual(key):
    return bool(key and key.partition(":")[2].startswith("poly-") and len(key.partition(":")[2])==37)


def split(key):
    engine,sep,sid=key.partition(":")
    if not sep or not sid or engine not in ("agy","codex","kimi","deepseek"):
        raise ValueError("会话标识无效")
    return engine,sid


def room(db,root):
    return db.execute("SELECT * FROM poly_rooms WHERE root=?",(root,)).fetchone()


def member(db,key):
    return db.execute("SELECT * FROM poly_members WHERE native=?",(key,)).fetchone()


def participants(db,root):
    return db.execute("SELECT * FROM poly_members WHERE root=? ORDER BY rowid",(root,)).fetchall()


def assert_available(db,key,root):
    hs.assert_visible(db,key)
    m=member(db,key)
    if m and m["root"]!=root:
        raise ValueError("此原生会话已属于其他主会话，请选择新会话")
    if db.execute("SELECT 1 FROM session_overrides WHERE session_key=? AND hidden=1",(key,)).fetchone():
        raise ValueError("该原生会话已隐藏")
    if key.startswith("agy:") and db.execute("SELECT 1 FROM poly_internal WHERE sid=?",(split(key)[1],)).fetchone():
        raise ValueError("不能使用后台摘要会话")


def _continuation_target(db, root, engine, target, mode):
    """Resolve an unambiguous native session for the next Poly turn."""
    mode=(mode or "auto").strip().lower()
    if mode not in CONTINUATION_MODES:
        raise ValueError("无效的会话模式，请选择继续、新建或 Fork")
    target=(target or "").strip()
    if target and split(target)[0]!=engine:
        raise ValueError("目标助手已变化")
    if mode=="new":
        if target:
            raise ValueError("新建模式不能指定已有原生会话")
        return "",mode
    if target:
        return target,mode
    if not root or virtual(root):
        return "",mode
    candidates=[]
    for row in participants(db,root):
        key=row["native"]
        if virtual(key) or split(key)[0]!=engine:
            continue
        try:
            assert_available(db,key,root)
        except ValueError:
            continue
        # Occupancy affects *when* we deliver, never *where*. The queue
        # must see the user's original destination, even when it is busy.
        candidates.append(key)
    if mode in ("reuse","fork"):
        if not candidates:
            raise ValueError("当前主会话没有可续用的原生会话，请改为新建")
        if len(candidates)>1:
            raise ValueError("当前助手有多条原生会话，请选择目标会话")
        return candidates[0],mode
    owner=db.execute("SELECT owner FROM poly_rooms WHERE root=?",(root,)).fetchone()
    owner_key=owner[0] if owner else ""
    if owner_key in candidates and split(owner_key)[0]==engine:
        return owner_key,mode
    if len(candidates)==1:
        return candidates[0],mode
    return "",mode


def snapshot(api,db,key):
    eng,sid=split(key)
    item=api.exact_session(eng,sid,db)
    if not item:return None
    if item.get("is_sidecar") or item.get("session_kind")=="feishu" or (
            eng=="agy" and (item.get("title","") or "").startswith(context.MARK)):
        raise ValueError("托管会话不能加入共享对话")
    turns=transcript.read_page(item,60)[0]
    pairs=[]
    for t in turns:
        if t.get("phase")=="commentary":continue
        text=transcript.clean(t["text"],t["role"])
        if not text:continue
        if t["role"]=="user":pairs.append([text,""])
        elif pairs:pairs[-1][1]=text
    return item,pairs


def signatures(pairs):
    return [hashlib.sha256(json.dumps(p,ensure_ascii=False).encode()).hexdigest() for p in pairs]


def steered_echo(db,root,key,prompt,reply):
    # Some native transcripts store a second user entry for live input. Their
    # final answer then appears paired with that entry, not the initial text.
    # Match only an acknowledged correction AND the completed response.
    rows=db.execute("""SELECT e.seq,e.job,e.prompt,e.reply FROM poly_events e
        WHERE e.root=? AND e.native=? AND e.echoed=0 AND e.status='done'
        AND EXISTS(SELECT 1 FROM steer_receipts x WHERE x.job_id=e.job AND x.status='accepted')
        ORDER BY e.seq""",(root,key))
    for row in rows:
        if not reply_matches(split(key)[0],reply,row["reply"]):continue
        extra=[transcript.clean(r[0],"user") for r in db.execute("""SELECT prompt FROM steer_receipts
            WHERE job_id=? AND status='accepted' ORDER BY rowid""",(row["job"],))]
        if extra and (prompt==extra[-1] or prompt=="\n".join([row["prompt"].strip(),*extra])):
            return row


def append_native(db,root,key,pairs,kind="native"):
    for prompt,reply in pairs:
        if dialogue.is_control(reply):continue
        # The worker and the native client both expose a Hub turn. Match just
        # one unconsumed echo, so a later identical user request remains valid.
        echo=db.execute("""SELECT seq FROM poly_events WHERE root=? AND native=? AND job IS NOT NULL
            AND echoed=0 AND status='done' AND trim(prompt,?) IN (?,?) ORDER BY seq LIMIT 1""",
                (root,key," \t\r\n\v\f\u00a0\u3000",prompt,
                prompt[6:] if key.startswith("agy:") and prompt.startswith("/plan ") else prompt)).fetchone()
        if not echo:
            echo=db.execute("""SELECT seq FROM poly_events JOIN poly_receipts USING(job) WHERE root=? AND native=?
                    AND echoed=0 AND status='done' AND poly_receipts.prompt=? AND poly_receipts.reply=? LIMIT 1""",
                    (root,key,hashlib.sha256(prompt.encode()).hexdigest(),hashlib.sha256(reply.encode()).hexdigest())).fetchone()
        if not echo:
            echo=steered_echo(db,root,key,prompt,reply)
        if echo:
            db.execute("UPDATE poly_events SET echoed=1 WHERE seq=?", (echo[0],))
            continue
        q=db.execute("""INSERT INTO poly_events(root,native,engine,kind,prompt,reply,stamp)
                      VALUES(?,?,?,?,?,?,?)""",(root,key,split(key)[0],kind,prompt,reply,hs.now_iso()))
        db.execute("INSERT OR REPLACE INTO poly_native_heads VALUES(?,?,?)",(root,key,q.lastrowid))
        dialogue.index(db,root,q.lastrowid,prompt+"\n"+reply,"原生会话")


def sync_busy(db,key):
    eng,sid=split(key)
    if session_busy(db,eng,sid):return True
    # A delegate's private turn is confirmed and consumed by link_step()
    # immediately after completion. Never race that receipt or re-import
    # the task body as an ordinary user request in another worker.
    return db.execute("""SELECT 1 FROM jobs j JOIN studio_parts p ON p.job=j.id
        JOIN studio_parts l ON l.run=p.run AND l.role='lead'
        JOIN jobs a ON a.id=l.job AND a.status IN ('queued','running','waiting')
        WHERE p.role='delegate' AND j.engine=? AND (j.session_id=? OR j.resolved_session_id=?) LIMIT 1""",
        (eng,sid,sid)).fetchone() is not None


def sync(api,db,root,*,unavailable=None):
    """Read native histories outside the writer lock. Compare the old cursor before appending."""
    missing=[]
    for m in participants(db,root):
        key=m["native"]
        if virtual(key) or sync_busy(db,key):continue
        try:
            assert_available(db,key,root)
            shot=snapshot(api,db,key)
        except (OSError,ValueError,sqlite3.Error,getattr(hs.ar,"AgyIndexUnavailable",OSError)):
            # A native index outage must not mask a completed Hub turn.
            shot=None
        if not shot:
            missing.append(key)
            continue
        # Retain readable history for archived threads without offering them for reuse.
        if unavailable is not None and shot[0].get("archived"):
            unavailable.add(key)
        pairs=[p for p in shot[1] if p[1]]
        new=signatures(pairs)
        old=json.loads(m["cursor"])
        if old and not new:
            missing.append(key)
            continue
        if not new or old==new:continue
        # A rolling reader may drop its first several turns between polls.
        match=next((n for n in range(min(len(old),len(new)),0,-1) if old[-n:]==new[:n]),0)
        if not match and old:
            # A growing byte budget or an edited answer can produce a larger prefix.
            positions=[i for i,value in enumerate(new) if value==old[-1]]
            if positions:match=positions[-1]+1
            else:
                # Never import pre-link history when a native log cannot be aligned.
                if m["linked"]:
                    missing.append(key)
                    continue
                common=0
                while common<min(len(old),len(new)) and old[common]==new[common]:common+=1
                match=common
        with db:
            db.execute("BEGIN IMMEDIATE")
            fresh=member(db,key)
            if not fresh or fresh["cursor"]!=m["cursor"] or sync_busy(db,key):continue
            db.execute("UPDATE poly_members SET cursor=? WHERE native=?",(json.dumps(new),key))
            before=db.execute("SELECT max(seq) FROM poly_events WHERE root=?",(root,)).fetchone()[0]
            append_native(db,root,key,pairs[match:])
            after=db.execute("SELECT max(seq) FROM poly_events WHERE root=?",(root,)).fetchone()[0]
            if after!=before:
                db.execute("UPDATE poly_rooms SET updated=? WHERE root=?",(hs.now_iso(),root))
    return missing


def active(db,root):
    return db.execute("""SELECT j.* FROM poly_events e JOIN jobs j ON e.job=j.id
            WHERE e.root=? AND j.status IN ('queued','running','waiting') ORDER BY (j.status='waiting') DESC,e.seq DESC LIMIT 1""",(root,)).fetchone()


def finish(db,jid,*,hub_only=False):
    """Runs inside the job finalization transaction. Only successful sends advance receipts."""
    e=db.execute("SELECT * FROM poly_events WHERE job=?",(jid,)).fetchone()
    if not e or e["status"] not in ACTIVE:return
    job=db.execute("SELECT * FROM jobs WHERE id=?",(jid,)).fetchone()
    if not job or job["status"] in ACTIVE:return
    root=e["root"]
    # An internal read-only summary belongs to the Hub turn only. The next
    # native send must still receive it, so do not acknowledge a native write.
    key="" if hub_only else e["native"]
    engine=e["engine"]
    status=job["status"]
    if status=="done" and not hub_only:
        sid=job["resolved_session_id"] or job["session_id"]
        if sid and not key:
            key=engine+":"+sid
        if key and member(db,key) and member(db,key)["root"]!=root:
            # A native adapter can return an unexpected session. Never adopt it.
            key=""
        if key:
            db.execute("""INSERT OR IGNORE INTO poly_members(native,root,label,linked,cursor)
                 VALUES(?,?,?,?,?)""",(key,root,e["prompt"][:60],0,"[]"))
            db.execute("INSERT OR REPLACE INTO poly_native_heads VALUES(?,?,?)",(root,key,e["seq"]))
            context.acknowledge(db,e,key)
            db.execute("""UPDATE poly_members SET ack=max(ack,?),
                last_main=CASE WHEN ?='say' THEN max(last_main,?) ELSE last_main END WHERE native=? AND root=?""",
                (e["until_seq"],e["kind"],e["seq"],key,root))
            if virtual(root) and key!=root:
                db.execute("DELETE FROM poly_members WHERE root=? AND native=?",(root,root))
            if e["kind"]=="say":
                # The most recent successful user turn owns the conversation.
                # A slow earlier summary cannot steal it back by finishing last.
                db.execute("""UPDATE poly_rooms SET owner=? WHERE root=? AND NOT EXISTS(
                    SELECT 1 FROM poly_members WHERE root=? AND last_main>?)""",
                    (key,root,root,e["seq"]))
    if status=="cancelled" and not key and job["resolved_session_id"] and not hub_only:
        candidate=engine+":"+job["resolved_session_id"]
        linked=member(db,candidate)
        if (not linked or linked["root"]==root) and not coordinating(db,jid):
            db.execute("""INSERT OR IGNORE INTO poly_members(native,root,label,linked,cursor)
                           VALUES(?,?,?,?,?)""",(candidate,root,e["prompt"][:60],0,"[]"))
            key=candidate
    text=job["output"] if status=="done" else job["error"]
    if status=="failed" and job["output"] and job["error"].startswith("交付待核实"):
        text+="\n\n"+job["output"]
    if status!="done" or key:
        db.execute("""DELETE FROM poly_gaps WHERE root=? AND seq=? AND (native=? OR ?!='done')""",
                   (root,e["seq"],key,status))
    if status=="done":dialogue.index(db,root,e["seq"],text,engine)
    else:db.execute("UPDATE poly_requests SET state='cancelled',result='步骤已结束' WHERE lead=? AND state='open'",(jid,))
    db.execute("UPDATE poly_events SET status=?,native=?,reply=? WHERE seq=?",(status,key,text,e["seq"]))
    db.execute("UPDATE poly_rooms SET updated=? WHERE root=?",(hs.now_iso(),root))


def settle(db):
    rows=db.execute("""SELECT e.job FROM poly_events e JOIN jobs j ON j.id=e.job
        WHERE e.status IN ('running','queued','waiting') AND j.status NOT IN ('running','queued','waiting')""").fetchall()
    if rows:
        with db:
            db.execute("BEGIN IMMEDIATE")
            for r in rows:finish(db,r[0])


def meta(db,r):
    identity=db.execute("SELECT conversation FROM poly_identity WHERE root=?",(r["root"],)).fetchone()
    pending=dialogue.cards(db,r["root"],True)
    return dict(reply_version=1,extra_dirs=inherited_dirs(db,r["root"],r["project"],r["cwd"]),conversation_id=identity[0] if identity else "",requests=pending,pending=len(pending),root=r["root"],owner=r["owner"],version=r["version"],members=[
        dict(key=m["native"],engine=split(m["native"])[0],label=m["label"],
             step=m["last_main"]<0,last=m["last_main"],ack=m["ack"],linked=bool(m["linked"])) for m in participants(db,r["root"]) if not virtual(m["native"])])


def reply_matches(engine,observed,output):
    """An Antigravity transcript can retain byte-counted bookends of a full CLI reply."""
    if not output or not observed:return False
    if observed==output:return True
    if engine!="agy":return False
    markers=list(re.finditer(r"\n<truncated ([1-9][0-9]{0,9}) bytes>\n",observed))
    if len(markers)!=1:return False
    cut=markers[0]
    left,right=observed[:cut.start()],observed[cut.end():]
    if not (output.startswith(left) and output.endswith(right)):return False
    a,b=len(left.encode()),len(right.encode())
    return min(a,b)>=1024 and a+b+int(cut[1])==len(output.encode())


def step_receipt(db,scope,sid):
    return db.execute("""SELECT j.output,j.session_id,r.context,p.position,j.id
        FROM jobs j JOIN studio_parts p ON p.job=j.id AND p.role='delegate'
        JOIN studio_runs r ON r.id=p.run AND r.kind='mention'
        JOIN studio_parts l ON l.run=r.id AND l.role='lead' AND l.position=0
        JOIN poly_events e ON e.job=l.job AND e.root=r.root
        WHERE j.id=? AND l.job=? AND r.root=? AND p.position=? AND j.engine=?
          AND j.status='done' AND j.resolved_session_id=?""",
        (scope["job"],scope["lead"],scope["root"],scope["step"],scope["engine"],sid)).fetchone()


def link_step(db,scope,sid,output):
    """Validate a completed @ receipt and index its native thread, without importing the step."""
    if not scope or not scope["step"] or not sid or not output:return False
    root=scope["root"]
    key=scope["engine"]+":"+sid
    try:
        import bridge
        receipt=step_receipt(db,scope,sid)
        if not receipt or receipt["output"]!=output or receipt["session_id"] not in ("",sid):return False
        found=snapshot(bridge,db,key)
        if not found or found[0].get("archived"):return False
        pairs=[pair for pair in found[1] if pair[1]]
        if not pairs or not reply_matches(scope["engine"],pairs[-1][1],output):return False
        cursor=signatures(pairs)
        with db:
            db.execute("BEGIN IMMEDIATE")
            assert_available(db,key,root)
            assert_available(db,root,root)
            if not room(db,root) or not step_receipt(db,scope,sid):return False
            existing=member(db,key)
            if existing:
                if existing["root"]!=root or receipt["session_id"]!=sid:return False
                # Consume the private delegation only. Never overwrite pending native turns.
                old=json.loads(existing["cursor"])
                if old==cursor:return True
                if (old and (len(cursor)<2 or old[-1]!=cursor[-2])) or (not old and len(cursor)>1):return False
                db.execute("UPDATE poly_members SET cursor=? WHERE native=? AND root=?",
                           (json.dumps(cursor),key,root))
                return True
            if room(db,key) or receipt["session_id"]:return False
            if db.execute("""SELECT 1 FROM jobs j JOIN studio_parts p ON p.job=j.id
                JOIN studio_runs r ON r.id=p.run WHERE j.engine=? AND j.resolved_session_id=?
                AND r.root!=?""",(scope["engine"],sid,root)).fetchone():return False
            steps=json.loads(receipt["context"]).get("steps",[])
            task=steps[scope["step"]-1]["task"] if len(steps)>=scope["step"] else ""
            label=" ".join(task.split())[:56] or "第 "+str(scope["step"])+" 步"
            db.execute("""INSERT INTO poly_members(native,root,label,linked,cursor,last_main)
                  VALUES(?,?,?,1,?,-1)""",(key,root,label,json.dumps(cursor)))
            return True
    except (ValueError,OSError,sqlite3.Error,getattr(hs.ar,"AgyIndexUnavailable",OSError)):
        return False


def display_time(value):
    # Native summaries are Shanghai wall time, whereas Poly stores ISO instants.
    if isinstance(value,str) and len(value)==16 and value[10]==" ":
        value += "+08:00"
    return hs.ar.parse_timestamp(value)


def decorate(db,items):
    """Keep the original sidebar key and position. Group native sessions below it while keeping unrelated pins accessible."""
    settle(db)
    rooms=db.execute("SELECT * FROM poly_rooms").fetchall()
    ignored={r[0] for r in db.execute("SELECT sid FROM poly_internal")}
    items=[s for s in items if not (s["engine"]=="agy" and s["id"] in ignored)]
    plans={r[0] for r in db.execute("""SELECT j.engine||':'||j.resolved_session_id FROM jobs j
          JOIN studio_parts p ON p.job=j.id WHERE p.role IN ('planner','internal_summary') AND j.resolved_session_id!=''""")}
    items=[s for s in items if s["key"] not in plans]
    bykey={s["key"]:s for s in items}
    children=set()
    for r in rooms:
        key=r["root"]
        info=meta(db,r)
        root=bykey.get(key)
        if not root:
            if db.execute("SELECT 1 FROM session_overrides WHERE session_key=? AND hidden=1",(key,)).fetchone():
                continue
            eng,sid=split(key)
            root=dict(key=key,id=sid,short_id=sid[:8],engine=eng,title=r["title"],cwd=r["cwd"],store=eng,
                      project_id=r["project"],session_kind="interactive",is_sidecar=False,pinned=False,
                      preview="",model="",live_state="idle",is_active=False,kind_badge="",updated_epoch=0)
            items.append(root)
        if virtual(key):
            override=db.execute("SELECT * FROM session_preferences WHERE session_key=?",(key,)).fetchone()
            if override:
                data=dict(override)
                root["pinned"]=bool(data.get("pinned"))
                if data.get("alias"):root["title"]=root["alias"]=data["alias"]
        root["poly"]=info
        root["project_id"]=r["project"]
        updated=r["updated"]
        for m in info["members"]:
            # Reuse the live state already computed before nesting the native rows.
            child=bykey.get(m["key"],{})
            if child.get("live_state")=="running" or session_busy(db,*split(m["key"])):
                root.setdefault("busy_natives",[]).append(m["key"])
            if m["key"]!=key:
                child=bykey.get(m["key"])
                children.add(m["key"])
                if child:
                    child["poly_parent"]=key
                    # Keep aliases searchable after nesting the linked session.
                    if child.get("alias"):m["label"]=child["alias"]
                    if child.get("is_active"):root["is_active"]=True
                    if display_time(child.get("updated"))>display_time(updated):
                        updated=child["updated"]
        ts=display_time(updated)
        if ts>root["updated_epoch"]:
            root.update(updated=updated,updated_epoch=ts)
        if hs.ar.parse_timestamp(hs.now_iso())-ts<172800:root["is_active"]=True
        j=active(db,key)
        if j:
            root.update(is_active=True,live_state="running" if j["status"]!="waiting" else "attention",
                        live_detail="等你处理" if j["status"]=="waiting" else "执行中")
    return [s for s in items if s["key"] not in children]


def detail(api,db,p):
    hs.reconcile_stale_jobs(db)
    settle(db)
    root=p["root"]
    if not room(db,root):raise ValueError("主会话已变化，请刷新")
    assert_available(db,root,root)
    unavailable=set()
    missing=sync(api,db,root,unavailable=unavailable)
    limit=min(200,max(12,int(p.get("limit",36))))
    with db:
        db.execute("BEGIN")
        r=room(db,root)
        info=meta(db,r)
        for m in info["members"]:
            if m["key"] in unavailable:m["unavailable"]=True
        import studio
        info["requests"]=dialogue.cards(db,root)
        info["assets"]=dialogue.assets(db,root)
        excluded={a[0] for a in db.execute("SELECT seq FROM poly_excluded WHERE root=?",(root,))}
        info["studio"]=studio.overview(db,root,r["project"])
        events=db.execute("""SELECT e.*,j.task_id,j.status AS live,j.stop_state,j.model,j.reasoning_effort,j.native_json,
                     j.engine AS job_engine,j.session_id AS job_session_id,j.resolved_session_id AS job_resolved_session_id,
                     j.started_at AS job_started_at,j.created_at AS job_created_at,
                     l.reply_to,l.anchor_seq,f.id AS fork_job_id, f.status AS fork_status
              FROM poly_events e LEFT JOIN jobs j ON e.job=j.id
              LEFT JOIN poly_reply_links l ON l.job=e.job
              LEFT JOIN jobs f ON f.fork_from_job=j.id AND f.fork_from_job!=''
              WHERE e.root=? ORDER BY e.seq DESC LIMIT ?""",
              (root,limit+1)).fetchall()
        import mentions
        listing=[]
        total=0
        for row in events[:limit]:
            item=dict(row,excluded=row["seq"] in excluded)
            item["status"]=item.pop("live") or item["status"]
            refs=item.pop("reply_to")
            anchor=item.pop("anchor_seq")
            if anchor:
                item.update(anchor_seq=anchor,anchor_used=item["context_mode"]=="anchor")
            elif refs:
                item["reply_to"]=json.loads(refs)
            # Keep the control-plane event separate from its execution-plane
            # session. The UI can open the native transcript on demand without
            # pretending that the summarized Poly reply is the full trace.
            if item.get("native") or item.get("job"):
                item["execution"]={"engine":item.get("engine"),"session":item.get("native"),
                                   "job":item.get("job"),"status":item.get("status"),
                                   "trace_available":True}
            if not listing and item["status"]=="cancelled" and dialogue.stopped_before_delivery(db,root,item["job"]):
                item["can_continue"]=True
            native=item.pop("native_json",None)
            if native and item["status"]=="running" and json.loads(native).get("phase") not in ("input","answered"):
                state=json.loads(native)
                if state.get("phase")=="active":item["stop_state"]="external"
                item["native_delivery"]={k:state[k] for k in ("phase","reason","token","waiting") if k in state}
            total+=len(item["prompt"])+len(item["reply"])
            if total>400000 and listing:break
            if item.get("job"):
                progress=mentions.progress(db,item["job"])
                if progress:
                    item["coordination"]=progress
                    item["coordinating"]=item["status"] in ACTIVE and coordinating(db,item["job"])
                # The newest Poly event carries a public, job-scoped projection
                # of native transport events. Older rows keep the compact
                # control-plane record so a long conversation stays readable.
                if not listing:
                    live_trace=[]
                    native_key=item.get("native") or ""
                    if not native_key:
                        live_engine=item.get("job_engine") or item.get("engine") or ""
                        live_sid=item.get("job_resolved_session_id") or item.get("job_session_id") or ""
                        native_key=f"{live_engine}:{live_sid}" if live_engine and live_sid else ""
                    if (":" in native_key and native_key not in missing and native_key not in unavailable
                            and not db.execute("SELECT 1 FROM execution_events WHERE job=? LIMIT 1",(item["job"],)).fetchone()):
                        try:
                            live_engine,live_sid=native_key.split(":",1)
                            native_view=api.exact_session(live_engine,live_sid,db)
                            if native_view:
                                live_trace=transcript.trace_page(native_view)[0]
                        except (OSError,ValueError,sqlite3.Error,TypeError,KeyError,getattr(hs.ar,"AgyIndexUnavailable",OSError)):
                            live_trace=[]
                    item["live_execution"]=execution_progress.snapshot(
                        db, item["job"], engine=item.get("job_engine") or item.get("engine") or "",
                        status=item.get("status") or "",
                        started_at=item.get("job_started_at") or item.get("job_created_at") or "",
                        trace=live_trace)
            for key in ("job_engine","job_session_id","job_resolved_session_id","job_started_at","job_created_at"):
                item.pop(key,None)
            listing.append(item)
        context.add_reply_previews(db,root,listing)
        # Keep workflow navigation on the shared timeline. Only pass stage
        # pointers, never copy step instructions or results into shared context.
        routes={}
        grouped={}
        for m in info["members"]:
            engine,sid=split(m["key"])
            grouped.setdefault(engine,[]).append(sid)
        for engine,ids in grouped.items():
            for link in session_links(db,engine,ids[0],ids[1:]):
                if link["project_id"]==r["project"] and len(link.get("route",{}).get("steps",()))>1:
                    routes[link["id"]]=link
        info["task_links"]=sorted(routes.values(),key=lambda t:0 if t["status"]=="running" else 1)
        info.update(events=listing[::-1],more=len(events)>len(listing),missing=missing)
    # The send version alone does not cover an @ step, changed membership,
    # or a linked workflow. Compare the complete visible snapshot after
    # access checks and sync. Keep no transcript cache across requests.
    encoded = json.dumps([limit, info], ensure_ascii=False, separators=(",", ":"))
    revision = hashlib.sha256(encoded.encode("utf-8")).hexdigest()
    if p.get("known_revision") == revision:
        return dict(ok=True, root=root, revision=revision, unchanged=True)
    return dict(ok=True, poly=info, revision=revision)


def record(db,jid,spec):
    """Append one independent public turn within spawn_job's transaction."""
    if not spec:return
    root=spec["root"]
    r=room(db,root)
    if (r and r["version"]!=spec["version"]) or (not r and spec["version"]):
        raise ValueError("此对话已在另一个窗口推进，请刷新后再发送")
    assert_available(db,root,root)
    refs,anchor=context.validate_replies(db,root,spec)
    key=spec["target"]
    if key:assert_available(db,key,root)
    if not r:
        s=spec["source"]
        db.execute("INSERT INTO poly_rooms VALUES(?,?,?,?,?,0,?)",
                   (root,s["project_id"],s["title"],s["cwd"],root,hs.now_iso()))
        if not virtual(root):
            db.execute("INSERT INTO poly_members(native,root,label,cursor) VALUES(?,?,?,?)",
                       (root,root,s["title"],json.dumps(signatures(spec["initial"]))))
        append_native(db,root,root,spec["initial"],"origin")
    if key and not member(db,key):
        # Existing independent clients are opt-in. Mark the entire previous log as already seen.
        db.execute("INSERT INTO poly_members(native,root,label,linked,cursor) VALUES(?,?,?,1,?)",
                   (key,root,spec["title"],json.dumps(signatures(spec["prior"]))))
    until=db.execute("SELECT coalesce(max(seq),0) FROM poly_events WHERE root=?",(root,)).fetchone()[0]
    if spec["kind"]=="native" or not spec.get("include",True):until=0
    db.execute("""INSERT INTO poly_events(root,native,engine,kind,prompt,stamp,job,status,until_seq,context_mode,continuation_mode)
          VALUES(?,?,?,?,?,?,?,?,?,?,?)""",(root,key,spec["engine"],spec["kind"],spec["prompt"],hs.now_iso(),jid,
          "queued",until,spec.get("context_mode",""),spec.get("continuation_mode","auto")))
    seq=db.execute("SELECT seq FROM poly_events WHERE job=?",(jid,)).fetchone()[0]
    dialogue.index(db,root,seq,spec["prompt"],"用户")
    if refs or anchor:
        db.execute("INSERT INTO poly_reply_links VALUES(?,?,?)",(jid,json.dumps(refs),anchor))
    if spec["kind"]!="native" and spec.get("include",True):
        dep=context.freeze(db,root,jid,until,spec.get("after_job",""))
        selected=set(refs or ([anchor] if anchor else []))
        if selected and dep:selected.add(dep)
        assets=assets_for_send(db,root,until,selected)
        db.execute("INSERT OR IGNORE INTO poly_inputs VALUES(?,?)",(jid,json.dumps(assets,ensure_ascii=False)))
    db.execute("UPDATE poly_rooms SET version=version+1,updated=? WHERE root=?",(hs.now_iso(),root))


def assets_for_send(db,root,until,selected=None):
    unfinished={r[0] for r in db.execute("SELECT seq FROM poly_events WHERE root=? AND seq<=? AND status!='done'",(root,until))}
    return [a for a in dialogue.assets(db,root) if not a["excluded"] and a["seq"]<=until and a["seq"] not in unfinished
            and (not selected or a["seq"] in selected)][:20]


def inherited_dirs(db,root,project,cwd,sid="",engine=""):
    """Reuse explicit roots only in their original conversation and project."""
    if not cwd or not root:return []
    row=db.execute("""SELECT j.extra_dirs_json FROM jobs j JOIN poly_events e ON e.job=j.id
        WHERE e.root=? AND j.project_id=? AND j.cwd=? AND j.status='done'
        ORDER BY (j.engine=? AND (j.session_id=? OR j.resolved_session_id=?)) DESC,e.seq DESC LIMIT 1""",
        (root,project,str(cwd),engine,sid,sid)).fetchone()
    return json.loads(row[0] or "[]") if row else []


def create(api,db,directory,p):
    engine=api.normalize(p.get("engine") or "agy")
    if engine not in api.ENGINES:raise ValueError("请选择助手")
    pid=p.get("project_id") or "inbox"
    text=p["prompt"]
    if not text.strip():raise ValueError("请填写任务指令")
    idem=(p.get("idempotency_key") or "").strip()
    key=engine+":poly-"+(hashlib.sha256(idem.encode()).hexdigest()[:32] if idem else uuid.uuid4().hex)
    spec=dict(root=key,kind="say",engine=engine,target="",prompt=text,version=0,initial=[],new_room=True,
              continuation_mode="new",
              source=dict(project_id=pid,title=text.strip().splitlines()[0][:60]))
    response=api.spawn_job(db,directory,engine=engine,project_id=pid,prompt=text,cwd=p.get("cwd",""),
        extra_dirs=p.get("extra_dirs"),model=p.get("model",""),reasoning_effort=p.get("reasoning_effort",""),
        continuation_mode="new",poly_spec=spec,skills=p.get("skills"),permission_mode=p.get("permission_mode",""),
        idempotency_key=idem)
    if response.get("job"):
        # A deduplicated retry must return the original room, even when the
        # caller recomputed its local root from a request token.
        job=response["job"]
        job_id=job.get("id") if isinstance(job,dict) else job if isinstance(job,str) else ""
        event=db.execute("SELECT root FROM poly_events WHERE job=?",(job_id,)).fetchone() if job_id else None
        key=event[0] if event else key
        response.update(root=key,room=meta(db,room(db,key)))
    return response


def send(api,db,directory,p):
    hs.reconcile_stale_jobs(db)
    settle(db)
    root=p["root"]
    engine=p["engine"]
    mode=(p.get("continuation_mode") or "auto").strip().lower()
    target,mode=_continuation_target(db,root,engine,p.get("target",""),mode)
    text=p["prompt"]
    if not text.strip() or engine not in api.ENGINES or p["kind"] not in ("native","say","call"):
        raise ValueError("请检查助手和指令")
    if target and split(target)[0]!=engine:raise ValueError("目标助手已变化")
    assert_available(db,root,root)
    r=room(db,root)
    if (r["version"] if r else 0)!=p["version"]:
        raise ValueError("此会话已有新进展，请刷新后再发送")
    spec=context.pin_legacy_reply(db,root,dict(p,prompt=text,target=target,continuation_mode=mode),target)
    context.validate_replies(db,root,spec)
    if p["kind"]=="native":spec["include"]=False
    if r:
        pid,cwd=r["project"],r["cwd"]
        sync(api,db,root)
    else:
        shot=snapshot(api,db,root)
        if not shot:raise ValueError("无法读取当前会话")
        source=api.enrich_sessions(db,[shot[0]],api.load_projects(db),api.load_overrides(db))
        if not source:raise ValueError("当前会话不可用")
        s=source[0]
        pid,cwd=s["project_id"],s["cwd"]
        spec.update(source=s,initial=[pair for pair in shot[1] if pair[1]])
    if pid!=p["project_id"]:raise ValueError("所属项目已变动，请刷新")
    if p["kind"]=="native" and not (target and member(db,target)):
        raise ValueError("原生会话未关联")
    sid=""
    if target:
        assert_available(db,target,root)
        sid=split(target)[1]
        if member(db,target) or target==root:
            dest=api.exact_session(engine,sid,db)
            if not dest:raise ValueError("原生会话暂不可用，请改选新会话")
            if p["kind"]=="native" and dest.get("cwd"):cwd=dest["cwd"]
            latest=db.execute("""SELECT cwd FROM jobs WHERE project_id=? AND engine=? AND (session_id=? OR resolved_session_id=?)
                    AND status='done' ORDER BY rowid DESC LIMIT 1""",(pid,engine,sid,sid)).fetchone()
            if latest and latest[0]:cwd=latest[0]
        else:
            cwd=api.target_session(db,engine,sid,pid)
            shot=snapshot(api,db,target)
            if not shot:raise ValueError("原生会话暂不可用，请改选新会话")
            item,pairs=shot
            spec.update(title=(item.get("title") or sid)[:80],prior=[x for x in pairs if x[1]])
    inherited=inherited_dirs(db,root,pid,cwd,sid,engine) if p.get("include",True) or sid else []
    extra=list(dict.fromkeys([*inherited,*(p.get("extra_dirs") or [])]))
    return api.spawn_job(db,directory,engine=engine,session_id=sid,cwd=cwd,project_id=pid,prompt=text,extra_dirs=extra,
                         model=p.get("model",""),reasoning_effort=p.get("reasoning_effort",""),
                         skills=None if spec.get("mention") else p.get("skills"),
                         continuation_mode=mode,poly_spec=spec,permission_mode=p.get("permission_mode",""))
