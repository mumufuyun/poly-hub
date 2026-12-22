"""Conversation-scoped decisions, frozen message forks and independent jobs."""
from __future__ import annotations
from pathlib import Path
from types import SimpleNamespace
import json, os, shutil, sqlite3, uuid
import hub_store as hs
import group_control as groups
import poly
import poly_context
import runtime_options as options
import workflow
import workspaces

CATEGORIES=('决定','要求','目标','产物','资料')
ACTIVE=('running','queued')


def encode(value):
    return json.dumps(value,ensure_ascii=False,separators=(',',':'))


def source(api,db,p):
    key=p['root']
    engine,sid=poly.split(key)
    room=poly.room(db,key) if p.get('timeline') else None
    if room:
        poly.assert_available(db,key,key)
        if room['project']!=p['project_id']:raise ValueError('会话已移到其他项目，请刷新')
        return room['cwd'],room,None
    if p.get('timeline'):raise ValueError('会话已变化，请刷新')
    detail=api.cmd_session_detail(db,SimpleNamespace(engine=engine,session_id=sid,turns=p.get('limit',16)))
    s=detail.get('session')
    if not s or s['project_id']!=p['project_id'] or s.get('is_sidecar') or s.get('session_kind')=='feishu':
        raise ValueError('无法在此会话启动协作，请检查会话来源和所属项目')
    return s['cwd'],None,detail


def frame(db,p,room,detail):
    """Take an inclusive prefix from the authoritative log. A user anchor excludes its answer."""
    anchor=p.get('anchor','')
    out=[]
    if room:
        if room['version']!=p.get('version'):raise ValueError('主会话已更新，请刷新重试')
        seq=int(anchor.split(':')[1]) if anchor.startswith('p:') else 2**63-1
        rows=db.execute("""SELECT seq,prompt,reply,engine,status FROM poly_events
          WHERE root=? AND seq<=? AND coalesce(job,'')<>?
          AND seq NOT IN (SELECT seq FROM poly_excluded WHERE root=poly_events.root) ORDER BY seq DESC LIMIT 200""",(p['root'],seq,p.get('exclude','-'))).fetchall()
        for r in reversed(rows):
            # Unfinished turns belong to independent work, not to another
            # task's launch context. An explicit anchor can still branch.
            if not anchor and r['status']!='done':continue
            for side,role,body in [('q','user',r['prompt']),('a',r['engine'],r['reply'])]:
                if body and (side=='q' or r['status']=='done'):
                    if side=='q' and r['status']=='done' and not anchor:
                        extra=[x[0] for x in db.execute('''SELECT s.prompt FROM steer_receipts s
                            JOIN poly_events e ON e.job=s.job_id WHERE e.seq=? AND s.status='accepted'
                            ORDER BY s.rowid''',(r['seq'],))]
                        if extra:body+='\n用户在执行中补充：'+encode(extra)
                    out.append((f"p:{r['seq']}:{side}",role,body))
    else:
        if not p.get('revision') or p['revision']!=detail['revision']:
            raise ValueError('原生对话已更新，请重新选择消息')
        out=[('n:'+str(i),t['role'],t['text']) for i,t in enumerate(detail['turns']) if t.get('text')]
    if anchor:
        at=next((i for i,item in enumerate(out) if item[0]==anchor),None)
        if at is None:raise ValueError('原消息已变化，请刷新后重试')
        out=out[:at+1]
    items=[]
    remaining=15000
    for _,role,text in reversed(out):
        if remaining<100:break
        part=workflow.compact(text,min(remaining,4500))
        items.append([role,part])
        remaining-=len(part)
    return list(reversed(items)),out[-1][2] if out else ''


def active_notes(db,root,project):
    return [dict(r) for r in db.execute("""SELECT id,category,content,source,replaces,created,active FROM studio_notes
        WHERE root=? AND project=? AND active=1 ORDER BY id DESC""",(root,project))]


def memory(db,root,project):
    return [{'类型':n['category'],'内容':n['content']} for n in active_notes(db,root,project)]


