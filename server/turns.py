"""Durable follow-ups. A pending instruction is not a native turn until admission.

The owning session is pinned at submission. Admission reserves no long-lived
DB transaction. Actual creation, the queue receipt, and the second ownership
check share spawn_job's BEGIN IMMEDIATE. No blind replay after a lost reply.
"""
from __future__ import annotations
import contextlib,fcntl,hashlib,json,os,subprocess,sys,time,uuid
from pathlib import Path

import hub_store as hs
import poly,mentions,live_input,steer,skill_catalog,mention_routes

ACTIVE=("queued","running","waiting")
OPEN=("queued","sending","paused","failed","steering","unknown")
METHODS=("app_dispatch","app_poly_send","app_mention_send")


def init(db):
    db.executescript("""
      CREATE TABLE IF NOT EXISTS followups (
        id TEXT PRIMARY KEY, token TEXT UNIQUE NOT NULL, digest TEXT NOT NULL,
        method TEXT NOT NULL, payload TEXT NOT NULL, root TEXT NOT NULL,
        target TEXT NOT NULL, target_job TEXT NOT NULL DEFAULT '', engine TEXT NOT NULL,
        after_job TEXT NOT NULL DEFAULT '', blocker TEXT NOT NULL DEFAULT '',
        status TEXT NOT NULL, job TEXT NOT NULL DEFAULT '', revision INTEGER NOT NULL DEFAULT 1,
        created TEXT NOT NULL, modified REAL NOT NULL, error TEXT NOT NULL DEFAULT '');
      CREATE INDEX IF NOT EXISTS follow_live ON followups(status,target);
      CREATE INDEX IF NOT EXISTS follow_room ON followups(root,status);

      -- Pin the original owner independently of the mutable FIFO blocker.
      -- A new job may still be starting when the user queues a correction.
      CREATE TABLE IF NOT EXISTS followup_now (
        item TEXT PRIMARY KEY, job_id TEXT NOT NULL, sid TEXT NOT NULL DEFAULT '',
        turn_id TEXT NOT NULL DEFAULT '', token TEXT UNIQUE, requested INTEGER);
      CREATE INDEX IF NOT EXISTS followup_now_job ON followup_now(job_id,turn_id);
      CREATE TRIGGER IF NOT EXISTS followup_first_turn AFTER INSERT ON steer_live BEGIN
        UPDATE followup_now SET sid=NEW.sid,turn_id=NEW.turn_id
          WHERE job_id=NEW.job_id AND turn_id='';
      END;

      -- The worker owns the receipt. Commit its terminal state and the queue
      -- transition together even if the requesting client has disconnected.
      CREATE TRIGGER IF NOT EXISTS followup_now_ack AFTER UPDATE OF status ON steer_receipts
      WHEN NEW.status IN ('accepted','rejected','unknown') BEGIN
        UPDATE followups SET
          status=CASE NEW.status WHEN 'accepted' THEN 'sent' WHEN 'rejected' THEN 'paused' ELSE 'unknown' END,
          error=CASE WHEN NEW.status='accepted' THEN '' WHEN NEW.status='unknown' THEN '接收未确认，请先核对原会话'
                     ELSE coalesce(nullif(NEW.error,''),'本轮未接收，已暂停排队') END,
          payload=CASE WHEN NEW.status='accepted' THEN '{}' ELSE payload END,
          revision=revision+1,modified=strftime('%s','now')
          WHERE status IN ('steering','unknown')
            AND id=(SELECT item FROM followup_now WHERE token=NEW.token);
      END;
    """)


def bind(db,idem,job):
    if not idem.startswith('follow:'):return
    updated=db.execute("""UPDATE followups SET status='sent',job=?,modified=?,revision=revision+1,
                payload='{}',error='' WHERE id=? AND status='sending'""",(job,time.time(),idem[7:]))
    if updated.rowcount!=1:raise ValueError("这条指令已发生变化，未重复派发")


