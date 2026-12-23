"""Plan local @ steps with room-scoped numeric references, never model-provided session IDs."""
import re
import time
import poly
import transcript

TAG=re.compile(r"\[(新建|续用|复用)(?::([a-zA-Z0-9_.-]{1,160}))?\]")
# Only an explicit chip is a binding. The planner interprets unstructured language,
# including quoted UI labels, negations and user requests in any language.
def instructions(text,marks):
    matches=[m for m in marks.finditer(text) if m[1]]
    result=[]
    for i,m in enumerate(matches):
        tail=text[m.end():matches[i+1].start() if i+1<len(matches) else None]
        flag=TAG.match(tail)
        if flag:
            result.append("new" if flag[1]=="新建" else flag[2] or "reuse")
            continue
        if tail.startswith(("[新建","[续用","[复用")):raise ValueError("请重新选择 @ 助手的会话")
        result.append("")
    return result


def freeze(db,spec,seats,sources=None):
    root=spec["root"]
    modes=spec["routes"]
    wanted={s["engine"] for s in seats}
    options=[]
    for row in reversed(poly.participants(db,root)):
        key=row["native"]
        eng,sid=poly.split(key)
        if eng not in wanted or poly.virtual(key):continue
        try:poly.assert_available(db,key,root)
        except ValueError:continue
        options.append(dict(key=key,engine=eng,label=row["label"][:80],last=row["last_main"],
                            lead=spec.get("target")==key))
    options.sort(key=lambda x:x['last'],reverse=True)
    if sources is not None:
        # Reply order first. A user-selected [续用:id] can still name another
        # thread in this room, but it must not become visible to other seats.
        rank={key:i for i,key in enumerate(sources)}
        options.sort(key=lambda x:rank.get(x["key"],len(rank)))
        pins=tuple(m for m in modes if m and m not in ("reuse","new","independent"))
        # An implicit follow-up should still allow a different assistant to
        # reuse its thread. Never force a new session merely for switching.
        scoped=wanted if spec.get("reply_to") else {poly.split(k)[0] for k in sources}
        options=[item for item in options if item["engine"] not in scoped or item["key"] in rank
                 or poly.split(item["key"])[1].startswith(pins)]
    for n,(seat,mode) in enumerate(zip(seats,modes),1):
        possible=[i for i,item in enumerate(options,1) if item["engine"]==seat["engine"]]
        if sources is not None and seat["engine"] in scoped and mode in ("","reuse"):
            possible=[i for i in possible if options[i-1]["key"] in rank]
            seat["choices"]=possible[:24]
        if mode and mode not in ("reuse","new","independent"):
            possible=[i for i in possible if poly.split(options[i-1]["key"])[1].startswith(mode)]
            if len(possible)!=1:raise ValueError(f"第 {n} 步指定的会话已变化，请重新选择")
            seat["pin"]=possible[0]
        elif mode=="reuse" and not possible:
            raise ValueError(f"第 {n} 步没有可续用的关联会话，请先关联或改为新建")
        elif mode in ("new","independent") or (not mode and not spec.get("include",True)):
            seat["pin"]=0
        if mode=="reuse":seat["require_reuse"]=True
    return options


def seats_for_plan(data):
    out=[]
    for i,seat in enumerate(data["seats"],1):
        row=dict(id=i,agent=seat["engine"])
        if seat.get("skill"):row["已选技能"]=seat["skill"]["name"]
        if "pin" in seat:row["指定会话"]=seat["pin"]
        if seat.get("require_reuse"):row["要求续用"]=True
        row["可选会话"]=[dict(session=n,标题=item["label"],主助手当前会话=item["lead"])
            for n,item in enumerate(data.get("threads",[]),1)
            if item["engine"]==seat["engine"] and seat.get("pin",n)==n
            and ("choices" not in seat or n in seat["choices"])][:24]
        out.append(row)
    return out


def check(db,root,lead,key,engine,access,*,defer_busy=False):
    import bridge
    actual,sid=poly.split(key)
    m=poly.member(db,key)
    if actual!=engine or not m or m["root"]!=root or poly.virtual(key) or sid.startswith("-"):
        raise ValueError("目标会话不属于当前主会话或助手")
    poly.assert_available(db,key,root)
    if poly.session_busy(db,engine,sid,lead):
        if defer_busy:return sid
        raise ValueError("指定会话正在执行其他任务")
    raw=bridge.exact_session(engine,sid,db)
    if (not raw or raw.get('id')!=sid or raw.get('engine')!=engine or raw.get('archived')
        or raw.get("is_sidecar") or raw.get("session_kind") in ("feishu","scheduled")
        or (engine=="agy" and raw.get("store")=="agy-app")):
        raise ValueError("原生会话不可直接续用")
    if raw.get("busy") or (engine=="codex" and raw.get("rollout_path") and transcript.codex_running(raw["rollout_path"],time.time())):
        raise ValueError("原生会话正在执行其他任务")
    return sid


def resolve(db,lead,run,data,steps):
    threads=data.get("threads",[])
    chosen={}
    # Allocate explicit destinations first. Only dependency-ordered steps can
    # share a thread, even when the scheduler happens to run them sequentially.
    def depends(i,k):
        return any(p==k or depends(p,k) for p in steps[i-1]['after'])
    order=sorted(range(1,len(steps)+1),key=lambda i:not explicit(data["seats"][i-1]))
    for i in order:
        s,seat=steps[i-1],data["seats"][i-1]
        if s.get("resume"):
            # Bound to the verified native ID at dispatch, never a planner-supplied ID.
            continue
        engine=seat["engine"]
        index=seat.get("pin",s.get("session",0))
        if index and (index>len(threads) or threads[index-1]["engine"]!=engine
                      or ("choices" in seat and index not in seat["choices"])):
            raise ValueError(f"第 {i} 步的会话编号不属于当前助手，未派发")
        if seat.get("require_reuse") and not index:
            opts=seat.get("choices",[n for n,t in enumerate(threads,1) if t["engine"]==engine])
            if len(opts)!=1:raise ValueError(f"第 {i} 步请指定要续用的原生会话")
            index=opts[0]
        if not index:continue
        key=threads[index-1]["key"]
        try:
            if any(not depends(i,k) and not depends(k,i) for k in chosen.get(key,[])):
                raise ValueError("并行步骤不能同时续用同一会话")
            check(db,run["root"],lead["id"],key,engine,s["access"],defer_busy=explicit(seat))
        except ValueError as exc:
            if explicit(seat):raise ValueError(f"第 {i} 步无法续用，{exc}") from None
            continue
        reviewing=s.get("phase") in ("verify","retest")
        if any((steps[k-1].get("phase") in ("verify","retest")) != reviewing
               for k in chosen.get(key,[])):
            raise ValueError("验证与开发指定了同一会话，未派发")
        chosen.setdefault(key,[]).append(i)
        s["target"]=key


def explicit(seat):
    return bool(seat.get("pin") or seat.get("require_reuse"))
