"""A Poly conversation owns an ordered public timeline, never a native transcript."""
from __future__ import annotations
import hashlib
import json
import sqlite3
from pathlib import Path
import hub_store as hs
import poly_context as context
import transcript
from workflow import compact, session_links

ACTIVE=("queued","running")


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
    m=member(db,key)
    if m and m["root"]!=root:
        raise ValueError("此原生会话已属于其他主会话，请选择新会话")
    if db.execute("SELECT 1 FROM session_overrides WHERE session_key=? AND hidden=1",(key,)).fetchone():
        raise ValueError("该原生会话已隐藏")
    if key.startswith("agy:") and db.execute("SELECT 1 FROM poly_internal WHERE sid=?",(split(key)[1],)).fetchone():
        raise ValueError("不能使用后台摘要会话")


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


def append_native(db,root,key,pairs,kind="native"):
    for prompt,reply in pairs:
        # The worker and the native client both expose a Hub turn. Match just
        # one unconsumed echo, so a later identical user request remains valid.
        echo=db.execute("""SELECT seq FROM poly_events WHERE root=? AND native=? AND job IS NOT NULL
            AND echoed=0 AND status='done' AND prompt IN (?,?) ORDER BY seq LIMIT 1""",(root,key,prompt,
                prompt[6:] if key.startswith("agy:") and prompt.startswith("/plan ") else prompt)).fetchone()
        if echo:
            db.execute("UPDATE poly_events SET echoed=1 WHERE seq=?", (echo[0],))
            continue
        db.execute("""INSERT INTO poly_events(root,native,engine,kind,prompt,reply,stamp)
                      VALUES(?,?,?,?,?,?,?)""",(root,key,split(key)[0],kind,prompt,reply,hs.now_iso()))


def sync(api,db,root):
    """Read native histories outside the writer lock. Compare the old cursor before appending."""
    missing=[]
    if active(db,root):return missing
    for m in participants(db,root):
        key=m["native"]
        if virtual(key):continue
        try:
            assert_available(db,key,root)
            shot=snapshot(api,db,key)
        except (OSError,ValueError,sqlite3.Error,getattr(hs.ar,"AgyIndexUnavailable",OSError)):
            # A native index outage must not mask a completed Hub turn.
            shot=None
        if not shot:
            missing.append(key)
            continue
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
            if not fresh or fresh["cursor"]!=m["cursor"] or active(db,root):continue
            db.execute("UPDATE poly_members SET cursor=? WHERE native=?",(json.dumps(new),key))
            before=db.execute("SELECT max(seq) FROM poly_events WHERE root=?",(root,)).fetchone()[0]
            append_native(db,root,key,pairs[match:])
            after=db.execute("SELECT max(seq) FROM poly_events WHERE root=?",(root,)).fetchone()[0]
            if after!=before:
                db.execute("UPDATE poly_rooms SET updated=? WHERE root=?",(hs.now_iso(),root))
    return missing


def active(db,root):
    return db.execute("""SELECT j.* FROM poly_events e JOIN jobs j ON e.job=j.id
            WHERE e.root=? AND j.status IN ('queued','running','waiting') LIMIT 1""",(root,)).fetchone()


def finish(db,jid):
    """Runs inside the job finalization transaction. Only successful sends advance receipts."""
    e=db.execute("SELECT * FROM poly_events WHERE job=?",(jid,)).fetchone()
    if not e or e["status"] not in ACTIVE:return
    job=db.execute("SELECT * FROM jobs WHERE id=?",(jid,)).fetchone()
    if not job or job["status"] in ACTIVE:return
    root=e["root"]
    key=e["native"]
    engine=e["engine"]
    status=job["status"]
    if status=="done":
        sid=job["resolved_session_id"] or job["session_id"]
        if sid and not key:
            key=engine+":"+sid
        if key and member(db,key) and member(db,key)["root"]!=root:
            # A native adapter can return an unexpected session. Never adopt it.
            key=""
        if key:
            db.execute("""INSERT OR IGNORE INTO poly_members(native,root,label,linked,cursor)
                 VALUES(?,?,?,?,?)""",(key,root,e["prompt"][:60],0,"[]"))
            db.execute("""UPDATE poly_members SET ack=max(ack,?),
                last_main=CASE WHEN ?='say' THEN ? ELSE last_main END WHERE native=? AND root=?""",
                (e["until_seq"],e["kind"],e["seq"],key,root))
            if virtual(root) and key!=root:
                db.execute("DELETE FROM poly_members WHERE root=? AND native=?",(root,root))
            if e["kind"]=="say":
                db.execute("UPDATE poly_rooms SET owner=? WHERE root=?",(key,root))
    text=job["output"] if status=="done" else job["error"]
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
    return dict(root=r["root"],owner=r["owner"],version=r["version"],members=[
        dict(key=m["native"],engine=split(m["native"])[0],label=m["label"],
             last=m["last_main"],ack=m["ack"],linked=bool(m["linked"])) for m in participants(db,r["root"])])