def stopped(db,job):
    db.execute("""UPDATE followups SET status='paused',error='上一步已停止，请核对后继续',
            revision=revision+1,modified=? WHERE status='queued'
            AND (blocker=? OR after_job=? OR target_job=? OR
                 id IN (SELECT item FROM followup_now WHERE job_id=?))""",(time.time(),job,job,job,job))


def row(db,key):
    return db.execute("SELECT rowid AS pos,* FROM followups WHERE id=?",(key,)).fetchone()


def view(r):
    args=json.loads(r["payload"])
    return dict(id=r["id"],method=r["method"],status=r["status"],prompt=args.get("prompt",""),
                **{k:args[k] for k in ("reply_to","anchor_seq") if k in args},
                engine=r["engine"],root=r["root"],target=r["target"],target_job=r["target_job"],
                after=r["after_job"],error=r["error"],revision=r["revision"],created=r["created"])


def text(v,limit,empty=False):
    if not isinstance(v,str) or len(v)>limit or '\0' in v or (not empty and not v.strip()):
        raise ValueError("无效的指令或会话标识")
    return v


def validate_prompt(method,p):
    prompt=text(p.get("prompt"),24000 if method=="app_mention_send" else 48000)
    if method=="app_mention_send" and (mentions.names(prompt)!=p.get('invited') or
            not 1<=len(p.get("invited") or [])<=8):
        raise ValueError("编辑后如需更换 @ 助手，请先撤回再重新发送")
    skill_catalog.validate(p.get("skills"),p["engine"],prompt,
                           p.get("invited") if method=="app_mention_send" else None,
                           mentions.MARKS,mention_routes.TAG)
    return prompt

def packet(p):
    return json.dumps(p,ensure_ascii=False,sort_keys=True,separators=(',',':'))


def check_args(method,args):
    if method not in METHODS or not isinstance(args,dict):
        raise ValueError("未知的会话操作")
    common={"skills","permission_mode","engine","project_id","prompt","model","reasoning_effort"}
    shared={"root","target","version","include","kind","continuation_mode","reply_to","anchor_seq","extra_dirs"}
    extra={"app_dispatch":{"session_id","cwd","extra_dirs","return_job_id","task_id"},
           "app_poly_send":shared,
           "app_mention_send":shared|{"invited","token"}}
    if args.keys()-(common|extra[method]):raise ValueError("发送参数已变更，请重新选择目标")
    eng=text(args.get("engine"),30)
    live_input.validate_mode(eng,args.get("permission_mode",""))
    if args.get("permission_mode") and method=="app_mention_send":
        raise ValueError("协作步骤统一使用各助手默认权限")
    if eng not in ("agy","codex","deepseek","kimi"):raise ValueError("未知助手")
    text(args.get("project_id"),500)
    for k in ("model","reasoning_effort","cwd","return_job_id","session_id","target"):
        text(args.get(k,""),4096,True)
    if args.get("task_id"):raise ValueError("工作流步骤请从原任务继续")
    folders=args.get("extra_dirs",[])
    if not isinstance(folders,list) or len(folders)>16:raise ValueError("无效目录")
    for d in folders:text(d,4096)
    validate_prompt(method,args)
    if method=="app_dispatch":
        sid=args.get("session_id","").strip()
        return "",eng+":"+sid if sid else ""
    root=text(args.get("root"),500)
    poly.split(root)
    if type(args.get("version"))!=int or args["version"]<0 or type(args.get("include",True))!=bool:
        raise ValueError("请刷新主会话")
    target=args.get("target","")
    if target and (poly.split(target)[0]!=eng or poly.virtual(target)):
        raise ValueError("目标会话已变化")
    if method=="app_poly_send" and args.get("kind") not in ("native","say","call"):
        raise ValueError("请重新选择会话类型")
    if method=="app_mention_send" and args.get("kind","say") not in ("say","call"):
        raise ValueError("请重新选择会话类型")
    mode=args.get("continuation_mode","auto")
    if mode not in poly.CONTINUATION_MODES or (mode=="new" and target) or (mode in ("reuse","fork") and not target):
        raise ValueError("请重新选择新建或续用的原生会话")
    if args.get("kind")=="native" and not target:raise ValueError("请选择原生会话")
    return root,target


