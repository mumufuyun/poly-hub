"""Ephemeral decisions tied to exactly one running job and a random request ID."""
import json
import secrets
import time
import execution_control as control


def check_stop(db,jid):
    """Wake the owner of a pending question without fabricating an answer.

    A native prompt in progress must catch this and wait for its *own* stop
    receipt. Before submission or between prompts there is no remote work.
    """
    if control.requested(db,jid):
        raise control.Interrupted("已停止，未提交答复")


def state(db,jid):
    row=db.execute("SELECT native_json FROM jobs WHERE id=? AND status='running'",(jid,)).fetchone()
    if row is None:raise ValueError("任务已停止，未继续执行")
    return json.loads(row[0] or "{}")


def validate_mode(engine,mode):
    supported={"codex":("native","ask","read","full"),"agy":("native","interactive","sandbox","turbo","workspace"),
               "kimi":("native","manual","full"),"deepseek":("native","interactive","full",)}
    if mode!="" and mode not in supported.get(engine,()):
        raise ValueError("该助手无法应用所选权限，未发送")


def pending(db):
    out=[]
    for row in db.execute("""SELECT j.id,j.engine,j.native_json,j.project_id,j.cwd,j.session_id,
              j.resolved_session_id,j.step_index,
              COALESCE(e.root,s.root,f.root,'') AS owner_root,p.position
              FROM jobs j LEFT JOIN poly_events e ON e.job=j.id
              LEFT JOIN studio_parts p ON p.job=j.id LEFT JOIN studio_runs s ON s.id=p.run
              LEFT JOIN studio_runs f ON f.task=j.task_id AND j.task_id!=''
              WHERE j.status='running'
              AND j.native_json!='' ORDER BY j.created_at"""):
        data=json.loads(row["native_json"])
        if data.get("phase")=="input" and control.requested(db,row["id"]):continue
        if data.get("phase")=="active" and data.get("waiting") and row["engine"]=="codex":
            data=dict(phase="input",kind="external",question=data["waiting"],token=data["ticket"],detail="",options=[])
        if data.get("phase")!="input":continue
        out.append(dict(id=row["id"],engine=row["engine"],project=row["project_id"],
            cwd=row["cwd"],session=row["resolved_session_id"] or row["session_id"],
            root=row["owner_root"],step=max(row["position"] or 0,row["step_index"]+1),
            multiple=data.get("multiple",False),fixed=data.get("fixed",False),token=data["token"],kind=data["kind"],scope=data.get("scope","once"),
            question=data["question"],detail=data["detail"],options=data["options"],
            **({"rules":data["rules"]} if data.get("rules") else {})))
    return out


def answer(db,req):
    jid=req.get("job")
    with db:
        db.execute("BEGIN IMMEDIATE")
        x=state(db,jid)
        if control.requested(db,jid):raise ValueError("已请求停止，不再接受答复")
        if x.get("phase")!="input" or x["token"]!=req.get("token"):
            raise ValueError("请求已变化，未重复提交")
        choice=req.get("choice")
        text=req.get("text","")
        if choice not in ("yes","no") or not isinstance(text,str) or len(text)>48000:
            raise ValueError("无效答复")
        if x["kind"]=="confirm" and text:
            # Persistent choices carry a one-request reference, never a rule
            # supplied by the client. A denial cannot select an allow rule.
            kind="allow_always" if choice=="yes" else "reject_always"
            if not any(r["ref"]==text and r["kind"]==kind for r in x.get("rules",())):
                raise ValueError("授权选项已变化，请重新核对")
        if choice=="yes" and x["kind"]=="ask" and not text.strip():
            raise ValueError("请补充回答")
        if choice=="yes" and x.get("fixed"):
            try:values=json.loads(text) if x.get("multiple") else [text]
            except ValueError:raise ValueError("选项无效")
            if (not isinstance(values,list) or not values or any(v not in x["options"] for v in values)
                    or len(set(values))!=len(values)):
                raise ValueError("请从当前选项中选择")
        db.execute("UPDATE jobs SET native_json=? WHERE id=?",
            (json.dumps(dict(phase="answered",token=x["token"],accepted=choice=="yes",text=text),ensure_ascii=False),jid))
    return {"ok":True}


