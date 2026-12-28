"""Bounded @ collaboration. The lead reserves its native thread only for the summary."""
from __future__ import annotations
from concurrent.futures import ThreadPoolExecutor,wait,FIRST_COMPLETED
from pathlib import Path
import json,os,re,time,uuid
import hub_store as hs
import group_control as groups
import agy_review
import live_input
import mention_routes, mention_plan, skill_catalog
from mention_plan import parse_plan
import runtime_options as options
import poly,poly_context,workflow,workspaces,dialogue

KEY="mention_preferences_v1"
NAMES={"codex":"codex","antigravity":"agy","agy":"agy","kimi":"kimi","kimi code":"kimi",
       "deepseek":"deepseek","deepseek harness":"deepseek","dsh":"deepseek"}
PLAN_CONFIRM="确认执行该方案"
PLAN_AFFIRMATIVES={PLAN_CONFIRM,"确认","确认执行","同意","可以","行","好的","开始","开始执行","ok","yes","y"}
ENGINE_LABELS={"codex":"Codex","agy":"Antigravity","kimi":"Kimi","deepseek":"DeepSeek"}
PERMISSION_OPTIONS={
    "codex": ("ask", "full"),
    "agy": ("interactive", "turbo"),
    "kimi": ("manual", "full"),
    "deepseek": ("interactive", "full"),
}
DEFAULT_PERMISSIONS={engine: modes[0] for engine, modes in PERMISSION_OPTIONS.items()}
# This must agree with ui/src/mentions.ts, including unfinished code while typing.
MARKS=re.compile(r'```[\s\S]*?(?:```|$)|~~~[\s\S]*?(?:~~~|$)|``(?:[^`\n]|`(?!`))*(?:``|(?=\n|$))|`[^`\n]*(?:`|(?=\n|$))|(?:https?://|www\.)[^\s，。\u3000\u00a0]+|(?<![a-z0-9_./+%\\@＠-])[@＠](antigravity|agy|codex|kimi(?: code)?|deepseek(?: harness)?|dsh)(?![a-z0-9_@＠/-]|\.[a-z0-9])',re.I|re.ASCII)
MAX=8


class PlanCancelled(Exception):
    """The user closed the plan confirmation without starting execution."""


def names(text):
    return [NAMES[m[1].lower()] for m in MARKS.finditer(text) if m[1]]


def pack(data):
    return json.dumps(data,ensure_ascii=False,separators=(',',':'))


def prefs(db, *, fill_defaults=True):
    row=db.execute("SELECT value FROM meta WHERE key=?",(KEY,)).fetchone()
    data=json.loads(row[0]) if row else {"revision":0,"agents":{}}
    if not isinstance(data,dict):data={}
    data.setdefault("revision",0)
    data.setdefault("agents",{})
    # Distinguish a user's explicit choices from the initial settings shown
    # in the composer. Old clients with no choices keep their legacy policy.
    raw=data.get("permissions")
    permissions={k:v for k,v in raw.items() if v in PERMISSION_OPTIONS.get(k,())} if isinstance(raw,dict) else {}
    data["permissions"]={**DEFAULT_PERMISSIONS,**permissions} if fill_defaults else permissions
    return data


def default_permission(db,engine):
    return prefs(db,fill_defaults=False)["permissions"].get(engine,"")


def validate_permission(engine,mode):
    if mode not in PERMISSION_OPTIONS.get(engine,()):
        raise ValueError("该助手无法应用所选默认权限")


def configure(db,directory,p):
    with db:
        db.execute("BEGIN IMMEDIATE")
        data=prefs(db,fill_defaults=False)
        if p.get("revision")!=data["revision"]:raise ValueError("另一端已更改默认模型，请重新打开设置")
        for item in p.get("agents") or []:
            engine=item["engine"]
            if engine not in workflow.ENGINES:raise ValueError("未知助手")
            model=item.get("model","")
            effort=item.get("reasoning_effort","")
            options.validate(engine,directory,model,effort)
            if model:data["agents"][engine]=dict(model=model,reasoning_effort=effort)
            else:data["agents"].pop(engine,None)
        for item in p.get("permissions") or []:
            engine=item["engine"]
            if engine not in workflow.ENGINES:raise ValueError("未知助手")
            mode=item.get("permission_mode","")
            if mode in ("", "native"):
                continue  # Legacy placeholder, never overwrite a saved choice.
            validate_permission(engine,mode)
            data["permissions"][engine]=mode
        data["revision"]+=1
        db.execute("INSERT OR REPLACE INTO meta(key,value) VALUES (?,?)",(KEY,pack(data)))
    data["permissions"]={**DEFAULT_PERMISSIONS,**data["permissions"]}
    return dict(ok=True,**data)


