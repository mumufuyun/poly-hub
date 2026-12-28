"""Durable user decisions. Model replies are questions only, never permissions."""
from __future__ import annotations
import json,re,time,uuid,os
from datetime import datetime,timedelta
from pathlib import Path
import hub_store as hs
import room_docs as docs
import poly_context as ctx

def pack(x):return json.dumps(x,ensure_ascii=False,separators=(",",":"))
def now():return int(time.time())
def assets(db,root):
    return [dict(x) for x in db.execute("""SELECT title,url,source,revision,checked,seq,
      seq IN (SELECT seq FROM poly_excluded WHERE root=?) excluded FROM poly_assets
      WHERE root=? ORDER BY seq DESC,rowid DESC LIMIT 60""",(root,root))]
def index(db,root,seq,text,source):
    refs=list(dict.fromkeys(re.findall(r"https?://[^\s<>\]\)）。，、\"'`]+",text)))[:20]
    for rel in re.findall(r"\[[^\]\n]{1,120}\]\((\./[^)\n]+)\)",text)[:16]:
        folder=db.execute("SELECT cwd FROM poly_rooms WHERE root=?",(root,)).fetchone()
        if folder and folder[0] and ".." not in Path(rel).parts:
            refs.append(str(Path(folder[0])/rel)[:1500])
    for match in re.finditer(r'\[[^\]\n]{1,120}\]\(((?:file://)?/[^)\n]+)\)',text):
        refs.append(match[1][:1500])
    for url in refs[:24]:
        m=re.search(r'\[([^\]\n]{1,150})\]\('+re.escape(url),text)
        title=m[1] if m else url.rsplit("/",1)[-1]
        db.execute("INSERT OR IGNORE INTO poly_assets(root,url,title,source,seq) VALUES(?,?,?,?,?)",
                   (root,url,title,source,seq))
def register(db,root,d,seq):
    db.execute("""INSERT INTO poly_assets(root,url,title,source,revision,checked,seq) VALUES(?,?,?,?,?,?,?)
       ON CONFLICT(root,url) DO UPDATE SET title=excluded.title,revision=excluded.revision,
       checked=excluded.checked,source=excluded.source,seq=excluded.seq""",
       (root,d["url"],d["title"],"飞书",d["revision"],hs.now_iso(),seq))
LEGACY_QUESTION="需要哪几篇原文？可从当前会话选择或在飞书查找。"

def stopped_before_delivery(db,root,jid):
    """Offer one explicit retry only on the latest unexecuted 2.0.6 turn."""
    return db.execute("""SELECT e.*,j.model,j.reasoning_effort,j.project_id FROM poly_events e
        JOIN jobs j ON j.id=e.job JOIN poly_requests r ON r.job=e.job AND r.root=e.root
        WHERE e.root=? AND e.job=? AND e.seq=(SELECT MAX(seq) FROM poly_events WHERE root=e.root)
        AND e.kind IN ('say','call') AND e.status='cancelled' AND j.status='cancelled'
        AND j.error='用户手动停止' AND j.output='' AND j.prompt=e.prompt AND j.engine=e.engine
        AND j.session_id=r.sid AND (e.native='' OR e.native=j.engine||':'||j.session_id)
        AND r.kind='material' AND r.state='cancelled' AND r.lead=j.id AND r.step=0
        AND json_extract(r.body,'$.question')=? AND json_type(r.body,'$.post_model') IS NULL
        AND NOT EXISTS (SELECT 1 FROM poly_requests x WHERE x.job=j.id AND x.id<>r.id)
        AND NOT EXISTS (SELECT 1 FROM studio_parts s WHERE s.job=j.id)""",(root,jid,LEGACY_QUESTION)).fetchone()

def legacy_preflight(db,r,body):
    # 2.0.6 synthesized this question before invoking a harness. Never skip an
    # actual assistant question, a follow-up, or a permission prompt.
    if (r["kind"]!="material" or r["state"]!="open" or "post_model" in body
            or body.get("question")!=LEGACY_QUESTION):
        return False
    return bool(db.execute("""SELECT 1 FROM jobs j WHERE j.id=? AND j.engine=?
        AND coalesce(j.session_id,'')=? AND j.status='waiting' AND j.pid IS NULL
        AND j.worker_pid IS NULL AND coalesce(j.output,'')='' AND coalesce(j.error,'')=''
        AND NOT EXISTS (SELECT 1 FROM poly_requests q WHERE q.job=j.id AND q.id<>?)""",
        (r["job"],r["engine"],r["sid"],r["id"])).fetchone())

