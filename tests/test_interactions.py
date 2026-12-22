"""Deterministic regression tests. No actual model requests or changes to the live DB."""
import argparse
import json
import os
from pathlib import Path
import sys
from tempfile import TemporaryDirectory
from unittest import TestCase, main, mock

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "server"))
import bridge
import hub_store as hs
import runtime_options as options
import transcript
import worker


class Checks(TestCase):
    def setUp(self):
        temp = TemporaryDirectory()
        self.addCleanup(temp.cleanup)
        self.data = temp.name
        self.db = hs.open_db(self.data)
        self.addCleanup(self.db.close)
        self.one = Path(self.data) / "中文, 路径"
        self.two = Path(self.data) / "two"
        import time
        Path(self.data,"agy-models.json").write_text(json.dumps(dict(time=time.time(),models=options.parse_agy(
            "demo-agy-b-medium  Carbon (Medium)\ndemo-agy-a-high  Neon (High)"))))
        self.one.mkdir()
        self.two.mkdir()
        self.spec = dict(engine="agy", title="集成检查", cwd=str(self.one),
                         extra_dirs=[str(self.two), str(self.two), str(self.one)],
                         model="demo-agy-b-medium", reasoning_effort="medium")

    def test_project_names_by_harness(self):
        shared=["研究小组","Studio, West"]
        rules=dict(all=shared,agy=[" 原生实验室 ","原生实验室","AG2"],codex=["Board"],kimi=["Notebook"],deepseek=["Engine"])
        result=bridge.cmd_upsert_project(self.db,dict(id="rules",name="演示",kind="project",harness_projects=rules))
        self.assertTrue(result["ok"])
        self.assertEqual(result["project"]["agy_projects"],["原生实验室","AG2"])
        self.assertEqual(result["project"]["codex_projects"],["Board"])
        self.assertEqual(result["project"]["harness_projects"]["all"],shared)
        projects=bridge.load_projects(self.db)
        def match(engine,project="",cwd="",**other):
            return bridge.classify_session(dict(engine=engine,id="example",project=project,cwd=cwd,**other),projects,{})[0]
        for engine in ("agy","codex","kimi","deepseek"):
            self.assertEqual(match(engine,shared[0]),"rules")
        self.assertEqual(match("codex",codex_projects=["local","BOARD"]),"rules")
        self.assertEqual(match("agy","AG2"),"rules")
        self.assertNotEqual(match("agy","Board"),"rules")
        self.assertNotEqual(match("codex","AG2"),"rules")
        self.assertEqual(match("kimi",cwd="/tmp/Notebook"),"rules")
        self.assertEqual(match("deepseek",cwd="/tmp/Engine/"),"rules")
        self.assertEqual(match("deepseek",cwd="/tmp/Studio, West"),"rules")
        self.assertNotEqual(match("kimi",cwd="/tmp/Engine"),"rules")
        self.assertNotEqual(match("kimi",cwd="/tmp/Notebook/chapter"),"rules")
        self.assertNotEqual(match("kimi",cwd="/tmp/Notebooks"),"rules")
        self.assertNotEqual(match("kimi","Other","/tmp/Notebook"),"rules")
        self.assertEqual(self.db.execute("SELECT agy_projects_json FROM projects WHERE id='rules'").fetchone()[0],'["原生实验室", "AG2"]')
        self.assertEqual(bridge.classify_session(dict(id="example",engine="agy",project="AG2"),projects,{"agy:example":dict(hidden=False,project_id="manual")}),("manual",False))

    def test_harness_paths_and_collisions(self):
        def create(pid,rules,dirs=None):
            return bridge.cmd_upsert_project(self.db,dict(id=pid,name=pid,kind="project",cwds=dirs or [],harness_projects=rules))
        create("one",{"all":["HELLO","Ambiguous","Child"]})
        create("two",{"kimi":["hello"],"all":["Ambiguous"]},[str(self.one)])
        projects=bridge.load_projects(self.db)
        def match(engine,folder):
            return bridge.classify_session(dict(engine=engine,id="sid",cwd=str(folder)),projects,{})[0]
        self.assertEqual(match("kimi","/tmp/hello"),"two")
        self.assertEqual(match("deepseek","/tmp/hello"),"one")
        self.assertEqual(match("kimi",self.one/"Child"),"two")
        self.assertNotIn(match("deepseek","/tmp/Ambiguous"),["one","two"])
        self.assertEqual(match("deepseek",self.one/"Ambiguous"),"two")

    def test_legacy_harness_save_clear_and_reset(self):
        def up(**kw):
            return bridge.cmd_upsert_project(self.db,dict(id="rules",name="演示",kind="project",**kw))
        up()
        self.db.execute("UPDATE projects SET codex_projects_json=?,agy_projects_json=? WHERE id='rules'",('["Previous"]','["Old"]'))
        self.db.commit()
        def classify(name):
            return bridge.classify_session(dict(id="example",engine="codex",codex_projects=[name]),bridge.load_projects(self.db),{})[0]
        self.assertEqual(classify("Old"),"rules")
        up(harness_projects=dict(agy=["Old","New"],deepseek=["Folder"]))
        self.assertEqual(classify("Old"),"rules")
        self.assertNotEqual(classify("New"),"rules")
        self.assertEqual(classify("Previous"),"rules")
        project=up(agy_projects=["Old"])["project"]
        self.assertEqual(project["harness_projects"]["deepseek"],["Folder"])
        for wrong in [None,{"other":["A"]},{"all":"abc"},{"codex":[1]},{"agy":["a\nb"]}]:
            self.assertFalse(up(harness_projects=wrong)["ok"])
        self.assertEqual(classify("Previous"),"rules")
        up(harness_projects=dict(agy=[],codex=[],deepseek=[]))
        self.assertNotEqual(classify("Old"),"rules")
        self.assertNotEqual(classify("Previous"),"rules")
        up(harness_projects=dict(kimi=["Folder"]))
        bridge.cmd_delete_project(self.db,"rules")
        self.assertEqual(up()["project"]["harness_projects"]["kimi"],[])
        up(harness_projects=dict(kimi=["Folder"]))
        hs.reset_taxonomy(self.db)
        self.assertIsNone(self.db.execute("SELECT 1 FROM meta WHERE key GLOB 'harness-projects:*'").fetchone())

    def test_nested_legacy_title(self):
        p="【跨端接力任务：A → B】\n\n- 源会话：【跨端接力任务：B → A】 - 源会话：原论文（agy:123）\n- 本次交接指令：\n核对公式"
        task=hs.row_to_task(dict(title="接力(A→B): 【跨端接力任务：B → A】",prompt=p,workflow_json=""))
        self.assertEqual(task["title"],"原论文 · 核对公式")
        self.assertEqual(task["prompt"],p)

    def test_task_and_run(self):
        saved = bridge.cmd_create_task(self.db, self.data, self.spec)["task"]
        self.assertEqual(saved["extra_dirs"], [str(self.two)])
        self.assertEqual(saved["status"], "todo")
        with mock.patch.object(bridge.subprocess, "Popen") as run:
            run.return_value.pid = 1234
            job = bridge.cmd_run_task(self.db, self.data, saved["id"])["job"]
            self.assertEqual(run.call_args.kwargs["cwd"], str(self.one))
            self.assertFalse(bridge.cmd_run_task(self.db, self.data, saved["id"])["ok"])
            run.assert_called_once()
        for field in ("cwd", "extra_dirs", "model", "reasoning_effort"):
            self.assertEqual(job[field], saved[field])
        worker.finalize_job(self.db, job["id"], saved["id"], "done", "sample-id", "result", "")
        self.assertEqual(self.db.execute("SELECT status FROM tasks").fetchone()[0], "done")
        with self.assertRaises(ValueError):bridge.cmd_update_task(self.db, dict(id=saved["id"],status="review"))

    def test_handoff_and_immediate(self):
        with mock.patch.object(bridge.subprocess, "Popen") as run:
            run.return_value.pid = 1234
            obj = bridge.cmd_handoff(self.db, self.data, dict(**self.spec, source_engine="kimi",
                target_engine="agy", prompt="数据日期 2026-12-13\n继续", run_immediately=True))
            job = obj["run"]["job"]
            self.assertEqual(job["model"], self.spec["model"])
            self.assertEqual(job["reasoning_effort"], "medium")
            self.assertEqual(job["extra_dirs"], [str(self.two)])
            self.assertEqual(transcript.clean(job["prompt"]), "数据日期 2026-12-13\n继续")
            self.assertIn("跨端接力任务", job["prompt"])
            self.assertEqual(obj["task"]["status"], "running")

    def test_reject_incompatible_and_invalid(self):
        for engine, model, effort in (("kimi", "", "high"), ("deepseek", "invalid", ""),
                                     ("agy", "demo-agy-b-medium", "xhigh"),
                                     ("codex", "not-a-model", "max")):
            with self.assertRaises(ValueError):
                options.validate(engine, self.data, model, effort)
        with self.assertRaises(ValueError):
            bridge.cmd_create_task(self.db, self.data, dict(self.spec, cwd="/missing-agent-hub-dir"))
        self.assertEqual(self.db.execute("SELECT count(*) FROM tasks").fetchone()[0], 0)

    def test_arguments(self):
        with mock.patch.object(worker.ar, "find_bin", return_value="/sample/cli"):
            for eng, model, effort in (("agy", self.spec["model"], "medium"), ("codex", "example", "high"),
                                       ("kimi", "alias", ""), ("deepseek", "", "")):
                for sid in ("", "resume-id"):
                    cmd, err = worker.build_command(eng, "run", sid, self.one, model, effort, "", self.two / "output", [str(self.two)])
                    self.assertIsNone(err)
                    if eng=="kimi":
                        # cwd, model, extra directories and session id now travel over ACP.
                        self.assertEqual(cmd,["/sample/cli","acp"])
                        continue
                    self.assertEqual(cmd[cmd.index("--add-dir") + 1], str(self.two))
                    if model:
                        self.assertIn(model, cmd)
                    if sid:
                        self.assertIn(sid, cmd)
                    if eng == "codex":
                        self.assertIn('model_reasoning_effort="high"', cmd)
                        self.assertIn("-o", cmd)

    def test_message_content(self):
        prompt = "<USER_REQUEST>\n测试 data = 3\n2026-12-13\n</USER_REQUEST>\n<ADDITIONAL_METADATA>\nThe current local time is: 2026.\n</ADDITIONAL_METADATA>"
        self.assertEqual(transcript.clean(prompt), "测试 data = 3\n2026-12-13")
        self.assertEqual(transcript.clean('{"date":"2026","data":1}'), '{"date":"2026","data":1}')
        self.assertFalse(transcript.clean("<environment_context>system</environment_context>"))
        self.assertEqual(transcript.clean("回答\n<oai-mem-citation>internal</oai-mem-citation>", "assistant"), "回答")
        self.assertEqual(transcript.clean([dict(type="input_image", data="raw"), dict(type="input_text", text="hello")]), "〔图片〕\nhello")
        self.assertEqual(transcript.clean([dict(type="think", text="private"),dict(type="text", text="shown")]), "shown")

    def test_codex_rollout(self):
        content = "## 结果\n\n- **保留**\n" + "正文" * 600
        events = [
            dict(type="event_msg", payload=dict(type="user_message", message="请检查")),
            dict(type="response_item", payload=dict(type="message", role="user", content=[dict(type="input_text", text="请检查")])),
            dict(type="response_item", payload=dict(type="reasoning", summary=[dict(text="private")])),
            dict(type="response_item", payload=dict(type="custom_tool_call", name="exec", input="private")),
            dict(type="event_msg", payload=dict(type="agent_message", message=content)),
            dict(type="response_item", payload=dict(type="message", role="assistant", phase="final_answer", content=content)),
        ]
        path = self.one / "trace.jsonl"
        path.write_text("\n".join(map(json.dumps, events)))
        turns, _, tools = transcript.read(dict(engine="codex", rollout_path=str(path)), 8)
        self.assertEqual([t["text"] for t in turns], ["请检查", content])
        self.assertEqual(tools, ["exec"])
        self.assertEqual(turns[-1]["phase"], "final_answer")

    def test_kimi_wire(self):
        path = self.one / "agents/main/wire.jsonl"
        path.parent.mkdir(parents=True)
        events = [dict(type="context.append_message", message=dict(role="user", origin=dict(kind=k), content=k))
                  for k in ("user", "injection")]
        events.append(dict(type="agent.message.appended", message=dict(message=dict(role="assistant", content=[
            dict(type="think", text="hidden"), dict(type="text", text="公开答复")]))))
        path.write_text("\n".join(map(json.dumps, events)))
        turns, _, _ = transcript.read(dict(engine="kimi", session_dir=str(self.one)), 8)
        self.assertEqual([t["text"] for t in turns], ["user", "公开答复"])

        events.pop()
        for kind in ("think", "text"):
            events.append(dict(type="context.append_loop_event", event=dict(type="content.part", part=dict(type=kind, text=kind))))
        path.write_text("\n".join(map(json.dumps, events)))
        turns, _, _ = transcript.read(dict(engine="kimi", session_dir=str(self.one)), 8)
        self.assertEqual([t["text"] for t in turns], ["user", "text"])

    def test_real_worker_with_simulated_cli(self):
        # Run an actual local subprocess that only echoes flags and prints a diagnostic.
        cli = self.one / "sample"
        cli.write_text("""#!/usr/bin/env python3
import sys,json
print("diagnostics",file=sys.stderr)
print(json.dumps(dict(type="session",sessionId="session-fixture")))
print(json.dumps(dict(type="final",sessionId="session-fixture",reason={"kind":"completed"},text="\\n".join(sys.argv[1:]))))
""")
        cli.chmod(0o700)
        with mock.patch.object(bridge.subprocess, "Popen") as run:
            run.return_value.pid = 1234
            job = bridge.cmd_dispatch(self.db, self.data, {
                "engine": "deepseek", "cwd": str(self.one), "extra_dirs": [str(self.two)], "prompt": "输出示例"
            })["job"]
        with mock.patch.object(worker.ar, "find_bin", return_value=str(cli)):
            self.assertEqual(worker.run_job(self.data, job["id"]), 0)
        row = self.db.execute("SELECT * FROM jobs WHERE id=?", (job["id"],)).fetchone()
        self.assertEqual(row["status"], "done")
        self.assertIn("--add-dir\n" + str(self.two), row["output"])
        self.assertNotIn("diagnostics", row["output"])
        self.assertIn("diagnostics", Path(row["log_path"]).read_text())

    def test_legacy_and_new_output(self):
        out = self.two / "last"
        out.write_text("正文")
        args = ("resume", 0, out, self.one, 0)
        self.assertEqual(worker.parse_engine_output("codex", "trace", *args)[2], "正文")
        self.assertNotIn("trace", worker.parse_engine_output("codex", "trace", *args)[2])
        self.assertEqual(worker.parse_engine_output("agy", 'warning\n{"response":"ok"}', *args)[2], "ok")

    def test_unattended_denial_is_not_a_result(self):
        args=("resume",0,self.two/"last",self.one,0)
        agent=dict(conversation_id="resume",status="SUCCESS",denied_actions=[dict(action="mcp")],response="partial")
        for data in (agent,dict(event="result",result=agent)):
            result=worker.parse_engine_output("agy",json.dumps(data),*args)
            self.assertFalse(result[0])
            self.assertEqual(result[2],"partial")
            self.assertIn("拒绝",result[3])
        (self.two/"last").write_text("answer")
        result=worker.parse_engine_output("codex",json.dumps(dict(type="thread.started",thread_id="wrong")),*args)
        self.assertFalse(result[0])
        self.assertIn("不一致",result[3])

    def test_spawn_job_rejects_busy_session_and_bridge(self):
        ts = hs.now_iso()
        self.db.execute(
            """INSERT INTO jobs (id, project_id, engine, session_id, resolved_session_id, cwd, prompt, status, pid, created_at, started_at)
               VALUES ('job-busy-1', 'inbox', 'agy', 'cli-target', 'cli-target', ?, 'busy', 'running', ?, ?, ?)""",
            (str(self.one), os.getpid(), ts, ts),
        )
        self.db.execute(
            """INSERT INTO session_bridges (source_key, source_updated, target_engine, target_session_id, updated_at)
               VALUES ('agy:app-source', '2026-12-13 02:30', 'agy', 'cli-target', ?)""",
            (ts,),
        )
        self.db.commit()

        res_direct = bridge.spawn_job(self.db, self.data, engine="agy", prompt="ping", session_id="cli-target", cwd=str(self.one))
        self.assertFalse(res_direct["ok"])
        self.assertIn("正在执行任务", res_direct["error"])

        with mock.patch.object(bridge.ar, "find_session_by_ref", return_value=[{"id": "app-source", "store": "agy-app", "updated": "2026-12-13 02:30"}]):
            res_bridge = bridge.spawn_job(self.db, self.data, engine="agy", prompt="ping", session_id="app-source", cwd=str(self.one))
        self.assertFalse(res_bridge["ok"])
        self.assertIn("后台接力会话", res_bridge["error"])
        self.assertEqual(self.db.execute("SELECT count(*) FROM jobs WHERE status = 'failed'").fetchone()[0], 0)

    def test_enrich_sessions_clears_superseded_attention(self):
        self.db.execute(
            """INSERT INTO jobs (id, project_id, engine, session_id, resolved_session_id, cwd, prompt, status, error, created_at, finished_at)
               VALUES ('job-fail-1', 'inbox', 'agy', 'sess-a', 'sess-a', ?, 'p', 'failed', 'busy err', '2026-12-13T02:34:26+08:00', '2026-12-13T02:34:26+08:00')""",
            (str(self.one),),
        )
        self.db.commit()
        projects = bridge.load_projects(self.db)
        base_sess = {"engine": "agy", "store": "agy-app", "id": "sess-a", "title": "T", "cwd": str(self.one), "updated": "2026-12-13T02:34:20+08:00"}

        res_att = bridge.enrich_sessions(self.db, [dict(base_sess)], projects, {})
        self.assertEqual(res_att[0]["live_state"], "attention")

        # Newer session activity clears stale orange dot
        res_newer_sess = bridge.enrich_sessions(self.db, [{**base_sess, "updated": "2026-12-13T02:36:00+08:00"}], projects, {})
        self.assertEqual(res_newer_sess[0]["live_state"], "idle")

        # Newer done job also clears attention even at original session timestamp
        self.db.execute(
            """INSERT INTO jobs (id, project_id, engine, session_id, resolved_session_id, cwd, prompt, status, error, created_at, finished_at)
               VALUES ('job-ok-2', 'inbox', 'agy', 'sess-a', 'sess-a', ?, 'p2', 'done', '', '2026-12-13T02:35:00+08:00', '2026-12-13T02:35:30+08:00')""",
            (str(self.one),),
        )
        self.db.commit()
        res_done = bridge.enrich_sessions(self.db, [dict(base_sess)], projects, {})
        self.assertEqual(res_done[0]["live_state"], "idle")

    def test_enrich_sessions_propagates_bridge_running(self):
        ts = hs.now_iso()
        self.db.execute(
            """INSERT INTO jobs (id, project_id, engine, session_id, resolved_session_id, cwd, prompt, status, pid, created_at, started_at)
               VALUES ('job-cli-run', 'inbox', 'agy', 'cli-child', 'cli-child', ?, 'working', 'running', ?, ?, ?)""",
            (str(self.one), os.getpid(), ts, ts),
        )
        self.db.execute(
            """INSERT INTO session_bridges (source_key, source_updated, target_engine, target_session_id, updated_at)
               VALUES ('agy:app-parent', '2026-12-13 02:30', 'agy', 'cli-child', ?)""",
            (ts,),
        )
        self.db.commit()
        projects = bridge.load_projects(self.db)
        sess = {"engine": "agy", "store": "agy-app", "id": "app-parent", "title": "Parent", "cwd": str(self.one), "updated": "2026-12-13 02:30"}
        res = bridge.enrich_sessions(self.db, [sess], projects, {})
        self.assertEqual(res[0]["live_state"], "running")
        self.assertIn("cli-chil", res[0]["live_detail"])

    def test_upsert_project_without_color_preserves_existing(self):
        created = bridge.cmd_upsert_project(
            self.db,
            {"name": "无色测试项目", "kind": "project", "parent_id": "group-workspace"},
        )
        self.assertTrue(created["ok"])
        pid = created["project"]["id"]
        self.assertEqual(created["project"]["color"], "#3b82f6")

        existing = bridge.cmd_upsert_project(
            self.db,
            {"id": "inbox", "name": "默认项目", "kind": "project", "parent_id": "group-workspace", "color": "#123456"},
        )
        self.assertEqual(existing["project"]["color"], "#123456")

        updated = bridge.cmd_upsert_project(
            self.db,
            {"id": "inbox", "name": "默认项目", "kind": "project", "parent_id": "group-workspace"},
        )
        self.assertTrue(updated["ok"])
        self.assertEqual(updated["project"]["color"], "#123456")
        row = self.db.execute("SELECT color FROM projects WHERE id = ?", (pid,)).fetchone()
        self.assertEqual(row["color"], "#3b82f6")

    def test_derived_bridge_and_workflow_sessions_hidden_and_merged(self):
        ts = hs.now_iso()
        self.db.execute(
            """INSERT INTO session_bridges (source_key, source_updated, target_engine, target_session_id, updated_at)
               VALUES ('agy:app-main', '2026-12-13 10:00', 'agy', 'cli-bridge', ?)""",
            (ts,),
        )
        self.db.execute(
            """INSERT INTO jobs (id, project_id, engine, session_id, resolved_session_id, cwd, prompt, status, created_at, finished_at)
               VALUES ('job-br-fail', 'inbox', 'agy', 'app-main', 'cli-orphan', ?, 'p1', 'failed', ?, ?)""",
            (str(self.one), ts, ts),
        )
        wf_steps = json.dumps([{"engine": "agy", "role": "plan", "resume": -1}, {"engine": "codex", "role": "execute", "resume": -1}])
        self.db.execute(
            """INSERT INTO tasks (id, project_id, title, prompt, engine, session_id, cwd, status, workflow_json, created_at, updated_at)
               VALUES ('task-wf-1', 'inbox', 'WF', 'goal', 'agy', 'app-main', ?, 'running', ?, ?, ?)""",
            (str(self.one), wf_steps, ts, ts),
        )
        self.db.execute(
            """INSERT INTO jobs (id, task_id, project_id, engine, session_id, resolved_session_id, cwd, prompt, status, step_index, created_at)
               VALUES ('job-wf-step1', 'task-wf-1', 'inbox', 'codex', '', 'codex-child', ?, 'step1', 'done', 1, ?)""",
            (str(self.one), ts),
        )
        self.db.commit()

        raw = [
            {"engine": "agy", "store": "agy-app", "id": "app-main", "title": "主会话", "cwd": str(self.one), "updated": "2026-12-13 10:00"},
            {"engine": "agy", "store": "agy-cli", "id": "cli-bridge", "title": "请接力继续推进以下 Antigravity 会话的工作。", "cwd": str(self.one), "updated": "2026-12-13 10:05"},
            {"engine": "agy", "store": "agy-cli", "id": "cli-orphan", "title": "请接力继续推进以下 Antigravity 会话的工作。", "cwd": str(self.one), "updated": "2026-12-13 10:02"},
            {"engine": "codex", "store": "codex", "id": "codex-child", "title": "【Poly Hub 编排 2/2 · 执行】", "cwd": str(self.one), "updated": "2026-12-13 10:04"},
        ]
        projects = bridge.load_projects(self.db)
        enriched = {s["key"]: s for s in bridge.enrich_sessions(self.db, raw, projects, {})}
        self.assertEqual(enriched["agy:app-main"]["derived_from"], "")
        self.assertEqual(enriched["agy:app-main"]["updated"], "2026-12-13 10:05")
        self.assertEqual(enriched["agy:cli-bridge"]["derived_from"], "agy:app-main")
        self.assertEqual(enriched["agy:cli-orphan"]["derived_from"], "agy:app-main")
        self.assertEqual(enriched["codex:codex-child"]["derived_from"], "agy:app-main")

        # Dashboard filters out derived sessions when parent exists
        args = argparse.Namespace(project_id="all", engine="all", query="", limit=50, include_pings=False, pinned_only=False, all_task_engines=False, handoff_project_id="")
        with mock.patch.object(bridge, "fetch_all_sessions", return_value=(list(raw), {})):
            dash = bridge.cmd_dashboard(self.db, args)
        keys = [s["key"] for s in dash["sessions"]]
        self.assertEqual(keys, ["agy:app-main"])

        # Session detail merges bridge turns with synthetic preamble stripped + bridge jobs
        app_turns = [{"role": "user", "text": "桌面提问"}, {"role": "assistant", "text": "桌面回答"}]
        cli_turns = [
            {"role": "user", "text": "请接力继续推进以下 Antigravity 会话的工作。\n- 原会话标题：主会话\n\n本次新指令：\n继续落地"},
            {"role": "assistant", "text": "后台已落地"},
        ]
        def fake_exact(eng, sid, conn=None):
            return next((r for r in raw if r["engine"] == eng and r["id"] == sid), None)
        def fake_read_page(sess, count):
            return (app_turns if sess["id"] == "app-main" else cli_turns), "demo-agy-a-high", ["edit_file"], {"has_more": False}
        with mock.patch.object(bridge, "exact_session", side_effect=fake_exact), \
             mock.patch.object(bridge.transcript, "read_page", side_effect=fake_read_page):
            detail = bridge.cmd_session_detail(self.db, argparse.Namespace(engine="agy", session_id="app-main", turns=12, known_revision=""))
        self.assertTrue(detail["ok"])
        self.assertEqual([t["text"] for t in detail["turns"]], ["桌面提问", "桌面回答", "继续落地", "后台已落地"])
        self.assertEqual(detail["jobs"][0]["id"], "job-br-fail")

        # When desktop session is newer than an older bridge, do not append stale bridge turns at bottom
        raw[0]["updated"] = "2026-12-13 10:30"
        with mock.patch.object(bridge, "exact_session", side_effect=fake_exact), \
             mock.patch.object(bridge.transcript, "read_page", side_effect=fake_read_page):
            detail_newer = bridge.cmd_session_detail(self.db, argparse.Namespace(engine="agy", session_id="app-main", turns=12, known_revision=""))
        self.assertEqual([t["text"] for t in detail_newer["turns"]], ["桌面提问", "桌面回答"])

    def test_agy_bridge_reuse_and_headless_permissions(self):
        ts = hs.now_iso()
        self.db.execute(
            """INSERT INTO session_bridges (source_key, source_updated, target_engine, target_session_id, updated_at)
               VALUES ('agy:app-s1', '2026-12-13 10:00', 'agy', 'cli-s1', ?)""",
            (ts,),
        )
        self.db.commit()
        app_target = {"id": "app-s1", "store": "agy-app", "title": "桌面会话", "updated": "2026-12-13 10:20"}
        cli_target = {"id": "cli-s1", "store": "agy-cli", "title": "桥接会话", "updated": "2026-12-13 10:05"}
        def fake_find(ref, eng):
            return [app_target] if ref == "app-s1" else ([cli_target] if ref == "cli-s1" else [])
        with mock.patch.object(worker.ar, "find_session_by_ref", side_effect=fake_find), \
             mock.patch.object(worker.transcript, "read", return_value=([{"role": "user", "text": "新增桌面消息"}], "", [])):
            sid, prompt, _, src = worker.prepare_agy_execution(self.db, "app-s1", "下一步", self.one, "demo-agy-a-high")
        self.assertEqual(sid, "cli-s1")
        self.assertIn("原 Antigravity 桌面会话有新进展", prompt)
        self.assertIn("本次新指令：\n下一步", prompt)
        self.assertEqual(src["id"], "app-s1")

        # Direct failed bridge persists initial mapping via INSERT OR IGNORE without replacing working bridge
        self.db.execute(
            """INSERT INTO jobs (id, task_id, project_id, engine, session_id, resolved_session_id, cwd, prompt, status, step_index, created_at)
               VALUES ('job-direct-fail', '', 'inbox', 'agy', 'app-new', '', ?, 'hello', 'running', -1, ?)""",
            (str(self.one), ts),
        )
        self.db.commit()
        worker.finalize_job(self.db, "job-direct-fail", "", "failed", "cli-new-1", "", "denied", self.data, bridge_source={"id": "app-new", "updated": "2026-12-13 11:00"})
        row = self.db.execute("SELECT target_session_id FROM session_bridges WHERE source_key = 'agy:app-new'").fetchone()
        self.assertEqual(row["target_session_id"], "cli-new-1")

        # Normal calls inherit the native CLI defaults. Internal planning stays sandboxed.
        with mock.patch.object(worker.ar, "find_bin", return_value="/sample/agy"):
            cmd_exec, err1 = worker.build_command("agy", "do it", "sid1", self.one, "demo-agy-a-high", "", "", self.two / "o", [], agy_mode="execute")
            cmd_plan, err2 = worker.build_command("agy", "plan it", "sid1", self.one, "demo-agy-a-high", "", "", self.two / "o", [], agy_mode="plan")
        self.assertIsNone(err1)
        self.assertIsNone(err2)
        self.assertNotIn("--dangerously-skip-permissions", cmd_exec)
        self.assertNotIn("--sandbox",cmd_exec)
        self.assertNotIn("--mode",cmd_exec)
        self.assertNotIn("--disable-slash-commands",cmd_exec)
        self.assertIn("--mode", cmd_plan)
        self.assertEqual(cmd_plan[cmd_plan.index("--mode") + 1], "plan")
        self.assertNotIn("--dangerously-skip-permissions", cmd_plan)


if __name__ == "__main__":
    main()
