"""Poll while the CLI is running, including before it returns a session ID."""
from pathlib import Path
from unittest import TestCase,mock
from tempfile import TemporaryDirectory
from types import SimpleNamespace
import sys,os,uuid,json
sys.path.insert(0,str(Path(__file__).resolve().parents[1]/"server"))
import bridge,hub_store as hs,mentions,poly,poly_context,worker,inflight,transcript,studio


class Sidebar(TestCase):
    def setUp(self):
        tmp=TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.folder=Path(tmp.name).resolve()
        self.db=hs.open_db(self.folder)
        self.addCleanup(self.db.close)
        request=dict(action="run",prompt="请 @Antigravity 评审并修改，@Kimi 验证",invited=["agy","kimi"],
           token=uuid.uuid4().hex,engine="codex",project_id="unassigned",version=0,target="",cwd=str(self.folder))
        with mock.patch.object(bridge,"launch",return_value=dict(ok=True,job=dict(id="new"))):
            self.root=mentions.handle(bridge,self.db,self.folder,request)["root"]
        self.lead=dict(self.db.execute("SELECT * FROM jobs").fetchone())
        self.run=mentions.part(self.db,self.lead["id"])
        with self.db:
            self.db.execute("UPDATE jobs SET status='running',worker_pid=?",(os.getpid(),))
            prompt=poly_context.wrap("sample"*1100,"审核页面上的按钮")
            self.jid=mentions.enqueue(self.db,self.folder,self.lead,self.run,1,dict(engine="agy"),prompt,"edit")
            self.db.execute("UPDATE jobs SET status='running',started_at=?,worker_pid=? WHERE id=?",
                             (hs.now_iso(),os.getpid(),self.jid))
        self.job=self.db.execute("SELECT * FROM jobs WHERE id=?",(self.jid,)).fetchone()
        self.text=inflight.mark(self.db,self.job,self.job["prompt"])
        self.raw=[]
        for p in (mock.patch.object(bridge,'fetch_all_sessions',return_value=(self.raw,{})),
                  mock.patch.object(bridge,'probe_engines',return_value={}),
                  mock.patch.object(bridge.hs,"reconcile_stale_jobs"),
                  mock.patch.object(hs.ar,"AGY_STORES",[("agy-cli",self.folder)])):
            p.start();self.addCleanup(p.stop)

    def item(self,text,engine="agy",sid="running"):
        return dict(id=sid,engine=engine,title=text[:50],preview=text[:150],cwd=str(self.folder),
                    store="agy-cli" if engine=="agy" else engine,updated=hs.now_iso())

    def dashboard(self,**kw):
        p=dict(project_id="all",compact=True,query="",limit=1200,engine="all")
        p.update(kw)
        return bridge.cmd_dashboard(self.db,SimpleNamespace(**p))

    def keys(self,**kw):
        return {s["key"] for s in self.dashboard(**kw)["sessions"]}

    def plain_main(self,text):
        with mock.patch.object(bridge,"launch",side_effect=lambda db,d,jid,cwd:dict(ok=True,job=dict(id=jid))):
            result=bridge.cmd_dispatch(self.db,self.folder,dict(prompt=text,engine="agy",
                project_id="unassigned",cwd=str(self.folder)))
        jid=result["job"]["id"]
        with self.db:
            self.db.execute("UPDATE jobs SET status='running',started_at=?,worker_pid=? WHERE id=?",
                            (hs.now_iso(),os.getpid(),jid))
        return self.db.execute("SELECT * FROM jobs WHERE id=?",(jid,)).fetchone(),result["root"]

    def first_request(self,sid,text,stamp,truncated=False):
        log=self.folder/"brain"/sid/".system_generated/logs/transcript.jsonl"
        log.parent.mkdir(parents=True,exist_ok=True)
        log.write_text(json.dumps(dict(type="USER_INPUT",created_at=stamp,
            content="<USER_REQUEST>\n"+text+"\n</USER_REQUEST>",truncated_fields=["content"] if truncated else []))+"\n")

    def test_plain_first_request_is_temporary_and_does_not_modify_message(self):
        text="复核报告\n  保留缩进"
        job,root=self.plain_main(text)
        self.assertEqual(inflight.mark(self.db,job,text),text)
        self.raw.append(self.item(text))
        self.assertIn("agy:running",self.keys())  # No first record yet.
        stamp=hs.ar.parse_timestamp(job["started_at"])
        for body,created,truncated in [(text+" ",stamp,False),(text,stamp,True),(text,stamp-1,False),(text,stamp+31,False)]:
            self.first_request("running",body,created,truncated)
            self.assertIn("agy:running",self.keys())
        self.first_request("running",text,stamp+1)
        self.raw[0]["cwd"]=str(self.folder/"other")
        self.assertIn("agy:running",self.keys())
        self.raw[0]["cwd"]=str(self.folder)
        self.assertEqual(self.keys(),{self.root,root})
        self.assertFalse(self.db.execute("SELECT resolved_session_id FROM jobs WHERE id=?",(job["id"],)).fetchone()[0])
        self.assertIsNone(poly.member(self.db,"agy:running"))
        with self.db:self.db.execute("UPDATE jobs SET status='cancelled' WHERE id=?",(job["id"],))
        self.assertIn("agy:running",self.keys())

    def test_plain_ambiguous_and_pinned_sessions_remain_visible(self):
        text="检查标题"
        job,_=self.plain_main(text)
        for sid in ("first","second"):
            self.raw.append(self.item(text,sid=sid))
            self.first_request(sid,text,job["started_at"])
        self.assertTrue({"agy:first","agy:second"}<=self.keys())
        self.raw.pop()
        self.assertNotIn("agy:first",self.keys())
        other,_=self.plain_main(text)
        with self.db:self.db.execute("UPDATE jobs SET started_at=? WHERE id=?",(job["started_at"],other["id"]))
        self.assertIn("agy:first",self.keys())
        with self.db:self.db.execute("UPDATE jobs SET status='cancelled' WHERE id=?",(other["id"],))
        bridge.preference(self.db,dict(engine="agy",session_id="first",pinned=True))
        self.assertIn("agy:first",self.keys(pinned_only=True))

    def test_only_root_before_id_then_clickable_after_id(self):
        self.assertEqual(transcript.clean(self.text),"审核页面上的按钮")
        self.raw.append(self.item(self.text))
        self.assertEqual(self.keys(),{self.root})
        self.assertEqual(self.keys(engine="agy"),{self.root})
        self.assertEqual(self.keys(query="Antigravity"),{self.root})
        self.assertFalse(self.dashboard()["targets"])
        self.assertEqual(self.dashboard()["counts"]["total_sessions"],1)
        self.assertFalse(self.db.execute("SELECT resolved_session_id FROM jobs WHERE id=?",(self.jid,)).fetchone()[0])
        with self.db:self.db.execute("UPDATE jobs SET resolved_session_id='running' WHERE id=?",(self.jid,))
        self.assertEqual(self.keys(),{self.root})
        self.assertEqual(studio.execution_links(self.db)["agy:running"]["root"],self.root)
        self.assertIsNone(poly.member(self.db,"agy:running"))

    def test_no_guessing_from_directory_title_or_other_engine(self):
        self.raw.extend([self.item(self.text),self.item(self.text,"kimi"),self.item(self.job["prompt"],sid="unrelated"),
                         self.item("自己的想法 "+self.text,sid="quote"),self.item("自己创建的",sid="second")])
        self.assertEqual(self.keys(),{self.root,"kimi:running","agy:unrelated","agy:quote","agy:second"})
        bridge.preference(self.db,dict(engine="agy",session_id="running",pinned=True))
        self.assertIn("agy:running",self.keys(pinned_only=True))

    def test_summary_while_lead_waits_for_receipt(self):
        prompt=inflight.mark(self.db,self.lead,poly_context.wrap("results","主会话汇总"))
        self.raw.append(self.item(prompt,engine="codex",sid="summary"))
        self.assertEqual(self.keys(),{self.root})
        with self.db:self.db.execute("UPDATE jobs SET resolved_session_id='summary' WHERE id=?",(self.lead["id"],))
        self.raw[0]=self.item("已重新命名的汇总",engine="codex",sid="summary")
        self.assertEqual(self.keys(),{self.root})
        worker.finalize_job(self.db,self.lead["id"],"","done","summary","完整汇总","")
        self.assertEqual(self.keys(),{self.root})
        self.assertEqual(poly.member(self.db,"codex:summary")["root"],self.root)

    def test_legacy_requires_native_first_turn_and_timestamp(self):
        text=self.job["prompt"]
        self.raw.append(self.item(text))
        self.assertIn("agy:running",self.keys())
        path=self.folder/"brain/running/.system_generated/logs/transcript.jsonl"
        path.parent.mkdir(parents=True)
        def first(body,stamp,truncated=True):
            event=dict(type="USER_INPUT",content="<USER_REQUEST>\n"+body+"\n</USER_REQUEST>",created_at=stamp,
                       truncated_fields=["content"] if truncated else [])
            path.write_text(json.dumps(event)+"\n")
        short=text[:500]+"…"+text[-500:]
        first(short,"2023-01-01T10:00:00Z")
        self.assertIn("agy:running",self.keys())
        first(short+"另一条",hs.now_iso())
        self.assertIn("agy:running",self.keys())
        first(short,hs.now_iso(),False)
        self.assertIn("agy:running",self.keys())
        first(short,hs.now_iso())
        self.assertEqual(self.keys(),{self.root})
        first(text,hs.now_iso(),False)
        self.assertEqual(self.keys(),{self.root})

    def test_explicit_branch_and_resumed_conversations_are_never_tagged(self):
        self.assertEqual(inflight.mark(self.db,dict(self.job,session_id='old'),self.job["prompt"]),self.job["prompt"])
        self.assertEqual(inflight.mark(self.db,self.job,"normal user question"),"normal user question")
        with self.db:self.db.execute("UPDATE studio_runs SET kind='branch' WHERE id=?",(self.run['id'],))
        self.assertEqual(inflight.mark(self.db,self.job,self.job["prompt"]),self.job["prompt"])

    def test_kimi_empty_title_before_first_turn(self):
        with self.db:self.db.execute("UPDATE jobs SET engine='kimi' WHERE id=?",(self.jid,))
        sid="session_"+str(uuid.uuid4())
        folder=self.folder/sid
        path=folder/"agents/main/wire.jsonl"
        path.parent.mkdir(parents=True)
        (folder/"state.json").write_text("{}")
        self.raw.append(dict(self.item("",engine="kimi",sid=sid),title=sid[:16],store="kimi-code",session_dir=str(folder)))
        def write_first(text):
            path.write_text(json.dumps(dict(type="turn.prompt",input=[dict(type="text",text=text)])))
        with mock.patch.object(inflight.time,"sleep",side_effect=lambda _:write_first(self.text)):
            self.assertEqual(self.keys(),{self.root})
        write_first("普通新会话")
        self.assertEqual(self.keys(),{self.root,"kimi:"+sid})
        path.unlink()
        with mock.patch.object(inflight.time,"monotonic",side_effect=[0,1]):
            self.assertIsNone(inflight.first_kimi(self.raw[0],.01))
        self.assertFalse(self.db.execute("SELECT resolved_session_id FROM jobs WHERE id=?",(self.jid,)).fetchone()[0])

    def test_final_receipt_during_refresh(self):
        self.raw.append(self.item(self.text))
        def transition(*args):
            with self.db:self.db.execute("UPDATE jobs SET resolved_session_id='running',status='done' WHERE id=?",(self.jid,))
            return {}
        with mock.patch.object(studio,"execution_links",side_effect=transition):
            self.assertEqual(self.keys(),{self.root})
        self.assertEqual(self.keys(),{self.root})

    def test_deleted_native_kimi_index_does_not_reappear(self):
        home=self.folder/"kimi"
        sid="session_"+str(uuid.uuid4())
        folder=home/"sessions/wd_project"/sid
        folder.mkdir(parents=True)
        item=dict(self.item("",engine="kimi",sid=sid),title=sid[:16],store="kimi-code",session_dir=str(folder),
                  cwd=str(self.folder/"old-project"))
        self.raw.append(item)
        key="kimi:"+sid
        with mock.patch.object(hs.ar,"KIMI_HOME",home),mock.patch.object(inflight,"snapshot",return_value=[]):
            self.assertIn(key,self.keys())
            folder.rmdir()
            self.assertNotIn(key,self.keys())
            self.assertNotIn(key,[s["key"] for s in self.dashboard()["targets"]])
            self.assertTrue(inflight.stale_kimi(item))
            self.assertFalse(inflight.stale_kimi(dict(item,title="原会话")))
            self.assertFalse(inflight.stale_kimi(dict(item,session_dir=str(self.folder/sid))))
            bridge.preference(self.db,dict(engine="kimi",session_id=sid,pinned=True))
            self.assertIn(key,self.keys())
            folder.parent.rmdir()
            (home/"sessions").rmdir()
            self.assertFalse(inflight.stale_kimi(item))
