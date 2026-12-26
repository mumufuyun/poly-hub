"""Regression coverage for the cross-review priority fixes."""
import argparse
import json
import os
import sys
from pathlib import Path
from tempfile import TemporaryDirectory
from types import SimpleNamespace
from unittest import TestCase, mock

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "server"))
import bridge
import hub_store as hs
import mentions
import task_records
import workflow
import worker


class PriorityImprovements(TestCase):
    def setUp(self):
        self.tmp = TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        self.db = hs.open_db(self.tmp.name)
        self.addCleanup(self.db.close)
        self.cwd = Path(self.tmp.name) / "cwd"
        self.cwd.mkdir()

    def test_project_references_and_parent_shape_are_rejected(self):
        bad_parent = bridge.cmd_upsert_project(
            self.db, {"id": "child", "name": "child", "kind": "project", "parent_id": "missing"}
        )
        self.assertFalse(bad_parent["ok"])
        bad_self = bridge.cmd_upsert_project(
            self.db, {"id": "inbox", "name": "默认项目", "kind": "project", "parent_id": "inbox"}
        )
        self.assertFalse(bad_self["ok"])
        with self.assertRaisesRegex(ValueError, "项目不存在"):
            bridge.spawn_job(self.db, self.tmp.name, engine="codex", prompt="x",
                             project_id="missing", cwd=str(self.cwd))
        with self.assertRaisesRegex(ValueError, "项目不存在"):
            bridge.cmd_create_task(self.db, self.tmp.name, dict(
                title="x", prompt="x", engine="codex", project_id="missing", cwd=str(self.cwd)
            ))

    def test_task_create_is_idempotent(self):
        payload = dict(title="一次任务", prompt="执行一次", engine="codex",
                       project_id="inbox", cwd=str(self.cwd), idempotency_key="task-request-1")
        first = bridge.cmd_create_task(self.db, self.tmp.name, payload)
        second = bridge.cmd_create_task(self.db, self.tmp.name, payload)
        self.assertFalse(first.get("deduplicated", False))
        self.assertTrue(second["deduplicated"])
        self.assertEqual(first["task"]["id"], second["task"]["id"])
        self.assertEqual(self.db.execute("SELECT count(*) FROM tasks").fetchone()[0], 1)
        with self.assertRaises(ValueError):
            bridge.cmd_create_task(self.db, self.tmp.name,
                                   dict(payload, prompt="变更后的同一请求"))

    def test_launch_exception_is_persisted_as_unknown_delivery(self):
        with mock.patch.object(bridge, "launch", side_effect=RuntimeError("worker receipt lost")):
            result = bridge.spawn_job(self.db, self.tmp.name, engine="codex", prompt="一次派发",
                                      project_id="inbox", cwd=str(self.cwd),
                                      idempotency_key="dispatch-request-1")
        self.assertTrue(result["delivery_unknown"])
        self.assertEqual(result["job"]["dispatch_state"], "unknown")
        retry = bridge.spawn_job(self.db, self.tmp.name, engine="codex", prompt="一次派发",
                                 project_id="inbox", cwd=str(self.cwd),
                                 idempotency_key="dispatch-request-1")
        self.assertTrue(retry["deduplicated"])
        self.assertEqual(result["job"]["id"], retry["job"]["id"])

    def test_log_tail_redacts_credentials_and_home_path(self):
        path = Path(self.tmp.name) / "diagnostic.log"
        path.write_text("Bearer abc.def\napi_key=secret-value\n" + str(Path.home()) + "/private\n")
        output = bridge.read_log_tail(path, 80)
        self.assertNotIn("abc.def", output)
        self.assertNotIn("secret-value", output)
        self.assertNotIn(str(Path.home()), output)
        self.assertIn("[redacted]", output)

    def test_workflow_waiting_admission_and_idempotency(self):
        self.db.execute("""INSERT INTO jobs(id,project_id,engine,session_id,cwd,prompt,status,created_at)
                          VALUES('waiting-job','inbox','codex','thread-a',?,'hold','waiting',?)""",
                        (str(self.cwd), hs.now_iso()))
        self.db.commit()
        steps = [dict(engine="codex", role="plan"), dict(engine="agy", role="summary")]
        payload = dict(project_id="inbox", prompt="编排目标", steps=steps,
                       cwd=str(self.cwd), idempotency_key="flow-request-1")
        with self.assertRaisesRegex(ValueError, "正在执行任务"):
            workflow.create(self.db, self.tmp.name,
                            dict(payload, session_id="thread-a", run_immediately=True), lambda *_: None)
        clean = workflow.create(self.db, self.tmp.name, payload, lambda *_: None)
        duplicate = workflow.create(self.db, self.tmp.name, payload, lambda *_: None)
        self.assertTrue(duplicate["deduplicated"])
        self.assertEqual(clean["task"]["id"], duplicate["task"]["id"])

    def test_internal_delegate_is_absent_from_execution_records(self):
        now = hs.now_iso()
        self.db.execute("""INSERT INTO studio_runs(id,root,project,kind,prompt,context,anchor,mode,origin,baseline,summary,created,token)
                          VALUES('run-1','codex:room','inbox','mention','p','{}','','shared',?,'','',?, 'token-1')""",
                        (str(self.cwd), now))
        for jid, role in (("lead-job", "lead"), ("delegate-job", "delegate")):
            self.db.execute("""INSERT INTO jobs(id,project_id,engine,cwd,prompt,status,created_at,finished_at)
                              VALUES(?,?,?,?,?,'done',?,?)""",
                            (jid, "inbox", "codex", str(self.cwd), role, now, now))
            self.db.execute("INSERT INTO studio_parts(job,run,position,role) VALUES(?,?,?,?)",
                            (jid, "run-1", 0 if role == "lead" else 1, role))
        self.db.commit()
        projects = bridge.load_projects(self.db)
        result = task_records.page(self.db, {"limit": 20}, projects, None, bridge.LABELS)
        self.assertEqual([row["job_id"] for row in result["tasks"]], ["lead-job"])

    def test_plan_cancel_has_distinct_terminal_exception(self):
        lead = {"id": "lead"}
        with mock.patch.object(mentions.live_input, "ask", return_value=None):
            with self.assertRaises(mentions.PlanCancelled):
                mentions.confirm_plan(self.db, lead, {}, {"seats": [], "threads": []}, [])

    def test_worker_maps_plan_cancel_to_stopped_state(self):
        now = hs.now_iso()
        self.db.execute("""INSERT INTO jobs(id,project_id,engine,cwd,prompt,status,created_at,log_path)
                          VALUES('cancel-plan','inbox','codex',?,'plan','queued',?,?)""",
                        (str(self.cwd), now, str(Path(self.tmp.name) / "cancel-plan.log")))
        self.db.commit()
        with mock.patch.object(worker, "run_one", side_effect=mentions.PlanCancelled("用户取消编排")):
            self.assertEqual(worker.run_job(self.tmp.name, "cancel-plan"), 1)
        row = self.db.execute("SELECT status,error FROM jobs WHERE id='cancel-plan'").fetchone()
        self.assertEqual(row["status"], "cancelled")
        self.assertIn("用户取消编排", row["error"])


if __name__ == "__main__":
    import unittest
    unittest.main()