def handle(api,db,directory,p):
    if p["action"]=="get":return dict(ok=True,**prefs(db))
    if p["action"]=="save":return configure(db,directory,p)
    key=p.get("root")
    engine=p["engine"]
    prompt=p["prompt"].strip()
    invited=names(prompt)
    if not 1<=len(invited)<=MAX or invited!=p["invited"]:
        raise ValueError("请检查正文中的 @ 助手，每轮可点名 1 至 8 次")
    if not MARKS.sub("",prompt).strip(" \n，,。:：、"):raise ValueError("请补充要交给助手的任务")
    if '\0' in prompt:raise ValueError("请删除无效字符")
    picks=skill_catalog.validate(p.get("skills"),engine,prompt,invited,MARKS,mention_routes.TAG)
    saved=prefs(db)
    seats=[]
    for eng in invited:
        choice=dict(engine=eng,**saved["agents"].get(eng,{}))
        options.validate(eng,directory,choice.get("model",""),choice.get("reasoning_effort",""))
        if len(seats)+1 in picks:
            choice["skill"]=picks[len(seats)+1]
        seats.append(choice)
    modes=mention_routes.instructions(prompt,MARKS)
    for match in reversed([m for m in MARKS.finditer(prompt) if m[1]]):
        tag=mention_routes.TAG.match(prompt,match.end())
        if tag:
            suffix=prompt[tag.end():]
            prompt=prompt[:match.end()]+("" if suffix.startswith("【技能 ") else " ")+suffix.lstrip(" ")
    prompt=prompt.strip()
    if not MARKS.sub("",prompt).strip(" ，。:：、"):raise ValueError("请补充要交给助手的任务")
    # A targeted reply is a one-turn call. The summary must not replace
    # the permanent lead, even when it goes to a different assistant.
    if p.get("kind","say") not in ("say","call"):raise ValueError("请在主会话中发起 @ 协作")
    if not key and (p.get("reply_to") or p.get("anchor_seq")):
        raise ValueError("新会话不能引用其他对话的回复")
    kind="call" if key and (p.get("kind")=="call" or p.get("reply_to")) else "say"
    spec=dict(p,kind=kind,prompt=prompt,mention=seats,routes=modes,context_mode="mentions")
    if "retry_graph" in p or str(p.get("token","")).startswith("mention-retry:"):raise ValueError("无效协作请求")
    if key:
        if p.get("cwd"):raise ValueError("已有会话沿用当前工作目录")
        result=poly.send(api,db,directory,spec)
    else:
        pid=p["project_id"]
        if p.get("target") or p.get("version"):raise ValueError("新会话不能指定历史目标")
        if pid!="unassigned" and not db.execute("SELECT 1 FROM projects WHERE id=? AND hidden=0",(pid,)).fetchone():
            raise ValueError("项目已变化，请重新选择")
        key=engine+":poly-"+uuid.uuid4().hex
        spec.update(root=key,target="",version=0,initial=[],new_room=True,
                    source=dict(project_id=pid,title=prompt.splitlines()[0][:60]))
        result=api.spawn_job(db,directory,engine=engine,project_id=pid,prompt=prompt,cwd=p.get("cwd",""),
            extra_dirs=p.get("extra_dirs",[]),model=p.get("model",""),reasoning_effort=p.get("reasoning_effort",""),poly_spec=spec)
    if result.get("job"):
        result["root"]=key
        result["room"]=poly.meta(db,poly.room(db,key))
    return result


def bind(db,jid,spec):
    """Inside the same BEGIN IMMEDIATE as job creation. A duplicate send rolls back both."""
    import studio
    if db.execute("SELECT 1 FROM studio_runs WHERE token=?",(spec["token"],)).fetchone():
        raise ValueError("这次协作已经提交，请查看原会话")
    job=db.execute("SELECT * FROM jobs WHERE id=?",(jid,)).fetchone()
    root=spec["root"]
    room=poly.room(db,root)
    db.execute("INSERT INTO poly_leads(job,phase) VALUES(?,'delegating')",(jid,))
    if spec.get("retry_graph"):
        graph=spec["retry_graph"]
        check_replies(db,graph)
        gid="at-"+uuid.uuid4().hex
        studio.save_run(db,dict(spec,action="mention",mode="shared",prompt=graph["original"]),
                        gid,graph,"",job["cwd"],{})
        db.execute("INSERT INTO studio_parts(job,run,position,role) VALUES(?,?,0,'lead')",(jid,gid))
        return
    context={}
    selected,anchor=poly_context.reply_binding(db,jid)
    material=poly_context.reply_material(db,jid)
    if material:
        # A reply already includes the selected decision(s) and dependency.
        # Do not concatenate arbitrary recent turns, including late summaries.
        context["指定回复"]=material
    elif spec.get("include",True):
        msgs,_=studio.frame(db,dict(root=root,version=room["version"],exclude=jid),room,None)
        if msgs:context["近期消息"]=msgs
        dep=poly_context.dependency(db,root,spec.get("after_job"),2**63-1)
        if dep and not any(text==dep["reply"] for _,text in msgs):
            context["指定前序结果"]=workflow.compact(dep["reply"],4500)
        decisions=[row[0] for row in db.execute("""SELECT r.answer FROM poly_requests r JOIN poly_events e ON e.job=r.lead
            WHERE r.root=? AND r.kind='ask' AND r.state='answered' AND e.status='done'
            AND e.seq NOT IN (SELECT seq FROM poly_excluded WHERE root=?) ORDER BY e.seq DESC,r.rowid DESC LIMIT 5""",(root,root))]
        if decisions:context["近期用户决定"]=[workflow.compact(x,500) for x in decisions[::-1]]
    if spec.get("include",True):
        notes=studio.memory(db,root,room["project"])
        if notes:context["有效记忆"]=notes
    assets=dialogue.inputs(db,jid)
    if assets:context["会话材料引用"]=[{k:x[k] for k in ("url","revision","title")} for x in assets]
    sources=reply_threads(db,root,selected or [anchor]) if selected or anchor else None
    threads=mention_routes.freeze(db,spec,spec["mention"],sources)
    data=dict(seats=spec["mention"],threads=threads,shared=context,steps=[])
    if material:data["reply_source"]=jid
    gid="at-"+uuid.uuid4().hex
    # The visible message retains the selections. Neither the planner nor
    # other delegates receive invocations in their copy of the request.
    plain=spec["prompt"]
    for seat,match in reversed(list(zip(spec["mention"],(m for m in MARKS.finditer(plain) if m[1])))):
        if seat.get("skill"):
            end=match.end()
            tail=plain[end+len(skill_catalog.label(seat["skill"])):]
            plain=plain[:end]+" "+tail.lstrip(" ")
    studio.save_run(db,dict(spec,action="mention",mode="shared",prompt=plain),gid,data,"",job["cwd"],{})
    db.execute("INSERT INTO studio_parts(job,run,position,role) VALUES(?,?,0,'lead')",(jid,gid))


