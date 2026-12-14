"""Double-host cold starts, idempotence and snapshot visibility. Temporary data only."""
from concurrent.futures import ThreadPoolExecutor
from contextlib import closing
from pathlib import Path
import sqlite3
import sys
from tempfile import TemporaryDirectory
from threading import Barrier
from unittest import TestCase

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "server"))
import hub_store as hs


def project(conn, key):
    with conn:
        conn.execute("INSERT INTO projects(id,name,created_at,updated_at) VALUES (?,?,'start','start')",
                     (key,"测试 "+key))


class ConcurrentOpen(TestCase):
    def setUp(self):
        directory=TemporaryDirectory()
        self.addCleanup(directory.cleanup)
        self.root=directory.name

    def test_read_while_another_host_is_writing(self):
        with closing(hs.open_db(self.root)) as writer:
            project(writer,"shared")
            writer.execute("BEGIN IMMEDIATE")
            writer.execute("UPDATE projects SET name='未提交' WHERE id='shared'")
            with closing(hs.open_db(self.root)) as reader:
                sql="SELECT name FROM projects WHERE id='shared'"
                self.assertEqual(reader.execute(sql).fetchone()[0],"测试 shared")
                self.assertEqual(reader.total_changes,0)
                self.assertFalse(reader.in_transaction)
                writer.commit()
                self.assertEqual(reader.execute(sql).fetchone()[0],"未提交")

    def test_parallel_cold_start_preserves_all_new_projects(self):
        gate=Barrier(4)
        def insert(i):
            gate.wait(timeout=5)
            with closing(hs.open_db(self.root)) as conn:
                project(conn,"parallel-"+str(i))
        with ThreadPoolExecutor(max_workers=4) as pool:
            list(pool.map(insert,range(4)))
        with closing(hs.open_db(self.root)) as conn:
            self.assertEqual(conn.execute("SELECT count(*) FROM projects WHERE id LIKE 'parallel-%'").fetchone()[0],4)
            self.assertEqual(conn.execute("PRAGMA integrity_check").fetchone()[0],"ok")

    def test_reopen_after_missing_version_does_not_reset_existing_projects(self):
        with closing(hs.open_db(self.root)) as conn:
            project(conn,"custom")
            with conn:
                conn.execute("UPDATE projects SET name='我的工作区',hidden=1 WHERE id='inbox'")
                conn.execute("DELETE FROM meta WHERE key='taxonomy_version'")
        with closing(hs.open_db(self.root)) as conn:
            self.assertEqual(conn.execute("SELECT name FROM projects WHERE id='custom'").fetchone()[0],"测试 custom")
            self.assertEqual(tuple(conn.execute("SELECT name,hidden FROM projects WHERE id='inbox'").fetchone()),("我的工作区",1))
            self.assertEqual(conn.execute("SELECT value FROM meta WHERE key='taxonomy_version'").fetchone()[0],"4")

    def test_missing_columns_repaired_once(self):
        if sqlite3.sqlite_version_info < (3,35,0):
            self.skipTest("DROP COLUMN not supported")
        with closing(hs.open_db(self.root)) as conn:
            project(conn,"kept")
            with conn:
                conn.execute("ALTER TABLE jobs DROP COLUMN worker_pid")
                conn.execute("ALTER TABLE projects DROP COLUMN codex_projects_json")
        with closing(hs.open_db(self.root)) as conn:
            self.assertIn("worker_pid",[r["name"] for r in conn.execute("PRAGMA table_info(jobs)")])
            self.assertEqual(conn.execute("SELECT codex_projects_json FROM projects WHERE id='kept'").fetchone()[0],"[]")
        with closing(hs.open_db(self.root)) as conn:
            self.assertEqual(conn.total_changes,0)
