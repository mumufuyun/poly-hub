"""First launch without existing projects, indexes or model credentials."""
from pathlib import Path
import sys
from tempfile import TemporaryDirectory
from unittest import TestCase, mock

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "server"))
import hub_store as hs
import local_sessions as local
import poly_context
import worker


class Portable(TestCase):
    def test_missing_versus_broken_index(self):
        with TemporaryDirectory() as tmp, mock.patch.object(local, "AGY_STORES", [("agy-cli",Path(tmp))]):
            self.assertEqual(local.list_agy_sessions(), [])
            (Path(tmp) / "conversation_summaries.db").write_bytes(b"bad sqlite")
            with self.assertRaises(local.AgyIndexUnavailable):
                local.list_agy_sessions()

    def test_clean_catalog(self):
        with TemporaryDirectory() as tmp:
            db = hs.open_db(tmp)
            self.addCleanup(db.close)
            for row in db.execute("SELECT cwds_json, keywords_json, handoff_path FROM projects"):
                self.assertEqual(tuple(row), ("[]","[]",""))

    def test_compression_requires_opt_in(self):
        with mock.patch.object(poly_context, "MODEL", ""), mock.patch.object(local, "find_bin", side_effect=AssertionError):
            self.assertEqual(poly_context.neon(None, "test"), "")

    def test_harness_uses_own_policy(self):
        with mock.patch.object(local, "find_bin", return_value="/sample/cli"):
            cmd, err = worker.build_command("deepseek", "hello", "", Path.cwd(), "", "", "", Path("out"))
            self.assertIsNone(err)
            self.assertNotIn("--approval-policy", cmd)