def part(db,jid):
    return db.execute("""SELECT s.*,p.role AS part_role,p.position FROM studio_parts p
        JOIN studio_runs s ON s.id=p.run AND s.kind='mention' WHERE p.job=?""",(jid,)).fetchone()


def job_list(db,gid):
    jobs={r["position"]:groups.public_job(r) for r in db.execute("""SELECT p.position,p.role,j.id,j.status,j.stop_state,j.native_json,j.output,j.error,
        j.engine,coalesce(nullif(j.resolved_session_id,''),j.session_id) sid,j.model,j.reasoning_effort FROM studio_parts p JOIN jobs j ON j.id=p.job
        WHERE p.run=? AND p.position>=-2 ORDER BY p.position""",(gid,))}
    row=db.execute("SELECT context FROM studio_runs WHERE id=?",(gid,)).fetchone()
    if row:
        for pos,jid in json.loads(row[0]).get("reuse",{}).items():
            old=db.execute("""SELECT p.position,p.role,j.id,j.status,j.stop_state,j.native_json,j.output,j.error,j.engine,
                j.resolved_session_id sid,j.model,j.reasoning_effort FROM studio_parts p
                JOIN jobs j ON p.job=j.id WHERE j.id=? AND p.position=? AND p.role='delegate'
                AND j.status IN ('done','failed','cancelled')""",(jid,int(pos))).fetchone()
            if not old or int(pos) in jobs:raise ValueError("原步骤记录已发生变化")
            jobs[int(pos)]=dict(groups.public_job(old),reused=True)
    return jobs


def check_replies(db,data):
    # Retries keep the original reference, never the current last message.
    source=data.get("reply_source")
    if source and poly_context.reply_material(db,source)!=data["shared"]["指定回复"]:
        raise ValueError("引用的回复已变化，请重新选择")


def reply_threads(db,root,selected):
    """Only offer the selected turns' actual workers and summary threads."""
    keys=[]
    for seq in selected:
        row=db.execute("""SELECT e.native,p.run FROM poly_events e LEFT JOIN studio_parts p
            ON p.job=e.job AND p.role='lead' WHERE e.root=? AND e.seq=? AND e.status='done'""",
            (root,seq)).fetchone()
        if not row:raise ValueError("引用的回复已变化，请重新选择")
        if row["run"]:
            for step in job_list(db,row["run"]).values():
                if step["role"]=="delegate" and step["status"]=="done" and step["sid"]:
                    keys.append(step["engine"]+":"+step["sid"])
        if row["native"]:keys.append(row["native"])
    return list(dict.fromkeys(keys))


def lookup(db,jid):
    job=db.execute("SELECT * FROM jobs WHERE id=? AND engine='agy' AND status='failed'",(jid,)).fetchone()
    if not job or not job["error"].startswith(agy_review.DENIED):return
    if not agy_review.headless(Path(job["log_path"])):return
    return agy_review.search_request(job,agy_review.interrupted(job,job["resolved_session_id"]))


def candidates(graph,jobs,index):
    """Only the chosen step and never-run descendants whose other dependencies are satisfied."""
    steps=graph["steps"]
    good={k for k,j in jobs.items() if k>0 and j["status"]=="done"}
    if not set(steps[index-1]["after"])<=good:return []
    ready=[index]
    for _ in steps:
        for n,step in enumerate(steps,1):
            deps=set(step["after"])
            if n not in jobs and n not in ready and deps.intersection(ready) and deps<=good.union(ready):
                ready.append(n)
    return ready


def retry_key(jid):
    return "mention-retry:"+jid