def fetch_job(db,jid):
    return db.execute("""SELECT j.id,j.status,j.engine,j.project_id,j.session_id,j.resolved_session_id,
              COALESCE(e.root,r.root,'') AS room,p.role AS part_role
            FROM jobs j LEFT JOIN poly_events e ON e.job=j.id LEFT JOIN studio_parts p ON p.job=j.id
            LEFT JOIN studio_runs r ON r.id=p.run WHERE j.id=?""",(jid,)).fetchone()


def keys(j):
    return [j['engine']+":"+x for x in (j['session_id'],j['resolved_session_id']) if x]


def belongs(j,root,target):
    return bool((root and j['room']==root) or (target and target in keys(j)))


def origin(db,r,args):
    # Never guess a new thread if an in-flight first native turn has not
    # announced its id. Persist the binding when it becomes known.
    target=r["target"]
    if r["target_job"]:
        source=fetch_job(db,r["target_job"])
        if (not source or source["part_role"] in ("planner","internal_summary") or
                source["engine"]!=r["engine"] or source["project_id"]!=args["project_id"]):
            raise ValueError("原任务已变化，请核对目标")
        if source["status"]=="done" and not keys(source):raise ValueError("原会话尚未返回标识")
        if keys(source):
            actual=keys(source)[0]
            if target and target not in keys(source):raise ValueError("原生会话已变化")
            target=actual
    return target


def change(db,r,state,err="",blocker=None):
    db.execute("""UPDATE followups SET status=?,error=?,modified=?,revision=revision+1,
           blocker=coalesce(?,blocker),payload=CASE WHEN ?='cancelled' THEN '{}' ELSE payload END
           WHERE id=?""",(state,err[:500],time.time(),blocker,state,r["id"]))


def check_room(db,root,target):
    if root:
        poly.assert_available(db,root,root)
        if not poly.room(db,root):raise ValueError("主会话已不存在")
    if target:
        hs.assert_visible(db,target)
        if root:poly.assert_available(db,target,root)
        elif db.execute("""SELECT 1 FROM jobs j JOIN studio_parts p ON p.job=j.id
               WHERE j.engine=? AND j.resolved_session_id=? AND p.role IN ('planner','internal_summary')""",
               poly.split(target)).fetchone() or (target.startswith("agy:") and db.execute(
               "SELECT 1 FROM poly_internal WHERE sid=?",(target[4:],)).fetchone()):
            raise ValueError("不能向内部规划或摘要会话发送指令")


def targets(db,key):
    if not key.startswith("agy:"):return (key,)
    aliases={key}
    aliases.update("agy:"+r[0] for r in db.execute("""SELECT target_session_id FROM session_bridges
                   WHERE source_key=? AND target_engine='agy' AND target_session_id!=''""",(key,)))
    for alias in tuple(aliases):
        aliases.update(r[0] for r in db.execute("""SELECT source_key FROM session_bridges
                   WHERE target_engine='agy' AND target_session_id=?""",(alias[4:],)))
    return tuple(aliases)


def claim(db,r):
    """Called in an immediate transaction. FIFO for the same physical target only."""
    if r["status"]!="queued":return False
    args=json.loads(r["payload"])
    target=origin(db,r,args)
    root=r["root"]
    check_room(db,root,target)
    if root:poly.context.validate_replies(db,root,dict(args,after_job=r["after_job"]))
    if target and target!=r["target"]:
        db.execute("UPDATE followups SET target=? WHERE id=?",(target,r["id"]))
    for jid in dict.fromkeys([r["after_job"],r["target_job"],r["blocker"]]):
        if not jid:continue
        j=fetch_job(db,jid)
        if not j:raise ValueError("前序任务不可用，请重新确认")
        if j["status"] in ACTIVE:return False
        if j["status"]!="done":
            change(db,r,"paused","前序任务未成功，已暂停。请确认是否仍需发送。")
            return False
    if target and r["method"]!="app_mention_send":
        lanes=targets(db,target)
        fields=",".join("?" for _ in lanes)
        if db.execute(f"""SELECT 1 FROM followups WHERE rowid<? AND
                NOT EXISTS (SELECT 1 FROM jobs dep WHERE dep.id=followups.after_job AND dep.status IN ('queued','running','waiting')) AND
                (target IN ({fields}) OR (target_job!='' AND target_job=?))
                AND method!='app_mention_send' AND status IN ('queued','sending','paused','failed','steering','unknown')""",
                (r["pos"],*lanes,r["target_job"])).fetchone():return False
        busy=poly.session_busy(db,*poly.split(target))
        if busy:
            if r["blocker"]!=busy["id"]:
                db.execute("UPDATE followups SET blocker=? WHERE id=?",(busy["id"],r["id"]))
            return False
    change(db,r,"sending")
    return True


