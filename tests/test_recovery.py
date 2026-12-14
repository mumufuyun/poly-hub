"""No model calls or live state. Two independent SQLite clients share only fixtures."""
from concurrent.futures import ThreadPoolExecutor
from contextlib import closing
from pathlib import Path
import sys
from tempfile import TemporaryDirectory
from threading import Barrier
from types import SimpleNamespace
from unittest import TestCase, mock

sys.path.insert(0,str(Path(__file__).resolve().parents[1]/"server"))
import bridge, hub_store as hs, workflow, worker


class Recovery(TestCase):
    def setUp(self):
        root=TemporaryDirectory()
        self.addCleanup(root.cleanup)
        self.d=root.name
        self.c=hs.open_db(self.d)
        self.addCleanup(self.c.close)
        self.steps=[dict(role="plan",engine="agy"),dict(role="execute",engine="codex",instruction="保留原要求"),
                    dict(role="verify",engine="codex"),dict(role="summary",engine="agy",resume=0)]
        forbidden=mock.patch.object(worker.subprocess,"Popen",side_effect=AssertionError("unexpected launch"))
        forbidden.start()
        self.addCleanup(forbidden.stop)

    @staticmethod
    def launch(conn,d,jid,cwd):
        return {"ok":True,"job":dict(conn.execute("SELECT * FROM jobs WHERE id=?",(jid,)).fetchone())}

    def create(self,steps=None,sid=""):
        spec=dict(steps=steps or self.steps,project_id="unassigned",cwd=self.d,
                  session_id=sid,prompt="离线验收",run_immediately=True)
        self.task=workflow.create(self.c,self.d,spec,self.launch)["task"]["id"]
        return self.latest()

    def latest(self):
        return dict(self.c.execute("SELECT * FROM jobs WHERE task_id=? ORDER BY rowid DESC LIMIT 1",
                                   (self.task,)).fetchone())

    def finish(self,status="done",sid="sample",output="模拟证据",**kw):
        job=self.latest()
        worker.finalize_job(self.c,job["id"],self.task,status,sid,output,
                            "模拟故障" if status=="failed" else "",self.d,**kw)
        return self.latest()

    def reroute(self,target):
        return workflow.start(self.c,self.d,self.task,self.launch,target=target,
                              expected_job_id=self.latest()["id"])["job"]

    def detail(self):
        return workflow.detail(self.c,self.task)

    def test_retry_preserves_committed_steps_and_verification(self):
        self.create()
        self.finish(sid="planner",output="一号计划")
        self.finish(status="failed",output="不可靠的中间回复")
        delegated=self.reroute("kimi")
        self.assertEqual(delegated["status"],"queued")
        self.assertIn("一号计划",delegated["prompt"])
        self.assertIn("保留原要求",delegated["prompt"])
        self.assertNotIn("不可靠的中间回复",delegated["prompt"])
        self.finish(output="二号结果")
        self.assertEqual(self.latest()["engine"],"codex")
        self.finish(output="证据不足")
        self.assertEqual(self.detail()["task"]["status"],"failed")
        self.reroute("deepseek")
        self.finish(output="口头通过")
        self.assertEqual(self.detail()["task"]["status"],"failed")
        self.reroute("kimi")
        self.finish(output="核对二号结果成功\nHUB_CHECK: PASS")
        summary=self.latest()
        self.assertEqual(summary["session_id"],"planner")
        self.assertIn("二号结果",summary["prompt"])
        self.assertNotIn("口头通过",summary["prompt"])
        self.finish(sid="planner",output="总结")
        info=self.detail()
        self.assertEqual(info["task"]["status"],"done")
        self.assertEqual([j["step_index"] for j in info["jobs"]],[0,1,1,2,2,2,3])
        self.assertEqual({j["task_id"] for j in info["jobs"]},{self.task})

    def test_switch_first_detaches_only_its_direct_resume_links(self):
        self.steps[2]["resume"]=1
        original=self.create(sid="pinned-planning")
        self.finish(status="failed")
        next_job=self.reroute("deepseek")
        task=self.detail()["task"]
        self.assertEqual(task["engine"],"deepseek")
        self.assertEqual(task["session_id"],"")
        self.assertEqual(next_job["session_id"],"")
        self.assertEqual([s["resume"] for s in task["steps"]],[-1,-1,1,-1])
        self.assertEqual(original["session_id"],"pinned-planning")
        self.assertEqual(self.detail()["jobs"][0]["engine"],"agy")
        self.assertEqual(task["steps"][0]["model"],"")

    def test_two_hosts_and_late_click(self):
        self.create()
        old=self.finish(status="failed")["id"]
        gate=Barrier(2)
        def attempt():
            with closing(hs.open_db(self.d)) as conn:
                gate.wait(timeout=5)
                try:
                    return workflow.start(conn,self.d,self.task,self.launch,
                                          target="kimi",expected_job_id=old)["ok"]
                except ValueError as exc:
                    self.assertIn("其他窗口",str(exc))
                    return False
        with ThreadPoolExecutor(max_workers=2) as executor:
            self.assertEqual(sorted(executor.map(lambda _:attempt(),range(2))),[False,True])
        self.finish(status="failed",output="很快再次失败")
        with self.assertRaisesRegex(ValueError,"其他窗口"):
            bridge.cmd_run_task(self.c,self.d,self.task,expected_job_id=old)
        with self.assertRaisesRegex(ValueError,"其他窗口"):
            workflow.start(self.c,self.d,self.task,self.launch,target="deepseek",expected_job_id=old)
        with self.assertRaises(ValueError):
            bridge.cmd_delete_task(self.c,self.task,old)
        with self.assertRaisesRegex(ValueError,"其他窗口"):
            bridge.cmd_update_task(self.c,dict(id=self.task,status="done",expected_job_id=old))
        self.assertEqual(len(self.detail()["jobs"]),2)

    def test_rework_feedback_survives_interrupt_and_switch(self):
        self.create()
        self.finish()
        self.finish()
        failed=self.finish(output="实际为两行\nHUB_CHECK: FAIL")
        retry=workflow.rework(self.c,self.d,self.task,failed["id"],self.launch)["job"]
        self.assertIn("\n\n上次未通过验证",retry["prompt"])
        bridge.cmd_cancel_job(self.c,SimpleNamespace(job_id=retry["id"]))
        replacement=self.reroute("kimi")
        self.assertEqual(retry["prompt"],replacement["prompt"])
        worker.finalize_job(self.c,retry["id"],self.task,"done","late","迟到回复","",self.d)
        self.assertEqual(self.latest()["status"],"queued")
        self.finish(output="已更正")
        self.assertEqual(self.latest()["step_index"],2)
        self.assertIn("已更正",self.latest()["prompt"])
        self.assertNotIn("迟到回复",self.latest()["prompt"])

    def test_stale_job_reconciliation_and_fresh_retry(self):
        job=self.create(sid="old")
        with self.c:
            self.c.execute("UPDATE jobs SET pid=111,worker_pid=222,status='running' WHERE id=?",(job["id"],))
        with mock.patch.object(hs,"is_pid_alive",side_effect=lambda p:p==111):
            self.assertEqual(self.detail()["task"]["status"],"running")
        with mock.patch.object(hs,"is_pid_alive",return_value=False):
            info=self.detail()
        self.assertEqual(info["task"]["status"],"failed")
        self.assertIn("核对已有产物",info["task"]["result_summary"])
        self.assertEqual(len(info["jobs"]),1)
        new=workflow.start(self.c,self.d,self.task,self.launch,fresh=True,expected_job_id=job["id"])["job"]
        self.assertEqual(new["session_id"],"")
        self.assertEqual(self.detail()["task"]["session_id"],"")
        worker.finalize_job(self.c,job["id"],self.task,"done","late","过期","",self.d)
        self.assertEqual(self.latest()["id"],new["id"])
        self.assertEqual(self.latest()["status"],"queued")

    def test_cancel_child_still_alive_does_not_duplicate(self):
        job=self.create()
        with self.c:
            self.c.execute("UPDATE jobs SET pid=123 WHERE id=?",(job["id"],))
        with mock.patch.object(hs,"terminate_process_group",return_value=True):
            bridge.cmd_cancel_job(self.c,SimpleNamespace(job_id=job["id"]))
        with mock.patch.object(hs,"is_pid_alive",return_value=True):
            with self.assertRaisesRegex(ValueError,"退出"):
                self.reroute("kimi")
        self.assertEqual(len(self.detail()["jobs"]),1)

    def test_refuse_rebinding_on_cancellation_or_bad_verdict(self):
        origin=dict(id="app-s",updated="time")
        first=self.create([dict(engine="agy",role="verify"),dict(engine="codex",role="summary")])
        self.finish(output="没有依据",bridge_source=origin)
        self.assertEqual(self.detail()["task"]["status"],"failed")
        self.assertEqual(self.c.execute("SELECT count(*) FROM session_bridges").fetchone()[0],0)
        job=workflow.start(self.c,self.d,self.task,self.launch)["job"]
        bridge.cmd_cancel_job(self.c,SimpleNamespace(job_id=job["id"]))
        self.finish(sid="too-late",output="证据\nHUB_CHECK: PASS",bridge_source=origin)
        self.assertEqual(self.c.execute("SELECT count(*) FROM session_bridges").fetchone()[0],0)
        workflow.start(self.c,self.d,self.task,self.launch)
        self.finish(sid="correct",output="证据\nHUB_CHECK: PASS",bridge_source=origin)
        self.assertEqual(self.c.execute("SELECT target_session_id FROM session_bridges").fetchone()[0],"correct")

    def test_popen_error_ends_attempt_cleanly(self):
        job=self.create()
        with mock.patch.object(worker.ar,"find_bin",return_value="fake"), \
             mock.patch.object(worker.subprocess,"Popen",side_effect=OSError("模拟权限拒绝")):
            self.assertEqual(worker.run_job(self.d,job["id"]),1)
        info=self.detail()
        self.assertEqual(info["task"]["status"],"failed")
        self.assertIn("模拟权限拒绝",info["jobs"][0]["error"])
        self.assertEqual(len(info["jobs"]),1)

    def test_busy_resume_rolls_back_or_can_change_assistant(self):
        self.create()
        self.finish(sid="planner")
        self.finish()
        with self.c:
            self.c.execute("""INSERT INTO jobs (id,project_id,engine,session_id,cwd,prompt,status,created_at)
                              VALUES ('occupied','unassigned','agy','planner',?,'other','queued',?)""",(self.d,hs.now_iso()))
        self.finish(output="数据通过\nHUB_CHECK: PASS")
        t=self.detail()["task"]
        self.assertEqual(t["active_step"],3)
        self.assertIn("正在执行",t["result_summary"])
        self.assertEqual(len(self.detail()["jobs"]),3)
        with self.assertRaisesRegex(ValueError,"正在执行"):
            workflow.start(self.c,self.d,self.task,self.launch)
        self.assertEqual(self.detail()["task"]["steps"][-1]["resume"],0)
        # A different assistant can work in the same directory immediately.
        self.reroute("deepseek")
        self.assertEqual(self.latest()["cwd"],self.d)
        self.finish(output="人工汇总")
        self.assertEqual(self.detail()["task"]["status"],"done")
        self.assertEqual(self.c.execute("SELECT status FROM jobs WHERE id='occupied'").fetchone()[0],"queued")