def retry(api,db,directory,p):
    """Rebuild the retry entirely from a frozen server plan, under the room's send lock."""
    hs.reconcile_stale_jobs(db)
    poly.settle(db)
    with db:
        db.execute("BEGIN IMMEDIATE")
        jid=p["lead"]
        run=part(db,jid)
        root=p["root"]
        room=poly.room(db,root)
        if (not run or run["part_role"]!="lead" or run["root"]!=root or not room
            or room["project"]!=run["project"] or room["project"]!=p["project_id"]
            or room["version"]!=p["version"]):
            raise ValueError("协作已变化，请刷新后在原会话重试")
        poly.assert_available(db,root,root)
        lead=db.execute("""SELECT j.*,e.native FROM jobs j JOIN poly_events e ON e.job=j.id
            WHERE j.id=? AND e.root=? AND j.status IN ('done','failed')""",(jid,root)).fetchone()
        if (not lead or lead["project_id"]!=run["project"] or lead["cwd"]!=run["origin"]
                or db.execute("SELECT 1 FROM studio_runs WHERE token=?",(retry_key(jid),)).fetchone()):
            raise ValueError("本轮已重试或无法继续，请查看最新进度")
        jobs=job_list(db,run["id"])
        data=json.loads(run["context"])
        index=p["step"]
        if type(index)!=int or not 1<=index<=len(data["steps"]):raise ValueError("步骤无效")
        before=jobs.get(index)
        step=data["steps"][index-1]
        if (before and (before["status"]!="failed" or before["id"]!=p["expected_job_id"])
            or not before and (not step.get("skip") or p["expected_job_id"])):
            raise ValueError("步骤状态已变化，请刷新")
        todo=candidates(data,jobs,index)
        if not todo:raise ValueError("请先完成依赖步骤")
        if not p["downstream"]:todo=[index]
        search=None
        if p.get("search"):
            if not before or step["access"]!="read":raise ValueError("无法确认查找范围")
            search=lookup(db,before["id"])
            if not search or search["signature"]!=p["search"]:raise ValueError("查找范围已变化，请重新确认")
        for i in todo:
            seat=data["seats"][i-1]
            options.validate(seat["engine"],directory,seat.get("model",""),seat.get("reasoning_effort",""))
            data["steps"][i-1].pop("skip",None)
        for i,node in enumerate(data["steps"],1):
            if i not in jobs and i not in todo and not node.get("not_needed"):node["skip"]="本次未执行"
        data.update(original=run["prompt"],todo=todo,search=search,
                    reuse={str(i):j["id"] for i,j in jobs.items() if i>0 and i not in todo})
        title="重试第 "+str(index)+" 步" if before else "继续第 "+str(index)+" 步"
        if search:title+="（允许本次文件名查找）"
        if len(todo)>1:title+="，成功后继续第 "+"、".join(map(str,todo[1:]))+" 步"
        return _resume_plan(api,db,directory,room,run,lead,data,title)


def resume_stopped(api,db,directory,run,jid):
    """Explicit continuation creates a new main turn with frozen successful evidence."""
    room=poly.room(db,run["root"])
    lead=db.execute("""SELECT j.*,e.native FROM jobs j JOIN poly_events e ON e.job=j.id
        WHERE j.id=? AND e.root=? AND j.status='cancelled'""",(jid,run["root"])).fetchone()
    if not room or not lead or room["project"]!=run["project"]:
        raise ValueError("会话已变化，请重新核对")
    poly.assert_available(db,run["root"],run["root"])
    data=json.loads(run["context"])
    check_replies(db,data)
    jobs=job_list(db,run["id"])
    # Never reuse partial outputs, propagate a one-time authorization, or
    # expand a prior retry to include unrelated steps that were skipped.
    data.pop("search",None)
    data["reuse"]={str(i):j["id"] for i,j in jobs.items()
                   if i>0 and (j["status"]=="done" or j.get("reused"))}
    if data["steps"]:
        data["todo"]=[i for i,step in enumerate(data["steps"],1)
                      if not step.get("skip") and not step.get("not_needed") and str(i) not in data["reuse"]]
    data.setdefault("original",run["prompt"])
    for i in data.get("todo",range(1,len(data["seats"])+1)):
        seat=data["seats"][i-1]
        options.validate(seat["engine"],directory,seat.get("model",""),seat.get("reasoning_effort",""))
    return _resume_plan(api,db,directory,room,run,lead,data,"继续编排 · "+run["prompt"][:100])


def _resume_plan(api,db,directory,room,run,lead,data,title):
    jid,root=lead["id"],run["root"]
    target=lead["native"]
    if not target and lead["session_id"]:
        target=lead["engine"]+":"+lead["session_id"]
    if target:
        poly.assert_available(db,target,root)
        member=poly.member(db,target)
        if not member or member["root"]!=root or poly.split(target)[0]!=lead["engine"]:
            raise ValueError("汇总会话已变化，请刷新")
    spec=dict(root=root,kind="say" if target==room["owner"] else "call",target=target,engine=lead["engine"],
              version=room["version"],project_id=run["project"],prompt=title,mention=data["seats"],
              context_mode="mentions",include=False,token=retry_key(jid),retry_graph=data)
    if data.get("reply_source"):
        refs,_=poly_context.reply_binding(db,data["reply_source"])
        if refs:spec.update(reply_to=refs,kind="call")
    return api.spawn_job(db,directory,engine=lead["engine"],session_id=poly.split(target)[1] if target else "",
        project_id=run["project"],cwd=lead["cwd"],extra_dirs=json.loads(lead["extra_dirs_json"]),
        model=lead["model"],reasoning_effort=lead["reasoning_effort"],prompt=title,poly_spec=spec)


