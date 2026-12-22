"""Real SQLite, scheduler, worker processes and synthetic CLI fixtures. No accounts."""
import json
from contextlib import closing
import os
import sys
import time
import threading
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path
from unittest import TestCase

sys.path.insert(0,str(Path(__file__).resolve().parents[1]/"server"))
import test_mentions, test_studio
import bridge, mentions, worker


class Actions:
    def act(self, op, jid=None, gid=None):
        packet=dict(action="group_control", op=op, run=gid or self.gid, job_id=jid)
        return bridge.cmd_dispatch(self.db,self.d,dict(engine="poly",prompt="",session_id=json.dumps(packet)))

    def status(self,jid):
        return self.db.execute("SELECT status FROM jobs WHERE id=?", (jid,)).fetchone()[0]


class MentionControl(Actions, TestCase):
    def setUp(self):
        f=self.f=test_mentions.Coordination()
        self.addCleanup(f.doCleanups)
        f.setUp()
        self.d,self.db=f.d,f.db
        self.pool=ThreadPoolExecutor(1)
        self.addCleanup(self.pool.shutdown)
        self.release=f.base/"release"
        self.addCleanup(self.release.touch)

    def begin(self, *slow, four=False):
        f=self.f
        opts={}
        if four:
            f.steps.append(dict(id=4,task="独立处理第二项",access="context",after=[2]))
            opts=dict(prompt="@Kimi 给出方案 @DeepSeek 独立分析 @Codex 复核，@Antigravity 独立处理第二项",
                      invited=["kimi","deepseek","codex","agy"])
        self.lead=f.start(**opts)["job"]["id"]
        self.gid=mentions.part(self.db,self.lead)["id"]
        if slow:
            def delayed(**kw):
                cmd,error=f.fake(**kw)
                if cmd[-6] in map(str,slow):
                    path=Path(cmd[0])
                    path.write_text(path.read_text().replace("if fail==step", """
for _ in range(1200):
 if (Path(folder)/'release').exists():break
 time.sleep(.01)
else:sys.exit(19)
if fail==step"""))
                return cmd,error
            f.patch(worker,"build_command",side_effect=delayed)
        return self.pool.submit(worker.run_job, self.d, self.lead)

    def progress(self):
        return mentions.progress(self.db,self.lead)

    def wait(self, pos, status="running"):
        deadline=time.monotonic()+7
        while time.monotonic()<deadline:
            row=self.db.execute("""SELECT j.id,j.status,j.pid FROM studio_parts p JOIN jobs j ON p.job=j.id
                WHERE p.run=? AND p.position=?""",(self.gid,pos)).fetchone()
            if (row and row["status"]==status and
                    (status!="running" or row["pid"] and (self.f.base/str(pos)).exists())):
                return row["id"]
            time.sleep(.025)
        self.fail(self.progress())

    def test_pause_when_both_busy_preserves_results_and_resumes_once(self):
        future=self.begin(1,2)
        one,two=self.wait(1),self.wait(2)
        self.act("pause")
        self.assertEqual(self.progress()["control"]["state"],"paused")
        self.release.touch()
        future.result(10)
        self.assertEqual([self.status(x) for x in (one,two,self.lead)],["done","done","waiting"])
        self.assertEqual(self.progress()["steps"][2]["job"],"")
        self.act("resume")
        with self.assertRaises(ValueError):self.act("resume")
        self.assertEqual(worker.run_job(self.d,self.lead),0)
        self.assertEqual(self.status(self.lead),"done")
        self.assertEqual(len(self.f.commands),5)
        self.assertIn("第1项独立结果",self.f.commands[3]["prompt"])

    def test_stop_branch_independent_work_continues_retry_does_not_repeat_it(self):
        future=self.begin(1,2,four=True)
        one,two=self.wait(1),self.wait(2)
        result=self.act("stop_step",one)
        self.assertIn(result["stop_state"],("stopping","stopped"))
        self.wait(1,"cancelled")
        self.release.touch()
        future.result(12)
        p=self.progress()
        self.assertEqual([x["status"] for x in p["steps"]],["cancelled","done","pending","done"])
        self.assertEqual(p["control"]["state"],"blocked")
        self.assertTrue(p["steps"][0]["can_retry"])
        self.assertEqual(self.status(self.lead),"waiting")
        self.act("retry_step",one)
        with self.assertRaises(ValueError):self.act("retry_step",one)
        self.assertEqual(worker.run_job(self.d,self.lead),0)
        q=self.progress()
        self.assertEqual(q["phase"],"done")
        self.assertNotEqual(q["steps"][0]["job"],one)
        self.assertEqual(q["steps"][1]["job"],two)
        self.assertEqual(q["steps"][3]["job"],p["steps"][3]["job"])
        self.assertEqual(self.status(one),"cancelled")

    def test_stop_all_freezes_promotion_and_reuses_completed_result_on_next_turn(self):
        future=self.begin(1)
        one,two=self.wait(1),self.wait(2,"done")
        self.act("stop_all")
        future.result(10)
        p=self.progress()
        self.assertEqual(self.status(one),"cancelled")
        self.assertEqual(self.status(self.lead),"cancelled")
        self.assertTrue(p["control"]["can_resume"])
        self.assertFalse(p["steps"][2]["job"])
        self.release.touch()
        new=self.act("resume")["job"]["id"]
        with self.assertRaises(ValueError):self.act("resume")
        self.assertNotEqual(new,self.lead)
        self.assertEqual(worker.run_job(self.d,new),0)
        result=mentions.progress(self.db,new)
        self.assertEqual(result["phase"],"done")
        self.assertTrue(result["steps"][1]["reused"])
        self.assertEqual(result["steps"][1]["job"],two)
        self.assertEqual(len(self.f.commands),6)

    def test_pause_before_planner_survives_worker_exit(self):
        self.lead=self.f.start()["job"]["id"]
        self.gid=mentions.part(self.db,self.lead)["id"]
        self.act("pause")
        self.assertEqual(worker.run_job(self.d,self.lead),0)
        self.assertFalse(self.f.commands)
        self.act("resume")
        self.assertEqual(worker.run_job(self.d,self.lead),0)
        self.assertEqual(self.status(self.lead),"done")

    def test_pause_at_summary_gate_then_resume_with_all_evidence_once(self):
        entered=threading.Event()
        proceed=threading.Event()
        self.addCleanup(proceed.set)
        original=mentions.claim_summary
        def delayed(*args):
            entered.set()
            self.assertTrue(proceed.wait(8))
            return original(*args)
        self.f.patch(mentions,"claim_summary",side_effect=delayed)
        future=self.begin()
        self.assertTrue(entered.wait(8))
        self.act("pause")
        proceed.set()
        future.result(10)
        self.assertEqual(self.status(self.lead),"waiting")
        self.assertEqual(len(self.f.commands),4)
        self.act("resume")
        self.assertEqual(worker.run_job(self.d,self.lead),0)
        self.assertEqual(self.status(self.lead),"done")
        self.assertEqual(len(self.f.commands),5)

    def test_unconfirmed_branch_cannot_advance_to_verification_or_summary(self):
        import execution_control
        original=worker.run_one
        def lost(directory,jid):
            with closing(bridge.hs.open_db(directory)) as db:
                part=mentions.part(db,jid)
                if part and part["position"]==1:
                    (self.f.base/"1").touch()
                    raise execution_control.Unconfirmed("隔离连接中断")
            return original(directory,jid)
        self.f.patch(worker,"run_one",side_effect=lost)
        future=self.begin()
        future.result(10)
        p=self.progress()
        self.assertEqual(self.status(self.lead),"waiting")
        self.assertEqual(p["control"]["state"],"unconfirmed")
        self.assertFalse(p["control"]["can_resume"])
        self.assertEqual(p["steps"][2]["job"],"")
        self.assertFalse(p["steps"][0]["can_retry"])
        self.act("stop_all")
        self.assertFalse(self.progress()["control"]["can_resume"])

    def test_waiting_delegate_stop_does_not_answer_and_old_request_cannot_resume(self):
        import dialogue
        f=self.f
        f.steps=[dict(id=1,task="核对修改内容",access="read",after=[],session=0)]
        def question(**kw):
            cmd,error=f.fake(**kw)
            if kw["engine"]=="agy":
                cmd[-8]='HUB_CONFIRM:{"action":"更新","target":"测试","details":"补充"}'
            return cmd,error
        f.patch(worker,"build_command",side_effect=question)
        self.lead=f.start(prompt="@Antigravity 核对修改内容",invited=["agy"])["job"]["id"]
        self.gid=mentions.part(self.db,self.lead)["id"]
        worker.run_job(self.d,self.lead)
        step=self.wait(1,"waiting")
        self.act("stop_step",step)
        self.assertEqual(self.status(step),"cancelled")
        self.assertEqual(self.db.execute("SELECT state FROM poly_requests WHERE job=?",(step,)).fetchone()[0],"cancelled")
        self.assertFalse(dialogue.answers(self.db,step))
        self.assertTrue(self.progress()["steps"][0]["can_retry"])
        self.act("stop_all")
        self.assertTrue(self.progress()["control"]["can_resume"])


