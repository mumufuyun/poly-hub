"""Exercise the real SQLite / child process boundary with a deterministic local CLI."""
from pathlib import Path
import sys
from tempfile import TemporaryDirectory
from types import SimpleNamespace
from unittest import TestCase,mock
sys.path.insert(0,str(Path(__file__).resolve().parents[1]/"server"))
import bridge
import worker
import hub_store as hs
import task_records

class ForkTest(TestCase):
    def setUp(self):
        tmp=TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.root=tmp.name
        self.db=hs.open_db(tmp.name)
        self.addCleanup(self.db.close)
        self.cli=Path(tmp.name)/"fake"
        self.cli.write_text("""#!/bin/sh
case " $* " in
*" resume "*) echo "Error: thread/resume: thread/resume failed: thread old-123 already has an active writer (code -32600)" >&2; exit 1;;
*" fork "*)
  while [ "$1" != "-o" ]; do shift; done
  printf 'new result' > "$2"
  echo '{"type":"thread.started","thread_id":"new-456"}';;
*) exit 2;;
esac
""")
        self.cli.chmod(0o700)
        self.prompt="核对日期，保留原话"
    def queued(self):
        with mock.patch.object(bridge.subprocess,"Popen") as run:
            run.return_value.pid=1234
            return bridge.cmd_dispatch(self.db,self.root,dict(engine="codex",cwd=self.root,
                    prompt=self.prompt,session_id="old-123"))["job"]["id"]
    def get(self,jid):
        return bridge.cmd_job_status(self.db,SimpleNamespace(job_id=jid,tail_lines=8))["job"]
    def execute(self,jid):
        with mock.patch.object(worker.ar,"find_bin",return_value=str(self.cli)):
            return worker.run_job(self.root,jid)
    def fork(self,jid):
        with mock.patch.object(bridge.subprocess,"Popen") as run:
            run.return_value.pid=1234
            return bridge.cmd_fork_codex(self.db,self.root,jid)["job"]["id"]
    def test_explicit_fork(self):
        jid=self.queued()
        self.assertEqual(self.execute(jid),1)
        job=self.get(jid)
        self.assertEqual(job["error"],hs.WRITER_CONFLICT)
        self.assertTrue(job["can_fork"])
        self.assertEqual(self.db.execute("SELECT count(*) FROM jobs").fetchone()[0],1)
        child=self.fork(jid)
        self.assertEqual(self.execute(child),0)
        branch=self.get(child)
        self.assertEqual(branch["output"],"new result")
        self.assertEqual(branch["session_id"],"")
        self.assertEqual(branch["resolved_session_id"],"new-456")
        for k in ("model","prompt","cwd","project_id","reasoning_effort","extra_dirs"):
            self.assertEqual(branch[k],job[k])
        self.assertEqual(self.get(jid)["fork_job_id"],child)
        self.assertEqual(self.get(jid)["status"],"failed")
        with self.assertRaises(ValueError):self.fork(jid)
        with self.assertRaises(ValueError):self.fork(child)
        self.assertEqual(self.db.execute("SELECT count(*) FROM jobs").fetchone()[0],2)
    def test_historical_log_and_staleness(self):
        jid=self.queued()
        self.execute(jid)
        with self.db:
            self.db.execute("UPDATE jobs SET error='进程退出码 1'")
        self.assertTrue(self.get(jid)["can_fork"])
        self.assertEqual(self.db.execute("SELECT error FROM jobs").fetchone()[0],"进程退出码 1")
        latest=self.queued()
        self.execute(latest)
        self.assertFalse(self.get(jid).get("can_fork"))
        with self.assertRaises(ValueError):self.fork(jid)
        path=Path(self.get(latest)["log_path"])
        text=path.read_text()
        for wrong in (text.replace("old-123","old-999"),text+'\n{"type":"turn.started"}',"exit 1"):
            path.write_text(wrong)
            self.assertFalse(hs.writer_conflict(path,"old-123"))
        with self.db:
            self.db.execute("UPDATE jobs SET error='进程退出码 1'")
        self.assertFalse(self.get(latest).get("can_fork"))
        with self.assertRaises(ValueError):self.fork(latest)
    def test_missing_or_parent_id_is_never_published_as_new(self):
        for emitted in ("old-123",""):
            jid=self.queued()
            self.execute(jid)
            child=self.fork(jid)
            script=self.cli.read_text()
            self.cli.write_text(script.replace("new-456",emitted))
            self.assertEqual(self.execute(child),1)
            self.assertFalse(self.get(child)["resolved_session_id"])
            self.cli.write_text(script)
    def sessions(self):
        raw=[dict(engine="codex",id=sid,store="codex",title="测试",cwd=self.root)
             for sid in ("old-123","new-456")]
        return bridge.enrich_sessions(self.db,raw,bridge.load_projects(self.db),{})
    def detail(self):
        item=dict(engine="codex",id="old-123",store="codex",title="测试",cwd=self.root)
        with mock.patch.object(bridge,"exact_session",return_value=item), \
             mock.patch.object(bridge.transcript,"read_page",return_value=([],"",[],{})):
            return bridge.cmd_session_detail(self.db, SimpleNamespace(engine="codex",session_id="old-123",turns=16))
    def test_fork_link_survives_later_sends(self):
        jid=self.queued()
        self.execute(jid)
        self.assertEqual(self.sessions()[0]["live_state"],"attention")
        self.assertTrue(self.detail()["jobs"][0]["can_fork"])
        child=self.fork(jid)
        self.assertEqual(self.execute(child),0)
        parent,branch=self.sessions()
        self.assertEqual(parent["live_state"],"idle")
        self.assertEqual(parent["live_detail"],"")
        self.assertEqual(branch["fork_parent"],parent["key"])
        self.assertEqual(self.detail()["jobs"][0]["fork_status"],"done")
        newest=self.queued()
        self.execute(newest)
        self.assertEqual(self.sessions()[0]["live_state"],"attention")
        new,old=self.detail()["jobs"]
        self.assertEqual(old["fork_job_id"],child)
        self.assertTrue(new["can_fork"])
        self.assertNotIn("fork_job_id",new)
        self.assertFalse(old.get("can_fork"))
        self.assertEqual(self.get(jid)["fork_job_id"],child)
        with self.assertRaises(ValueError):self.fork(jid)
        records=task_records.page(self.db,{},[],None,bridge.LABELS)["tasks"]
        by_id={r["job_id"]:r for r in records}
        self.assertEqual(by_id[jid]["fork_job_id"],child)
        self.assertEqual(by_id[jid]["status"],"failed")
        self.assertEqual(by_id[child]["status"],"done")
    def test_fork_failure_is_reported_on_the_child(self):
        jid=self.queued()
        self.execute(jid)
        child=self.fork(jid)
        self.cli.write_text(self.cli.read_text().replace("new-456",""))
        self.assertEqual(self.execute(child),1)
        self.assertEqual(self.get(jid)["fork_status"],"failed")
        self.assertEqual(self.get(jid)["fork_job_id"],child)
        self.assertEqual(self.sessions()[0]["live_state"],"idle")
        self.assertNotIn("fork_parent",self.sessions()[1])
        self.assertTrue(self.get(child)["error"])