def deliver(api,db,directory,item):
    """A reservation can go stale between a UI click and native dispatch.
    A busy/refresh response occurred before job insertion and is safe to defer.
    An unknown response never triggers a second send.
    """
    r=row(db,item)
    p=json.loads(r["payload"])
    idem="follow:"+item
    try:
        p["token"]=idem
        if r["after_job"]:p["after_job"]=r["after_job"]
        if r["method"]=="app_dispatch":
            sid=poly.split(r["target"])[1]
            result=api.spawn_job(db,directory,engine=r["engine"],session_id=sid,
                prompt=p["prompt"],cwd=p.get("cwd",""),extra_dirs=p.get("extra_dirs"),
                model=p.get("model",""),reasoning_effort=p.get("reasoning_effort",""),
                skills=p.get("skills"),permission_mode=p.get("permission_mode",""),return_job_id=p.get("return_job_id",""),project_id=p["project_id"],idempotency_key=idem)
        else:
            room=poly.room(db,r["root"])
            if not room or room["project"]!=p["project_id"]:raise ValueError("所属项目已变化")
            p.update(version=room["version"],target=r["target"])
            if not r["target"]:p["continuation_mode"]="new"
            if r["method"]=="app_mention_send":
                result=mentions.handle(api,db,directory,dict(p,action="run"))
            else:
                result=poly.send(api,db,directory,p)
        if result.get("job"):return result
    except Exception as err:
        result=dict(ok=False,error=str(err) or "派发未完成")
    db.rollback()
    with db:
        db.execute("BEGIN IMMEDIATE")
        saved=row(db,item)
        if saved["job"]:
            known=db.execute("SELECT * FROM jobs WHERE id=?",(saved["job"],)).fetchone()
            return dict(ok=True,job=hs.row_to_job(known),deduplicated=True)
        error=result.get("error") or "派发未完成，请核对原会话"
        if result.get("busy") or error in ("此对话已在另一个窗口推进，请刷新后再发送","此会话已有新进展，请刷新后再发送"):
            change(db,r,"queued",error)
        else:
            change(db,r,"failed",error)
        return dict(ok=True,queued=view(row(db,item)))


