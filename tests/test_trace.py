"""Provenance, bidirectional links and navigation with isolated synthetic data."""
import json
from pathlib import Path
import sys
from tempfile import TemporaryDirectory
from types import SimpleNamespace
from unittest import TestCase, mock

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "server"))
import bridge, worker, workflow, hub_store as hs


class Transfers(TestCase):
    def setUp(self):
        tmp = TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.directory = tmp.name
        self.db = hs.open_db(tmp.name)
        self.addCleanup(self.db.close)
        self.sessions = {}
        for patch in (mock.patch.object(bridge, "exact_session", side_effect=lambda e, s, c=None: self.sessions.get((e, s))),
                      mock.patch.object(bridge, "launch", side_effect=self._launch),
                      mock.patch.object(bridge.subprocess, "Popen", side_effect=AssertionError("must not launch"))):
            patch.start()
            self.addCleanup(patch.stop)

    @staticmethod
    def _launch(conn, directory, jid, cwd):
        return dict(ok=True, job=hs.row_to_job(conn.execute("SELECT * FROM jobs WHERE id=?", (jid,)).fetchone()))

    def record(self, engine, sid="item:01", output="样例回复"):
        path = Path(self.directory) / f"{engine}-{sid.replace(':', '_')}.jsonl"
        path.write_text(json.dumps(dict(type="response_item", payload=dict(type="message", role="assistant", content=output))) + "\n")
        self.sessions[(engine, sid)] = dict(
            engine=engine, id=sid, store=engine, short_id=sid[:8], title="会话",
            cwd=self.directory, updated="2026-12-13T10:00:00+08:00", rollout_path=str(path),
        )
        with self.db:
            self.db.execute(
                "INSERT OR REPLACE INTO session_overrides(session_key,project_id,hidden,updated_at) VALUES(?,?,0,'2026-12-13T10:00:00+08:00')",
                (f"{engine}:{sid}", "unassigned"),
            )
        return sid

    def transfer(self, **fields):
        payload = dict(source_engine="codex", target_engine="agy", cwd=self.directory,
                       project_id="unassigned", prompt="核对来源", context="", run_immediately=False)
        payload.update(fields)
        return bridge.cmd_handoff(self.db, self.directory, payload)["task"]

    def links(self, engine, sid):
        info = bridge.cmd_session_detail(self.db, SimpleNamespace(engine=engine, session_id=sid, turns=4))
        return {t["id"]: t["direction"] for t in info["task_links"]}

    def detail(self, item):
        return workflow.detail(self.db, item["id"])

    def test_exact_both_directions_and_distinct_returns(self):
        src = self.record("codex")
        dest = self.record("agy")
        self.record("kimi")
        self.record("codex", "item:010")
        task = self.transfer(source_session_id=src, target_session_id=dest)
        self.assertEqual(self.links("codex", src), {task["id"]: "outbound"})
        self.assertEqual(self.links("agy", dest), {task["id"]: "participant"})
        self.assertEqual(self.links("kimi", dest), {})
        self.assertEqual(self.links("codex", "item:010"), {})
        job = bridge.cmd_run_task(self.db, self.directory, task["id"])["job"]
        worker.finalize_job(self.db, job["id"], task["id"], "done", dest, "样例回复", "", self.directory)
        self.assertEqual(len(workflow.session_links(self.db, "agy", dest)), 1)
        self.assertNotIn("样例回复", str(workflow.session_links(self.db, "agy", dest)))

    def test_exact_attempt_after_retry(self):
        task = self.transfer(run_immediately=True)
        jid = task["job_id"]
        worker.finalize_job(self.db, jid, task["id"], "failed", "agy-1", "原始错误", "失败", self.directory)
        original = self.detail(task)["jobs"][0]
        retry = bridge.cmd_run_task(self.db, self.directory, task["id"])["job"]
        worker.finalize_job(self.db, retry["id"], task["id"], "done", "agy-2", "新结果", "", self.directory)
        ref = dict(parent_task_id=task["id"], source_job_id=jid, source_engine="agy",
                   source_session_id=original["resolved_session_id"])
        with mock.patch.object(bridge, "exact_session", side_effect=AssertionError("read later conversation")):
            context = bridge.handoff_context(self.db, ref)
        self.assertIn("原始错误", context["history"])
        self.assertNotIn("新结果", context["history"])
        self.assertFalse(context["missing"])
        child = self.transfer(**ref, target_engine="kimi")
        self.assertEqual(self.detail(child)["origin_job"]["id"], jid)
        links = bridge.cmd_job_status(self.db, SimpleNamespace(job_id=jid, tail_lines=10))["job"]["task_links"]
        self.assertEqual([(r["id"], r["direction"]) for r in links],
                         [(task["id"], "participant"), (child["id"], "outbound")])
        self.assertEqual(len(workflow.job_links(self.db, retry)), 1)
        for bad in [dict(source_engine="codex"), dict(parent_task_id="wrong"),
                    dict(source_job_id="unknown"), dict(source_session_id="wrong")]:
            with self.assertRaisesRegex(ValueError, "不匹配"):
                self.transfer(**{**ref, **bad})

    def test_bounded_ancestry_branches_orphans_and_cycle(self):
        chain = [self.transfer()]
        for i in range(14):
            chain.append(self.transfer(parent_task_id=chain[-1]["id"], prompt=str(i)))
        leaf = self.detail(chain[-1])
        self.assertEqual(leaf["ancestry_stop"], "limit")
        self.assertEqual([p["id"] for p in leaf["ancestry"]], [t["id"] for t in chain[-13:-1]])
        branch = self.transfer(parent_task_id=chain[0]["id"], target_engine="kimi")
        self.assertEqual({t["id"] for t in self.detail(chain[0])["related"]}, {branch["id"], chain[1]["id"]})
        with self.db:
            self.db.execute("UPDATE tasks SET parent_task_id=? WHERE id=?", (chain[1]["id"], chain[0]["id"]))
        loop = self.detail(chain[1])
        self.assertEqual(loop["ancestry_stop"], "cycle")
        self.assertEqual(len({t["id"] for t in loop["related"]}), len(loop["related"]))
        bridge.cmd_delete_task(self.db, chain[0]["id"])
        self.assertEqual(self.detail(branch)["ancestry_stop"], "missing")

    def test_hidden_preview_and_moved_destination(self):
        sid = self.record("codex")
        dest = self.record("agy")
        task = self.transfer(target_session_id=dest)
        with self.db:
            self.db.execute("UPDATE session_overrides SET hidden=1 WHERE session_key=?", ("codex:" + sid,))
            self.db.execute("UPDATE session_overrides SET project_id='group-workspace' WHERE session_key=?", ("agy:" + dest,))
        with mock.patch.object(bridge.transcript, "read", side_effect=AssertionError("hidden")):
            context = bridge.handoff_context(self.db, dict(source_engine="codex", source_session_id=sid))
        self.assertTrue(context["missing"])
        self.assertEqual(context["history"], "")
        with self.assertRaisesRegex(ValueError, "不属于"):
            bridge.cmd_run_task(self.db, self.directory, task["id"])
        self.assertEqual(self.detail(task)["jobs"], [])
