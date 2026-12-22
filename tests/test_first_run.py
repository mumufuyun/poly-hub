"""Disposable stores only. No installed assistants or personal profiles are used."""
import json
import os
from pathlib import Path
import sys
import tempfile
from types import SimpleNamespace
from unittest import TestCase, mock

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "server"))
import bridge
import first_run as setup
import hub_store as hs


class FirstLaunch(TestCase):
    def setUp(self):
        temp = tempfile.TemporaryDirectory(prefix="poly-onboarding-")
        self.addCleanup(temp.cleanup)
        self.home = Path(temp.name).resolve()
        self.a = self.home/"lab"
        self.b = self.a/"private"
        self.b.mkdir(parents=True)
        self.db = hs.open_db(self.home/"store")
        self.addCleanup(self.db.close)
        self.items = [dict(engine="codex", id="a", cwd=str(self.a), title="not in preview"),
                      dict(engine="codex", id="b", cwd=str(self.b)),
                      dict(engine="kimi", id="k", cwd=str(self.a))]
        for field, result in (("load_codex_project_map", {}), ("load_codex_active_automations", {})):
            patch=mock.patch.object(bridge, field, return_value=result)
            patch.start()
            self.addCleanup(patch.stop)
        for target, name, fn in ((bridge, "codex_threads", lambda *a, **k: [] if k.get("managed") else
                                 [dict(s) for s in self.items if s["engine"]=="codex" and k.get("exact",s["id"])==s["id"]]),
                                 (hs.ar, "list_sessions_for_engine", lambda e, **k: [dict(s) for s in self.items if s["engine"]==e])):
            patch=mock.patch.object(target, name, side_effect=fn)
            setattr(self, name, patch.start())
            self.addCleanup(patch.stop)

    def call(self, action, names=("codex",), revision=0, **kw):
        return setup.handle(bridge,self.db,dict(action=action,engines=names,revision=revision,**kw))

    def test_no_lookup_without_opt_in_and_blank_reopen(self):
        self.assertEqual(setup.summary(self.db)["revision"],0)
        for stage in (0,1):
            self.assertEqual(bridge.fetch_all_sessions(conn=self.db),([],{}))
            self.assertEqual(bridge.scan_projects(self.db,True)["discovered"],[])
            self.assertIsNone(bridge.exact_session("codex","a",self.db))
            if not stage:self.call("finish",names=(),projects=[])
        self.codex_threads.assert_not_called()
        self.list_sessions_for_engine.assert_not_called()
        other=hs.open_db(self.home/"store")
        self.addCleanup(other.close)
        self.assertEqual(setup.summary(other)["revision"],1)

    def test_shared_directory_and_no_raw_utterance(self):
        r=self.call("preview",("kimi","codex"))
        self.assertNotIn("not in preview",json.dumps(r))
        self.assertNotIn("title",json.dumps(r))
        self.assertEqual(len(r["projects"]),2)
        row=r["projects"][0]
        self.assertEqual(row["count"],2)
        self.assertEqual(row["engines"],["codex","kimi"])
        ack=self.call("finish",("kimi","codex"),projects=[row["id"]],lead="kimi")
        self.assertEqual(len(ack["added"]),1)
        self.assertEqual(ack["lead"],"kimi")
        items,errors=bridge.fetch_all_sessions(conn=self.db)
        self.assertFalse(errors)
        self.assertEqual({s["id"] for s in items},{"a","k"})
        self.assertIsNone(bridge.exact_session("codex","b",self.db))
        self.assertEqual(bridge.exact_session("codex","a",self.db)["id"],"a")
        self.assertEqual({bridge.classify_session(x,bridge.load_projects(self.db),{})[0] for x in items},set(ack["added"]))

    def test_unselected_adapter_never_read_and_no_duplicate_on_extend(self):
        with mock.patch.object(hs.ar,"load_agy_projects") as agy:
            row=next(x for x in self.call("preview")["projects"] if x["cwd"]==str(self.a))
            self.call("finish",projects=[row["id"]])
            self.assertEqual([s["id"] for s in bridge.fetch_all_sessions(conn=self.db)[0]],["a"])
            agy.assert_not_called()
            self.list_sessions_for_engine.assert_not_called()
        with self.assertRaises(ValueError):
            self.call("finish",projects=[])
        r=self.call("finish",("kimi",),revision=1,projects=[row["id"]])
        self.assertEqual(r["added"],[])
        self.assertEqual(len(bridge.fetch_all_sessions(conn=self.db)[0]),2)
        self.assertEqual(self.db.execute("select count(*) from jobs").fetchone()[0],0)

    def test_excludes_deleted_mixed_and_alias_escapes(self):
        alias=self.home/"alias"
        alias.symlink_to(self.a,target_is_directory=True)
        self.items.extend([dict(engine="codex",id="duplicate",cwd=str(alias)),
                           dict(engine="codex",id="missing",cwd=str(self.home/"gone"))])
        self.assertEqual(setup.directory(bridge,dict(engine="agy",cwd=str(self.a)+", "+str(self.b))),"")
        self.assertEqual(setup.directory(bridge,dict(engine="agy",cwd="/")),"")
        rows=self.call("preview")["projects"]
        self.assertEqual(len(rows),2)
        self.assertEqual(rows[0]["count"],2)
        self.b.rmdir()
        with self.assertRaises(ValueError):
            self.call("finish",projects=[r["id"] for r in rows])
        self.assertEqual(setup.summary(self.db)["revision"],0)
        self.assertEqual(len(bridge.load_projects(self.db)),4)

    def test_import_rolls_back_all_rows(self):
        rows=self.call("preview")["projects"]
        real=bridge.cmd_upsert_project
        def insert(db,payload,**kw):
            if payload['name']=='private':raise ValueError('fixture')
            return real(db,payload,**kw)
        with mock.patch.object(bridge,"cmd_upsert_project",side_effect=insert), self.assertRaises(ValueError):
            self.call("finish",projects=[r["id"] for r in rows])
        self.assertEqual(len(bridge.load_projects(self.db)),4)
        self.assertEqual(setup.summary(self.db)["revision"],0)

    def test_legacy_users_keep_existing_projects_and_visibility(self):
        with self.db:
            self.db.execute("delete from meta where key=?",(setup.KEY,))
            self.db.execute("update projects set name='Custom' where id='inbox'")
        other=hs.open_db(self.home/"store")
        self.addCleanup(other.close)
        self.assertEqual(setup.summary(other)["revision"],-1)
        self.assertEqual(other.execute("select name from projects where id='inbox'").fetchone()[0],"Custom")
        with mock.patch.object(hs.ar,"load_agy_projects",return_value={}), mock.patch.object(hs.ar,"list_agy_sessions",return_value=[]):
            self.assertEqual(len(bridge.fetch_all_sessions(conn=other)[0]),3)

    def test_failed_reader_is_not_empty_success(self):
        with mock.patch.object(bridge,"codex_threads",side_effect=OSError("private detail")):
            self.assertEqual(self.call("preview"),dict(ok=True,failed=["codex"],projects=[]))

    def test_login_probe_never_returns_account_details_or_runs_prompt(self):
        def check(key, code, message):
            spec=dict(id=key,available=True,bin=sys.executable)
            with mock.patch("first_run.subprocess.run",return_value=SimpleNamespace(returncode=code,stdout=message)) as run:
                r=setup.login_state(spec)
                if key in ("kimi","deepseek"):run.assert_not_called()
                else:self.assertEqual(run.call_args.args[0][1:],["login","status" if key=="codex" else "--status"])
                return r
        for key in ("codex","agy"):
            self.assertEqual(check(key,0,b"account info"),"signed")
            self.assertEqual(check(key,1,b"not logged in"),"login")
            self.assertEqual(check(key,2,b"unrecognized"),"unknown")
        for key in ("kimi","deepseek"):
            self.assertEqual(check(key,0,b""),"unknown")
        self.assertEqual(setup.login_state({"available":False}),"missing")