def submit(api,db,directory,req):
    token=text(req.get("token"),128)
    method=req.get("method")
    args=req.get("args")
    root,target=check_args(method,args)
    after=text(req.get("after") or "",100,True)
    target_job=text(req.get("target_job") or "",100,True)
    if target_job and method!="app_dispatch":raise ValueError("请从原生会话继续")
    if not (root or target or target_job):raise ValueError("未选择目标会话")
    digest=hashlib.sha256(packet([method,args,after,target_job]).encode()).hexdigest()
    with db:
        db.execute("BEGIN IMMEDIATE")
        prior=db.execute("SELECT * FROM followups WHERE token=?",(token,)).fetchone()
        if prior:
            if prior["digest"]!=digest:raise ValueError("该指令已提交，请勿重复发送")
            if prior["job"]:
                j=db.execute("SELECT * FROM jobs WHERE id=?",(prior["job"],)).fetchone()
                if j:return dict(ok=True,deduplicated=True,job=hs.row_to_job(j))
            if prior["status"] in OPEN:return dict(ok=True,queued=view(prior))
            raise ValueError("该条指令已处理，请查看原会话")
        check_room(db,root,target)
        if root:
            room=poly.room(db,root)
            if room["project"]!=args["project_id"]:raise ValueError("项目归属已变更")
            if args["version"]>room["version"]:raise ValueError("主会话已变化，请刷新")
            if target and args.get("kind")=="native" and not poly.member(db,target):
                raise ValueError("原生会话未关联")
            if (not target and args.get("continuation_mode","auto")=="auto"
                    and not poly.virtual(room["owner"]) and room["owner"].startswith(args["engine"]+":")):
                target=room["owner"]
            # A just-created Poly conversation has no native owner until its
            # first job replies. An ordinary follow-up must wait for that
            # exact sid; only explicit "new" should fork the interaction.
            if (not target and args.get("kind")=="say" and args.get("continuation_mode","auto")=="auto"
                    and poly.virtual(room["owner"])):
                pending=db.execute("""SELECT j.id FROM jobs j JOIN poly_events e ON e.job=j.id
                    WHERE e.root=? AND e.kind='say' AND j.engine=? AND j.status IN ('queued','running','waiting')
                    ORDER BY e.seq DESC LIMIT 1""",(root,args["engine"])).fetchone()
                if pending:target_job=pending[0]
            # Freeze the sender's selection before any wait for a lane.
            if not after:args=poly.context.pin_legacy_reply(db,root,args,target,queue=True)
            _,anchor=poly.context.validate_replies(db,root,dict(args,after_job=after))
            if not anchor:args={key:value for key,value in args.items() if key!="anchor_seq"}
        if after:
            prior_job=fetch_job(db,after)
            if not prior_job or prior_job["project_id"]!=args["project_id"] or not (
                    belongs(prior_job,root,target) or target_job==after):
                raise ValueError("这项任务不属于当前会话")
        item=uuid.uuid4().hex
        db.execute("""INSERT INTO followups(id,token,digest,method,payload,root,target,target_job,
             engine,after_job,status,created,modified) VALUES(?,?,?,?,?,?,?,?,?,?,'queued',?,?)""",
             (item,token,digest,method,packet(args),root,target,target_job,args["engine"],after,hs.now_iso(),time.time()))
        immediate=claim(db,row(db,item))
        if not immediate:pin_now(db,row(db,item))
    if immediate:result=deliver(api,db,directory,item)
    else:result=dict(ok=True,queued=view(row(db,item)))
    if result.get("queued"):wake(db,directory)
    return result


def pin_now(db,r):
    """Only the original physical writer can receive this item mid-turn.
    The second queued item need not have a FIFO blocker of its own."""
    if r["status"]!="queued" or r["after_job"] or r["method"]=="app_mention_send":return
    job=r["target_job"] or r["blocker"]
    if not job and r["target"]:
        busy=poly.session_busy(db,*poly.split(r["target"]))
        if busy:job=busy["id"]
    if not job:return
    db.execute("""INSERT INTO followup_now(item,job_id,sid,turn_id)
        SELECT ?,j.id,coalesce(l.sid,''),coalesce(l.turn_id,'') FROM jobs j
        LEFT JOIN steer_live l ON j.id=l.job_id
        WHERE j.id=? AND j.engine=? AND j.status IN ('running','queued')""",
        (r["id"],job,r["engine"]))


