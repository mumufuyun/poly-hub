"""Shared folders never require a second dispatch. Only disposable SQLite jobs."""
import json
import os
import sys
from pathlib import Path
from tempfile import TemporaryDirectory
from unittest import TestCase, mock
sys.path.insert(0, str(Path(__file__).resolve().parents[1]/"server"))
import bridge, hub_store as hs, workflow, mentions, poly


class SharedFolder(TestCase):
    def setUp(self):
        tmp=TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.folder=tmp.name
        self.db=hs.open_db(self.folder)
        self.addCleanup(self.db.close)
        self.other="scheduled"
        self.project="inbox"
        self.started=[]
        self.active("first")
        self.args=dict(project_id=self.project,engine="codex",session_id="dashboard",prompt="检查本周数字",cwd=self.folder)
        patch=mock.patch.object(bridge,"launch",self.launch)
        patch.start()
        self.addCleanup(patch.stop)

    def launch(self,db,folder,jid,cwd):
        row=dict(db.execute("SELECT * FROM jobs WHERE id=?",(jid,)).fetchone())
        self.started.append(row)
        return dict(ok=True,job=hs.row_to_job(row))

    def active(self,jid,project=None,status="running",path=None):
        with self.db:
            self.db.execute("""INSERT INTO jobs(id,project_id,engine,session_id,cwd,prompt,status,worker_pid,created_at)
                VALUES(?,?,'codex',?,?,'private task',?,?,?)""",
                (jid,project or self.other,jid,path or self.folder,status,os.getpid(),hs.now_iso()))

    def dispatch(self,**change):
        return bridge.cmd_dispatch(self.db,self.folder,{**self.args,**change})

    def test_same_directory_different_project_preserves_target(self):
        self.assertTrue(self.dispatch()["ok"])
        self.assertEqual(len(self.started),1)
        self.assertEqual(self.started[0]["session_id"],"dashboard")
        self.assertEqual(self.started[0]["cwd"],self.folder)
        self.assertEqual(self.started[0]["project_id"],self.project)

    def test_busy_native_session_still_blocks_by_id_and_resolved_id(self):
        with self.db:
            self.db.execute("UPDATE jobs SET resolved_session_id='resolved' WHERE id='first'")
        for target in ("first","resolved"):
            answer=self.dispatch(session_id=target,cwd=str(Path(self.folder).parent))
            self.assertFalse(answer["ok"])
            self.assertIn("会话",answer["error"])
        self.assertFalse(self.started)

    def test_same_project_queued_and_running_and_unassigned(self):
        self.active("queued",self.project,status="queued")
        self.active("mine",self.project)
        self.assertTrue(self.dispatch()["ok"])
        self.assertTrue(self.dispatch(session_id="",project_id="unassigned")["ok"])
        self.assertTrue(self.dispatch(session_id="",engine="agy")["ok"])
        self.assertEqual(len(self.started),3)

    def test_child_parent_symlink_extra_and_legacy_payload(self):
        root=Path(self.folder)
        child=root/"child"
        child.mkdir()
        alias=root/"alias"
        alias.symlink_to(child)
        for location in [child,root.parent,alias]:
            self.assertTrue(self.dispatch(session_id="",cwd=str(location))["ok"])
        with TemporaryDirectory() as other:
            self.assertTrue(self.dispatch(session_id="",cwd=other,extra_dirs=[self.folder])["ok"])
            with self.db:
                self.db.execute("UPDATE jobs SET cwd=?,extra_dirs_json=?",(other,json.dumps([str(child)])))
            self.assertTrue(self.dispatch(session_id="",workspace_approval="0"*64)["ok"])
        self.assertEqual(len(self.started),5)

    def test_invalid_folder_still_rejected(self):
        with self.assertRaisesRegex(ValueError,"工作目录不存在"):
            self.dispatch(cwd=str(Path(self.folder)/"missing"))
        self.assertFalse(self.started)

    def test_poly_keeps_original_target(self):
        root="codex:dashboard"
        with self.db:
            self.db.execute("INSERT INTO poly_rooms VALUES(?,?,?,?,?,?,?)",
                (root,self.project,"示例任务",self.folder,root,2,hs.now_iso()))
            self.db.execute("INSERT INTO poly_members(native,root,label) VALUES(?,?,?)",(root,root,"示例任务"))
        with mock.patch.object(poly,"sync"),mock.patch.object(bridge,"exact_session",return_value={"id":"dashboard"}):
            result=poly.send(bridge,self.db,self.folder,dict(root=root,project_id=self.project,version=2,
                 engine="codex",target=root,kind="say",prompt="核对指标"))
            self.assertTrue(result["ok"])
            self.assertEqual(poly.room(self.db,root)["version"],3)
            self.assertEqual(self.started[0]["session_id"],"dashboard")
            self.assertEqual(self.db.execute("select count(*) from poly_members").fetchone()[0],1)

    def test_at_creates_one_room(self):
        result=mentions.handle(bridge,self.db,self.folder,dict(action="run",engine="codex",
            project_id=self.project,cwd=self.folder,prompt="请 @Codex 检查",token="fixture-123",invited=["codex"]))
        self.assertTrue(result["ok"])
        self.assertEqual(self.db.execute("SELECT count(*) FROM poly_rooms").fetchone()[0],1)
        self.assertEqual(len(self.started),1)

    def test_workflow_keeps_advancing_as_new_jobs_arrive(self):
        workflow.create(self.db,self.folder,dict(project_id=self.project,prompt="核对",cwd=self.folder,
            steps=[dict(role="plan",engine="codex"),dict(role="execute",engine="codex"),dict(role="summary",engine="agy")],
            run_immediately=True),self.launch)
        def finish(jid):
            with self.db:
                self.db.execute("UPDATE jobs SET status='done',output='OK' WHERE id=?",(jid,))
                row=self.db.execute("select * from jobs where id=?",(jid,)).fetchone()
                return workflow.advance(self.db,self.folder,row,"done","OK","")
        self.active("new",self.project)
        next_id=finish(self.started[0]["id"])
        self.assertTrue(next_id)
        self.active("another")
        last=finish(next_id)
        self.assertTrue(last)
        self.assertEqual(self.db.execute("select count(*) from jobs where task_id!=''").fetchone()[0],3)
        self.assertEqual(self.db.execute("select count(*) from meta where key like 'workspace-step:%'").fetchone()[0],0)
