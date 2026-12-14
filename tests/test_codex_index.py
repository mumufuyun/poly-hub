"""Codex can checkpoint its WAL and close its last connection during a long task."""
from contextlib import closing
import json
from pathlib import Path
import shutil
import sqlite3
import sys
from tempfile import TemporaryDirectory
from unittest import TestCase, mock

sys.path.insert(0,str(Path(__file__).resolve().parents[1]/"server"))
import bridge

CANT_OPEN = "unable to open database file"


def insert(conn, sid, *, archived=0, source="user", title="示例", cwd="/work", originator="desktop"):
    conn.execute("INSERT INTO threads VALUES (?,?,?,?,?,?,?,?,?,?,?,?,?)", (
        sid, "", title, cwd, 99, archived, "/tmp/local-sample", "提问", "片段",source,originator,"sample","medium"))


class Index(TestCase):
    def setUp(self):
        folder=TemporaryDirectory()
        self.addCleanup(folder.cleanup)
        self.base=Path(folder.name)
        self.path=self.base/"state_5.sqlite"
        source=self.base/"source"
        with closing(sqlite3.connect(source)) as conn,conn:
            self.assertEqual(conn.execute("PRAGMA journal_mode=WAL").fetchone()[0],"wal")
            conn.executescript("""
                CREATE TABLE threads(id PRIMARY KEY,name,title,cwd,updated_at,archived,rollout_path,first_user_message,
                                     preview,thread_source,originator,model,reasoning_effort);
                CREATE TABLE settings(key PRIMARY KEY,value);
                CREATE TABLE automations(id,name,status,target_thread_id,rrule);
                INSERT INTO automations VALUES ('local','日常检查','ACTIVE','normal','daily');
                INSERT INTO automations VALUES ('off','已停','paused','other','daily');
            """)
            conn.executemany("INSERT INTO settings VALUES (?,?)",[
                ("local-projects",json.dumps({"p":{"name":"阅读"}})),
                ("thread-project-assignments",json.dumps({"normal":{"projectId":"p"}}))])
            insert(conn,"normal",title="测试\n  会话")
            insert(conn,"archive",archived=1)
            insert(conn,"agent",source="agent")
            insert(conn,"probe",title="Guardian review")
            insert(conn,"other",originator="acpx")
            insert(conn,"prefix",title="Dispatch Context: auto")
            insert(conn,"managed-a",cwd="/tmp/integrations/a",title="核对工作")
            insert(conn,"managed-b",cwd="/tmp/integrations/b",title="阅读反馈")
        env=mock.patch.dict("os.environ", {"POLY_HUB_MANAGED_DIRS":"/tmp/integrations"})
        env.start()
        self.addCleanup(env.stop)
        # Only the checkpointed main file exists, as after the last writer exits.
        shutil.copy2(source,self.path)
        for obj,name in [(bridge.ar,"CODEX_STATE_DB"),(bridge,"CODEX_GLOBAL_STATE_DB"),(bridge,"CODEX_AUTOMATIONS_DB")]:
            patch=mock.patch.object(obj,name,self.path)
            patch.start()
            self.addCleanup(patch.stop)

    def test_ordinary_and_managed_windows_remain_separate(self):
        with closing(sqlite3.connect(self.path)) as conn:
            conn.execute("SELECT count(*) FROM threads").fetchone()
            for include in (True,False):
                actual={r["id"] for r in bridge.codex_threads(250, archived=include)}
                self.assertEqual(actual, {"normal","archive"} if include else {"normal"})
            self.assertEqual([r["id"] for r in bridge.codex_threads(250)],["normal"])
            self.assertEqual({r["id"]:r["kind_badge"] for r in bridge.codex_threads(30,managed=True)},
                             {"managed-a":"集成会话","managed-b":"集成会话"})
            self.assertEqual(bridge.exact_session("codex","managed-a")["session_kind"],"feishu")
            self.assertTrue(bridge.exact_session("codex","archive")["archived"])
            for ref in ("norm","测试 会话","agent","probe","other","prefix","' OR 1=1 --"):
                self.assertIsNone(bridge.exact_session("codex",ref))

    def test_no_session_expansion_past_the_visible_window(self):
        with closing(sqlite3.connect(self.path)) as conn,conn:
            for i in range(252):
                insert(conn,"new-"+str(i))
            conn.execute("UPDATE threads SET updated_at=101 WHERE id LIKE 'new-%'")
        self.assertIsNone(bridge.exact_session("codex","normal"))
        self.assertEqual(len(bridge.codex_threads(300)),250)

    def test_snapshot_without_sidecars_and_escaped_uri(self):
        escaped=self.base/"资料 #1?.sqlite"
        shutil.copy2(self.path,escaped)
        with mock.patch.object(bridge.ar,"CODEX_STATE_DB",escaped):
            self.assertEqual(bridge.exact_session("codex","normal")["title"],"测试 会话")
        self.assertEqual(bridge.load_codex_project_map(),{"normal":["阅读"]})
        self.assertEqual(set(bridge.load_codex_active_automations()),{"normal"})

    def test_cantopen_fallback_only_uses_read_only_connections(self):
        real=sqlite3.connect
        seen=[]
        def simulate(uri, /, **args):
            seen.append(uri.split("?",1)[1])
            if not uri.endswith("&immutable=1"):
                raise sqlite3.OperationalError(CANT_OPEN)
            return real(uri,**args)
        with mock.patch.object(bridge.sqlite3,"connect",side_effect=simulate):
            self.assertEqual(bridge.exact_session("codex","normal")["id"],"normal")
            self.assertEqual(bridge.load_codex_project_map(),{"normal":["阅读"]})
            self.assertEqual(bridge.load_codex_active_automations()["normal"]["id"],"local")
        self.assertEqual(seen,["mode=ro","mode=ro&immutable=1"]*3)
        self.assertEqual(list(self.base.glob(self.path.name+"*")),[self.path])

    def test_live_wal_is_never_skipped(self):
        with closing(sqlite3.connect(self.path)) as conn:
            conn.execute("PRAGMA wal_autocheckpoint=0")
            insert(conn,"recent")
            conn.commit()
            self.assertGreater(Path(str(self.path)+"-wal").stat().st_size,0)
            with mock.patch.object(bridge,"_checkpoint",side_effect=AssertionError("unexpected fallback")):
                self.assertEqual(bridge.exact_session("codex","recent")["id"],"recent")

    def test_concurrent_reopen_discards_partial_snapshot(self):
        real=sqlite3.connect
        seen=[]
        def simulate(uri, /, **args):
            seen.append(uri.split("?",1)[1])
            if len(seen)==1:
                raise sqlite3.OperationalError(CANT_OPEN)
            if uri.endswith("&immutable=1"):
                writer=real(self.path)
                self.addCleanup(writer.close)
                insert(writer,"during")
                writer.commit()
            return real(uri,**args)
        with mock.patch.object(bridge.sqlite3,"connect",side_effect=simulate):
            self.assertIn("during",[t["id"] for t in bridge.codex_threads(100)])
        self.assertEqual(seen,["mode=ro","mode=ro&immutable=1","mode=ro"])

    def test_real_errors_and_journals_do_not_downgrade(self):
        for suffix,msg in (("-wal",CANT_OPEN),("-journal",CANT_OPEN),("","database is locked"),("","no such table")):
            temp=Path(str(self.path)+suffix)
            if suffix:temp.touch()
            with mock.patch.object(bridge.sqlite3,"connect",side_effect=sqlite3.OperationalError(msg)) as conn:
                with self.assertRaisesRegex(sqlite3.OperationalError,msg):
                    bridge.codex_threads(100)
                self.assertEqual(conn.call_count,1)
            if suffix:temp.unlink()