def remember(db,p,quote):
    key,project=p['root'],p['project_id']
    with db:
        db.execute('BEGIN IMMEDIATE')
        old=p.get('note')
        if old:
            changed=db.execute('UPDATE studio_notes SET active=0 WHERE id=? AND active=1 AND root=? AND project=?',
                               (old,key,project))
            if not changed.rowcount:raise ValueError('这条记忆已变更，请重新打开')
        if p['action']=='save':
            content=p.get('content','').strip()
            category=p.get('category')
            if category not in CATEGORIES or not 0<len(content)<=2000:raise ValueError('请填写 1 至 2000 字的有效内容')
            existing=active_notes(db,key,project)
            if len(existing)>=40 or sum(len(n['content']) for n in existing)+len(content)>10000:
                raise ValueError('当前有效记忆较多，请先替换或停用旧内容')
            db.execute("""INSERT INTO studio_notes(root,project,category,content,source,replaces,created)
                VALUES(?,?,?,?,?,?,?)""",(key,project,category,content,
                encode(dict(anchor=p.get('anchor',''),excerpt=quote[:180])),old,hs.now_iso()))
        elif not old:raise ValueError('请选择要停用的记忆')
    return notes(db,p)


def notes(db,p,detail=None):
    key,project=p['root'],p['project_id']
    query=p.get('query','').strip()
    rows=db.execute("""SELECT * FROM studio_notes WHERE root=? AND project=?
        AND instr(lower(content),lower(?))>0 ORDER BY active DESC,id DESC LIMIT 80""",(key,project,query))
    history=[]
    if query and p.get('timeline'):
        history=[dict(r) for r in db.execute("""SELECT seq,engine,substr(prompt,1,500) prompt,substr(reply,1,700) reply
          FROM poly_events WHERE root=? AND status='done' AND
          (instr(lower(prompt),lower(?)) OR instr(lower(reply),lower(?))) ORDER BY seq DESC LIMIT 20""",(key,query,query))]
    if query and detail:
        for turn in reversed(detail.get('turns',[])):
            text=turn.get('text','')
            pos=text.casefold().find(query.casefold())
            if pos<0:continue
            excerpt=text[max(0,pos-40):pos+320]
            history.append(dict(engine=detail['session']['engine'],seq=0,
                                prompt='我' if turn['role']=='user' else '助手',reply=excerpt))
            if len(history)==20:break
    return dict(ok=True,notes=[dict(r) for r in rows],history=history)


def execution_links(db):
    """Only fresh workers have a presentation parent. Never enlist one in shared memory."""
    links = {}
    ambiguous = set()
    for row in db.execute("""
        SELECT r.root,r.project,r.kind,p.role,p.position,j.engine,j.resolved_session_id sid,
               j.status,substr(j.created_at,12,5) AS clock,
               CASE WHEN p.role='delegate' AND p.position>0 AND json_valid(r.context)
               THEN substr(json_extract(r.context,'$.steps['||(p.position-1)||'].task'),1,90) ELSE '' END AS task_label
          FROM studio_runs r JOIN studio_parts p ON p.run=r.id JOIN jobs j ON j.id=p.job
         WHERE ((r.kind='mention' AND p.role='delegate')
             OR (r.kind='parallel' AND p.role IN ('answer','summary')))
           AND j.session_id='' AND j.resolved_session_id!=''
         UNION ALL
        SELECT r.root,r.project,r.kind,'step',j.step_index,j.engine,j.resolved_session_id, j.status,substr(j.created_at,12,5),''
          FROM studio_runs r JOIN jobs j ON j.task_id=r.task
         WHERE r.kind='flow' AND r.task!='' AND j.step_index>=0
           AND j.session_id='' AND j.resolved_session_id!=''"""):
        key = row["engine"]+":"+row["sid"]
        if key == row["root"] or (key in links and links[key]["root"] != row["root"]):
            ambiguous.add(key)
        links[key] = row
    if not links:
        return links
    ambiguous.update(r[0] for r in db.execute("SELECT root FROM poly_rooms UNION SELECT native FROM poly_members"))
    return {key:v for key,v in links.items() if key not in ambiguous}


