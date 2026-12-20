"""Ephemeral decisions tied to exactly one running job and a random request ID."""
import json
import secrets
import time


def state(db,jid):
    row=db.execute("SELECT native_json FROM jobs WHERE id=? AND status='running'",(jid,)).fetchone()
    if row is None:raise ValueError("任务已停止，未继续执行")
    return json.loads(row[0] or "{}")


def pending(db):
    out=[]
    for row in db.execute("""SELECT j.id,j.engine,j.native_json,j.project_id,j.cwd,j.session_id,
              j.resolved_session_id,j.step_index FROM jobs j WHERE j.status='running'
              AND j.native_json!='' ORDER BY j.created_at"""):
        data=json.loads(row["native_json"])
        if data.get("phase")!="input":continue
        out.append(dict(id=row["id"],engine=row["engine"],project=row["project_id"],
            cwd=row["cwd"],session=row["resolved_session_id"] or row["session_id"],
            step=row["step_index"]+1,token=data["token"],kind=data["kind"],scope=data.get("scope","once"),
            question=data["question"],detail=data["detail"],options=data["options"]))
    return out


def answer(db,req):
    jid=req.get("job")
    with db:
        db.execute("BEGIN IMMEDIATE")
        x=state(db,jid)
        if x.get("phase")!="input" or x["token"]!=req.get("token"):
            raise ValueError("请求已变化，未重复提交")
        choice=req.get("choice")
        text=req.get("text","")
        if choice not in ("yes","no") or not isinstance(text,str) or len(text)>48000:
            raise ValueError("无效答复")
        if choice=="yes" and x["kind"]=="ask" and not text.strip():
            raise ValueError("请补充回答")
        db.execute("UPDATE jobs SET native_json=? WHERE id=?",
            (json.dumps(dict(phase="answered",token=x["token"],accepted=choice=="yes",text=text),ensure_ascii=False),jid))
    return {"ok":True}


def ask(db,jid,question,detail="",*,options=(),kind="confirm",timeout=86400,scope="once"):
    token=secrets.token_hex(32)
    if not question or len(question)+len(detail)>180000:
        raise ValueError("授权内容过长或缺失，请在原助手核对")
    data=dict(phase="input",token=token,scope=scope,question=question,detail=detail,options=list(options),kind=kind)
    with db:
        db.execute("BEGIN IMMEDIATE")
        old=state(db,jid)
        if old:raise ValueError("上一个请求尚未结束，请核对执行状态")
        db.execute("UPDATE jobs SET native_json=? WHERE id=?",(json.dumps(data,ensure_ascii=False),jid))
    end=time.monotonic()+timeout
    while time.monotonic()<end:
        current=state(db,jid)
        if current.get("token")!=token:raise ValueError("当前请求已失效")
        if current["phase"]=="answered":
            with db:
                db.execute("BEGIN IMMEDIATE")
                if state(db,jid)!=current:raise ValueError("答复已失效")
                db.execute("UPDATE jobs SET native_json='' WHERE id=?",(jid,))
            if current["accepted"]:return current["text"] if kind=="ask" else True
            return None
        time.sleep(.35)
    raise ValueError("等待答复已超时，未执行所请求的操作")
