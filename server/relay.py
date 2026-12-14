"""Read-only handoff paths. A session is addressed by both engine and full id."""
from collections import defaultdict
from pathlib import Path
import re

LIMIT = 50
MAX_HOPS = 12


def _legacy_thread(logs, row):
    """Old text-mode Codex workers omitted resolved_session_id. Only trust the CLI header."""
    if not logs or row["engine"] != "codex" or not row["log_path"]:
        return ""
    path = Path(row["log_path"])
    try:
        if path != logs / (row["job_id"] + ".log") or path.parent != logs:
            return ""
        if logs.is_symlink() or path.is_symlink() or not path.is_file():
            return ""
        with path.open("rb") as stream:
            header = stream.read(4096).decode("utf-8", "replace").splitlines()
    except (OSError,ValueError):
        return ""
    # Do not scan user messages, tool results or model responses for identifiers.
    for i,line in enumerate(header[:16]):
        if line in ("user","assistant","codex") or line.startswith("{"):
            break
        if re.fullmatch(r"OpenAI Codex v[\w.+-]+",line):
            if header[i+1:i+2] != ["--------"]:
                return ""
            for field in header[i+2:i+20]:
                if not re.fullmatch(r"[A-Za-z ]+: .*",field):
                    break
                match = re.fullmatch(r"session id: ([a-f0-9]{8}(?:-[a-f0-9]{4}){3}-[a-f0-9]{12})",field)
                if match:
                    return match[1]
            break
    return ""


def routes(conn, engines, keys=(), job_id=""):
    """Build separate branches. Never infer a transfer from a title or a project."""
    if not keys and not job_id:
        return []
    db = conn.execute("PRAGMA database_list").fetchone()[2]
    logs = Path(db).parent / "logs" if db else None
    hidden = {r[0] for r in conn.execute("SELECT session_key FROM session_overrides WHERE hidden=1")}
    aliases = {r[1]+":"+r[2]:r[0] for r in conn.execute(
        "SELECT source_key,target_engine,target_session_id FROM session_bridges WHERE target_session_id!=''")}
    def canonical(key):
        return aliases.get(key,key) if key else ""
    def key_for(engine,sid):
        return canonical(engine+":"+sid) if engine in engines and sid else ""
    def visible(key):
        return "" if key in hidden else key
    keys = {canonical(key) for key in keys if key}
    # No transcript, job output, or prompt is returned. Older auto-generated titles
    # sometimes contained a nested header; use only their final instruction line.
    rows = conn.execute("""
        SELECT t.rowid AS seq,t.id,t.title,t.engine,t.session_id,t.status,t.job_id,t.created_at,t.updated_at,
               t.handoff_from_session AS source,t.handoff_from_job AS origin,t.parent_task_id AS parent,
               j.resolved_session_id AS resolved,j.session_id AS target,j.log_path,j.status AS job_status,
               j.finished_at,src.engine AS src_engine,
               src.resolved_session_id AS src_resolved,src.session_id AS src_session,
               p.engine AS parent_engine,p.session_id AS parent_session,
               CASE WHEN t.title LIKE '接力(%' THEN substr(t.prompt,-512) ELSE '' END AS legacy
          FROM tasks t LEFT JOIN jobs j ON j.id=t.job_id AND j.task_id=t.id
          LEFT JOIN jobs src ON src.id=t.handoff_from_job
          LEFT JOIN tasks p ON p.id=t.parent_task_id
         WHERE t.workflow_json='' AND t.relay_mode='' AND (t.handoff_from_session!='' OR t.handoff_from_job!='' OR t.parent_task_id!='')
         ORDER BY t.rowid""")
    edges={}
    arrivals=defaultdict(list)
    related=set()
    for row in rows:
        if row["engine"] not in engines:
            continue
        src = (canonical(row["source"]) or key_for(row["src_engine"],row["src_resolved"] or row["src_session"])
               or key_for(row["parent_engine"],row["parent_session"]))
        src_engine = src.partition(":")[0] or row["src_engine"] or row["parent_engine"]
        if src_engine not in engines:
            continue
        dest = key_for(row["engine"],row["resolved"] or row["target"] or row["session_id"] or _legacy_thread(logs,row))
        name = row["title"]
        if row["legacy"]:
            _,mark,tail=row["legacy"].rpartition("\n- 本次交接指令：\n")
            name=tail.strip().splitlines()[0][:56] if mark and tail.strip() else "转交任务"
        tid=row["id"]
        node=dict(engine=row["engine"],key=visible(dest),job_id=row["job_id"],task_id=tid,
                  title=name,status=row["status"],stopped=row["job_status"]=="cancelled")
        start=dict(engine=src_engine,key=visible(src),job_id=row["origin"],task_id="",title="",status="source")
        edges[tid]=(row,start,node)
        if keys.intersection((src,dest)) or (job_id and job_id in (row["job_id"],row["origin"])):
            related.add(tid)
    if not related:
        return []

    parents={}
    children=defaultdict(list)
    for tid,(row,start,node) in edges.items():
        # Insertion order breaks ties in second-resolution timestamps. A link
        # cannot point at a task created later, even in corrupted legacy data.
        if node["key"]:
            arrivals[node["key"]].append(tid)
        parent=row["parent"]
        if parent:
            if parent not in edges or edges[parent][0]["seq"]>=row["seq"]:
                continue
            prior,_,last=edges[parent]
            # A handoff from a superseded attempt stays bound to that attempt.
            if (row["origin"] and row["origin"]!=prior["job_id"]) or (
                start["key"] and last["key"] and start["key"]!=last["key"]):
                continue
        elif start["key"] and not row["origin"]:
            # Session-level handoffs lack parent ids. Only join an unambiguous,
            # completed predecessor on this exact conversation in temporal order.
            candidates=arrivals[start["key"]]
            if len(candidates)!=1:
                continue
            parent=candidates[0]
            prior=edges[parent][0]
            if (parent==tid or prior["job_status"]!="done" or not prior["finished_at"]
                    or prior["finished_at"]>row["created_at"]):
                continue
        else:
            continue
        parents[tid]=parent
        children[parent].append(tid)

    # Follow descendants only from a directly related edge. A sibling branch
    # must not appear to be part of a conversation on a different branch.
    def order(tid):
        row=edges[tid][0]
        return (row["status"] in ("running","waiting"),row["updated_at"],tid)
    result={}
    seen=set()
    stack=[(tid,1) for tid in sorted(related,key=order)]
    while stack and len(result)<LIMIT:
        tid,depth=stack.pop()
        if tid in seen:
            continue
        seen.add(tid)
        if children[tid] and depth<MAX_HOPS:
            stack.extend((c,depth+1) for c in sorted(children[tid],key=order) if c not in seen)
            continue
        chain=[tid]
        step=tid
        while len(chain)<MAX_HOPS and step in parents and parents[step] not in chain:
            step=parents[step]
            chain.append(step)
        nodes=[edges[step][1]] + [edges[p][2] for p in reversed(chain)]
        if not any(p in related for p in chain):
            continue
        last=nodes[-1]
        result[tid]=dict(id=tid,engine=last["engine"],title=last["title"],status=last["status"],relay=nodes)
    return sorted(result.values(),key=lambda path:order(path["id"]),reverse=True)