def group_executions(items, overrides):
    """Group after virtual rooms exist, before counts, project filters and pagination."""
    by_key = {s["key"]:s for s in items}
    grouped = set()
    for s in items:
        key = s.get("execution_root")
        if not key:
            continue
        root = by_key.get(key)
        if not root:
            # A missing native index must not make accessible work disappear.
            if overrides.get(key,{}).get("hidden"):
                grouped.add(s["key"])
            continue
        if root.get("execution_root") or key == s["key"]:
            continue
        grouped.add(s["key"])
        # A verified job ID identifies the display parent even while transcript
        # import is delayed. This grants no membership or resumption authority.
        if root.get("poly") and not any(m["key"]==s["key"] for m in root["poly"]["members"]):
            root.setdefault("native_steps",[]).append(dict(key=s["key"],engine=s["engine"],
                label=s.get("execution_label") or s.get("title","").partition(" · ")[-1] or "协作步骤",
                step=True,viewOnly=True,last=-1,ack=0,failed=s.get("execution_status")=="failed",
                clock=s.get("execution_clock","")))
        engines = root.setdefault("execution_engines",[])
        if s["engine"] not in engines:
            engines.append(s["engine"])
        if s.get("is_active"):
            root["is_active"] = True
        if s.get("live_state") == "running":
            busy=root.setdefault("busy_natives",[])
            if s["key"] not in busy:busy.append(s["key"])
            root.update(live_state="running",live_detail="协作中",is_active=True)
        if s.get("updated_epoch",0) > root.get("updated_epoch",0):
            root.update(updated=s.get("updated",""),updated_epoch=s["updated_epoch"])
    # A deliberate branch from a worker remains visible with its topic.
    for s in items:
        if s.get("fork_parent") in grouped:
            s["fork_parent"]=by_key[s["fork_parent"]]["execution_root"]
    return [s for s in items if s["key"] not in grouped]


def overview(db,key,project,limit=5):
    rows=db.execute("""SELECT r.id,r.kind,r.prompt,r.created,r.task,r.mode,r.summary,t.status AS stage,
            t.result_summary,t.job_id,t.active_step
            FROM studio_runs r LEFT JOIN tasks t ON t.id=r.task
            WHERE r.root=? AND r.project=? AND r.kind!='mention' AND (r.task IS NULL OR t.id IS NOT NULL)
            ORDER BY (coalesce(t.status='running',0) OR EXISTS (SELECT 1 FROM studio_parts p
                JOIN jobs j ON p.job=j.id WHERE p.run=r.id AND j.status IN ('queued','running'))) DESC,
                r.rowid DESC LIMIT ?""",(key,project,limit))
    runs=[]
    for row in rows:
        r=dict(row)
        r['prompt']=r['prompt'][:96]
        r['parts']=[groups.public_job(j) for j in db.execute("""SELECT p.role,j.id,j.engine,j.status,j.stop_state,j.native_json,j.resolved_session_id AS sid
            FROM studio_parts p JOIN jobs j ON p.job=j.id WHERE p.run=? AND p.position>=0 ORDER BY p.position""",(r['id'],))]
        if r['task'] and not r['stage']:continue
        if r['kind'] in ('parallel','flow'):
            r.update(run=r['id'],control=groups.describe(db,r))
            for part in r['parts']:
                part['can_retry']=r['control']['can_retry'] and part['status']=='cancelled'

        if r['result_summary']:r['result_summary']=r['result_summary'][:240]
        runs.append(r)
    count=db.execute('SELECT count(*) FROM studio_notes WHERE root=? AND project=? AND active=1',(key,project)).fetchone()[0]
    parent=db.execute("""SELECT r.root,r.id FROM jobs j JOIN studio_parts p ON p.job=j.id
        JOIN studio_runs r ON r.id=p.run WHERE j.engine||':'||j.resolved_session_id=? AND j.resolved_session_id!='' AND p.role NOT IN ('lead','planner')
        ORDER BY j.rowid DESC LIMIT 1""",(key,)).fetchone()
    return dict(runs=runs,count=count,parent=dict(parent) if parent else None)


def save_run(db,p,run,ctx,excerpt,origin,manifest,task=None):
    if db.execute("SELECT 1 FROM studio_runs WHERE token=?",(p['token'],)).fetchone():
        raise ValueError('此请求已提交，请刷新会话查看结果')
    db.execute("""INSERT INTO studio_runs(id,root,project,kind,prompt,context,anchor,mode,origin,baseline,
               summary,created,token,task) VALUES(?,?,?,?,?,?,?,?,?,?,?,?,?,?)""",
               (run,p['root'],p['project_id'],p['action'],p['prompt'].strip(),encode(ctx),excerpt[:220],
                p['mode'],origin,encode(manifest),p.get('summary',''),hs.now_iso(),p['token'],task))


