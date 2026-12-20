"""Run with unittest. All harnesses, project directories and jobs here are local fixtures."""
import argparse
import json
import os
from pathlib import Path
import sys
from tempfile import TemporaryDirectory
from unittest import TestCase, mock, main

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "server"))
import bridge
import hub_store as hs
import worker
import workflow

class WorkflowTests(TestCase):
    def setUp(self):
        tmp = TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.root = Path(tmp.name)
        self.data = tmp.name
        self.conn = hs.open_db(tmp.name)
        self.addCleanup(self.conn.close)
        self.steps = [dict(engine="agy", role="plan"), dict(engine="codex", role="execute"),
                      dict(engine="codex", role="verify"), dict(engine="agy", role="summary", resume=0)]
        self.args = dict(steps=self.steps, project_id="unassigned", cwd=tmp.name, prompt="核对 2026 数据")
        self.cli = self.root/"mock"
        self.cli.write_text("""#!/usr/bin/env python3
import json,sys,pathlib,uuid
a=sys.argv
if '-o' in a:
    print(json.dumps(dict(type='thread.started',thread_id=str(uuid.uuid4()))))
    verify='· 验证】' in a[-1].split('【本轮用户指令】')[-1]
    result='日期符合' + ('\\nHUB_CHECK: FAIL' if pathlib.Path('fail').exists() else '\\nHUB_CHECK: PASS') if verify else '已执行测试'
    pathlib.Path(a[a.index('-o')+1]).write_text(result)
else:
    prompt=a[a.index('-p')+1]
    if '--conversation' in a:
        assert a[a.index('--conversation')+1]=='planner'
        assert '日期符合' in prompt and '已执行测试' in prompt
        msg='汇总结束'
    else:msg='规划结果'
    print(json.dumps(dict(status="SUCCESS",conversation_id="planner",response=msg)))
""")
        self.cli.chmod(0o700)

    def launch(self,conn,directory,jid,cwd):
        return dict(ok=True,job=dict(conn.execute("SELECT * FROM jobs WHERE id=?",(jid,)).fetchone()))

    def create(self, run=True):
        result=workflow.create(self.conn,self.data,dict(self.args,run_immediately=run),self.launch)
        self.tid=result["task"]["id"]
        self.jid=result["task"]["job_id"]
        return result

    def run_worker(self):
        with mock.patch.object(worker.ar,"find_bin",return_value=str(self.cli)), \
             mock.patch.object(worker.ar,"find_session_by_ref",return_value=[]):
            return worker.run_job(self.data, self.jid)

    def detail(self):
        return workflow.detail(self.conn,self.tid)

    def test_full_and_idempotent(self):
        self.create()
        self.assertEqual(self.run_worker(),0)
        self.assertEqual(self.run_worker(),0)
        info=self.detail()
        self.assertEqual(info["task"]["status"],"done")
        self.assertEqual(info["task"]["result_summary"],"汇总结束")
        ids=[j["resolved_session_id"] for j in info["jobs"]]
        self.assertEqual(len(ids),4)
        self.assertNotEqual(ids[1],ids[2])
        self.assertEqual(ids[0],ids[-1])
        with self.assertRaises(ValueError):bridge.cmd_update_task(self.conn,dict(id=self.tid,status="done"))
        with self.assertRaises(ValueError): workflow.start(self.conn,self.data,self.tid,self.launch)

    def test_failed_verify_resumes_only_once(self):
        (self.root/"fail").touch()
        self.create()
        self.assertEqual(self.run_worker(),1)
        info=self.detail()
        self.assertEqual(info["task"]["status"],"failed")
        self.assertEqual(info["task"]["active_step"],2)
        context=bridge.handoff_context(self.conn,dict(source_engine="codex",parent_task_id=self.tid,project_id="unassigned"))
        self.assertIn("第 3 步 验证",context["history"])
        self.assertIn("HUB_CHECK: FAIL",context["history"])
        self.assertEqual(len(info["jobs"]),3)
        (self.root/"fail").unlink()
        self.jid=workflow.start(self.conn,self.data,self.tid,self.launch)["job"]["id"]
        self.assertEqual(self.run_worker(),0)
        self.assertEqual([j["step_index"] for j in self.detail()["jobs"]],[0,1,2,2,3])

    def test_return_to_execution(self):
        (self.root/"fail").touch()
        self.create()
        self.assertEqual(self.run_worker(),1)
        failed=self.detail()["task"]["job_id"]
        (self.root/"fail").unlink()
        self.jid=workflow.rework(self.conn,self.data,self.tid,failed,self.launch)["job"]["id"]
        with self.assertRaises(ValueError):workflow.rework(self.conn,self.data,self.tid,failed,self.launch)
        self.assertIn("HUB_CHECK: FAIL",self.conn.execute("select prompt from jobs where id=?",(self.jid,)).fetchone()[0])
        self.assertEqual(self.run_worker(),0)
        self.assertEqual([j["step_index"] for j in self.detail()["jobs"]],[0,1,2,1,2,3])

    def test_stage_titles_and_projects(self):
        import transcript
        self.args["project_id"]="inbox"
        self.create()
        j=self.detail()["jobs"][0]
        raw=self.conn.execute("SELECT prompt FROM jobs WHERE id=?",(self.jid,)).fetchone()[0]
        self.assertEqual(transcript.clean(raw),self.args["prompt"])
        worker.finalize_job(self.conn,self.jid,self.tid,"done","planner","plan","",self.data)
        session=dict(engine="agy",id="planner",title="【Poly Hub 编排 1/4 · 规划】",cwd=self.data)
        projects=bridge.load_projects(self.conn)
        view=bridge.enrich_sessions(self.conn,[session],projects,{})[0]
        self.assertEqual(view["title"],self.args["prompt"])
        self.assertEqual(view["kind_badge"],"规划")
        self.assertEqual(view["project_id"],"inbox")
        overrides={"agy:planner":{"hidden":False,"project_id":"unassigned"}}
        self.assertEqual(bridge.enrich_sessions(self.conn,[session],projects,overrides)[0]["project_id"],"unassigned")

    def test_missing_id_stops_before_resume(self):
        self.args['steps']=[self.steps[0],self.steps[-1]]
        self.create()
        worker.finalize_job(self.conn,self.jid,self.tid,"done","","plan","",self.data)
        info=self.detail()
        self.assertEqual(info["task"]["status"],"failed")
        self.assertEqual(info["task"]["active_step"],1)
        with self.assertRaises(ValueError): workflow.start(self.conn,self.data,self.tid,self.launch)
        job=workflow.start(self.conn,self.data,self.tid,self.launch,fresh=True)["job"]
        self.assertEqual(job["session_id"],"")
        self.assertEqual(job["step_index"],1)

    def test_stop_and_late_worker(self):
        self.create()
        with self.assertRaises(ValueError): bridge.cmd_delete_task(self.conn,self.tid)
        with self.assertRaises(ValueError): bridge.cmd_update_task(self.conn,dict(id=self.tid,status="done"))
        with self.assertRaises(ValueError): workflow.start(self.conn,self.data,self.tid,self.launch)
        bridge.cmd_cancel_job(self.conn,argparse.Namespace(job_id=self.jid))
        worker.finalize_job(self.conn,self.jid,self.tid,"done","late","late","",self.data)
        self.assertEqual(self.run_worker(),0)
        self.assertEqual(self.detail()["task"]["status"],"todo")
        self.assertEqual([j["status"] for j in self.detail()["jobs"]],["cancelled"])

    def test_preflight(self):
        for invalid in ([], self.steps*3, [self.steps[0],dict(engine="codex",role="execute",resume=0)],
                        [self.steps[0],dict(engine="agy",role="other")],
                        [self.steps[0],dict(engine="agy",role="verify",resume=1)]):
            with self.assertRaises(ValueError):workflow.validate(invalid,self.data)
        self.assertEqual(self.conn.execute("SELECT count(*) FROM jobs").fetchone()[0],0)
        self.create(False)
        self.assertEqual(self.detail()["jobs"],[])

    def test_bad_verdict(self):
        for text in ("", "没有验收", "HUB_CHECK: PASS", "证据\nHUB_CHECK: FAIL\nHUB_CHECK: PASS",
                     "证据\nHUB_CHECK: PASS\n仍有问题"):
            self.assertTrue(workflow.check("verify",text))
        self.assertFalse(workflow.check("verify","数据吻合\nHUB_CHECK: PASS"))

    def test_handoff_exact_target_and_context(self):
        target=dict(engine="codex",id="exact",cwd=self.data,title="目标")
        payload=dict(source_engine="codex",target_engine="codex",source_session_id="source",
                     target_session_id="exact",prompt="再核查",context="只发这段",run_immediately=False,
                     project_id="unassigned",extra_dirs=["/nonexistent"])
        with mock.patch.object(bridge,"exact_session",return_value=target), \
             mock.patch.object(bridge,"classify_session",return_value=("unassigned",False)):
            r=bridge.cmd_handoff(self.conn,self.data,payload)["task"]
            self.assertEqual(r["session_id"],"exact")
            self.assertEqual(r["extra_dirs"],[])
            self.assertEqual(r["cwd"],self.data)
            self.assertIn("只发这段",r["prompt"])
            self.assertNotIn("HANDOFF",r["prompt"])
            with self.assertRaises(ValueError):
                bridge.cmd_handoff(self.conn,self.data,dict(payload,project_id="group-workspace"))
        with mock.patch.object(bridge,"codex_threads",return_value=[target]):
            self.assertIsNone(bridge.exact_session("codex","ex"))

    def test_pin_alias_and_restore(self):
        s=dict(engine="codex",id="x",title="原始标题",cwd=self.data)
        def view():
            return bridge.enrich_sessions(self.conn,[s],[],{})[0]
        bridge.preference(self.conn,dict(engine="codex",session_id="x",pinned=True,alias="自定义"))
        self.assertEqual(view()["title"],"自定义")
        bridge.preference(self.conn,dict(engine="codex",session_id="x",alias=""))
        self.assertTrue(view()["pinned"])
        self.assertEqual(view()["title"],"原始标题")

    def test_worker_start_failure(self):
        self.create(False)
        with mock.patch.object(bridge.subprocess,"Popen",side_effect=OSError("test denied")):
            r=bridge.cmd_run_task(self.conn,self.data,self.tid)
        self.assertFalse(r["ok"])
        self.assertEqual(self.detail()["task"]["status"],"failed")

if __name__=="__main__":main()