def now_eligible(db,r,pin):
    """Check the exact queue-to-worker association again under the send lock."""
    if not pin["turn_id"] or not pin["sid"] or r["status"]!="queued" or r["after_job"]:return False
    args=json.loads(r["payload"])
    if (args.get("skills") or r["method"] not in ("app_poly_send","app_dispatch") or args.get("reply_to") or
            args.get("kind")=="call" or args.get("return_job_id") or
            args.get("continuation_mode","auto") not in ("auto","reuse") or
            len(args["prompt"])>24000 or
            (args.get("kind")=="say" and mentions.names(args["prompt"]))):return False
    if any(j and j!=pin["job_id"] for j in (r["target_job"],r["blocker"])):return False
    j=db.execute("SELECT j.* "+steer.LIVE+"""
        AND l.job_id=? AND l.turn_id=? AND l.sid=?
        AND NOT EXISTS (SELECT 1 FROM steer_receipts x WHERE x.job_id=l.job_id AND x.turn_id=l.turn_id
                        AND (x.status IN ('sending','unknown') OR (x.status='pending' AND x.expires>?)))""",
        (time.time()-steer.LEASE,pin["job_id"],pin["turn_id"],pin["sid"],time.time())).fetchone()
    if (not j or j["engine"]!=r["engine"] or j["project_id"]!=args["project_id"] or
        j["permission_mode"]!=args.get("permission_mode","") or
        any(args.get(k) and args[k]!=j[k] for k in ("model","reasoning_effort","cwd")) or
        (args.get("extra_dirs") and args["extra_dirs"]!=json.loads(j["extra_dirs_json"]))):return False
    try:
        effective=j["engine"]+":"+pin["sid"]
        target=origin(db,r,args)
        if not target or effective not in targets(db,target):return False
        check_room(db,r["root"],target)
        if target!=effective:check_room(db,r["root"],effective)
        if r["root"]:
            room=poly.room(db,r["root"])
            if room["project"]!=args["project_id"] or fetch_job(db,j["id"])["room"]!=r["root"]:return False
    except ValueError:return False
    return True


def recover_now(db):
    """A crashed requester can leave a pending or already claimed receipt.
    Expired pending input can never be claimed. Claimed input may get a late ack."""
    expired="""SELECT x.token FROM followups f JOIN followup_now n ON n.item=f.id
               JOIN steer_receipts x ON n.token=x.token
               WHERE f.status='steering' AND x.expires<=?"""
    if not db.execute(expired+" LIMIT 1",(time.time(),)).fetchone():return
    with db:
        db.execute("BEGIN IMMEDIATE")
        now=time.time()
        db.execute("UPDATE steer_receipts SET status='rejected',error=? WHERE status='pending' AND token IN ("+
                   expired+")",(steer.STALE,now))
        db.execute("""UPDATE followups SET status='unknown',error=?,revision=revision+1,modified=?
                    WHERE status='steering' AND id IN (SELECT item FROM followup_now WHERE token IN ("""+
                   expired+"))",(steer.UNKNOWN,now,now))


def send_now(db,req):
    item=text(req.get("id"),100)
    jid=text(req.get("job_id"),100)
    turn=text(req.get("turn_id"),256)
    revision=req.get("revision")
    if type(revision)!=int or revision<1:raise ValueError("待发消息版本无效")
    with db:
        db.execute("BEGIN IMMEDIATE")
        r=row(db,item)
        pin=db.execute("SELECT * FROM followup_now WHERE item=?",(item,)).fetchone()
        if not r or not pin or (pin["job_id"],pin["turn_id"])!=(jid,turn):
            raise ValueError("追加目标已变化，请刷新待发消息")
        if pin["token"] and pin["requested"]==revision:
            token=pin["token"]  # Replay the receipt, never the instruction.
        else:
            if r["revision"]!=revision or r["status"]!="queued":
                raise ValueError("待发消息已变化，请刷新")
            error=None
            if not now_eligible(db,r,pin):
                error=steer.STALE
            else:
                token=uuid.uuid4().hex
                rejected=steer.enqueue(db,jid,turn,json.loads(r["payload"])["prompt"],token)
                if rejected:error=rejected["error"]
            if error:
                change(db,r,"paused",error)
                return dict(ok=True,status="rejected",error=error)
            db.execute("UPDATE followup_now SET token=?,requested=? WHERE item=?",(token,revision,item))
            change(db,r,"steering")
    # Never hold the transaction while awaiting the actual native acknowledgement.
    result=steer.wait(db,token)
    if result["status"]=="unknown":recover_now(db)
    return dict(result,ok=True)


