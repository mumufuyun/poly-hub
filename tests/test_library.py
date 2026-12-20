"""No native calls, no user data, no model. The native tool integration uses a separate temp HOME."""
from pathlib import Path
from tempfile import TemporaryDirectory
from types import SimpleNamespace
from unittest import TestCase, mock
import sqlite3,sys,uuid
sys.path.insert(0,str(Path(__file__).resolve().parents[1]/"server"))
import bridge, hub_store as hs, session_library as lib, session_native as native, poly


class Library(TestCase):
    def setUp(self):
        temp=TemporaryDirectory()
        self.addCleanup(temp.cleanup)
        self.d=temp.name
        self.db=hs.open_db(self.d)
        self.addCleanup(self.db.close)
        self.sid=str(uuid.uuid4())
        self.key="codex:"+self.sid
        self.raw=[dict(id=self.sid,engine="codex",store="codex",title="示例",cwd=self.d),
                  dict(id="other",engine="deepseek",store="dsh",title="另一条",cwd=self.d)]
        for target,field,value in [(bridge,"fetch_all_sessions",(self.raw,{})),(bridge,"probe_engines",{})]:
            patch=mock.patch.object(target,field,return_value=value)
            patch.start();self.addCleanup(patch.stop)
        patch=mock.patch.object(native,"apply",return_value="fingerprint")
        self.apply=patch.start();self.addCleanup(patch.stop)

    def act(self,action,scope="codex",ref=None,**kw):
        args=dict(key=self.key,scope=scope,action=action)
        if ref:args["revision"]=ref["revision"]
        args.update(kw)
        return lib.change(bridge,self.db,self.d,args)["item"]

    def dashboard(self,**kw):
        options=dict(project_id="all",compact=True,limit=1200,engine="all",query="")
        options.update(kw)
        return bridge.cmd_dashboard(self.db,SimpleNamespace(**options))

    def job(self,sid):
        with self.db:self.db.execute("""INSERT INTO jobs(id,engine,session_id,cwd,prompt,log_path,created_at,status)
            VALUES('j','codex',?,?,'text','','2026-01-01','running')""",(sid,self.d))

    def test_archive_filter_restore_preferences_shared_and_stale(self):
        bridge.preference(self.db,dict(engine="codex",session_id=self.sid,alias="我的名字",pinned=True))
        archived=self.act("archive")
        self.assertEqual(archived["title"],"我的名字")
        self.assertTrue(archived["synced"])
        other=hs.open_db(self.d)
        with other:
            self.assertEqual(lib.listing(other)["items"],[archived])
        other.close()
        d=self.dashboard(query="我的名字",pinned_only=True)
        self.assertEqual((d["sessions"],d["session_page"]["pinned"]),([],0))
        self.assertNotIn(self.sid,[s["id"] for s in d["targets"]])
        with self.assertRaisesRegex(ValueError,"归档"):poly.assert_available(self.db,self.key,self.key)
        moved=self.act("trash",ref=archived)
        self.assertEqual(self.apply.call_count,1)
        with self.assertRaises(ValueError):self.act("restore",ref=archived)
        with self.assertRaises(ValueError):self.act("purge",ref=moved,confirm="codex:wrong")
        self.act("restore",ref=moved)
        self.assertFalse(lib.listing(self.db)["items"])
        self.assertEqual(self.dashboard(pinned_only=True)["sessions"][0]["title"],"我的名字")
        self.assertEqual([r.args[2] for r in self.apply.call_args_list],["archive","restore"])

    def test_no_purge_without_trash_exact_native_confirmation_and_current_revision(self):
        with self.assertRaises(ValueError):self.act("purge",confirm=self.key)
        first=self.act("archive")
        with self.assertRaises(ValueError):self.act("purge",ref=first,confirm=self.key)
        row=self.act("trash",ref=first)
        with self.assertRaises(ValueError):self.act("purge",ref=row)
        with self.assertRaises(ValueError):self.act("purge","agy",row,confirm=self.key)
        self.act("purge",ref=row,confirm=self.key)
        self.assertEqual([r.args[2] for r in self.apply.call_args_list],["archive","delete"])
        self.assertFalse(lib.listing(self.db)["items"])
        self.assertNotIn(self.key,[s["key"] for s in self.dashboard()["sessions"]])
        with self.assertRaises(ValueError):self.act("purge",ref=row,confirm=self.key)

    def test_unsupported_never_writes_native(self):
        key="deepseek:other"
        with self.assertRaises(ValueError):self.act("trash",key=key)
        row=self.act("trash","",key=key)
        with self.assertRaises(ValueError):self.act("purge","",row,key=key,confirm=key)
        self.act("restore","",row,key=key)
        self.apply.assert_not_called()

    def test_no_name_prefix_automation_virtual_or_gui_deletion(self):
        for eng,store,sid,kind in [
            ("codex","codex",self.sid[:8],"interactive"),("codex","codex",self.sid,"feishu"),
            ("codex","codex","poly-"+uuid.uuid4().hex,"interactive"),
            ("agy","agy-app",self.sid,"interactive"),("agy","agy-cli",self.sid,"scheduled"),
            ("kimi","kimi-code","session_../../path","interactive")]:
            self.assertEqual(native.scope(dict(engine=eng,store=store,id=sid,session_kind=kind)),"")
        with self.assertRaises(ValueError):self.act("archive",key=self.key[:15])

    def test_archived_missing_parent_does_not_expose_workers_or_hide_branch(self):
        row=self.act("archive")
        worker=dict(key="agy:a",engine="agy",id="a",store="agy-app",execution_root=self.key)
        branch=dict(key="agy:b",engine="agy",id="b",store="agy-app",fork_parent=self.key)
        derived=dict(key="agy:c",engine="agy",id="c",store="agy-cli",derived_from=self.key)
        visible=lib.visible(self.db,[worker,branch,derived],{})
        self.assertEqual([x["key"] for x in visible],["agy:b"])
        self.act("restore",ref=row)

    def test_active_associated_job_blocks_but_shared_path_is_irrelevant(self):
        self.job("elsewhere")
        lib.idle(self.db,self.key)
        with self.db:
            self.db.execute("INSERT INTO poly_members(root,native,label) VALUES(?, 'codex:elsewhere','child')",(self.key,))
        with self.assertRaisesRegex(ValueError,"仍在执行"):lib.idle(self.db,self.key)
        with self.db:self.db.execute("UPDATE jobs SET session_id=?",(self.sid,))
        with self.assertRaisesRegex(ValueError,"仍在执行"):lib.idle(self.db,self.key)
        with hs.acquire_hub_lock(self.d,"codex",self.sid):
            with self.assertRaisesRegex(ValueError,"仍在执行"):self.act("archive")
        self.apply.assert_not_called()

    def test_failure_is_recoverable_without_silent_delete(self):
        self.apply.side_effect=ValueError(native.BUSY)
        with self.assertRaisesRegex(ValueError,"仍在执行"):self.act("trash")
        self.assertFalse(lib.hidden(self.db))
        self.apply.side_effect=ValueError(native.ERROR)
        failed=self.act("trash")
        self.assertTrue(failed["incomplete"])
        with self.assertRaises(ValueError):self.act("purge",ref=failed,confirm=self.key)
        self.apply.side_effect=None
        row=self.act("retry",ref=failed)
        self.assertFalse(row["incomplete"])
        self.apply.side_effect=ValueError(native.CHANGED)
        with self.assertRaises(ValueError):self.act("purge",ref=row,confirm=self.key)
        self.assertEqual(lib.listing(self.db)["items"],[row])

    def test_codex_changed_after_trash_refuses_native_delete(self):
        root=Path(self.d)
        db=root/"state_5.sqlite"
        file=root/"archived_sessions"/("rollout-"+self.sid+".jsonl")
        file.parent.mkdir();file.write_text("test")
        with sqlite3.connect(db) as con:
            con.execute("CREATE TABLE threads(id,archived,rollout_path,updated_at)")
            con.execute("INSERT INTO threads VALUES(?,1,?,0)",(self.sid,str(file)))
        with mock.patch.object(hs.ar,"CODEX_STATE_DB",db),mock.patch.object(native,"run") as run:
            version=native.codex(bridge,self.sid,"archive","")
            file.write_text("now changed")
            with self.assertRaisesRegex(ValueError,"已变化"):native.codex(bridge,self.sid,"delete",version)
            run.assert_not_called()

    def test_agy_multi_match_never_executes(self):
        root=Path(self.d)
        cli=root/"cli"; (cli/"conversations").mkdir(parents=True)
        (cli/"conversations"/(self.sid+".db")).touch()
        stores=[("agy-cli",cli),("agy-app",root/"app")]
        with mock.patch.object(hs.ar,"AGY_STORES",stores),mock.patch.object(native,"binary",return_value="/bin/agy"),\
                mock.patch.object(bridge,"_index_rows",return_value=[(0,"IDLE",0,0)]),\
                mock.patch.object(native,"run",return_value="Matched 2 conversation(s)") as run:
            version=native.agy(bridge,self.sid,"snapshot","")
            with self.assertRaisesRegex(ValueError,"范围"):native.agy(bridge,self.sid,"delete",version)
            self.assertEqual(run.call_count,1)
            self.assertIn("--dry-run",run.call_args.args[0])
