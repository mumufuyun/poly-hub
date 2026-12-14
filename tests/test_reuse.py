"""Read-only reuse of a fixture workflow, with no harnesses or personal data."""
import json
import sys
from pathlib import Path
from tempfile import TemporaryDirectory
from unittest import TestCase, mock

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "server"))
import hub_store as hs
import workflow


class ReuseTests(TestCase):
    def setUp(self):
        tmp = TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.db = hs.open_db(tmp.name)
        self.addCleanup(self.db.close)
        steps = [
            dict(role="plan", engine="agy", instruction="  分成三组  "),
            dict(role="execute", engine="codex"),
            dict(role="verify", engine="codex", instruction="核对条数\n记录原因"),
            dict(role="summary", engine="agy", resume=0),
        ]
        self.payload = dict(project_id="unassigned", prompt="旧目标", cwd=tmp.name,
                            session_id="old-session", steps=steps, run_immediately=False)
        self.launch = mock.Mock(side_effect=AssertionError("must not launch"))
        with mock.patch.object(workflow.options, "validate"):
            task = workflow.create(self.db, tmp.name, self.payload, self.launch)["task"]
        self.tid = task["id"]
        self.steps = task["steps"]
        self.steps[1].update(model="old-model", reasoning_effort="old-effort",
                             session_id="old-session", output="上个项目的产物", cwd=tmp.name)
        self.change(self.steps)

    def change(self, steps):
        with self.db:
            self.db.execute("UPDATE tasks SET workflow_json=? WHERE id=?", (json.dumps(steps), self.tid))

    def read(self, **args):
        return workflow.template(self.db, dict(task_id=self.tid, **args))

    def test_no_effect_and_no_implicit_bindings(self):
        self.db.execute("PRAGMA query_only=ON")
        with mock.patch.object(workflow.options, "validate", side_effect=AssertionError):
            preview = self.read()
            draft = self.read(expected_revision=preview["revision"])
        self.assertEqual(preview["notes"], ["分成三组", "", "核对条数\n记录原因", ""])
        self.assertEqual(set(draft), {"ok", "revision", "steps"})
        self.assertEqual(draft["steps"], preview["steps"])
        self.assertTrue(all(set(s) == {"role", "engine", "resume"} for s in draft["steps"]))
        self.assertEqual([s["resume"] for s in draft["steps"]], [-1, -1, -1, 0])
        self.assertEqual(self.db.execute("SELECT COUNT(*) FROM jobs").fetchone()[0], 0)
        self.launch.assert_not_called()

    def test_only_explicitly_selected_instructions(self):
        revision = self.read()["revision"]
        draft = self.read(expected_revision=revision, include_instructions=[2])
        self.assertEqual([s.get("instruction") for s in draft["steps"]], [None, None, "核对条数\n记录原因", None])
        with self.assertRaises(ValueError):
            self.read(include_instructions=[0])
        for invalid in [[-1], [1], [2, 2], [True], [0, 12], [0.0], "2", [[]]]:
            with self.subTest(invalid=invalid), self.assertRaises(ValueError):
                self.read(expected_revision=revision, include_instructions=invalid)

    def test_other_window_can_change_or_remove_the_source(self):
        for updates in [dict(engine="kimi"), dict(role="plan"), dict(instruction="新指令")]:
            revision = self.read()["revision"]
            self.steps[1].update(updates)
            self.change(self.steps)
            with self.assertRaisesRegex(ValueError, "已变更"):
                self.read(expected_revision=revision)
        self.db.execute("DELETE FROM tasks WHERE id=?", (self.tid,))
        with self.assertRaisesRegex(ValueError, "找不到"):
            self.read()

    def test_invalid_and_forward_references_rejected(self):
        for patch in [dict(role=["plan"]), dict(role="send"), dict(engine="unknown"), dict(resume=0),
                      dict(resume=2), dict(resume=True), dict(resume=-2), dict(instruction="字"*1501),
                      dict(instruction="x\x00"), dict(instruction=7)]:
            self.change([self.steps[0], {**self.steps[1], **patch}])
            with self.subTest(patch=patch), self.assertRaises(ValueError):
                self.read()

    def test_bounds(self):
        for size in [0, 1, 9]:
            self.change([self.steps[0]]*size)
            with self.assertRaises(ValueError):
                self.read()
        steps = [dict(engine=e, role="execute") for e in workflow.ENGINES] * 2
        self.change(steps)
        self.assertEqual(len(self.read()["steps"]), 8)
