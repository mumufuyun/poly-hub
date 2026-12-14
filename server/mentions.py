"""Bounded @ collaboration. The lead owns one visible turn and the workspace lease."""
from __future__ import annotations
from concurrent.futures import ThreadPoolExecutor,wait,FIRST_COMPLETED
from pathlib import Path
import json,os,re,uuid
import hub_store as hs
import runtime_options as options
import poly,poly_context,workflow,workspaces

KEY="mention_preferences_v1"
NAMES={"codex":"codex","antigravity":"agy","agy":"agy","kimi":"kimi","kimi code":"kimi",
       "deepseek":"deepseek","deepseek harness":"deepseek","dsh":"deepseek"}
# This must agree with ui/src/mentions.ts, including unfinished code while typing.
MARKS=re.compile(r'```[\s\S]*?(?:```|$)|~~~[\s\S]*?(?:~~~|$)|``(?:[^`\n]|`(?!`))*(?:``|(?=\n|$))|`[^`\n]*(?:`|(?=\n|$))|(?:https?://|www\.)[^\s，。\u3000\u00a0]+|(?<![a-z0-9_./+%\\@＠-])[@＠](antigravity|agy|codex|kimi(?: code)?|deepseek(?: harness)?|dsh)(?![a-z0-9_@＠/-]|\.[a-z0-9])',re.I|re.ASCII)
MAX=8


def names(text):
    return [NAMES[m[1].lower()] for m in MARKS.finditer(text) if m[1]]


def pack(data):
    return json.dumps(data,ensure_ascii=False,separators=(',',':'))


def prefs(db):
    row=db.execute("SELECT value FROM meta WHERE key=?",(KEY,)).fetchone()
    return json.loads(row[0]) if row else {"revision":0,"agents":{}}


def configure(db,directory,p):
    with db:
        db.execute("BEGIN IMMEDIATE")
        data=prefs(db)
        if p.get("revision")!=data["revision"]:raise ValueError("另一端已更改默认模型，请重新打开设置")
        for item in p.get("agents") or []:
            engine=item["engine"]
            if engine not in workflow.ENGINES:raise ValueError("未知助手")
            model=item.get("model","")
            effort=item.get("reasoning_effort","")
            options.validate(engine,directory,model,effort)
            if model:data["agents"][engine]=dict(model=model,reasoning_effort=effort)
            else:data["agents"].pop(engine,None)
        data["revision"]+=1
        db.execute("INSERT OR REPLACE INTO meta(key,value) VALUES (?,?)",(KEY,pack(data)))
    return dict(ok=True,**data)


def handle(api,db,directory,p):
    if p["action"]=="get":return dict(ok=True,**prefs(db))
    if p["action"]=="save":return configure(db,directory,p)
    key=p.get("root")
    engine=p["engine"]
    prompt=p["prompt"].strip()
    invited=names(prompt)
    if not 1<=len(invited)<=MAX or invited!=p["invited"]:
        raise ValueError("请检查正文中的 @ 助手，每轮可安排 1 至 8 个步骤")
    if not MARKS.sub("",prompt).strip(" \n，,。:：、"):raise ValueError("请补充要交给助手的任务")
    if '\0' in prompt:raise ValueError("请删除无效字符")
    saved=prefs(db)
    seats=[]
    for eng in invited:
        choice=dict(engine=eng,**saved["agents"].get(eng,{}))
        options.validate(eng,directory,choice.get("model",""),choice.get("reasoning_effort",""))
        seats.append(choice)
    spec=dict(p,kind="say",prompt=prompt,mention=seats,context_mode="mentions")
    if key:
        if p.get("cwd") or p.get("extra_dirs"):raise ValueError("已有会话沿用当前工作目录")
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
    context={}
    if spec.get("include",True):
        msgs,_=studio.frame(db,dict(root=root,version=room["version"],exclude=jid),room,None)
        context={"近期消息":msgs,"有效记忆":studio.memory(db,root,room["project"])}
    data=dict(seats=spec["mention"],shared=context,steps=[])
    gid="at-"+uuid.uuid4().hex
    studio.save_run(db,dict(spec,action="mention",mode="shared"),gid,data,"",job["cwd"],{})
    db.execute("INSERT INTO studio_parts(job,run,position,role) VALUES(?,?,0,'lead')",(jid,gid))


def part(db,jid):
    return db.execute("""SELECT s.*,p.role AS part_role,p.position FROM studio_parts p
        JOIN studio_runs s ON s.id=p.run AND s.kind='mention' WHERE p.job=?""",(jid,)).fetchone()


