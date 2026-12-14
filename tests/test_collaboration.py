"""Round ownership, revision, reuse, result attachment and automatic completion. No live harness."""
from pathlib import Path
from tempfile import TemporaryDirectory
from unittest import TestCase,mock
import sys
sys.path.insert(0,str(Path(__file__).resolve().parents[1]/"server"))
import bridge,worker,hub_store as hs,workflow


class CollaborationTests(TestCase):
    def setUp(self):
        tmp=TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.data=tmp.name
        self.c=hs.open_db(tmp.name)
        self.addCleanup(self.c.close)
        for patch in (mock.patch.object(bridge,"launch",side_effect=self.launch),
                      mock.patch.object(bridge,"target_session",return_value=self.data)):
            patch.start()
            self.addCleanup(patch.stop)

    def launch(self,c,d,jid,cwd):
        return dict(ok=True,job=hs.row_to_job(c.execute("SELECT * FROM jobs WHERE id=?",(jid,)).fetchone()))

    def send(self,src="codex:A",dest="agy:B",prior=None,**kw):
        engine,sid=src.split(":")
        other,target=dest.split(":")
        params=dict(source_engine=engine,source_session_id=sid,target_engine=other,
            target_session_id=target,context="原对话",mode="handoff",prompt="核对",project_id="unassigned",cwd=self.data)
        if prior:
            params.update(continue_task_id=prior["task_id"],expected_job_id=prior["id"])
        with self.c:
            r=bridge.cmd_handoff(self.c,self.data,{**params,**kw})
        self.assertTrue(r["ok"],r)
        return r["run"]["job"]

    def finish(self,j,sid=None,ok=True):
        worker.finalize_job(self.c,j["id"],j["task_id"],"done" if ok else "failed",
            sid or j["session_id"],"返回证据" if ok else "","" if ok else "错误")

    def paths(self,key):
        engine,sid=key.split(":")
        return bridge.session_routes(self.c,engine,sid,[sid])["relay_routes"]

    def reply(self,j,sid="A",**kw):
        with self.c:
            return bridge.cmd_dispatch(self.c,self.data,dict(engine="codex",session_id=sid,
                project_id="unassigned",prompt="我的新指令",cwd=self.data,return_job_id=j["id"],**kw))["job"]

    def test_five_rounds_new_then_existing(self):
        a,b="codex:A","agy:B"
        prior=None
        for n in range(1,6):
            j=self.send(a,b if prior else "agy:",prior,prompt="本轮 "+str(n))
            self.assertEqual(bridge.task_totals(self.c,hs.now_iso())["running_tasks"],1)
            self.assertEqual(j["round_no"],n)
            self.finish(j,b.split(":")[1])
            self.assertEqual(self.paths(a),self.paths(b))
            path,=self.paths(a)
            self.assertEqual(path["owner"],b)
            self.assertEqual(len(path["relay"]),2)
            self.assertEqual(len(path["rounds"]),n)
            self.assertEqual(path["status"],"done")
            a,b,prior=b,a,j
        self.assertEqual(bridge.task_totals(self.c,hs.now_iso()),dict(ended_today=1,running_tasks=0))
        self.assertEqual(self.c.execute("SELECT count(*) FROM tasks").fetchone()[0],1)
        self.assertEqual(len(workflow.detail(self.c,prior["task_id"])["jobs"]),5)
        next_job=self.send(a,b,prior)
        self.assertEqual(next_job["round_no"],6)
        self.assertEqual(next_job["task_id"],prior["task_id"])

    def test_return_once_and_only_to_source(self):
        j=self.send(mode="call")
        self.finish(j)
        self.assertNotIn("returned",self.paths("agy:B")[0])
        self.assertEqual(self.paths("codex:A")[0]["owner"],"codex:A")
        self.assertEqual(self.paths("codex:A")[0]["returned"],dict(output="返回证据",used=False))
        self.assertFalse(self.paths("codex:C"))
        with self.assertRaises(ValueError):self.reply(j,"C")
        next_job=self.reply(j)
        self.assertIn("返回证据",next_job["prompt"])
        self.assertTrue(next_job["prompt"].endswith("我的新指令"))
        self.assertEqual(bridge.transcript.clean(next_job["prompt"]),"我的新指令")
        self.finish(next_job,ok=False)
        self.assertFalse(self.paths("codex:A")[0]["returned"]["used"])
        accepted=self.reply(j)
        self.finish(accepted)
        self.assertTrue(self.paths("codex:A")[0]["returned"]["used"])
        self.assertFalse(accepted["task_id"])
        with self.assertRaises(ValueError):self.reply(j)

    def test_stale_wrong_owner_and_duplicate(self):
        j=self.send(mode="call")
        with self.assertRaises(ValueError):self.send(prior=j)
        self.finish(j)
        with self.assertRaises(ValueError):self.send("agy:B","codex:A",j)
        with self.assertRaises(ValueError):self.send(prior=j,project_id="other")
        j2=self.send(prior=j)
        self.finish(j2)
        with self.assertRaises(ValueError):self.send(prior=j)
        with self.assertRaises(ValueError):self.reply(j)
        self.assertEqual(len(self.paths("codex:A")[0]["rounds"]),2)

    def test_forward_return_only_by_request_and_preserve_edited_context(self):
        for edited in (False,True):
            j=self.send(mode="call")
            self.finish(j)
            a=dict(project_id="unassigned",source_engine="codex",source_session_id="A",target_engine="agy",
                   mode="handoff",prompt="下一步",include_return=True,continue_task_id=j["task_id"],
                   expected_job_id=j["id"],cwd=self.data)
            if edited:a["context"]="手工删改"
            with mock.patch.object(bridge,"handoff_context",return_value=dict(history="历史",missing=False)):
                result=bridge.cmd_handoff(self.c,self.data,a)
            self.assertEqual("返回证据" in result["run"]["job"]["prompt"],not edited)
            self.finish(result["run"]["job"],"B")

    def test_retry_is_one_round_and_failure_has_no_return(self):
        j=self.send(mode="call")
        self.finish(j,ok=False)
        self.assertNotIn("returned",self.paths("codex:A")[0])
        j2=bridge.cmd_run_task(self.c,self.data,j["task_id"],expected_job_id=j["id"])["job"]
        self.finish(j2)
        path,=self.paths("codex:A")
        self.assertEqual(len(path["rounds"]),1)
        self.assertEqual(path["returned"]["output"],"返回证据")
        self.assertEqual(len(workflow.detail(self.c,j["task_id"])["jobs"]),2)

    def test_branch_and_agy_bridge(self):
        first=self.send()
        self.finish(first,"cli-child")
        self.assertEqual(self.paths("codex:A")[0]["owner"],"agy:B")
        other=self.send()
        self.finish(other)
        self.assertEqual(len(self.paths("codex:A")),2)
        with self.assertRaises(ValueError):self.send("agy:cli-child","codex:A",first)
        self.send("agy:B","codex:A",first)