def cards(db,root,only_open=False):
    query="""SELECT r.*,j.status AS current FROM poly_requests r JOIN jobs j ON j.id=r.lead
            WHERE r.root=? """+("AND r.state IN ('open','executing')" if only_open else "")+"""
            ORDER BY (r.state IN ('open','executing')) DESC,r.rowid DESC LIMIT 60"""
    out=[]
    for row in db.execute(query,(root,)):
        body=json.loads(row["body"])
        item={k:row[k] for k in ("id","job","lead","engine","sid","step","kind","state","result","created")}
        # Pre-2.0.7 drafts are history only. Do not expose a write action or a pending badge.
        if row["kind"]=="write" and row["state"] in ("open","executing"):
            if only_open:continue
            item.update(state="retired",draft=body.get("draft",""),result="已保留旧草稿" if row["state"]=="open" else "旧操作结果未确认，请核对原文")
        elif legacy_preflight(db,row,body):
            item.update(kind="resume",question="原指令尚未发送",ready=row["current"]=="waiting")
        elif row["state"] in ("open","executing"):
            item.update({k:v for k,v in body.items() if k not in ("identity","token","payload")})
            item["ready"]=row["current"] in ("waiting","done")
            if now()-row["updated"]>90 and row["state"]=="executing":item["stale"]=True
            if row["state"]=="open" and now()-row["created"]>ttl(row["kind"]):item["expired"]=True
        elif row["kind"] in ("ask","confirm"):
            item["question"]=body.get("question","")
            if row["kind"]=="confirm":item["target"]=body["target"]
        elif row["state"] in ("uncertain","denied","changed") and body.get("draft"):
            item["draft"]=body["draft"]
        out.append(item)
    return out
def ttl(kind):return 900 if kind in ("read","search") else 86400*7
def make(db,root,lead,job,engine,sid,step,kind,body):
    key=uuid.uuid4().hex
    db.execute("""INSERT INTO poly_requests(id,root,lead,job,engine,sid,step,kind,body,created,updated)
       VALUES(?,?,?,?,?,?,?,?,?,?,?)""",(key,root,lead,job,engine,sid,step,kind,pack(body),now(),now()))
    return key
def successor(db,r,kind,body):
    return make(db,r["root"],r["lead"],r["job"],r["engine"],r["sid"],r["step"],kind,body)
def is_control(text):
    return bool(re.match(r"^HUB_(?:ASK|MATERIAL|CONFIRM)\s*[:：]",unfence(text)))
def unfence(text):
    return re.sub(r'^\s*```(?:json)?\s*|\s*```\s*$','',text.strip())
def decode(text):
    text=unfence(text)
    m=re.match(r"^HUB_(ASK|MATERIAL|CONFIRM)\s*[:：]\s*(.+)",text,re.S)
    if not m:return
    try:d=json.loads(m[2])
    except ValueError:d={"question":m[2]}
    if m[1]=="CONFIRM":
        # A proposal is data, not a CLI request. Never truncate the scope shown to the user.
        keys={"action","target","details"}
        if (not isinstance(d,dict) or set(d)!=keys or
            any(not isinstance(v,str) or not v.strip() or len(v)>48000 or
                re.search(r"[\x00-\x08\x0b-\x1f\u202a-\u202e\u2066-\u2069]",v) for v in d.values())):
            raise ValueError("助手未明确操作、目标和内容，未确认执行。")
        return "confirm",dict(question=d["action"],target=d["target"],details=d["details"])
    if not isinstance(d,dict) or not isinstance(d.get("question"),str) or not d["question"].strip():return
    opts=d.get("options")
    return ("material" if m[1]=="MATERIAL" else "ask",
        dict(question=d["question"].strip(),multiple=d.get("multiple")==True,
             options=[x for x in opts if isinstance(x,str) and x.strip()] if isinstance(opts,list) else []))
