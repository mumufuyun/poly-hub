"""Offline fixtures for the sidebar totals and workflow session strip."""
import json
from pathlib import Path
import sys
from tempfile import TemporaryDirectory
from types import SimpleNamespace
from unittest import TestCase, mock

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "server"))
import bridge, workflow, hub_store as hs

NOW = "2026-12-13T11:45:00+08:00"


class ProgressTests(TestCase):
    def setUp(self):
        tmp = TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.home = tmp.name
        self.db = hs.open_db(tmp.name)
        self.addCleanup(self.db.close)

    def job(self, jid, state, end="", tid="", step=-1, engine="codex", sid="", resolved=""):
        self.db.execute("""INSERT INTO jobs(id,task_id,engine,cwd,prompt,status,created_at,
                         finished_at,step_index,session_id,resolved_session_id)
                         VALUES(?,?,?,'','private prompt',?,?,?,?,?,?)""",
                        (jid,tid,engine,state,NOW,end,step,sid,resolved))

    def card(self, tid, state, jid="", sid="", steps=None, active=0):
        self.db.execute("""INSERT INTO tasks(id,project_id,title,prompt,engine,status,created_at,updated_at,
                         job_id,session_id,workflow_json,active_step)
                         VALUES(?,'unassigned','任务','private prompt','agy',?,?,?,?,?,?,?)""",
                        (tid,state,NOW,NOW,jid,sid,json.dumps(steps) if steps else "",active))

    def test_totals_unbounded_shanghai_midnight_and_one_per_card(self):
        totals=lambda:bridge.task_totals(self.db,NOW)
        self.assertEqual(totals(),dict(running_tasks=0,ended_today=0))
        self.card("ongoing","running","step3")
        for i in range(3):
            self.job("step"+str(i),"done",NOW,"ongoing",i)
        self.job("step3","running","","ongoing",3)
        self.job("standalone","queued")
        self.job("last night","done","2026-12-12T15:59:59Z")
        self.job("midnight","done","2026-12-12T16:00:00Z")
        self.job("orphan","done",NOW,"deleted",1)
        self.card("completed","done","finished")
        self.job("finished","done",NOW,"completed")
        self.card("stopped","todo","aborted")
        self.job("aborted","cancelled",NOW,"stopped")
        self.card("accepted today","done","prior")
        self.job("prior","done","2026-12-12T23:59:00+08:00","accepted today")
        self.card("draft","todo")
        self.card("manual","waiting")
        self.job("error","failed",NOW)
        self.assertEqual(totals(),dict(running_tasks=2,ended_today=4))
        for i in range(150):
            self.card(str(i),"done","job"+str(i))
            self.job("job"+str(i),"done",NOW,str(i))
        self.assertEqual(totals(),dict(running_tasks=2,ended_today=154))

    def test_upgrade_legacy_completion_preserves_jobs_and_timestamps(self):
        self.assertNotIn("require_review", [r[1] for r in self.db.execute("PRAGMA table_info(tasks)")])
        self.db.execute("ALTER TABLE tasks ADD COLUMN require_review INTEGER DEFAULT 1")
        for jid in ("done","failed","cancelled","waiting"):
            self.card("old-"+jid,"review",jid)
            self.job(jid,jid,NOW,"old-"+jid)
        self.card("other","todo")
        self.db.commit()
        before=[tuple(r) for r in self.db.execute("SELECT * FROM jobs ORDER BY id")]
        for _ in range(2):
            reopened=hs.open_db(self.home)
            try:
                self.assertNotIn("require_review", [r[1] for r in reopened.execute("PRAGMA table_info(tasks)")])
                states=dict(reopened.execute("SELECT id,status FROM tasks"))
                self.assertEqual(states,{"old-done":"done","old-failed":"failed","old-cancelled":"todo",
                                         "old-waiting":"waiting","other":"todo"})
                self.assertEqual([tuple(r) for r in reopened.execute("SELECT * FROM jobs ORDER BY id")],before)
                self.assertEqual(reopened.execute("SELECT DISTINCT updated_at FROM tasks").fetchall()[0][0],NOW)
            finally:
                reopened.close()

    def fixture(self):
        steps=[dict(role=role,engine=e,resume=0 if i==3 else -1)
               for i,(role,e) in enumerate(zip(("plan","execute","verify","summary"),("agy","codex","codex","agy")))]
        self.card("flow","running","check","main",steps,2)
        self.job("plan","done",NOW,"flow",0,"agy","main","cli")
        self.job("work","done",NOW,"flow",1,resolved="run")
        self.job("check","running","","flow",2,resolved="test")
        self.db.commit()

    def route(self, engine="agy", sid="main"):
        return workflow.session_links(self.db,engine,sid)[0]["route"]

    def test_two_codex_sessions_and_return_via_merged_bridge(self):
        self.fixture()
        route=self.route()
        self.assertEqual(route["primary"],"agy:main")
        self.assertEqual(route["active"],2)
        self.assertEqual([s["key"] for s in route["steps"]],["agy:main","codex:run","codex:test","agy:main"])
        self.assertEqual([s["status"] for s in route["steps"]],["done","done","running","pending"])
        self.assertNotIn("private prompt",json.dumps(route))
        for sid in ("test","run"):
            self.assertEqual(self.route("codex",sid),route)
        self.assertEqual(workflow.session_links(self.db,"agy","test"),[])
        self.assertEqual(workflow.session_links(self.db,"agy","other",["cli"])[0]["route"],route)
        self.job("return","running","","flow",3,"agy","cli","cli")
        self.db.execute("UPDATE tasks SET job_id='return', active_step=3")
        self.assertEqual(self.route()["steps"][-1]["key"],"agy:main")

    def test_rework_does_not_link_to_stale_verification(self):
        self.fixture()
        self.job("redo","queued","","flow",1)
        self.db.execute("UPDATE tasks SET active_step=1,job_id='redo'")
        route=self.route()
        self.assertEqual([(s["key"],s["status"]) for s in route["steps"][1:3]],
                         [("","queued"),("","pending")])
        self.db.execute("UPDATE tasks SET active_step=2,status='failed'")
        self.assertEqual(self.route()["steps"][2]["status"],"blocked")
        self.assertEqual(self.route()["steps"][2]["key"],"")

    def test_same_session_reused_and_plain_task_has_no_strip(self):
        self.card("plain","done",sid="main")
        self.assertNotIn("route",workflow.session_links(self.db,"agy","main")[0])
        steps=[dict(role=role,engine="agy",resume=i-1) for i,role in enumerate(["plan","execute","summary"])]
        self.card("same","running","work","",steps,1)
        self.job("plan","done",NOW,"same",0,"agy","","main")
        self.job("work","running","","same",1,"agy","main","main")
        self.assertEqual({s["key"] for s in self.route()["steps"]},{"agy:main"})

    def test_cached_text_includes_fresh_stage_pointers(self):
        rollout = Path(self.home) / "codex.jsonl"
        rollout.write_text(json.dumps(dict(type="response_item",payload=dict(type="message",role="assistant",content="同一段文字")))+"\n")
        fake_sess = dict(engine="codex",id="cli-run",store="codex",short_id="cli-run",title="示例",
                         cwd=self.home,updated=NOW,rollout_path=str(rollout))
        steps=[dict(role="plan",engine="agy"),dict(role="execute",engine="codex")]
        self.card("flow2","running","step2","m",steps,1)
        self.job("step1","done",NOW,"flow2",0,"agy","m","cli")
        self.job("step2","running","","flow2",1,"codex","","cli-run")
        self.db.commit()
        args=SimpleNamespace(engine="codex",session_id="cli-run",turns=16)
        with mock.patch.object(bridge,"exact_session",return_value=fake_sess), \
             mock.patch.object(hs,"reconcile_stale_jobs"):
            first=bridge.cmd_session_detail(self.db,args)
            args.known_revision=first["revision"]
            self.db.execute("UPDATE tasks SET status='done'")
            self.db.execute("UPDATE jobs SET status='done' WHERE id='step2'")
            self.db.commit()
            second=bridge.cmd_session_detail(self.db,args)
        self.assertTrue(second["unchanged"])
        self.assertEqual(first["task_links"][0]["route"]["steps"][1]["status"],"running")
        self.assertEqual(second["task_links"][0]["route"]["steps"][1]["status"],"done")