def job_list(db,gid):
    return {r["position"]:dict(r) for r in db.execute("""SELECT p.position,p.role,j.id,j.status,j.output,j.error,
        j.engine,j.resolved_session_id sid,j.model,j.reasoning_effort FROM studio_parts p JOIN jobs j ON j.id=p.job
        WHERE p.run=? ORDER BY p.position""",(gid,))}


def progress(db,jid):
    run=part(db,jid)
    if not run or run["part_role"]!="lead":return None
    jobs=job_list(db,run["id"])
    lead=jobs[0]
    graph=json.loads(run["context"])
    active=lead["status"] in ("queued","running")
    stages=[]
    for index,seat in enumerate(graph["seats"],1):
        node=graph["steps"][index-1] if graph["steps"] else {}
        job=jobs.get(index,{})
        stages.append(dict(**seat,step=index,task=node.get("task",""),after=node.get("after",[]),
          status=job.get("status","skipped" if node.get("skip") or not active else "pending"),
          job=job.get("id",""),sid=job.get("sid",""),error=node.get("skip") or job.get("error","")[:300],
          output=workflow.compact(job.get("output",""),1500)))
    phase="planning" if not graph["steps"] else "working" if any(s["status"] in ("pending","queued","running") for s in stages) else "summary"
    return dict(phase=phase if active else lead["status"],steps=stages)


def parse_plan(text,seats):
    error="主助手未返回可执行的 @ 分工，未派发子任务。请明确每位助手的具体任务。"
    clean=re.sub(r'^```(?:json)?\s*|\s*```$', '', text.strip(), flags=re.I)
    try:doc=json.loads(clean)
    except ValueError:raise ValueError(error) from None
    items=doc.get("steps") if isinstance(doc,dict) and set(doc)=={"steps"} else None
    if not isinstance(items,list) or len(items)!=len(seats):raise ValueError(error)
    out=[]
    for i,(item,seat) in enumerate(zip(items,seats),1):
        if not isinstance(item,dict) or set(item)!={"id","task","after","access"}:raise ValueError(error)
        task=item["task"]
        after=item["after"]
        if (type(item["id"])!=int or item["id"]!=i or not isinstance(task,str) or not 1<=len(task.strip())<=1800
            or '\0' in task or item["access"] not in ("context","read","edit") or not isinstance(after,list)
            or any(type(k)!=int or not 1<=k<=len(seats) or k==i for k in after)
            or len(set(after))!=len(after)):raise ValueError(error)
        out.append(dict(task=task.strip(),after=after,access=item["access"]))
    pending=set(range(1,len(out)+1))
    while pending:
        ready={i for i in pending if not pending.intersection(out[i-1]["after"])}
        if not ready:raise ValueError("分工出现循环依赖，已停止派发")
        pending-=ready
    return out


def plan_prompt(run,data):
    seats=[{"id":i,"agent":s["engine"]} for i,s in enumerate(data["seats"],1)]
    return poly_context.wrap(pack(data["shared"]),"""【Poly Hub · @ 分工】
你是主助手。只规划，不调用工具、不修改文件、不执行子任务。依据用户原话把每次 @ 分配给对应助手，职责按提及顺序编号，每次 @ 恰好一步。即使同名也保留独立步骤。
只返回严格 JSON，格式为 {"steps":[{"id":1,"task":"具体任务及交付要求","after":[],"access":"context"}]}。
after 是本步所需的前序编号数组。先后、复核、基于前一步的任务须有依赖。互不依赖的任务可并行。不得增加助手、扩大用户授权或额外行动。
access 只取 context（仅需对话、独立分析或资料研究）、read（需要读取项目或验证产物）、edit（仅限用户明确要求修改工作区文件）。你将在最后另行汇总，无需安排额外汇总步骤。
对应席位："""+pack(seats)+"\n用户本轮原话："+run["prompt"])


def delegate_prompt(run,data,i,jobs):
    step=data["steps"][i-1]
    sources=[dict(step=k,agent=jobs[k]["engine"],result=workflow.compact(jobs[k]["output"],3800)) for k in step["after"]]
    content=dict(data["shared"],前序结果=sources,完整请求仅供理解=run["prompt"])
    scope={"context":"只做分析，不访问项目文件，不写入外部目录。","read":"只读取和检查项目，不修改文件。",
           "edit":"仅在用户明确授权的项目文件范围内完成本步，不覆盖无关修改。"}[step["access"]]
    return poly_context.wrap(pack(content),f"只完成下面的第 {i} 步，提供结果和依据。{scope}不得自行调用其他助手或执行其他步骤，不发送外部消息。\n"+step["task"])


