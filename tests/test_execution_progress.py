import tempfile
import unittest
from pathlib import Path
import sys

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "server"))
import execution_events as progress
import hub_store as hs


class ExecutionProgress(unittest.TestCase):
    def test_empty_lifecycle_event_and_legacy_snapshot_are_safe(self):
        with tempfile.TemporaryDirectory() as path:
            db = hs.open_db(path)
            self.addCleanup(db.close)
            progress.append(db, "job", source="agy", kind="status", status="completed")
            self.assertEqual(progress.snapshot(db, "job")["current"], "")
            trace = [{"kind": "agent_thought_chunk", "text": "private"},
                     {"kind": "tool_result", "input": "private", "output": {"rawInput": "private"}}]
            snap = progress.snapshot(db, "legacy", trace=trace)
            self.assertEqual(snap["counts"], {"tool_result": 1})
            self.assertEqual(snap["current"], "")
            self.assertNotIn("private", str(snap))

    def test_antigravity_exposes_only_public_message_deltas(self):
        with tempfile.TemporaryDirectory() as path:
            db = hs.open_db(path)
            self.addCleanup(db.close)
            for kind in ("reasoning", "THINKING", "agent_thought_chunk", "rawInput",
                         "tool_call", "unknown_step", "agent_response"):
                progress.stream_event(db, "job", "agy", {"event": "step_update", "step_update": {
                    "step_type": kind, "state": "ACTIVE", "rawInput": {"command": "private"},
                    "text_delta": "public" if kind == "agent_response" else "private"}})
            rows = progress.read(db, "job")
            self.assertNotIn("private", str(rows))
            self.assertEqual([r["kind"] for r in rows], ["tool_call", "status", "status"])
            self.assertEqual(progress.snapshot(db, "job")["current"], "public")

    def test_raw_arguments_and_private_nested_fields_never_reach_storage(self):
        with tempfile.TemporaryDirectory() as path:
            db = hs.open_db(path)
            self.addCleanup(db.close)
            progress.append(db, "job", source="agy", kind="tool_result", input_value="private",
                            output={"result": [{"rawInput": "private", "text": "public"},
                                               {"type": "thinking", "text": "private"}]})
            progress.stream_event(db, "job", "deepseek", {"type": "tool_result",
                                  "output": '{"text":"public","raw_input":"private"}'})
            progress.stream_event(db, "job", "kimi", {"event": {
                "type": "reasoning", "role": "assistant", "content": "private"}})
            stored = db.execute("SELECT input,output FROM execution_events WHERE job='job'").fetchall()
            self.assertEqual(len(stored), 2)
            for row in stored:
                self.assertEqual(row["input"], "")
                self.assertNotIn("private", row["output"])
                self.assertIn("public", row["output"])

    def test_public_stream_is_bounded_and_private_reasoning_is_ignored(self):
        with tempfile.TemporaryDirectory() as path:
            db = hs.open_db(path)
            progress.stream_event(db, "job", "deepseek", {"type": "tool_call", "name": "读取文件"})
            progress.stream_event(db, "job", "deepseek", {"type": "reasoning", "text": "private"})
            progress.stream_event(db, "job", "deepseek", {"type": "tool_result", "name": "读取文件", "output": "ok"})
            snap = progress.snapshot(db, "job", engine="deepseek", status="running")
            self.assertEqual([row["kind"] for row in snap["events"]], ["tool_call", "tool_result"])
            self.assertEqual(snap["current"], "ok")

    def test_kimi_stream_projects_public_roles(self):
        with tempfile.TemporaryDirectory() as path:
            db = hs.open_db(path)
            progress.stream_event(db, "job", "kimi", {"role": "assistant", "tool_calls": [{"name": "搜索"}]})
            progress.stream_event(db, "job", "kimi", {"role": "tool", "name": "搜索", "content": "结果"})
            snap = progress.snapshot(db, "job", engine="kimi")
            self.assertEqual([row["kind"] for row in snap["events"]], ["tool_call", "tool_result"])
            self.assertEqual(snap["events"][-1]["output"], "结果")

    def test_antigravity_stream_projects_steps_and_result(self):
        with tempfile.TemporaryDirectory() as path:
            db = hs.open_db(path)
            progress.stream_event(db, "job", "agy", {"event": "init", "conversation_id": "sid"})
            progress.stream_event(db, "job", "agy", {"event": "step_update", "step_update": {
                "step_type": "agent_response", "state": "ACTIVE", "text_delta": "正在读取资料"}})
            progress.stream_event(db, "job", "agy", {"event": "result", "result": {
                "status": "SUCCESS", "response": "完成"}})
            snap = progress.snapshot(db, "job", engine="agy")
            self.assertEqual([row["kind"] for row in snap["events"]], ["status", "status", "status"])
            self.assertEqual(snap["events"][-1]["status"], "completed")

    def test_codex_cli_projects_public_json_lifecycle(self):
        with tempfile.TemporaryDirectory() as path:
            db = hs.open_db(path)
            progress.stream_event(db, "job", "codex", {"type": "thread.started", "thread_id": "sid"})
            progress.stream_event(db, "job", "codex", {"type": "turn.started"})
            progress.stream_event(db, "job", "codex", {
                "type": "item.started",
                "item": {"type": "command_execution", "status": "in_progress"},
            })
            progress.stream_event(db, "job", "codex", {
                "type": "item.completed",
                "item": {"type": "command_execution", "status": "completed", "aggregated_output": "/tmp"},
            })
            progress.stream_event(db, "job", "codex", {
                "type": "item.completed",
                "item": {"type": "agent_message", "phase": "final_answer", "text": "完成"},
            })
            progress.stream_event(db, "job", "codex", {"type": "turn.completed", "turn": {"status": "completed"}})
            snap = progress.snapshot(db, "job", engine="codex")
            self.assertEqual([row["kind"] for row in snap["events"]],
                             ["status", "status", "tool_call", "tool_result", "status", "status"])
            self.assertEqual(snap["events"][3]["output"], "/tmp")

    def test_user_message_markers_and_prompt_echoes_are_hidden(self):
        with tempfile.TemporaryDirectory() as path:
            db = hs.open_db(path)
            prompt = "做两个调整，适当增加光子支持的数量"
            with db:
                db.execute(
                    "INSERT INTO jobs(id,engine,cwd,prompt,status,created_at) VALUES(?,?,?,?,?,?)",
                    ("job", "codex", path, prompt, "running", "now"),
                )
            # New transport marker is rejected at write time. The second row
            # simulates a legacy status event that echoed the submitted prompt.
            self.assertEqual(progress.append(db, "job", source="codex", kind="status",
                                             name="userMessage", status="completed"), 0)
            progress.append(db, "job", source="codex", kind="status", name="Codex",
                            status="completed", text=prompt)
            progress.append(db, "job", source="codex", kind="tool_call", name="执行命令",
                            status="in_progress")
            snap = progress.snapshot(db, "job", engine="codex", status="running")
            self.assertEqual([row["kind"] for row in snap["events"]], ["tool_call"])
            self.assertEqual(snap["total"], 1)
            self.assertEqual(snap["current"], "执行命令")


if __name__ == "__main__":
    unittest.main()