def add_job(db,directory,run,pos,role,choice,folder,selected=(),worker=None):
    jid='job-'+uuid.uuid4().hex[:16]
    path=hs.get_paths(directory)['logs']/(jid+'.log')
    db.execute("""INSERT INTO jobs(id,project_id,engine,cwd,prompt,model,reasoning_effort,log_path,created_at,worker_pid)
        VALUES(?,?,?,?,?,?,?,?,?,?)""",(jid,run['project'],choice['engine'],folder,
        ('汇总 · ' if role=='summary' else '')+run['prompt'],choice.get('model',''),choice.get('reasoning_effort',''),
        str(path),hs.now_iso(),worker))
    if run["mode"]=="shared" and run["kind"]!="branch":
        extras=poly.inherited_dirs(db,run["root"],run["project"],folder)
        db.execute("UPDATE jobs SET extra_dirs_json=? WHERE id=?",(encode(extras),jid))
    db.execute('INSERT INTO studio_parts(job,run,position,role,selected) VALUES(?,?,?,?,?)',
               (jid,run['id'],pos,role,encode(selected)))
    return jid


def start(api,db,directory,p,origin,room,detail):
    kind=p['action']
    if not p.get('token') or not p.get('prompt','').strip() or '\x00' in p['prompt'] or len(p['prompt'])>12000:raise ValueError('请填写本次指令')
    if kind=='branch' and not p.get('anchor'):raise ValueError('请选择分支的起点')
    if kind!='branch' and p.get('anchor'):raise ValueError('请从当前对话发起')
    if p.get('summary') and p['summary'] not in workflow.ENGINES:raise ValueError('未知汇总助手')
    if kind!='parallel' and p.get('summary'):raise ValueError('当前模式不支持自动汇总')
    if room and kind!='branch':
        poly.sync(api,db,p['root'])
        room=poly.room(db,p['root'])
    messages,last=frame(db,p,room,detail)
    ctx={'近期消息':messages}
    # A historical fork must not receive even a later pinned decision.
    if kind!='branch':ctx['有效记忆，优先于旧讨论，本轮新指令优先']=memory(db,p['root'],p['project_id'])
    if kind=='flow':
        steps=workflow.validate(p.get('steps'),directory)
        choices=[steps[0]]
    else:
        choices=p.get('choices',[])
        if not (len(choices)==1 if kind=='branch' else 2<=len(choices)<=4):
            raise ValueError('请选择助手，最多同时调用四位')
        for choice in choices:
            if choice['engine'] not in workflow.ENGINES:raise ValueError('未知助手')
            options.validate(choice['engine'],directory,choice.get('model',''),choice.get('reasoning_effort',''))
    run='group-'+uuid.uuid4().hex[:16]
    if db.execute('SELECT 1 FROM studio_runs WHERE token=?',(p['token'],)).fetchone():
        raise ValueError('此请求已提交，请核对进度')
    group,places,manifest=workspaces.prepare(hs.get_paths(directory)['root'],origin,p['mode'],len(choices))
    def attach(task=None):
        hs.assert_visible(db,p["root"])
        latest=poly.room(db,p['root']) if room else None
        if room and (not latest or latest['version']!=room['version'] or latest['project']!=p['project_id']):
            raise ValueError('会话已更新，请刷新')
        save_run(db,p,run,ctx,last if kind=='branch' else '',origin,manifest,task)
        if task:db.execute('UPDATE tasks SET handoff_from_session=? WHERE id=?',(p['root'],task))
    try:
        if kind=='flow':
            result=workflow.create(db,directory,dict(project_id=p['project_id'],prompt=p['prompt'],
                steps=steps,cwd=places[0],extra_dirs=poly.inherited_dirs(db,p["root"],p["project_id"],places[0]) if p["mode"]=="shared" else [],run_immediately=True),api.launch,attach=attach)
            return dict(ok=True,id=run,task=result['task']['id'])
        with db:
            db.execute('BEGIN IMMEDIATE')
            attach()
            row=db.execute('SELECT * FROM studio_runs WHERE id=?',(run,)).fetchone()
            jobs=[add_job(db,directory,row,i,'answer',choice,places[i]) for i,choice in enumerate(choices)]
    except BaseException:
        if group and not db.execute('SELECT 1 FROM studio_runs WHERE id=?',(run,)).fetchone():
            shutil.rmtree(group,ignore_errors=True)
        raise
    for jid,folder in zip(jobs,places):api.launch(db,directory,jid,folder)
    return dict(ok=True,id=run)