class ManualControl(Actions,TestCase):
    def setUp(self):
        self.f=f=test_studio.Studio()
        self.addCleanup(f.doCleanups)
        f.setUp()
        self.db,self.d=f.db,f.d

    def report(self):
        return self.f.call('report',run=self.gid)

    def test_parallel_paused_last_writer_must_not_launch_summary(self):
        f=self.f
        self.gid=f.call("parallel",summary="codex")["id"]
        a,b=f.jobs()
        self.act("pause")
        f.finish(a,"A")
        self.assertIsNone(f.finish(b,"B"))
        self.assertEqual(len(f.jobs()),2)
        self.assertTrue(self.report()["control"]["can_resume"])
        self.act("resume")
        self.assertEqual(len(f.jobs()),3)
        with self.assertRaises(ValueError):self.act("resume")
        f.finish(f.jobs()[-1],"AB")
        self.assertEqual(self.report()["control"]["state"],"done")

    def test_parallel_cancel_one_continue_only_selected_preserve_history(self):
        f=self.f
        self.gid=f.call("parallel",summary="codex")["id"]
        a,b=f.jobs()
        self.act("stop_step",a["id"])
        self.assertTrue(self.report()["jobs"][0]["can_retry"])
        f.finish(b,"B")
        self.assertEqual(len(f.jobs()),2)
        self.act("retry_step",a["id"])
        self.assertEqual(self.status(a["id"]),"cancelled")
        self.assertEqual(self.status(b["id"]),"done")
        self.assertTrue(f.finish(f.jobs()[-1],"A"))
        self.assertEqual(len(self.report()["jobs"]),3)
        self.assertEqual(len(f.jobs()),4)

    def test_stop_whole_run_does_not_affect_unrelated_or_allow_cross_group_control(self):
        f=self.f
        self.gid=f.call("parallel",summary="codex")["id"]
        first=f.jobs()
        other=f.call("parallel")["id"]
        b=f.jobs()[-1]["id"]
        with self.assertRaises(ValueError):self.act("stop_step",b)
        self.act("stop_all")
        self.assertEqual([self.status(j["id"]) for j in first],["cancelled"]*2)
        self.assertEqual(self.status(b),"queued")
        self.act("resume")
        self.assertEqual([j["status"] for j in self.report()["jobs"]],["queued","queued"])
        self.assertEqual(len(f.jobs()),6)

    def test_late_external_result_not_stopped_nor_auto_summarized(self):
        f=self.f
        self.gid=f.call("parallel",summary="codex")["id"]
        a,b=f.jobs()
        f.finish(a,"A")
        with self.db:
            self.db.execute("""UPDATE jobs SET status='running',native_json=?,worker_pid=? WHERE id=?""",
                            ('{"phase":"active"}',os.getpid(),b['id']))
        self.assertEqual(self.report()["jobs"][1]["stop_state"],"external")
        self.act("stop_all")
        control=self.report()["control"]
        self.assertEqual((control["state"],control["remaining"]),("unconfirmed",1))
        with self.assertRaises(ValueError):self.act('resume')
        f.finish(b,"B")
        self.assertEqual(self.status(b["id"]),"done")
        self.assertEqual(len(f.jobs()),2)
        self.act("resume")
        self.assertEqual(len(f.jobs()),3)

    def test_all_answers_won_stop_race_return_done_without_replay(self):
        f=self.f
        self.gid=f.call("parallel")["id"]
        a,b=f.jobs()
        f.finish(a,"A")
        with self.db:
            self.db.execute("UPDATE jobs SET status='running',dispatch_state='running',worker_pid=? WHERE id=?",
                            (os.getpid(),b["id"]))
        self.act("stop_all")
        self.assertEqual(self.report()["control"]["state"],"stopping")
        f.finish(b,"B")
        state=self.report()["control"]
        self.assertEqual(state["state"],"done")
        self.assertFalse(state["can_resume"])
        self.assertEqual(len(f.jobs()),2)

    def test_serial_pauses_before_next_resumes_then_stops_and_continues(self):
        f=self.f
        r=f.call("flow",steps=[dict(role="execute",engine="codex"),dict(role="verify",engine="codex")])
        self.gid=r["id"]
        self.act("pause")
        f.finish(f.jobs()[0],"执行结果")
        self.assertEqual(len(f.jobs()),1)
        self.assertTrue(self.report()["control"]["can_resume"])
        self.act("resume")
        self.assertEqual(len(f.jobs()),2)
        job=f.jobs()[1]["id"]
        self.act("stop_all")
        self.assertTrue(self.report()["control"]["can_resume"])
        self.act("resume")
        self.assertEqual(len(f.jobs()),3)
        self.assertIn("执行结果",f.jobs()[2]["prompt"])
        self.assertEqual(self.status(job),"cancelled")
        f.finish(f.jobs()[-1],"复核\nHUB_CHECK: PASS")
        self.assertEqual(self.report()["stage"],"done")