def progress(db,jid):
    run=part(db,jid)
    if not run or run["part_role"]!="lead":return None
    jobs=job_list(db,run["id"])
    lead=jobs[0]
    graph=json.loads(run["context"])
    active=lead["status"] in ("queued","running","waiting")
    available=lead["status"] in ("done","failed") and not db.execute(
        "SELECT 1 FROM studio_runs WHERE token=?",(retry_key(jid),)).fetchone()
    stages=[]
    control=groups.describe(db,run)
    for index,seat in enumerate(graph["seats"],1):
        node=graph["steps"][index-1] if graph["steps"] else {}
        job=jobs.get(index,{})
        denied=job.get("engine")=="agy" and job.get("status")=="failed" and job["error"].startswith(agy_review.DENIED)
        retryable=available and (job.get("status")=="failed" or not job and node.get("skip"))
        retry_steps=candidates(graph,jobs,index) if retryable else []
        search=lookup(db,job["id"]) if retry_steps and denied and node["access"]=="read" else None
        runtime=False
        if denied and node.get("access")=="edit":
            original=db.execute("SELECT * FROM jobs WHERE id=?",(job["id"],)).fetchone()
            runtime=bool(original and agy_review.runtime_denial(original))
        output=node.get("not_needed") or job.get("output","")
        verdict=""
        if graph.get("receipts") and job.get("status")=="done":
            output,_,marker=output.rstrip().rpartition("\n")
            if node["phase"] in ("verify","retest"):
                verdict="pass" if marker.strip(" *`\t").upper()=="HUB_CHECK: PASS" else "issues"
        stages.append(dict(**seat,step=index,stage=node.get("phase","task"),verdict=verdict,
          denied=denied,retry=retry_steps,search=search,runtime=runtime,
          reused=bool(job.get("reused")),route=("resume" if node.get("target") else "new") if job else "",access=node.get("access"),task=node.get("task",""),after=node.get("after",[]),
          status=job.get("status","unneeded" if node.get("not_needed") else "skipped" if node.get("skip") or not active else "pending"),
          stop_state=job.get("stop_state",""),can_retry=bool(control["can_retry"] and
          job.get("status")=="cancelled" and not job.get("reused")),
          job=job.get("id",""),sid=job.get("sid",""),error=agy_review.RUNTIME_ERROR if runtime else node.get("skip") or job.get("error","")[:300],
          output=workflow.compact(output,1500)))
    phase="planning" if not graph["steps"] else "working" if any(s["status"] in ("pending","queued","running") for s in stages) else "summary"
    if phase=="planning" and lead["status"]=="running":
        current=db.execute("SELECT native_json FROM jobs WHERE id=? AND status='running'",(jid,)).fetchone()
        pending=json.loads(current[0] or "{}") if current else {}
        if pending.get("phase")=="input" and pending.get("options")==[PLAN_CONFIRM]:
            phase="confirm"
    if lead["status"]=="waiting":phase="waiting"
    return dict(run=run["id"],control=control,phase=phase if active else lead["status"],steps=stages,lead=jid,
                summary_waiting=active and phase=="summary" and poly.coordinating(db,jid))


def plan_prompt(run,data):
    # Keep titles in the reference block, never in instructions. Repeated
    # mentions of one assistant share a single table of numbered candidates.
    seats=mention_routes.seats_for_plan(data)
    choices={}
    for seat in seats:
        candidates=seat.pop("可选会话")
        if not candidates:continue
        seat["可选会话"]=[item["session"] for item in candidates]
        for item in candidates:choices[item["session"]]=item
    material=dict(data["shared"],席位=seats)
    if choices:
        material["会话"]=list(choices.values())
        route=("session 仅填本席可选编号或 0（新建）。服从指定、续用及用户明确要求，标题仅供匹配，"
               "并行步骤不得共用同一会话。")
    else:
        route="无可选会话，session 填 0。"
    if any(s.get("skill") for s in data["seats"]):
        route+="已选技能由系统按席位调用，task 只写任务与参数，勿添加或转述调用命令。"
    feedback=data.get("plan_feedback") or []
    revision=""
    if feedback:
        material["上一版方案与用户修改意见"]=feedback[-4:]
        revision="用户对上一版方案提出了修改意见，请严格按用户最新意见重新调整分工方案。"
    prompt=("【Poly Hub · @ 分工】"+revision+"只规划，不调用工具、不改文件。请自主理解用户本轮自然语言需求，拆成清晰可执行的步骤（1 至 8 步）。\n"
            "seat 是材料中的席位编号（1 至 N），每个被 @ 到的席位都必须分配至少一步；步骤先后与并行关系完全由你根据任务逻辑自主决定。\n"
            '只返回严格 JSON {"steps":[{"id":1,"seat":1,"phase":"task","task":"任务与交付要求","after":[],"access":"native","session":0,"resume":0}]}。\n'
            "id 从 1 连续编号；after 列出依赖的前序步骤编号（可并行时填 []）；同一席位若有多个步骤，后一步须依赖前一步，"
            "需续接同席前序会话时 resume 填对应前序步骤编号且 session 填 0，否则 resume 填 0。"
            "access 默认 native（仅作备注，context/read/edit 不改变原生权限）；phase 默认 task。\n"
            "保留必要材料与用户限制，不增派未 @ 到的助手、不添加未授权的工作。"
            +route+"\n用户本轮原话："+run["prompt"])
    return poly_context.wrap(pack(material),prompt)


def needs_confirmation(data,steps):
    return len(data["seats"])>=2 or len(steps)>=2


