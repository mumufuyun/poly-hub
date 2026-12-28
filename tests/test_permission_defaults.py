import tempfile
from pathlib import Path
from unittest import TestCase, mock

import sys
sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "server"))

import bridge
import hub_store as hs
import mentions
import worker


class PermissionDefaults(TestCase):
    def test_fresh_profile_does_not_grant_unattended_access(self):
        with tempfile.TemporaryDirectory() as directory:
            db = hs.open_db(directory)
            self.assertEqual(mentions.prefs(db)["permissions"], {
                "codex": "ask", "agy": "interactive", "kimi": "manual", "deepseek": "interactive",
            })
            for engine in mentions.PERMISSION_OPTIONS:
                self.assertEqual(mentions.default_permission(db, engine), "")
            mentions.configure(db, directory, {"revision": 0, "permissions": [
                {"engine": "agy", "permission_mode": "native"}]})
            self.assertEqual(mentions.default_permission(db, "agy"), "")

    def test_deepseek_interactive_transport_and_explicit_full(self):
        with tempfile.TemporaryDirectory() as tmp, mock.patch.object(worker.ar, "find_bin", return_value="dsh"):
            args = dict(engine="deepseek", prompt="test", session_id="", cwd=Path(tmp),
                        model="", reasoning_effort="", agy_project_id="", last_msg_file=Path(tmp)/"last")
            for mode in ("", "interactive"):
                cmd, error = worker.build_command(**args, permission_mode=mode)
                self.assertIsNone(error)
                self.assertEqual(cmd, ["dsh", "--profile", "acp"])
            cmd, error = worker.build_command(**args, permission_mode="full")
            self.assertIsNone(error)
            self.assertIn("--json", cmd)
            self.assertIn("danger-full-access", cmd)
            self.assertIn("never", cmd)

    def test_defaults_are_saved_and_legacy_native_preserves_choice(self):
        with tempfile.TemporaryDirectory() as directory:
            db = hs.open_db(directory)
            saved = mentions.configure(db, directory, {
                "revision": 0,
                "permissions": [
                    {"engine": "codex", "permission_mode": "ask"},
                    {"engine": "agy", "permission_mode": "turbo"},
                ],
            })
            self.assertEqual(saved["permissions"], {
                "codex": "ask", "agy": "turbo", "kimi": "manual", "deepseek": "interactive",
            })
            self.assertEqual(mentions.default_permission(db, "agy"), "turbo")
            saved = mentions.configure(db, directory, {
                "revision": 1,
                "permissions": [{"engine": "agy", "permission_mode": "native"}],
            })
            self.assertEqual(saved["permissions"]["agy"], "turbo")
            self.assertEqual(mentions.default_permission(db, "agy"), "turbo")

    def test_direct_dispatch_uses_default_and_legacy_native_resolves_to_default(self):
        with tempfile.TemporaryDirectory() as directory:
            db = hs.open_db(directory)
            cwd = Path(directory) / "work"
            cwd.mkdir()
            mentions.configure(db, directory, {
                "revision": 0,
                "permissions": [{"engine": "agy", "permission_mode": "turbo"}],
            })
            with mock.patch.object(bridge, "launch", side_effect=lambda conn, data, jid, path: {
                "ok": True, "job": hs.row_to_job(conn.execute("SELECT * FROM jobs WHERE id=?", (jid,)).fetchone())
            }):
                bridge.spawn_job(db, directory, engine="agy", project_id="inbox", prompt="a", cwd=str(cwd))
                bridge.spawn_job(db, directory, engine="agy", project_id="inbox", prompt="b", cwd=str(cwd),
                                 permission_mode="native")
            rows = db.execute("SELECT permission_mode FROM jobs ORDER BY rowid").fetchall()
            self.assertEqual([r[0] for r in rows], ["turbo", "turbo"])
