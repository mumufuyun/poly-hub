"""Project and session discovery across assistants using a synthetic, private catalog."""
import json
from pathlib import Path
import sys
from tempfile import TemporaryDirectory
from types import SimpleNamespace
from unittest import TestCase, mock

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "server"))
import bridge
import hub_store as hs


class Discovery(TestCase):
    def setUp(self):
        self.projects = [
            dict(id="g", name="研究空间", kind="group"),
            dict(id="a", name="访谈", parent_id="g", kind="project"),
            dict(id="b", name="笔记", parent_id="g", kind="project"),
            dict(id="p", name="归档", kind="group"),
        ]
        self.records = [
            dict(id="id-123", title="报告", original_title="稿件", engine="deepseek",
                 engine_label="DeepSeek Harness", cwd="/Data/预算", project_id="a", live_state="idle", pinned=True),
            dict(id="demo-222", engine="codex", title="稿件", project_id="p", live_state="running", pinned=False),
            dict(id="new-333", engine="kimi", title="报告", project_id="unassigned", live_state="idle", pinned=False),
        ]

    def search(self, query="", project="all", engine="all", pinned=False):
        rows, hits = bridge.search_scope(self.records, self.projects, project, engine, query, pinned)
        return [r["id"] for r in rows], hits

    def test_all_terms_across_catalog(self):
        self.assertEqual(self.search("研究，访谈 deepseek  报告，稿件 ｉＤ-１２３ data 预算"), (["id-123"], []))
        self.assertEqual(self.search("稿件", project="g", engine="deepseek"), (["id-123"], []))
        self.assertEqual(self.search("稿件", engine="codex", pinned=True), ([], []))
        self.assertEqual(self.search("稿件", project="g", engine="codex"), ([], []))
        self.assertEqual(self.search("未归类"), (["new-333"], ["unassigned"]))
        self.assertEqual(self.search("报告",engine="kimi"), (["new-333"], []))

    def test_search_by_bound_harness_name(self):
        self.projects[1]["harness_projects"]={"deepseek":["Focus"],"all":["共同课题"],"agy":["AGY Team"]}
        self.assertEqual(self.search("Focus"),(["id-123"],["a"]))
        self.assertEqual(self.search("研究 共同课题",engine="deepseek"),(["id-123"],["a"]))
        self.assertEqual(self.search("AGY Team",engine="deepseek"),([],[]))
        self.assertEqual(self.search("Focus",project="p"),([],[]))

    def test_empty_project_and_scoped_parent(self):
        self.assertEqual(self.search("研究"), (["id-123"], ["g","a","b"]))
        self.assertEqual(self.search("空间 笔记"), ([], ["b"]))
        self.assertEqual(self.search("笔记", project="p"), ([], []))
        self.assertEqual(self.search("笔记", pinned=True), ([], []))
        self.assertEqual(self.search("未归类", project="a"), ([], []))

    def test_pin_then_running_then_recency(self):
        self.records.reverse()
        self.assertEqual(self.search()[0], ["id-123", "demo-222", "new-333"])
        self.assertEqual(self.search(pinned=True)[0], ["id-123"])

    def test_only_the_open_project_drawer_reads_bounded_document_text(self):
        with TemporaryDirectory() as tmp:
            folder=Path(tmp)
            f=folder/"HANDOFF.md"
            f.write_text("甲组"*5000)
            (folder/"RECENT_ACTIVITY.md").write_text("事项"*4000)
            db=hs.open_db(tmp)
            try:
                with db:
                    db.execute("UPDATE projects SET handoff_path=? WHERE id='group-workspace'",(str(f),))
                with mock.patch.object(bridge,"fetch_all_sessions",return_value=([],{})), \
                     mock.patch.object(bridge,"probe_engines",return_value={}):
                    args=SimpleNamespace(project_id="all",engine="all",query="",limit=1,compact=True)
                    with mock.patch.object(Path,"open",side_effect=AssertionError("unexpected file read")):
                        empty=bridge.cmd_dashboard(db,args)["handoff"]
                    self.assertFalse(any(empty.values()))
                    args.handoff_project_id="group-workspace"
                    scoped=bridge.cmd_dashboard(db,args)["handoff"]
                    self.assertEqual(scoped,{"path":str(f),"handoff_md":"甲组"*4000,"recent_activity":"事项"*3000})
                    args.handoff_project_id="unassigned"
                    self.assertEqual(bridge.cmd_dashboard(db,args)["handoff"],empty)
                    args.compact=False
                    args.handoff_project_id=""
                    self.assertEqual(bridge.cmd_dashboard(db,args)["handoff"],scoped)
            finally:
                db.close()

    def test_older_pins_and_paging(self):
        with TemporaryDirectory() as td:
            rollout = Path(td) / "s0.jsonl"
            rollout.write_text(json.dumps(dict(type="response_item",payload=dict(type="message",role="user",content="合成内容")))+"\n")
            synthetic = [
                dict(engine="codex", id=str(n), store="codex", short_id=str(n), title="原始标题"+str(n),
                     cwd="", updated="2020-01-02T01:01:00+08:00" if n == 0 else f"2026-12-13T10:{n%60:02}:00+08:00",
                     rollout_path=str(rollout) if n == 0 else "")
                for n in range(265)
            ]
            with mock.patch.object(bridge, "fetch_all_sessions", side_effect=lambda **kw: (list(synthetic),{})) as fetch, \
                 mock.patch.object(bridge, "exact_session", side_effect=lambda e,s,c=None: synthetic[0] if e=="codex" and s=="0" else None), \
                 mock.patch.object(bridge, "read_handoff_context", return_value={}), \
                 mock.patch.object(bridge, "probe_engines", return_value={}):
                conn = hs.open_db(td)
                try:
                    bridge.preference(conn,dict(engine="codex", session_id="0", pinned=True, alias="要跟进"))
                    args = SimpleNamespace(engine="all", project_id="all", query="", limit=250)
                    snapshot = bridge.cmd_dashboard(conn, args)
                    self.assertEqual(fetch.call_args.kwargs["limit_per_engine"], bridge.SESSION_WINDOW)
                    self.assertEqual(len(snapshot["sessions"]), 250)
                    self.assertEqual(snapshot["session_page"], {"matched":265,"max":1200,"pinned":1})
                    self.assertEqual(snapshot["sessions"][0]["title"], "要跟进")
                    self.assertNotIn("合成内容", json.dumps(snapshot["sessions"], ensure_ascii=False))
                    self.assertIn("recent_sessions", snapshot)
                    args.compact = True
                    with mock.patch.object(bridge.transcript, "board_summary", side_effect=AssertionError("redundant read")):
                        compact = bridge.cmd_dashboard(conn, args)
                    for field in ("counts", "session_page", "matched_projects", "targets", "projects", "tasks", "jobs"):
                        self.assertEqual(snapshot[field], compact[field])
                    for field in ("live_sessions", "recent_sessions", "waiting_by_project"):
                        self.assertNotIn(field, compact)
                    self.assertEqual([s["key"] for s in compact["sessions"]], [s["key"] for s in snapshot["sessions"]])
                    self.assertEqual(compact["sessions"][0]["original_title"], "原始标题0")
                    for field in ("rollout_path","session_dir","cache_path","preview","workspace"):
                        self.assertNotIn(field,compact["sessions"][0])
                    args.limit = 500
                    self.assertEqual(len(bridge.cmd_dashboard(conn,args)["sessions"]), 265)
                    args.pinned_only = True
                    args.query = "未归类，codex 原始标题0"
                    self.assertEqual([s["id"] for s in bridge.cmd_dashboard(conn,args)["sessions"]], ["0"])
                    detail = SimpleNamespace(engine="codex", session_id="0", turns=10)
                    self.assertEqual(bridge.cmd_session_detail(conn,detail)["turns"][0]["text"], "合成内容")
                    with conn:
                        conn.execute("INSERT OR REPLACE INTO session_overrides(session_key,project_id,hidden,updated_at) VALUES('codex:0','unassigned',1,'')")
                    self.assertEqual(bridge.cmd_dashboard(conn,args)["sessions"], [])
                    with mock.patch.object(bridge.transcript, "read_page", side_effect=AssertionError("hidden")):
                        self.assertFalse(bridge.cmd_session_detail(conn,detail)["ok"])
                finally:
                    conn.close()

    def test_exact_match_after_skipped_polling_rows(self):
        items = [dict(id="old-extra", engine="agy"), dict(id="old", engine="agy", project_id="s")]
        with mock.patch.object(bridge.ar, "find_session_by_ref", return_value=[]), \
                mock.patch.object(bridge.ar, "list_agy_sessions", return_value=items), \
                mock.patch.object(bridge.ar, "load_agy_projects", return_value={"s":{"is_sidecar": True}}):
            self.assertIsNone(bridge.exact_session("agy", "ol"))
            self.assertTrue(bridge.exact_session("agy", "old")["is_sidecar"])