def combine(db,directory,run,engine,selected,auto=False):
    if groups.gate(db,run['id']):
        raise ValueError('请先继续编排，再进行汇总')
    rows=db.execute("""SELECT p.*,j.status FROM studio_parts p JOIN jobs j ON p.job=j.id
                        WHERE p.run=? AND p.position>=0 ORDER BY p.position""",(run['id'],)).fetchall()
    if not rows or any(r['status'] in ACTIVE for r in rows):raise ValueError('还有助手正在执行')
    successful=[r['job'] for r in rows if r['role']=='answer' and r['status']=='done']
    if auto:
        if len(successful)!=len(rows):return None
        selected=successful
    if not selected or not set(selected)<=set(successful) or len(set(selected))!=len(selected):
        raise ValueError('请选择本组已完成的结果')
    if engine not in workflow.ENGINES:raise ValueError('请指定汇总助手')
    if any(r['role']=='summary' and r['status']=='done' and set(json.loads(r['selected']))==set(selected)
           and db.execute('SELECT engine FROM jobs WHERE id=?',(r['job'],)).fetchone()[0]==engine for r in rows):
        raise ValueError('已汇总过相同结果，请查看已有汇总')
    folder=hs.get_paths(directory)['root']/'workspaces'
    folder.mkdir(mode=0o700,exist_ok=True)
    if folder.is_symlink():raise ValueError('工作区目录异常')
    dest=folder/('summary-'+uuid.uuid4().hex)
    dest.mkdir(mode=0o700)
    return add_job(db,directory,run,len(rows),'summary',dict(engine=engine),str(dest),
                   selected,os.getpid() if auto else None)


def advance(db,jid,directory):
    run=db.execute("""SELECT r.* FROM studio_parts p JOIN studio_runs r ON r.id=p.run
        WHERE p.job=? AND p.role='answer' AND r.summary!=''""",(jid,)).fetchone()
    if not run or groups.gate(db,run["id"]):return
    # The last writer creates the sole summary while holding the job completion transaction.
    if db.execute("""SELECT 1 FROM studio_parts p JOIN jobs j ON j.id=p.job WHERE p.run=? AND p.position>=0
                       AND (p.role!='answer' OR j.status!='done')""",(run['id'],)).fetchone():return
    db.execute('SAVEPOINT auto_summary')
    try:
        result=combine(db,directory,run,run['summary'],[],True)
    except (ValueError,OSError,sqlite3.Error):
        db.execute('ROLLBACK TO auto_summary')
        result=None
    db.execute('RELEASE auto_summary')
    return result


def scope_mode(db,job):
    row=db.execute("""SELECT r.mode FROM studio_runs r JOIN studio_parts p ON p.run=r.id WHERE p.job=?
                    UNION ALL SELECT mode FROM studio_runs WHERE task=? AND task!='' LIMIT 1""",
                   (job["id"],job["task_id"])).fetchone()
    return row[0] if row else "shared"


def prepare_prompt(db,job,text):
    part=db.execute("""SELECT r.*,p.role AS part_role,p.selected FROM studio_parts p
        JOIN studio_runs r ON p.run=r.id WHERE p.job=?""",(job['id'],)).fetchone()
    run=part or (db.execute("SELECT * FROM studio_runs WHERE task=?",(job['task_id'],)).fetchone() if job['task_id'] else None)
    if run and run['kind']=='mention' and run['part_role']!='lead':return text
    if run and run['kind']!='mention':
        payload={k:v for k,v in json.loads(run['context']).items() if v}
        if run['mode']!='shared':
            payload['工作范围']='仅使用当前独立工作目录，不要访问原目录、其他分支或修改外部文件。'
        if part and part['part_role']=='summary':
            evidence=[]
            for jid in json.loads(part['selected']):
                item=db.execute("""SELECT j.engine,j.output FROM jobs j JOIN studio_parts p ON p.job=j.id
                    WHERE j.id=? AND p.run=? AND p.role='answer' AND j.status='done'""",(jid,run['id'])).fetchone()
                if not item:raise ValueError('来源已变化，无法汇总')
                evidence.append([item['engine'],workflow.compact(item['output'],4500)])
            payload['独立结果']=evidence
            text='汇总所选助手的结果，列出共识、分歧与依据，标注未验证项。仅总结，不修改文件。原问题如下。\n'+run['prompt']
        return poly_context.wrap(encode(payload),text) if payload else text
    e=db.execute('SELECT root,kind,until_seq,native FROM poly_events WHERE job=?',(job['id'],)).fetchone()
    # Saved notes belong to the shared conversation, never a direct Harness turn.
    if not e or e['kind']=='native' or not e['until_seq']:return text
    if job["task_id"] or (job["engine"]=="agy" and job["prompt"].startswith("/") and not part):return text
    # Note ids are immutable. Count a delivery only after the correct native
    # thread returned successfully. An opt-out, failure or question cannot
    # consume a new version. Store ids, never a second copy of the contents.
    current=active_notes(db,e["root"],job["project_id"])
    frozen=db.execute("SELECT notes FROM poly_turn_context WHERE job=?",(job["id"],)).fetchone()
    if frozen:
        allowed=set(json.loads(frozen[0]))
        current=[n for n in current if n["id"] in allowed]
    version=encode([n["id"] for n in current])
    last=db.execute("""SELECT r.version FROM poly_events h JOIN poly_note_receipts r ON r.job=h.job
        WHERE h.root=? AND h.native=? AND h.status='done' AND h.native!=''
        ORDER BY h.seq DESC LIMIT 1""",(e["root"],e["native"])).fetchone()
    if (not current and not last) or (last and last[0]==version):return text
    notes=[{"类型":n["category"],"内容":n["content"]} for n in current]
    block=encode({"最新有效记忆（取代旧版，以本轮指令为准）":notes}) if notes else "此前共享的保存记忆已全部停用。"
    with db:
        db.execute("INSERT OR REPLACE INTO poly_note_receipts VALUES(?,?)",(job["id"],version))
    return poly_context.add_material(block,text)