# Text-only delegated steps must be able to pause their parent. Native
# conversations use provider events, with legacy structured replies still accepted.
STEP_GUIDE = ('须用户决定时仅回复 HUB_ASK:{"question":"问题"}，未委托的外部写入须先请求 '
              'HUB_CONFIRM:{"action":"操作","target":"对象","details":"影响"}，不替代原生审批。'
              '无法交付时用 HUB_BLOCKED: 说明原因。')


def binding(db,job,at):
    if at and at["part_role"] not in ("lead","delegate"):return
    if at:
        lead=db.execute("SELECT job FROM studio_parts WHERE run=? AND position=0",(at["id"],)).fetchone()[0]
    else:lead=job["id"]
    e=db.execute("SELECT * FROM poly_events WHERE job=?",(lead,)).fetchone()
    if e:return dict(root=e["root"],lead=lead,job=job["id"],engine=job["engine"],step=at["position"] if at else 0)
def answers(db,jid):
    return [dict(r) for r in db.execute("""SELECT sid,answer,kind,EXISTS(SELECT 1 FROM poly_requests origin WHERE origin.job=poly_requests.job
        AND origin.kind IN ('ask','material','confirm') AND json_extract(origin.body,'$.post_model')=1) post_model FROM poly_requests
       WHERE job=? AND state='answered' AND answer!='' ORDER BY rowid""",(jid,))]
def inputs(db,lead):
    row=db.execute("SELECT payload FROM poly_inputs WHERE job=?",(lead,)).fetchone()
    return json.loads(row[0]) if row else []
def prepare(db,scope,prompt,history):
    if not scope:return prompt
    if history:
        # A continuation must never replay the whole original instruction after it ran.
        user="根据这次补充继续当前步骤，保留已完成结果，不重复已执行的操作。"
        if history[-1]["sid"] and history[0]["post_model"]:prompt=user
        if history[-1]["kind"]=="confirm":
            prompt=user+"用户仅确认以下范围内的单次操作，仍须遵守当前权限设置。操作成功或结果不确定时不得重试。\n"+history[-1]["answer"]
    # The materials index remains available to the picker. Do not replay it
    # on every turn, since shared turns already carry their own references.
    if history and history[-1]["kind"]!="confirm":
        return ctx.add_material("本次用户补充："+history[-1]["answer"],prompt)
    return prompt


def wait_for(db,scope,sid,kind,body):
    with db:
        db.execute("BEGIN IMMEDIATE")
        job=scope["job"]
        import execution_control
        execution_control.check(db,job)
        if not db.execute("""UPDATE jobs SET status='waiting',pid=NULL,worker_pid=NULL,
                resolved_session_id=?,dispatch_state='waiting',attention_kind=?,attention_message=?
                WHERE id=? AND status='running'""",
                (sid,"question" if kind in ("ask","material") else "approval",body.get("question","")[:1000],job)).rowcount:return
        if db.execute("SELECT native_json FROM jobs WHERE id=?",(job,)).fetchone()[0]:
            db.execute("UPDATE jobs SET native_json='' WHERE id=?",(job,))
        if kind=="material":
            # New turns pass references to the same assistant, not a second provider.
            body["references"]=bool(body.get("post_model"))
            row=db.execute("SELECT prompt FROM poly_events WHERE job=?",(scope["lead"],)).fetchone()
            urls=docs.links(row[0])
            options={x["url"]:x for x in inputs(db,scope["lead"]) if docs.DOC.fullmatch(x["url"])}
            body["choices"]=[dict(url=k,title=options.get(k,{}).get("title",k)) for k in dict.fromkeys(urls+list(options))][:15]
        make(db,**scope,sid=sid,kind=kind,body=body)
        if not scope["step"] and sid:
            native=scope["engine"]+":"+sid
            import poly
            poly.assert_available(db,native,scope["root"])
            db.execute("INSERT OR IGNORE INTO poly_members(native,root,label) VALUES(?,?,?)",(native,scope["root"],"当前对话"))
            db.execute("UPDATE poly_events SET native=? WHERE job=? AND native=''",(native,job))
        db.execute("UPDATE poly_rooms SET updated=? WHERE root=?",(hs.now_iso(),scope["root"]))