def decorate(db,items):
    """Keep the original sidebar key and position. Group native sessions below it while keeping unrelated pins accessible."""
    settle(db)
    rooms=db.execute("SELECT * FROM poly_rooms").fetchall()
    ignored={r[0] for r in db.execute("SELECT sid FROM poly_internal")}
    items=[s for s in items if not (s["engine"]=="agy" and s["id"] in ignored)]
    plans={r[0] for r in db.execute("""SELECT j.engine||':'||j.resolved_session_id FROM jobs j
          JOIN studio_parts p ON p.job=j.id WHERE p.role='planner' AND j.resolved_session_id!=''""")}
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
        root["poly"]=info
        root["project_id"]=r["project"]
        updated=r["updated"]
        for m in info["members"]:
            if m["key"]!=key:
                child=bykey.get(m["key"])
                if not child or not child.get("pinned"):
                    children.add(m["key"])
                if child:
                    child["poly_parent"]=key
                    # Keep aliases searchable after nesting the linked session.
                    if child.get("alias"):m["label"]=child["alias"]
                    if child.get("is_active"):root["is_active"]=True
                    updated=max(updated,child.get("updated") or "")
        ts=hs.ar.parse_timestamp(updated)
        if ts>root["updated_epoch"]:
            root.update(updated=updated,updated_epoch=ts)
        if hs.ar.parse_timestamp(hs.now_iso())-ts<172800:root["is_active"]=True
        j=active(db,key)
        if j:
            root.update(is_active=True,live_state="running" if j["status"]!="waiting" else "attention",
                        live_detail="等待桌面回复" if j["status"]=="waiting" else "执行中")
    return [s for s in items if s["key"] not in children]


def detail(api,db,p):
    hs.reconcile_stale_jobs(db)
    settle(db)
    root=p["root"]
    if not room(db,root):raise ValueError("主会话已变化，请刷新")
    assert_available(db,root,root)
    missing=sync(api,db,root)
    limit=min(200,max(12,int(p.get("limit",36))))
    with db:
        db.execute("BEGIN")
        r=room(db,root)
        info=meta(db,r)
        import studio
        info["studio"]=studio.overview(db,root,r["project"])
        events=db.execute("""SELECT e.*,j.task_id,j.status AS live,j.model,j.reasoning_effort,
                     f.id AS fork_job_id, f.status AS fork_status
              FROM poly_events e LEFT JOIN jobs j ON e.job=j.id
              LEFT JOIN jobs f ON f.fork_from_job=j.id AND f.fork_from_job!=''
              WHERE e.root=? ORDER BY e.seq DESC LIMIT ?""",
              (root,limit+1)).fetchall()
        import mentions
        listing=[]
        total=0
        for row in events[:limit]:
            item=dict(row)
            item["status"]=item.pop("live") or item["status"]
            total+=len(item["prompt"])+len(item["reply"])
            if total>400000 and listing:break
            if item.get("job"):
                progress=mentions.progress(db,item["job"])
                if progress:item["coordination"]=progress
            listing.append(item)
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
    """Atomically reserve the room together with the queued job, before launch."""
    if not spec:return
    root=spec["root"]
    r=room(db,root)
    if (r and r["version"]!=spec["version"]) or (not r and spec["version"]) or active(db,root):
        raise ValueError("此对话已在另一个窗口推进，请刷新后再发送")
    assert_available(db,root,root)
    key=spec["target"]
    if key:assert_available(db,key,root)
    if not r:
        s=spec["source"]
        db.execute("INSERT INTO poly_rooms VALUES(?,?,?,?,?,0,?)",
                   (root,s["project_id"],s["title"],s["cwd"],root,hs.now_iso()))
        db.execute("INSERT INTO poly_members(native,root,label,cursor) VALUES(?,?,?,?)",
                   (root,root,s["title"],json.dumps(signatures(spec["initial"]))))
        append_native(db,root,root,spec["initial"],"origin")
    if key and not member(db,key):
        # Existing independent clients are opt-in. Mark the entire previous log as already seen.
        db.execute("INSERT INTO poly_members(native,root,label,linked,cursor) VALUES(?,?,?,1,?)",
                   (key,root,spec["title"],json.dumps(signatures(spec["prior"]))))
    until=db.execute("SELECT coalesce(max(seq),0) FROM poly_events WHERE root=?",(root,)).fetchone()[0]
    if not spec.get("include",True):until=0
    db.execute("""INSERT INTO poly_events(root,native,engine,kind,prompt,stamp,job,status,until_seq,context_mode)
          VALUES(?,?,?,?,?,?,?,?,?,?)""",(root,key,spec["engine"],spec["kind"],spec["prompt"],hs.now_iso(),jid,
          "queued",until,spec.get("context_mode","")))
    db.execute("UPDATE poly_rooms SET version=version+1,updated=? WHERE root=?",(hs.now_iso(),root))


def send(api,db,directory,p):
    hs.reconcile_stale_jobs(db)
    settle(db)
    root=p["root"]
    engine=p["engine"]
    target=p["target"]
    text=p["prompt"].strip()
    if not text or engine not in api.ENGINES or p["kind"] not in ("native","say","call"):
        raise ValueError("请检查助手和指令")
    if target and split(target)[0]!=engine:raise ValueError("目标助手已变化")
    assert_available(db,root,root)
    r=room(db,root)
    if active(db,root) or (r["version"] if r else 0)!=p["version"]:
        raise ValueError("此会话已有新进展，请等待完成并刷新")
    spec=dict(p,prompt=text)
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
            if not api.exact_session(engine,sid,db):raise ValueError("原生会话暂不可用，请改选新会话")
            latest=db.execute("""SELECT cwd FROM jobs WHERE engine=? AND (session_id=? OR resolved_session_id=?)
                    AND status='done' ORDER BY rowid DESC LIMIT 1""",(engine,sid,sid)).fetchone()
            if latest and latest[0]:cwd=latest[0]
        else:
            cwd=api.target_session(db,engine,sid,pid)
            shot=snapshot(api,db,target)
            if not shot:raise ValueError("原生会话暂不可用，请改选新会话")
            item,pairs=shot
            spec.update(title=(item.get("title") or sid)[:80],prior=[x for x in pairs if x[1]])
    return api.spawn_job(db,directory,engine=engine,session_id=sid,cwd=cwd,project_id=pid,prompt=text,
                         model=p.get("model",""),reasoning_effort=p.get("reasoning_effort",""),poly_spec=spec)