def update(db,req):
    item=text(req.get("id"),100)
    op=req["op"]
    with db:
        db.execute("BEGIN IMMEDIATE")
        r=row(db,item)
        if (not r or (r["status"] not in ("queued","paused","failed") and
                      not (r["status"]=="unknown" and op=="cancel")) or
                type(req.get("revision"))!=int or req["revision"]!=r["revision"]):
            raise ValueError("这条指令已变化或正在投递，请刷新")
        if op=="cancel":
            change(db,r,"cancelled")
        elif op=="edit":
            args=json.loads(r["payload"])
            args["prompt"]=req.get("prompt")
            validate_prompt(r["method"],args)
            db.execute("UPDATE followups SET payload=?,revision=revision+1,modified=? WHERE id=?",
                       (packet(args),time.time(),item))
        else:
            if r["status"] not in ("paused","failed"):raise ValueError("该指令正在排队")
            if r["target_job"] and not r["target"]:
                j=fetch_job(db,r["target_job"])
                if not j or not keys(j):raise ValueError("无法确认目标，请撤回后重新选择原生会话")
            for jid in (r["after_job"],r["target_job"]):
                if jid:
                    j=fetch_job(db,jid)
                    if not j or j["status"] not in (*ACTIVE,"done"):
                        raise ValueError("指定的前序任务未完成，请撤回后重新选择")
            change(db,r,"queued",blocker="")
    return {"ok":True,"item":view(row(db,item))}


def listing(db,req):
    root=text(req.get("root") or "",500,True)
    target=text(req.get("target") or "",650,True)
    job_id=text(req.get("job_id") or "",100,True)
    if root:poly.split(root)
    if target:poly.split(target)
    if not (root or target or job_id):return dict(ok=True,items=[],running=[],live=[],history=[])
    if root:hs.assert_visible(db,root)
    if target:hs.assert_visible(db,target)
    # Prefer native identity for a child, even when it also has a navigation parent.
    scope=targets(db,target) if target else ()
    recover_now(db)
    items=[]
    for r in db.execute("SELECT * FROM followups WHERE status IN ('queued','paused','sending','failed','steering','unknown') ORDER BY rowid"):
        if (target and r["target"] in scope or not target and root and r["root"]==root or
                job_id and r['target_job']==job_id):
            item=view(r)
            if r["status"]=="queued":
                binding=db.execute("SELECT * FROM followup_now WHERE item=?",(r["id"],)).fetchone()
                if binding and now_eligible(db,r,binding):
                    item["now"]=dict(job_id=binding["job_id"],turn_id=binding["turn_id"])
            items.append(item)
    running=[]
    ids=[]
    # Include recent completed ids for steer receipts, not their outputs or
    # original model instructions. Private planners are never valid targets.
    jobs=db.execute("""SELECT j.id,j.engine,j.session_id,j.resolved_session_id,j.status,j.stop_state,j.native_json,
          coalesce(e.root,s.root,f.root,'') AS room,p.role,p.position,j.step_index,
          CASE WHEN j.status IN ('running','queued','waiting') THEN substr(coalesce(e.prompt,j.prompt),1,200) ELSE '' END AS title,
          lead.job lead_id,CASE WHEN p.role='delegate' AND p.position>0 AND json_valid(s.context)
                 THEN substr(json_extract(s.context,'$.steps['||(p.position-1)||'].task'),1,140) END AS step_title
        FROM jobs j LEFT JOIN poly_events e ON e.job=j.id
        LEFT JOIN studio_parts p ON p.job=j.id
        LEFT JOIN studio_runs s ON s.id=p.run
        LEFT JOIN studio_runs f ON j.task_id!='' AND f.task=j.task_id
        LEFT JOIN studio_parts lead ON lead.run=p.run AND lead.role='lead'
        WHERE (j.status IN ('running','queued','waiting') OR
               EXISTS(SELECT 1 FROM steer_receipts x WHERE x.job_id=j.id))
          AND COALESCE(p.role,'') NOT IN ('planner','internal_summary')
        ORDER BY j.rowid DESC""")
    for j in jobs:
        native=keys(j)
        if not (target and any(t in scope for t in native) or not target and root and j["room"]==root or
                job_id and j["id"]==job_id):continue
        if len(ids)<80 or j["status"] in ACTIVE:ids.append(j["id"])
        if j["status"] not in ACTIVE:continue
        role=j["role"] or ("step" if j["step_index"]>=0 else "turn")
        phase=""
        if role=="lead":
            phase="coordinating" if poly.coordinating(db,j["id"]) else "summary"
            if phase=="coordinating" and target:continue
        state="external" if json.loads(j["native_json"] or "{}").get("phase")=="active" else j["stop_state"]
        running.append(dict(stop_state=state,job_id=j["id"],engine=j["engine"],root=j["room"],
            target=native[0] if native else "",status=j["status"],role=role,
            stage=phase,lead=j["lead_id"] or "",step=j["position"] or 0,
            prompt=j["step_title"] or (j["title"] if role in ("turn","lead") else "协作步骤")))
    return dict(ok=True,items=items,running=running,
                live=steer.capabilities(db,[j["job_id"] for j in running]),history=steer.history(db,ids))