def report(db,run):
    controls=dict(run=run['id'],control=groups.describe(db,run)) if run["kind"] in ("flow","parallel") else {}
    jobs=[groups.public_job(j) for j in db.execute("""SELECT j.id,j.engine,j.status,j.error,j.stop_state,j.native_json,j.resolved_session_id AS sid,
        j.output,j.cwd,j.model,p.position,p.role,p.selected FROM studio_parts p JOIN jobs j ON j.id=p.job
        WHERE p.run=? AND p.position>=0 ORDER BY p.position""",(run['id'],))]
    for j in jobs:
        j['output']=workflow.compact(j['output'] or '',28000)
        j['can_retry']=j['status']=='cancelled' and controls.get('control',{}).get('can_retry',False)
    flow={}
    if run['task']:
        row=db.execute("""SELECT t.status stage,t.cwd workspace,t.result_summary,
            j.output,j.id AS job_id,j.engine,j.stop_state,j.native_json FROM tasks t LEFT JOIN jobs j ON j.id=t.job_id
            WHERE t.id=?""",(run['task'],)).fetchone()
        if row:
            flow=groups.public_job(row)
            flow['output']=workflow.compact(flow['output'] or '',28000) if flow['stage']=='done' else ''
    compare=None
    if run['mode']!='shared' and flow.get('stage')!='running' and not any(j['status'] in ACTIVE for j in jobs):
        parts=[(j['id'],j['cwd']) for j in jobs if j['role']=='answer']
        if flow:parts=[(run['task'],flow['workspace'])]
        if parts:
            compare=workspaces.changes(run['origin'] if run['mode']=='copy' else '',json.loads(run['baseline']),parts)
    return dict(ok=True,id=run['id'],prompt=run['prompt'],kind=run['kind'],mode=run['mode'],task=run['task'],
                anchor=run['anchor'],jobs=jobs,compare=compare,**flow,**controls)


def handle(api,db,directory,p):
    hs.reconcile_stale_jobs(db)
    action=p['action']
    origin,room,detail=source(api,db,p)
    if action=='notes':return notes(db,p,detail)
    if action=='list':return dict(ok=True,**overview(db,p['root'],p['project_id'],100))
    if action in ('save','retire'):
        quote=frame(db,p,room,detail)[1] if p.get('anchor') else ''
        return remember(db,p,quote)
    if action in ('branch','parallel','flow'):
        return start(api,db,directory,p,origin,room,detail)
    run=db.execute('SELECT * FROM studio_runs WHERE id=? AND root=? AND project=?',
                   (p.get('run'),p['root'],p['project_id'])).fetchone()
    if not run or (run['task'] and not db.execute('SELECT 1 FROM tasks WHERE id=?',(run['task'],)).fetchone()):
        raise ValueError('未找到本会话中的协作记录')
    if action=='report':return report(db,run)
    if action=='combine':
        if run['kind']!='parallel':raise ValueError('仅并行结果可以汇总')
        with db:
            db.execute('BEGIN IMMEDIATE')
            hs.assert_visible(db,run["root"])
            jid=combine(db,directory,run,p.get('summary'),p.get('selected',[]))
        folder=db.execute('SELECT cwd FROM jobs WHERE id=?',(jid,)).fetchone()[0]
        api.launch(db,directory,jid,folder)
        return dict(ok=True,id=run['id'])
    raise ValueError('未知操作')