def format_plan_preview(data,steps):
    seats=data["seats"]
    threads=data.get("threads",[])
    lines=[f"主助手规划了共 {len(steps)} 步协作方案（点击「{PLAN_CONFIRM}」开始派发，或直接在下方输入修改意见让主助手调整）：",""]
    for pos,step in enumerate(steps,1):
        seat=seats[step["seat"]-1]
        label=ENGINE_LABELS.get(seat["engine"],seat["engine"])
        meta=[]
        if step["after"]:
            meta.append("依赖第 "+"、".join(map(str,step["after"]))+" 步")
        else:
            meta.append("并行" if len(steps)>1 else "独立执行")
        if step.get("resume"):
            meta.append(f"续接第 {step['resume']} 步会话")
        else:
            thread_idx=seat.get("pin",step.get("session",0))
            if thread_idx and 1<=thread_idx<=len(threads):
                title=threads[thread_idx-1].get("label","").strip()
                meta.append(f"续用会话「{title}」" if title else "续用已有会话")
            else:
                meta.append("新建会话")
        if seat.get("skill"):
            meta.append("技能："+seat["skill"]["name"])
        lines.append(f"{pos}. [{label}]（{' · '.join(meta)}）")
        lines.append("   "+step["task"])
        lines.append("")
    return "\n".join(lines).rstrip()


def confirm_plan(db,lead,run,data,steps):
    detail=format_plan_preview(data,steps)
    answer=live_input.ask(db,lead["id"],"请确认编排方案",detail,options=[PLAN_CONFIRM],kind="ask",fixed=False)
    if answer is None:
        raise PlanCancelled("已取消本次编排，未派发子任务")
    text=answer.strip()
    if text in PLAN_AFFIRMATIVES or text.lower() in PLAN_AFFIRMATIVES:
        return True,""
    return False,text


def _planner_error(db,plan):
    err=(plan.get("error") or "").strip()
    if err and not err.startswith("进程退出码"):
        return err[:250]
    row=db.execute("SELECT log_path FROM jobs WHERE id=?",(plan["id"],)).fetchone()
    if row and row[0]:
        try:
            for line in reversed(Path(row[0]).read_text(encoding="utf-8",errors="replace").splitlines()[-80:]):
                try:event=json.loads(line)
                except ValueError:continue
                if not isinstance(event,dict):continue
                if event.get("type")=="turn.failed":
                    msg=((event.get("error") or {}).get("message") or "").strip()
                    if msg:return msg[:250]
                if event.get("type")=="error":
                    msg=str(event.get("message") or "").strip()
                    if msg and not msg.startswith("Reconnecting"):return msg[:250]
        except OSError:
            pass
    return err[:250]


def delegate_prompt(run,data,i,jobs):
    step=data["steps"][i-1]
    content=dict(data["shared"])
    if step["after"]:
        content["前序结果"]=[dict(step=k,agent=jobs[k]["engine"],result=workflow.compact(jobs[k]["output"],3800))
                             for k in step["after"]]
    # An exact single-mention assignment already carries the user's entire
    # instruction. Keep the original in every other case, including negations.
    original=run["prompt"]
    tag=MARKS.match(original)
    # Strip only a leading @ token, never other text from the instruction.
    untagged=original[tag.end():].strip() if tag and tag[1] else original
    if len(data["steps"])!=1 or step["task"] not in (original,untagged):
        content["完整请求仅供理解"]=original
    duty=f"你负责第 {i} 步，共 {len(data['steps'])} 步。完整执行本步列出的工作，后续步骤由主助手调度。遵守用户授权和限制，不重复派发。"
    if data.get("receipts"):
        duty+=mention_plan.instruction(step)
    else:
        duty+="报告结果、依据及未完成项。"
    if content or data.get("receipts"):return poly_context.wrap(pack(content),duty+"\n"+step["task"])
    # A fresh delegate still needs an envelope for inflight.mark to attach
    # the native session before the harness returns its permanent ID.
    return poly_context.PREFIX+duty+poly_context.BOUNDARY+step["task"]


def publish(db,run,data):
    db.execute("UPDATE studio_runs SET context=? WHERE id=?",(pack(data),run["id"]))


def enqueue(db,directory,lead,run,position,choice,prompt,access,session_id=""):
    jid="job-"+uuid.uuid4().hex[:16]
    paths=hs.get_paths(directory)
    # Only internal planning runs in an empty directory. A model label never changes user access.
    internal=position < 0
    if internal:
        _,places,_=workspaces.prepare(paths["root"],"","empty",1)
        cwd=places[0]
    else:
        cwd=lead["cwd"]
    role={-2:"internal_summary",-1:"planner"}.get(position,"delegate")
    db.execute("""INSERT INTO jobs(id,engine,project_id,cwd,prompt,model,reasoning_effort,created_at,worker_pid,log_path,extra_dirs_json,session_id)
        VALUES(?,?,?,?,?,?,?,?,?,?,?,?)""",(jid,choice["engine"],lead["project_id"],cwd,prompt,choice.get("model",""),
        choice.get("reasoning_effort",""),hs.now_iso(),os.getpid(),str(paths["logs"]/(jid+".log")),
        lead["extra_dirs_json"] if not internal else "[]",session_id))
    if position>0 and choice.get("skill"):
        db.execute("UPDATE jobs SET skill_json=? WHERE id=?",(pack(choice["skill"]),jid))
    db.execute("INSERT INTO studio_parts(job,run,position,role,selected) VALUES (?,?,?,?,?)",
        (jid,run["id"],position,role,"[]"))
    return jid


def ensure_active(db,jid):
    if not db.execute("SELECT 1 FROM jobs WHERE id=? AND status='running'",(jid,)).fetchone():
        raise ValueError("本轮协作已停止")