def handle(api,db,directory,req):
    action=req.get("op")
    if action=="submit":return submit(api,db,directory,req)
    if action=="send_now":return send_now(db,req)
    if action=="steer":
        return steer.send(db,text(req.get("job_id"),100),text(req.get("turn_id"),500),
                          text(req.get("prompt"),24000),text(req.get("token"),128))
    if action=="list":
        wake(db,directory)
        return listing(db,req)
    if action in ("edit","cancel","resume"):
        out=update(db,req)
        wake(db,directory)
        return out
    raise ValueError("未知的队列操作")


def drain(api,db,directory):
    # Never hold a transaction across a tool invocation. Skip rows blocked
    # on another turn so independent lanes can each make progress.
    recover_now(db)
    progress=False
    for item, in db.execute("SELECT id FROM followups WHERE status='queued' ORDER BY rowid").fetchall():
        with db:
            db.execute("BEGIN IMMEDIATE")
            candidate=row(db,item)
            if not candidate:continue
            try:
                start=claim(db,candidate)
            except ValueError as exc:
                change(db,candidate,"failed",str(exc))
                continue
        if start:
            deliver(api,db,directory,item)
            progress=True
    return progress


def ready(db):
    return db.execute("""SELECT 1 FROM followups WHERE status IN ('queued','steering') OR
            (status='sending' AND modified<?) LIMIT 1""",(time.time()-120,)).fetchone()


def wake(db,directory):
    if not ready(db):return
    # Only one drainer per data directory. Transfer the locked fd into the
    # child before returning. The DB also serializes claims across windows.
    paths=hs.get_paths(directory)
    with (paths["locks"]/"followups.lock").open("a") as lock:
        try:fcntl.flock(lock,fcntl.LOCK_EX|fcntl.LOCK_NB)
        except BlockingIOError:return
        try:
            subprocess.Popen([sys.executable,"-B",str(Path(__file__).resolve()),
                        str(paths["root"]),str(lock.fileno())],pass_fds=(lock.fileno(),),
                        stdin=subprocess.DEVNULL,stdout=subprocess.DEVNULL,
                        stderr=subprocess.DEVNULL,start_new_session=True)
        except OSError:
            # A future list/submit will retry waking, never resubmit the payload.
            return


def pump(directory,fd):
    import bridge
    with contextlib.closing(hs.open_db(directory)) as db:
        last=0
        while True:
            if not ready(db):
                # Avoid losing an enqueue between last scan and releasing flock.
                fcntl.flock(fd,fcntl.LOCK_UN)
                if ready(db):wake(db,directory)
                return
            if time.monotonic()-last>8:
                hs.reconcile_stale_jobs(db)
                # A sent job always has a transactional receipt. A stale claim
                # without one cannot have started a model. Fence old binders.
                for item, in db.execute("SELECT id FROM followups WHERE status='sending' AND modified<?",
                                        (time.time()-120,)).fetchall():
                    with db:
                        db.execute("BEGIN IMMEDIATE")
                        r=row(db,item)
                        if r and r["status"]=="sending" and r["modified"]<time.time()-120:
                            change(db,r,"failed","发送已中断，未创建任务，请核对后继续")
                last=time.monotonic()
            if not drain(bridge,db,directory):time.sleep(0.8)


if __name__=="__main__":
    os.umask(0o077)
    pump(sys.argv[1],int(sys.argv[2]))