def publish(db,run,data):
    db.execute("UPDATE studio_runs SET context=? WHERE id=?",(pack(data),run["id"]))


def enqueue(db,directory,lead,run,position,choice,prompt,access):
    jid="job-"+uuid.uuid4().hex[:16]
    paths=hs.get_paths(directory)
    if access=="context":
        _,places,_=workspaces.prepare(paths["root"],"","empty",1)
        cwd=places[0]
    else:
        cwd=lead["cwd"]
    role="planner" if position<0 else "delegate"
    db.execute("""INSERT INTO jobs(id,engine,project_id,cwd,prompt,model,reasoning_effort,created_at,worker_pid,log_path,extra_dirs_json)
        VALUES(?,?,?,?,?,?,?,?,?,?,?)""",(jid,choice["engine"],lead["project_id"],cwd,prompt,choice.get("model",""),
        choice.get("reasoning_effort",""),hs.now_iso(),os.getpid(),str(paths["logs"]/(jid+".log")),
        lead["extra_dirs_json"] if access!="context" else "[]"))
    db.execute("INSERT INTO studio_parts(job,run,position,role,selected) VALUES (?,?,?,?,?)",
        (jid,run["id"],position,role,"[]"))
    return jid


def ensure_active(db,jid):
    if not db.execute("SELECT 1 FROM jobs WHERE id=? AND status='running'",(jid,)).fetchone():
        raise ValueError("本轮协作已停止")


def execute(db,directory,lead,run,execute_one):
    """One supervising worker, with a separate normal job/CLI per delegate."""
    data=json.loads(run["context"])
    with db:
        db.execute("BEGIN IMMEDIATE")
        ensure_active(db,lead["id"])
        planner=enqueue(db,directory,lead,run,-1,dict(lead),plan_prompt(run,data),"context")
    execute_one(directory,planner)
    ensure_active(db,lead["id"])
    plan=job_list(db,run["id"])[-1]
    if plan["status"]!="done":raise ValueError("主助手规划失败，未派发子任务。"+plan["error"][:250])
    steps=data["steps"]=parse_plan(plan["output"],data["seats"])
    todo=set(range(1,len(steps)+1))
    running={}
    with ThreadPoolExecutor(max_workers=4) as pool:
        while todo or running:
            with db:
                db.execute("BEGIN IMMEDIATE")
                ensure_active(db,lead["id"])
                jobs=job_list(db,run["id"])
                launch=[];before=len(todo)
                for i in sorted(todo):
                    step=steps[i-1]
                    seat=data["seats"][i-1]
                    deps=step["after"]
                    if any(steps[k-1].get("skip") or (k in jobs and jobs[k]["status"] in ("failed","cancelled")) for k in deps):
                        step["skip"]="前序步骤未完成，已跳过"
                        todo.remove(i)
                        continue
                    if any(k not in jobs or jobs[k]["status"]!="done" for k in deps):continue
                    access=step["access"]
                    if len(running)+len(launch)>=4:break
                    jid=enqueue(db,directory,lead,run,i,seat,delegate_prompt(run,data,i,jobs),access)
                    todo.remove(i);launch.append((i,jid))
                publish(db,run,data)
            for i,jid in launch:running[pool.submit(execute_one,directory,jid)]=i
            if running:
                done,_=wait(running,return_when=FIRST_COMPLETED)
                for f in done:
                    f.result()
                    del running[f]
            elif todo and len(todo)==before:
                raise ValueError("没有可继续的步骤，协作已停止")
    ensure_active(db,lead["id"])
    jobs=job_list(db,run["id"])
    results=[]
    for i,step in enumerate(steps,1):
        j=jobs.get(i,{})
        ok=j.get("status")=="done"
        results.append(dict(步骤=i,助手=data["seats"][i-1]["engine"],分工=step["task"],状态=j.get("status","skipped"),
            结果=workflow.compact(j["output"],4500) if ok else step.get("skip") or j.get("error","")[:400]))
    if not any(j["状态"]=="done" for j in results):raise ValueError("本轮协作未取得有效结果，请展开各步骤查看原因")
    return results


def cancel_children(db,lead_id,ts):
    run=part(db,lead_id)
    if not run or run["part_role"]!="lead":return
    for j in db.execute("""SELECT j.id,j.pid FROM jobs j JOIN studio_parts p ON p.job=j.id
        WHERE p.run=? AND p.position!=0 AND j.status IN ('queued','running')""",(run["id"],)).fetchall():
        db.execute("UPDATE jobs SET status='cancelled',error='协作已停止',finished_at=? WHERE id=?",(ts,j["id"]))
        if j["pid"]:hs.terminate_process_group(j["pid"])