def claim_summary(db,lead,run,sid):
    """Promote one coordinator to a real writer. Never hold SQLite while waiting.

    Old workers have no marker; they already own their native session. The
    transaction below races ordinary sends, other summaries and queued work
    using the very same session_busy() check as bridge.spawn_job().
    """
    jid=lead["id"]
    delay=.10
    while True:
        with db:
            db.execute("BEGIN IMMEDIATE")
            ensure_active(db,jid)
            if groups.gate(db,run["id"]):
                groups.park(db,jid)
                return None
            room=poly.room(db,run["root"])
            if not room or room["project"]!=lead["project_id"]:
                raise ValueError("主会话归属已变化，未发送汇总")
            poly.assert_available(db,run["root"],run["root"])
            if sid:
                key=lead["engine"]+":"+sid
                poly.assert_available(db,key,run["root"])
                if not poly.member(db,key):raise ValueError("原生会话已解除关联，未发送汇总")
            if not poly.session_busy(db,lead["engine"],sid,jid):
                db.execute("UPDATE poly_leads SET phase='summary' WHERE job=?",(jid,))
                # Keep using the existing thread, but label a delayed summary
                # without copying the intervening foreground turn into it.
                return bool(sid and db.execute("""SELECT 1 FROM poly_events current
                    JOIN poly_events newer ON newer.root=current.root AND newer.seq>current.seq
                    WHERE current.job=? AND newer.native=? AND newer.status='done' LIMIT 1""",
                    (jid,key)).fetchone())
            db.execute("UPDATE poly_leads SET phase='ready' WHERE job=? AND phase='delegating'",(jid,))
        # A separate process can cancel this job or answer a pending native
        # approval while we wait. Keep polling read-only until the thread frees.
        while poly.session_busy(db,lead["engine"],sid,jid) and not groups.gate(db,run["id"]):
            ensure_active(db,jid)
            time.sleep(delay)
            delay=min(.7,delay*1.4)


def plan_steps(db, directory, lead, run, data, execute_one):
    # Planning runs in an empty, tool-limited directory; multi-step or
    # multi-assistant plans are confirmed (or revised with user feedback)
    # before any delegate starts.
    while True:
        with db:
            db.execute("BEGIN IMMEDIATE")
            ensure_active(db, lead["id"])
            if groups.gate(db, run["id"]):
                groups.park(db, lead["id"])
                return
            check_replies(db, data)
            previous = job_list(db, run["id"]).get(-1)
            if not previous:
                prompt = plan_prompt(run, data)
                planner = enqueue(db, directory, lead, run, -1, dict(lead), prompt, "context")
        if not previous:
            execute_one(directory, planner)
        ensure_active(db, lead["id"])
        plan = job_list(db, run["id"])[-1]
        if plan["status"] != "done":
            raise ValueError("主助手规划失败，未派发子任务。" + _planner_error(db, plan))
        steps = parse_plan(plan["output"], data["seats"], run["prompt"])
        if not needs_confirmation(data, steps):
            return steps
        ok, feedback = confirm_plan(db, lead, run, data, steps)
        if ok:
            return steps
        with db:
            db.execute("BEGIN IMMEDIATE")
            ensure_active(db, lead["id"])
            groups.archive_attempt(db, run["id"], plan["id"])
            history = list(data.get("plan_feedback") or [])
            history.append(dict(方案=steps, 修改意见=feedback))
            data["plan_feedback"] = history[-4:]
            publish(db, run, data)