def ask(db,jid,question,detail="",*,options=(),kind="confirm",timeout=86400,scope="once",multiple=False,fixed=False,rules=()):
    token=secrets.token_hex(32)
    if not question or len(question)+len(detail)+len(json.dumps([options,rules],ensure_ascii=False))>180000:
        raise ValueError("授权内容过长或缺失，请在原助手核对")
    data=dict(phase="input",token=token,scope=scope,multiple=multiple,fixed=fixed,question=question,detail=detail,options=list(options),kind=kind)
    if rules:
        if kind!="confirm" or scope!="once" or options:raise ValueError("无效授权范围")
        data["rules"]=rules
    with db:
        db.execute("BEGIN IMMEDIATE")
        check_stop(db,jid)
        old=state(db,jid)
        if old:raise ValueError("上一个请求尚未结束，请核对执行状态")
        db.execute("UPDATE jobs SET native_json=? WHERE id=?",(json.dumps(data,ensure_ascii=False),jid))
    end=time.monotonic()+timeout
    while time.monotonic()<end:
        current=state(db,jid)
        check_stop(db,jid)
        if current.get("token")!=token:raise ValueError("当前请求已失效")
        if current["phase"]=="answered":
            with db:
                db.execute("BEGIN IMMEDIATE")
                check_stop(db,jid)
                if state(db,jid)!=current:raise ValueError("答复已失效")
                db.execute("UPDATE jobs SET native_json='' WHERE id=?",(jid,))
            if rules and current["text"]:
                rule_kind="allow_always" if current["accepted"] else "reject_always"
                if not any(r["ref"]==current["text"] and r["kind"]==rule_kind for r in rules):
                    raise ValueError("授权选项已变化，未继续执行")
                return current["text"]
            if current["accepted"]:return current["text"] if kind=="ask" else True
            return None
        time.sleep(.35)
    raise ValueError("等待答复已超时，未执行所请求的操作")


def sensitive(spec):
    if isinstance(spec,list):return any(sensitive(x) for x in spec)
    if not isinstance(spec,dict):return False
    return bool(spec.get("writeOnly") or spec.get("isSecret") or spec.get("format") in ("password","secret")
                or any(sensitive(x) for x in spec.values()))

def empty_object_schema(schema):
    if not isinstance(schema,dict) or sensitive(schema):return False
    if schema.get("type","object")!="object":return False
    props=schema.get("properties")
    if props is not None and (not isinstance(props,dict) or len(props)>0):return False
    if schema.get("required") or schema.get("minProperties"):return False
    if any(k in schema for k in ("oneOf","anyOf","allOf","$ref","patternProperties")):return False
    if isinstance(schema.get("additionalProperties"),dict):return False
    return True

def form(db,jid,p,source,*,allow_text=False):
    """Resolve all supported questions in order before replying to the original request."""
    schema=p.get("requestedSchema") or {}
    if sensitive(schema):raise ValueError("请在原助手中输入敏感内容")
    if p.get("mode","form")!="form" or not isinstance(schema,dict):return None
    if empty_object_schema(schema):
        # An empty form can still ask for control of another application.
        # The server name alone does not grant that permission.
        message=p.get("message") or p.get("description") or "原生助手请求确认"
        if p.get("serverName"):
            question="确认原生 MCP 授权？"
            detail="服务：%s\n%s"%(source,message)
        else:
            question="确认原生请求？"
            detail="%s\n%s"%(source,message) if source else str(message)
        ok=ask(db,jid,question,detail,kind="confirm",scope="once")
        return {"action":"accept","content":{}} if ok else {"action":"decline"}
    props=schema.get("properties") or {}
    if not isinstance(props,dict) or not 1<=len(props)<=20:return None
    fields=[]
    if set(schema.get("required",props))!=set(props):return None
    for key,spec in props.items():
        if not isinstance(spec,dict) or spec.get("format") or spec.get("writeOnly") or spec.get("isSecret"):
            return None
        multi=spec.get("type")=="array"
        item=spec.get("items",{}) if multi else spec
        if not isinstance(item,dict):return None
        if (allow_text and spec.get("type")=="string" and
                set(spec)<={"type","title","description","minLength","maxLength"}):
            detail=[source,p.get("message"),spec.get("description")]
            fields.append((key,spec,[],False,"\n".join(str(x) for x in detail if x)))
            continue
        entries=item.get("oneOf") or item.get("anyOf") or []
        choices=[e.get("const") for e in entries] or item.get("enum",[])
        if (not isinstance(choices,list) or not choices or len(choices)>100 or
                not all(isinstance(v,str) and v.strip() for v in choices) or len(set(choices))!=len(choices)):
            return None
        detail=[source,p.get("message"),spec.get("description")]
        detail.extend(str(e["const"])+" · "+str(e["description"]) for e in entries if e.get("description"))
        fields.append((key,spec,choices,multi,"\n".join(str(x) for x in detail if x)))
    result={}
    for key,spec,choices,multi,details in fields:
        answer=ask(db,jid,spec.get("title") or key,details,options=choices,kind="ask",multiple=multi,fixed=bool(choices))
        if answer is None:return {"action":"decline"}
        value=json.loads(answer) if multi else answer
        if not choices and not spec.get("minLength",1)<=len(value)<=spec.get("maxLength",48000):
            raise ValueError("文字长度不符合原请求")
        if multi and not spec.get("minItems",1)<=len(value)<=spec.get("maxItems",len(choices)):
            raise ValueError("选择数量不符合原请求")
        result[key]=value
    return {"action":"accept","content":result}
