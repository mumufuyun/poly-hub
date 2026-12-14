"""SQLite fixtures only. Larger than both dashboard windows."""
import json
from pathlib import Path
import sys
from tempfile import TemporaryDirectory
from types import SimpleNamespace
from unittest import TestCase, mock

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "server"))
import bridge
import hub_store as hs
import task_records


class TaskHistoryTests(TestCase):
    def setUp(self):
        tmp = TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.home = Path(tmp.name)
        self.db = hs.open_db(tmp.name)
        self.addCleanup(self.db.close)
        projects = bridge.load_projects(self.db)
        self.parent = next(p for p in projects if p["id"]=="group-workspace")
        self.leaf = next(p for p in projects if p["id"]=="inbox")

    def put(self, tid, pid="inbox", engine="codex", status="todo", steps=None,
            active=0, title="历史卡", prompt="确认项目范围", summary="", date="2022-01-01T09:00:00+08:00"):
        self.db.execute("""INSERT INTO tasks(id, project_id, title, prompt, engine, status, created_at,
                         updated_at, result_summary, workflow_json, active_step, job_id)
                         VALUES(?,?,?,?,?,?,?,?,?,?,?,?)""",
                        (tid,pid,title,prompt,engine,status,date,date,summary,
                         json.dumps(steps) if steps else "",active,"job-"+tid))

    def read(self, project="all", **kwargs):
        projects = bridge.load_projects(self.db)
        return task_records.page(self.db, kwargs, projects, bridge._scope_project_ids(project, projects), bridge.LABELS)

    def dashboard(self):
        with mock.patch.object(bridge, "fetch_all_sessions", return_value=([],{})), \
             mock.patch.object(bridge, "read_handoff_context", return_value={}), \
             mock.patch.object(bridge, "probe_engines", return_value={}):
            return bridge.cmd_dashboard(self.db, SimpleNamespace(project_id="all",engine="all",query="",limit=10))

    def test_page_beyond_dashboard_limits_no_duplicate_timestamps(self):
        with self.db:
            for i in range(463):
                self.put(f"task-{i:04}",status="done")
        self.db.execute("PRAGMA query_only=ON")
        seen = []
        cursor = None
        while True:
            result = self.read(status="done", before=cursor)
            self.assertLessEqual(len(result["tasks"]),20)
            seen.extend(t["id"] for t in result["tasks"])
            cursor = result["next"]
            if cursor is None:
                break
            self.assertEqual(cursor["id"], seen[-1])
            self.assertLess(len(seen),463)
        self.assertEqual(seen,[f"task-{i:04}" for i in reversed(range(463))])

    def test_insert_and_delete_cursor_between_pages(self):
        for i in range(10):
            self.put(str(i))
        first = self.read(limit=3)
        self.assertEqual(first["next"]["id"],"7")
        self.put("later", date="2026-01-01T10:00:00+08:00")
        self.db.execute("DELETE FROM tasks WHERE id='7'")
        second = self.read(limit=3, before=first["next"])
        self.assertEqual([t["id"] for t in second["tasks"]],["6","5","4"])

    def test_all_assistants_route_filter(self):
        route = [dict(engine=e, role="execute", resume=-1, instruction="本步私有要求") for e in bridge.ENGINES]
        self.put("mixed",engine=route[0]["engine"],status="running",steps=route,active=2)
        for e in bridge.ENGINES:
            rows = self.read(engine=e)["tasks"]
            self.assertEqual(len(rows),1)
            self.assertNotIn("本步私有要求",json.dumps(rows,ensure_ascii=False))
        self.assertEqual(self.read(status="running")["tasks"][0]["job_id"],"job-mixed")

    def test_combined_scope_and_search_on_full_stored_summary(self):
        self.put("LONG-1", status="done",engine="kimi",prompt="背景"*3000+"跨年",
                 summary="早期摘要"*800+"特殊标识 %_")
        self.put("not-this-one",pid="unassigned",status="done",engine="kimi",summary="跨年 特殊标识 %_")
        query="ＫＩＭＩ，跨年 特殊标识 %_ "+self.parent["name"]+" "+self.leaf["name"]+" long-1"
        rows = self.read("group-workspace",query=query,engine="kimi",status="done")["tasks"]
        self.assertEqual([t["id"] for t in rows], ["LONG-1"])
        self.assertEqual(len(rows[0]["prompt"]),2000)
        self.assertEqual(len(rows[0]["result_summary"]),1600)
        self.assertEqual(self.read(query="不存在_ %")["tasks"],[])
        self.assertEqual(self.read("group-personal",query="特殊标识")["tasks"],[])
        self.assertEqual(self.read("unassigned",query="特殊标识")["tasks"][0]["id"],"not-this-one")

    def test_open_counts_not_silently_capped(self):
        with self.db:
            for n in range(375):
                self.put(f"q{n}",engine="kimi",status="running" if n<118 else "todo")
            self.put("orphan",pid="removed",engine="deepseek",status="failed")
            self.put("done",pid="unassigned",status="done")
        overview = self.dashboard()
        self.assertEqual(len(overview["tasks"]),100)
        self.assertTrue(all(t["status"]=="running" for t in overview["tasks"]))
        self.assertEqual(overview["counts"]["open_tasks"],376)
        self.assertEqual(overview["unassigned_stats"]["tasks_open"],1)
        parent=next(p for p in overview["projects"] if p["id"]=="group-workspace")
        self.assertEqual(parent["stats"]["tasks_open"],375)
        self.assertEqual(self.read("unassigned",status="failed")["tasks"][0]["id"],"orphan")
        self.assertEqual(self.read(query="q0")["tasks"][0]["id"],"q0")

    def test_invalid_cursor_status_engine_or_page_size(self):
        for query in [dict(limit=31),dict(limit=0),dict(limit=False),dict(engine="remote"),
                      dict(status="maybe"),dict(query="x"*241),dict(before={"id":"a"}),dict(before=[1])]:
            with self.subTest(query=query), self.assertRaises(ValueError):
                self.read(**query)
        self.assertEqual(self.read("x' OR 1=1")["tasks"],[])

    def test_execution_and_workflow_share_one_cursor_and_filter(self):
        day="2026-12-13T10:00:00+08:00"
        self.put("workflow-A",status="done",date=day)
        def insert(jid,status,task="",step=-1,engine="codex",pid="inbox"):
            self.db.execute("""INSERT INTO jobs(id,task_id,step_index,project_id,engine,cwd,prompt,output,
              status,created_at,finished_at,resolved_session_id)
              VALUES(?,?,?,?,?,?,?,?,?,?,?,?)""",
              (jid,task,step,pid,engine,"/tmp","查询 "+jid,"命中 "+jid,status,day,day,"thread-"+jid))
        with self.db:
            for n in range(125):insert(f"q-{n:03d}","done")
            insert("queued","queued")
            insert("stop","cancelled")
            insert("first","done","workflow-A",0)
            insert("second","done","workflow-A",1)
            insert("deleted-step","done","",1)
            insert("other","done",engine="agy",pid="unassigned")
        self.db.execute("PRAGMA query_only=ON")
        rows=[];before=None
        while True:
            page=self.read("group-workspace",limit=10,before=before)
            rows+=page["tasks"]
            before=page["next"]
            if not before:break
        self.assertEqual(len(rows),128)
        self.assertEqual(len({r["id"] for r in rows}),128)
        self.assertEqual(next(r for r in rows if r["id"]=="workflow-A")["conversation"],"codex:thread-first")
        self.assertEqual(self.read(query="命中 q-000")["tasks"][0]["conversation"],"codex:thread-q-000")
        self.assertEqual(self.read(status="running")["tasks"][0]["job_id"],"queued")
        self.assertEqual(self.read(status="cancelled")["tasks"][0]["job_id"],"stop")
        self.assertEqual(self.read("unassigned",engine="agy")["tasks"][0]["job_id"],"other")