def execute(db,directory,lead,run,execute_one):
    """One supervising worker, with a separate normal job/CLI per delegate."""
    data=json.loads(run["context"])
    existing=job_list(db,run["id"])
    if data.get("steps"):
        steps=data["steps"]
        todo=set(data.get("todo",range(1,len(steps)+1)))
        todo={i for i in todo if (i not in existing and not steps[i-1].get("skip") and not steps[i-1].get("not_needed")) or existing.get(i,{}).get("status")=="waiting"}
    else:
        steps=plan_steps(db,directory,lead,run,data,execute_one)
        if not steps:return
        mention_plan.bind(data,steps)
        mention_routes.resolve(db,lead,run,data,steps)
        todo=set(range(1,len(steps)+1))
    running={}
    with ThreadPoolExecutor(max_workers=4) as pool:
        while todo or running:
            with db:
                db.execute("BEGIN IMMEDIATE")
                ensure_active(db,lead["id"])
                check_replies(db,data)
                jobs=job_list(db,run["id"])
                launch=[];before=len(todo)
                waiting_on=[]
                paused=bool(groups.gate(db,run["id"]))
                if paused and not running:
                    publish(db,run,data)
                    groups.park(db,lead["id"])
                    return
                for i in ([] if paused else sorted(todo)):
                    if i not in todo:continue
                    step=steps[i-1]
                    seat=data["seats"][i-1]
                    deps=step["after"]
                    # A user stop only blocks its descendants. Independent work
                    # remains eligible and failed (rather than stopped) branches
                    # retain the existing skip-and-summarize behavior.
                    if any(k in jobs and (jobs[k]["status"]=="cancelled" or jobs[k]["stop_state"]=="unconfirmed")
                           for k in deps):continue
                    if any(steps[k-1].get("skip") or (k in jobs and jobs[k]["status"]=="failed") for k in deps):
                        step["skip"]="前序步骤未完成，已跳过"
                        todo.remove(i)
                        continue
                    if any(k not in jobs or jobs[k]["status"]!="done" or k in running.values() for k in deps):continue
                    clean=mention_plan.clean_review_tail(steps,jobs,i)
                    if clean and set(clean)<=todo:
                        for n in clean:
                            steps[n-1]["not_needed"]="独立验证通过，无需修复或复测"
                            todo.remove(n)
                        continue
                    access=step["access"]
                    if len(running)+len(launch)>=4:break
                    if i in jobs:
                        jid=jobs[i]["id"]
                        if db.execute("SELECT 1 FROM poly_requests WHERE job=? AND state IN ('open','executing')",(jid,)).fetchone():continue
                        if not db.execute("UPDATE jobs SET status='queued',worker_pid=? WHERE id=? AND status='waiting'",(os.getpid(),jid)).rowcount:
                            raise ValueError("步骤已变化，请先核对")
                    else:
                        sid=""
                        if step.get("resume"):
                            source=jobs[step["resume"]]
                            if not source["sid"] or source["engine"]!=seat["engine"]:
                                raise ValueError(f"第 {i} 步缺少可核实的前序会话，未改派")
                            step["target"]=source["engine"]+":"+source["sid"]
                        if step.get("target"):
                            engine,pinned=poly.split(step["target"])
                            if poly.session_busy(db,engine,pinned,lead["id"]):
                                waiting_on.append((engine,pinned))
                                continue
                            sid=mention_routes.check(db,run["root"],lead["id"],step["target"],seat["engine"],access)
                        jid=enqueue(db,directory,lead,run,i,seat,delegate_prompt(run,data,i,jobs),access,sid)
                    todo.remove(i);launch.append((i,jid))
                publish(db,run,data)
            for i,jid in launch:running[pool.submit(execute_one,directory,jid)]=i
            if running:
                done,_=wait(running,return_when=FIRST_COMPLETED)
                for f in done:
                    f.result()
                    del running[f]
            elif todo and len(todo)==before:
                if dialogue.checkpoint(db,lead["id"]):return
                if waiting_on:
                    # Keep pinned workers on their own thread; other ready
                    # steps above were still eligible to run in parallel.
                    while not groups.gate(db,run["id"]) and all(poly.session_busy(db,eng,sid,lead["id"]) for eng,sid in waiting_on):
                        ensure_active(db,lead["id"])
                        time.sleep(.35)
                    continue
                if _wait_for_retry(db,run,lead["id"]):return
                raise ValueError("没有可继续的步骤，协作已停止")
    ensure_active(db,lead["id"])
    jobs=job_list(db,run["id"])
    if dialogue.checkpoint(db,lead["id"]):return
    if _wait_for_retry(db,run,lead["id"]):return
    results=[]
    for i,step in enumerate(steps,1):
        j=jobs.get(i,{})
        ok=j.get("status")=="done"
        results.append(dict(步骤=i,阶段=step.get("phase","task"),助手=data["seats"][i-1]["engine"],分工=step["task"],沿用已有结果=bool(j.get("reused")),状态=j.get("status","unneeded" if step.get("not_needed") else "skipped"),
            结果=workflow.compact(j["output"],4500) if ok else step.get("not_needed") or step.get("skip") or j.get("error","")[:400]))
        if not ok and j.get("output"):
            results[-1]["未通过的证据"]=workflow.compact(j["output"],1500)
    if not any(j["状态"]=="done" for j in results):raise ValueError("本轮协作未取得有效结果，请展开各步骤查看原因")
    return results


def _wait_for_retry(db,run,lead):
    with db:
        db.execute("BEGIN IMMEDIATE")
        ensure_active(db,lead)
        if groups.gate(db,run["id"]) or db.execute("""SELECT 1 FROM studio_parts p JOIN jobs j
            ON p.job=j.id WHERE p.run=? AND p.position>0
            AND (j.status IN ('cancelled','waiting') OR j.stop_state='unconfirmed')""",
            (run["id"],)).fetchone():
            groups.park(db,lead)
            return True
    return False


def completion_error(db, jid, sid, output):
    """Validate receipts inside the same transaction as job and conversation completion."""
    run = part(db, jid)
    if not run or run["part_role"] not in ("lead", "delegate"):
        return ""
    graph = json.loads(run["context"])
    if not graph.get("receipts"):
        return ""
    jobs = job_list(db, run["id"])
    steps = graph["steps"]
    if run["part_role"] == "lead":
        missing = [str(i) for i in range(1, len(steps)+1)
                   if jobs.get(i, {}).get("status") != "done" and not steps[i-1].get("not_needed")]
        if missing:
            return "协作未完成，第 " + "、".join(missing) + " 步未通过或未执行。请展开步骤查看证据。"
        return ""
    pos = run["position"]
    step = steps[pos-1]
    if step["phase"] in ("verify", "retest"):
        engine = jobs[pos]["engine"]
        if not sid:
            return "缺少独立验证的原生会话标识，未确认验证结果"
        key = engine + ":" + sid
        if not step.get("target") and poly.member(db, key):
            return "独立验证返回了已有会话，未确认验证结果"
        for i, job in jobs.items():
            if i <= 0 or i == pos or job["engine"] != engine:
                continue
            if steps[i-1]["phase"] in ("task", "fix") and job["sid"] == sid:
                return "验证与开发使用同一原生会话，未确认独立性"
    return mention_plan.receipt_error(graph, pos, output)
