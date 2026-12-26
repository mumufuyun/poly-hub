"""Read individual pages without scanning harnesses or using the dashboard's recent window."""
import unicodedata

import hub_store as hs
import transcript


def normal(text):
    return unicodedata.normalize("NFKC", text).casefold()


def page(conn, payload, projects, allowed, labels):
    limit = payload.get("limit", 20)
    status = payload.get("status", "all")
    engine = payload.get("engine", "all")
    query = payload.get("query", "")
    if type(limit) is not int or not 1 <= limit <= 30:
        raise ValueError("每页可读取 1 到 30 条任务")
    if status not in ("all", "todo", "running", "waiting", "failed", "done", "cancelled"):
        raise ValueError("任务状态无效")
    if engine != "all" and engine not in labels:
        raise ValueError("未知助手")
    if not isinstance(query, str) or len(query) > 240:
        raise ValueError("任务检索最多 240 字")
    terms = normal(query).replace(",", " ").split()
    names = {p["id"]: p["name"] for p in projects}
    paths = {p["id"]: names.get(p.get("parent_id"), "")+" "+p["name"] for p in projects}
    conditions, values = [], []
    if allowed is not None:
        if allowed == {"unassigned"}:
            # Tasks survive a project deletion, just as they do in the project tree.
            conditions.append("project_id NOT IN (SELECT id FROM projects WHERE hidden=0)")
        else:
            conditions.append("project_id IN (" + ",".join("?" for _ in allowed) + ")")
            values.extend(allowed)
    if status != "all":
        conditions.append("status=?")
        values.append(status)
    if engine != "all":
        # Exclude unrelated single-assistant tasks without decoding their text.
        conditions.append("(engine=? OR has_steps OR relay_mode!='')")
        values.append(engine)
    before = payload.get("before")
    if before is not None:
        if not isinstance(before, dict) or not all(isinstance(before.get(k), str) and before[k]
                                                  for k in ("updated_at", "id")):
            raise ValueError("分页位置无效")
        # updated_at has second resolution. A second, unique key avoids skipped ties.
        conditions.append("(updated_at,id)<(?,?)")
        values.extend([before["updated_at"], before["id"]])
    # IDs for dispatches are namespaced only in this read projection.
    # Read the actual payload after paging. Old tasks and linked attempts
    # must never produce a second actionable task.
    sql = """
        SELECT * FROM (
          SELECT id, updated_at, project_id, engine, status,
                 workflow_json NOT IN ('','[]') has_steps, relay_mode, 0 standalone
            FROM tasks
          UNION ALL
          SELECT 'run/'||id, coalesce(nullif(finished_at,''),created_at),
                 project_id, engine, CASE status WHEN 'queued' THEN 'running' ELSE status END,
                 0, '', 1
            FROM jobs
           WHERE task_id='' AND step_index<0
             AND NOT EXISTS (SELECT 1 FROM studio_parts p WHERE p.job=jobs.id
                              AND p.role IN ('planner','delegate','internal_summary'))
        )"""
    if conditions:
        sql += " WHERE " + " AND ".join(conditions)
    sql += " ORDER BY updated_at DESC,id DESC"
    if engine == "all" and not terms:
        sql += " LIMIT ?"
        values.append(limit + 1)

    tasks, cursor = [], None
    for row in conn.execute(sql, values):
        if len(tasks) == limit:
            cursor = {key: tasks[-1][key] for key in ("updated_at", "id")}
            # For a text or engine filter, only return a cursor if a further
            # matching row actually exists.
            if not terms and engine=="all":
                break
            cursor = None
        if row["standalone"]:
            job = conn.execute("""
              SELECT j.id job_id,coalesce(nullif(j.resolved_session_id,''),j.session_id) session_id,
                     f.id fork_job_id, f.status fork_status,
                     j.cwd,coalesce(e.prompt,j.prompt) prompt,
                     CASE WHEN j.status='failed' THEN j.error ELSE j.output END result_summary,
                     coalesce(e.root,(SELECT r.root FROM studio_parts p JOIN studio_runs r ON r.id=p.run
                       WHERE p.job=j.id),'') conversation
                FROM jobs j LEFT JOIN poly_events e ON e.job=j.id
                LEFT JOIN jobs f ON f.fork_from_job=j.id AND f.fork_from_job!=''
               WHERE j.id=?""",(row["id"][4:],)).fetchone()
            if not job:
                continue
            t = {**dict(row), **dict(job), "steps":[], "standalone":True}
            t["prompt"]=transcript.clean(t["prompt"])
            t["title"]=(t["prompt"].splitlines() or ["执行记录"])[0][:70]
            if not t["conversation"] and t["session_id"]:
                t["conversation"]=t["engine"]+":"+t["session_id"]
        else:
            task=conn.execute("SELECT * FROM tasks WHERE id=?", (row["id"],)).fetchone()
            if not task:
                continue
            t = hs.row_to_task(task)
            if t["session_id"] and t["steps"]:
                t["conversation"]=t["engine"]+":"+t["session_id"]
            elif t["job_id"]:
                # The first resolved step is the conversation that started a workflow.
                linked=conn.execute("""
                    SELECT engine, coalesce(nullif(resolved_session_id,''),session_id) sid
                      FROM jobs WHERE task_id=? AND (resolved_session_id!='' OR session_id!='')
                      ORDER BY step_index, rowid DESC LIMIT 1""",(t["id"],)).fetchone()
                if linked:
                    t["conversation"]=linked["engine"]+":"+linked["sid"]
        route = [s["engine"] for s in t["steps"]] or [t["engine"]]
        if t["relay_mode"] and (engine!="all" or terms):
            for stage in conn.execute("SELECT DISTINCT engine,round_source FROM jobs WHERE task_id=?",(t["id"],)):
                route.extend([stage["engine"],stage["round_source"].partition(":")[0]])
            route=list(dict.fromkeys(route))
        if engine != "all" and engine not in route:
            continue
        if terms:
            searchable = " ".join([paths.get(t["project_id"], "未归类"), t["id"], t["title"],
                                   t["prompt"], t["result_summary"], t["cwd"], *route,
                                   *(labels.get(e, "") for e in route)])
            haystack = normal(searchable)
            if not all(term in haystack for term in terms):
                continue
        if len(tasks) == limit:
            cursor = {key: tasks[-1][key] for key in ("updated_at", "id")}
            break
        t["prompt"] = (t["prompt"] if t.get("standalone") else transcript.clean(t["prompt"]))[:2000]
        t["result_summary"] = t["result_summary"][:1600]
        # The trace and the reuse dialog have their own detail lookups.
        t["steps"] = [{k: s.get(k) for k in ("engine", "role", "resume")} for s in t["steps"]]
        tasks.append(t)
    return {"ok": True, "tasks": tasks, "next": cursor}