def checkpoint(db,lead):
    with db:
        db.execute("BEGIN IMMEDIATE")
        if db.execute("SELECT 1 FROM poly_requests WHERE lead=? AND state='open'",(lead,)).fetchone():
            db.execute("UPDATE jobs SET status='waiting',worker_pid=NULL,pid=NULL WHERE id=? AND status='running'",(lead,))
            return True
    return False

def refresh(db,root):
    import poly
    return dict(ok=True,room=poly.meta(db,poly.room(db,root)))
def handle(api,db,directory,p):
    import poly
    action=p["action"]
    if action=="native-fold":
        group=p.get("group")
        if not isinstance(group,str) or type(p.get("open")) is not bool:
            raise ValueError("无效的会话分组")
        # Older open panels still persist folds per engine. New panels key by project.
        if group.startswith("@native/project/"):
            pid=group[len("@native/project/"):]
            if pid!="unassigned" and not db.execute("SELECT 1 FROM projects WHERE id=? AND hidden=0",(pid,)).fetchone():
                raise ValueError("无效的会话分组")
        elif group not in ["@native",*("@native/"+e for e in api.ENGINES)]:
            raise ValueError("无效的会话分组")
        with db:
            db.execute("INSERT OR REPLACE INTO meta(key,value) VALUES(?,?)",("nav:"+group,"1" if p["open"] else "0"))
        return dict(ok=True)
    root=p["root"]
    hs.assert_visible(db,root)
    if action=="attach":
        snap=poly.snapshot(api,db,root)
        if not snap:raise ValueError("原生会话不可用")
        item,pairs=snap
        pairs=[x for x in pairs if x[1]]
        selected=p.get("destination",p["project"])
        existing=p.get("room","")
        key=existing or item["engine"]+":poly-"+uuid.uuid4().hex
        count=int(p.get("count",0))
        if count<0 or count>60:raise ValueError("轮次无效")
        with db:
            db.execute("BEGIN IMMEDIATE")
            projects=api.load_projects(db,include_hidden=False)
            rows=api.enrich_sessions(db,[item],projects,api.load_overrides(db))
            if not rows:raise ValueError("原生会话已隐藏")
            source=rows[0]
            known={s["id"] for s in projects}
            current=source["project_id"] if source["project_id"] in known else "unassigned"
            if current!=p["project"]:raise ValueError("所属项目已变动")
            if selected!="unassigned" and selected not in known:raise ValueError("目标项目不可用")
            poly.assert_available(db,root,key)
            if (poly.room(db,root) or poly.member(db,root) or source.get("live_state")=="running"
                    or source.get("execution_root") or source.get("is_sidecar") or source.get("session_kind") in ("feishu","scheduled")):
                raise ValueError("会话已关联、正在执行或不支持接入")
            if existing:
                poly.assert_available(db,key,key)
                target=poly.room(db,key)
                if (not target or target["project"]!=selected or current!=selected or poly.active(db,key)
                        or target["version"]!=p.get("version")):
                    raise ValueError("主会话已变化或不属于当前项目，请重新选择")
                db.execute("UPDATE poly_rooms SET updated=?,version=version+1 WHERE root=?",(hs.now_iso(),key))
            else:
                db.execute("INSERT INTO poly_rooms VALUES(?,?,?,?,?,0,?)",(key,selected,source["title"],source["cwd"],root,hs.now_iso()))
            db.execute("INSERT INTO poly_members(native,root,label,linked,cursor) VALUES(?,?,?,1,?)",(root,key,source["title"],pack(poly.signatures(pairs))))
            if count:poly.append_native(db,key,root,pairs[-count:],"native" if existing else "origin")
        return dict(ok=True,root=key,room=poly.meta(db,poly.room(db,key)))
    room=poly.room(db,root)
    if not room:raise ValueError("请刷新主会话")
    if action=="exclude":
        with db:
            db.execute("BEGIN IMMEDIATE")
            if poly.active(db,root) or poly.room(db,root)["version"]!=p["version"]:raise ValueError("会话已更新，请稍后再试")
            for seq in p["seqs"]:
                if not db.execute("SELECT 1 FROM poly_events WHERE root=? AND seq=? AND kind='native'",(root,seq)).fetchone():
                    raise ValueError("记录不可用")
                db.execute("INSERT OR IGNORE INTO poly_excluded VALUES(?,?)" if p["exclude"] else "DELETE FROM poly_excluded WHERE root=? AND seq=?",(root,seq))
            db.execute("UPDATE poly_rooms SET version=version+1 WHERE root=?",(root,))
        return refresh(db,root)
    if action=="continue-stopped":
        # Read the original instruction server-side. A fresh send uses the usual
        # version and native ownership checks, preserving the cancelled event.
        prev=stopped_before_delivery(db,root,p["job"])
        if not prev or p.get("version")!=room["version"]:raise ValueError("指令已变化，请刷新")
        return poly.send(api,db,directory,dict(root=root,version=room["version"],project_id=prev["project_id"],
            engine=prev["engine"],target=prev["native"],prompt=prev["prompt"],kind=prev["kind"],
            include=bool(prev["until_seq"]),model=prev["model"],reasoning_effort=prev["reasoning_effort"]))
    if action=="draft":raise ValueError("请回到对话中告诉助手需要交付什么。")
    with db:
        db.execute("BEGIN IMMEDIATE")
        hs.assert_visible(db,root)
        r=db.execute("SELECT * FROM poly_requests WHERE root=? AND id=?",(root,p["id"])).fetchone()
        if not r:raise ValueError("没有这条请求")
        if r["kind"]=="write":raise ValueError("旧草稿已保留，请在对话中继续。")
        if r["state"]=="executing" and action=="close" and now()-r["updated"]>90:
            db.execute("UPDATE poly_requests SET state='uncertain',result='操作中断，请先核对原文' WHERE id=?",(r["id"],))
            if r["kind"] in ("search","read"):successor(db,r,"material",dict(question="上次读取未确认，请重新选择"))
            return refresh(db,root)
        if r["state"]!="open":raise ValueError("已处理或正在处理，未重复提交")
        lead=db.execute("SELECT * FROM jobs WHERE id=?",(r["lead"],)).fetchone()
        if lead["status"]!="waiting":raise ValueError("步骤状态已改变，请刷新")
        if r["sid"]:hs.assert_visible(db,r["engine"]+":"+r["sid"])
        body=json.loads(r["body"])
        if action=="deny":
            db.execute("UPDATE poly_requests SET state='denied',result='已拒绝，未继续' WHERE id=?",(r["id"],))
            if db.execute("SELECT 1 FROM poly_requests WHERE lead=? AND state='executing'",(r["lead"],)).fetchone():raise ValueError("正在核对其他操作结果")
            db.execute("UPDATE poly_requests SET state='cancelled',result='本轮已停止' WHERE lead=? AND state='open'",(r["lead"],))
            db.execute("UPDATE jobs SET status='cancelled',finished_at=?,error='未获同意，已保留完成的步骤' WHERE status='waiting' AND (id=? OR id IN (SELECT job FROM poly_requests WHERE lead=?))",(hs.now_iso(),r["lead"],r["lead"]))
            poly.finish(db,r["lead"])
            return refresh(db,root)
        if legacy_preflight(db,r,body):
            if action!="resume":raise ValueError("请刷新后选择继续原指令")
            # The initial request never reached a model. Resume the exact stored
            # job, with no invented material or permissions and no new dispatch.
            db.execute("UPDATE poly_requests SET state='answered',result='已继续原指令',updated=? WHERE id=?",(now(),r["id"]))
            if db.execute("SELECT 1 FROM poly_requests WHERE lead=? AND state IN ('open','executing')",(r["lead"],)).fetchone():
                return refresh(db,root)
            if not db.execute("UPDATE jobs SET status='queued',worker_pid=? WHERE id=? AND status='waiting'",
                              (os.getpid(),r["lead"])).rowcount:raise ValueError("原任务状态已变化")
        elif action=="back" and r["kind"] in ("read","search"):
            db.execute("UPDATE poly_requests SET state='changed',result='重新选择' WHERE id=?",(r["id"],))
            successor(db,r,"material",dict(question="请选择要交给此步骤的材料",choices=body.get("choices",[])))
            return refresh(db,root)
        else:
            if now()-r["created"]>ttl(r["kind"]):raise ValueError("请求已过期，请重新选择或结束")
            if r["kind"]=="material" and body.get("references") and action!="answer":
                raise ValueError("请直接补充材料、文件路径或链接")
            if action not in {"ask":("answer",),"confirm":("confirm",),"material":("choose","lookup","answer"),"read":("allow",),"search":("allow",)}[r["kind"]]:
                raise ValueError("必须通过对应的操作按钮处理")
            db.execute("UPDATE poly_requests SET state='executing',updated=? WHERE id=?",(now(),r["id"]))
    if action=="resume":
        return api.launch(db,directory,r["lead"],lead["cwd"])
    kind=r["kind"];result="";answer="";follow=None;documents=[]
    try:
        if kind=="confirm":
            # Accept only the proposal shown in this room for this waiting job.
            # The original harness resumes. Poly does not execute a tool here.
            answer=pack(dict(action=body["question"],target=body["target"],details=body["details"]))
            result="已确认本次操作"
        elif action=="answer":
            answer=p["answer"].strip()
            if not 0<len(answer)<=48000:raise ValueError("回答或材料需在 48,000 字内，可改用文件路径")
            result=answer
        elif action=="lookup":
            query=p["query"].strip()
            if not 1<=len(query)<=80:raise ValueError("请输入 1 至 80 字的检索关键词")
            until=datetime.now(hs.LOCAL_TZ).replace(microsecond=0)
            follow=("search",dict(docs.account(),query=query,since=(until-timedelta(days=7)).isoformat(),until=until.isoformat(),choices=body.get("choices",[])))
            result="申请查找 · "+query
        elif action=="choose":
            links=docs.links(p["links"])
            if not 1<=len(links)<=2:raise ValueError("一次请选择一至两篇飞书文档")
            labels={x["url"]:x["title"] for x in body.get("choices",[])}
            follow=("read",dict(docs.account(),choices=[dict(title=labels.get(k,k),url=k) for k in links]))
            result="已选 "+str(len(links))+" 篇"
        elif kind=="search":
            choices=docs.search(body)
            result="找到 "+str(len(choices))+" 篇候选"
            follow=("material",dict(question="选择原文或粘贴链接" if choices else "未找到匹配文档，请换关键词或粘贴原文链接",choices=choices))
        elif kind=="read":
            for x in body["choices"]:
                doc=docs.fetch(body,x["url"])
                doc["text"]=doc["text"][:6000]+("…（内容已截取）" if len(doc["text"])>6000 else "")
                documents.append(doc)
            result="已读取 "+"、".join(x["title"]+" · v"+str(x["revision"]) for x in documents)
            answer=pack(documents)
    except Exception as exc:
        reason=str(exc) if isinstance(exc,ValueError) else "未能核对结果"
        with db:
            db.execute("UPDATE poly_requests SET state='open',result=? WHERE id=? AND state='executing'",(reason,r["id"]))
        raise ValueError(reason)
    with db:
        db.execute("BEGIN IMMEDIATE")
        if not db.execute("""UPDATE poly_requests SET state='answered',result=?,answer=?,updated=?
               WHERE state='executing' AND id=?""",(result,answer,now(),r["id"])).rowcount:raise ValueError("状态变化，请核对结果")
        if follow:successor(db,r,*follow)
        seq=db.execute("SELECT seq FROM poly_events WHERE job=?",(r["lead"],)).fetchone()[0]
        for d in documents:register(db,root,d,seq)
        if follow:return refresh(db,root)
        if action=="answer":index(db,root,seq,answer,"用户补充")
        if db.execute("SELECT 1 FROM poly_requests WHERE lead=? AND state IN ('open','executing')",(r["lead"],)).fetchone():
            return refresh(db,root)
        # Only the supervisor gets launched. It re-enters the existing plan at waiting seats.
        db.execute("UPDATE jobs SET status='queued',worker_pid=? WHERE id=? AND status='waiting'",(os.getpid(),r["lead"]))
    return api.launch(db,directory,r["lead"],lead["cwd"])
