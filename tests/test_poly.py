"""Disposable adapters exercise the actual store, queue, worker receipts and conversation reader."""
from pathlib import Path
import unittest, sys, tempfile
from unittest.mock import patch
from contextlib import ExitStack
sys.path.insert(0,str(Path(__file__).resolve().parents[1]/"server"))
import bridge, worker, hub_store as hs, poly, poly_context as context, transcript


class Shared(unittest.TestCase):
    def setUp(self):
        stack=self.stack=ExitStack()
        self.addCleanup(stack.close)
        self.tmp=stack.enter_context(tempfile.TemporaryDirectory())
        self.db=hs.open_db(self.tmp)
        stack.callback(self.db.close)
        self.root="codex:first"
        self.text={self.root:[("旧决定","提出保留验收"),("删除验收","已移除")]}
        self.project="inbox"
        def native(engine,sid,conn):
            if engine+":"+sid not in self.text:return None
            return dict(engine=engine,id=sid,cwd=self.tmp,title="工作 A",updated=hs.now_iso(),store=engine)
        stack.enter_context(patch.object(bridge,"exact_session",native))
        stack.enter_context(patch.object(bridge,"enrich_sessions",lambda conn,raw,*a:[dict(raw[0],project_id=self.project)]))
        stack.enter_context(patch.object(transcript,"read_page",lambda s,n:([dict(role=r,text=p[i]) for p in self.text[s["engine"]+":"+s["id"]]
            for i,r in enumerate(["user","assistant"])],None,[],{})))
        def launch(db,path,jid,cwd):
            return dict(ok=True,job=hs.row_to_job(db.execute("select * from jobs where id=?",(jid,)).fetchone()))
        stack.enter_context(patch.object(bridge,"launch",launch))
        self.count=0
    def say(self,engine="agy",dest="",kind="say",text="继续",version=None,include=True):
        v=self.count if version is None else version
        try:
            j=poly.send(bridge,self.db,self.tmp,dict(root=self.root,version=v,project_id=self.project,
                engine=engine,target=dest,kind=kind,prompt=text,include=include))["job"]
        except Exception:
            self.db.rollback()
            raise
        self.count+=1
        return j
    def finish(self,j,sid="second",result="已调整",fail=False):
        key=j["engine"]+":"+sid
        sent=context.for_worker(self.db,j)
        worker.finalize_job(self.db,j["id"],"","failed" if fail else "done",sid,result if not fail else "","失败" if fail else "")
        if not fail:self.text.setdefault(key,[]).append((sent,result))
        return sent
    def read(self):
        return poly.detail(bridge,self.db,dict(root=self.root))["poly"]

    def test_poll_revision_includes_notes_progress_and_native_changes(self):
        self.finish(self.say())
        params=dict(root=self.root,limit=36)
        def get(**kwargs):
            return poly.detail(bridge,self.db,{**params,**kwargs})
        first=get()
        params["known_revision"]=first["revision"]
        same=get()
        self.assertEqual(same,dict(ok=True,root=self.root,unchanged=True,revision=first["revision"]))
        self.assertNotIn("poly",same)
        self.assertIn("poly",get(limit=72))
        # A child can finish without changing the send version.
        import mentions
        with patch.object(mentions,"progress",return_value={"phase":"working","steps":[]}):
            partial=get()
        self.assertEqual(first["poly"]["version"],partial["poly"]["version"])
        self.assertNotEqual(partial["revision"],first["revision"])
        with self.db:
            self.db.execute("UPDATE poly_members SET label='新名称' WHERE native=?",(self.root,))
        renamed=get()
        self.assertEqual(renamed["poly"]["members"][0]["label"],"新名称")
        params["known_revision"]=renamed["revision"]
        self.text[self.root].append(("补一项","已补充"))
        latest=get()
        self.assertEqual(latest["poly"]["events"][-1]["reply"],"已补充")
        params["known_revision"]=latest["revision"]
        with self.db:
            self.db.execute("INSERT OR REPLACE INTO session_overrides(session_key,project_id,hidden,updated_at) VALUES(?,?,1,'')",(self.root,self.project))
        with self.assertRaisesRegex(ValueError,"隐藏"):
            get()

    def test_linked_native_skips_unread_history_then_main_gets_delta_once(self):
        self.finish(self.say(),result="待同步到原助手")
        self.read()
        raw="  \n\t读取 https://example.feishu.cn/docx/onlyFixture1234  \n"
        j=self.say("codex",self.root,"native",raw,include=True)
        self.assertEqual(j["prompt"],raw)
        self.assertIsNone(self.db.execute("SELECT 1 FROM poly_inputs WHERE job=?",(j["id"],)).fetchone())
        self.assertEqual(self.finish(j,"first",result="原生回复"),raw)
        detail=self.read()
        self.assertEqual(len(detail["events"]),4)
        self.assertEqual(detail["owner"],"agy:second")
        sent=self.finish(self.say("codex",self.root,text="继续主线"),"first")
        self.assertEqual(sent.count("待同步到原助手"),1)
        self.assertNotIn("原生回复",sent)
        self.read()
        self.assertEqual(self.finish(self.say("codex",self.root,text=raw),"first"),raw)

    def test_four_harness_command_arguments_on_native_continuation(self):
        raw="  \n\t读取 https://example.feishu.cn/docx/onlyFixture1234  \n--more\n "
        for engine in ("codex","agy","kimi","deepseek"):
            with self.subTest(engine=engine):
                sid="original-"+engine
                self.text[engine+":"+sid]=[]
                res=bridge.cmd_dispatch(self.db,self.tmp,dict(engine=engine,session_id=sid,
                    project_id=self.project,cwd=self.tmp,prompt=raw))
                self.assertTrue(res["ok"],str(res))
                j=res["job"]
                self.assertEqual(j["prompt"],raw)
                args=[]
                original=worker.build_command
                def capture(**kw):
                    cmd,error=original(**kw)
                    self.assertIsNone(error)
                    if engine in ("kimi","deepseek"):
                        # ACP sends the prompt and session ID over the protocol, not argv.
                        arguments=["acp"] if engine=="kimi" else ["--profile","acp"]
                        self.assertEqual(cmd,["/no/real/cli",*arguments])
                        self.assertEqual(kw["prompt"],raw)
                        self.assertEqual(kw["session_id"],sid)
                    args.extend(cmd)
                    return [],"end test before launching CLI"
                with patch.object(worker.ar,"find_session_by_ref",return_value=[]), \
                     patch.object(worker.ar,"find_bin",return_value="/no/real/cli"), \
                     patch.object(worker,"host_feishu_material") as prefetch, \
                     patch.object(worker,"build_command",side_effect=capture):
                    self.assertEqual(worker.run_job(self.tmp,j["id"]),1)
                if engine in ("kimi","deepseek"):
                    self.assertNotIn(raw,args)
                    self.assertNotIn(sid,args)
                else:
                    self.assertEqual(args.count(raw),1)
                    self.assertIn(sid,args)
                prefetch.assert_not_called()

    def test_saved_note_delta_is_delivered_only_after_success_and_never_on_native(self):
        self.finish(self.say())
        self.read()
        def note(content):
            with self.db:
                self.db.execute("UPDATE studio_notes SET active=0")
                if content:
                    self.db.execute("INSERT INTO studio_notes(root,project,category,content,source,created) VALUES(?,?,?,?,?,?)",
                        (self.root,self.project,"要求",content,"",hs.now_iso()))
        def deliver(kind="say",fail=False,include=True):
            job=self.say("agy","agy:second",kind,"下一步",include=include)
            text=worker.studio.prepare_prompt(self.db,job,context.for_worker(self.db,job))
            self.finish(job,fail=fail)
            self.read()
            return text
        note("按日列出")
        self.assertEqual(deliver("native"),"下一步")
        self.assertEqual(deliver(include=False),"下一步")
        self.assertIn("按日列出",deliver(fail=True))
        self.assertIn("按日列出",deliver())
        self.assertEqual(deliver(),"下一步")
        note("改按月列出")
        self.assertIn("改按月列出",deliver())
        self.assertEqual(deliver(),"下一步")
        note(None)
        self.assertIn("停用",deliver())
        self.assertEqual(deliver(),"下一步")

    def test_mixed(self):
        j=self.say()
        self.assertIn("删除验收",self.finish(j))
        self.assertEqual(self.read()["owner"],"agy:second")
        self.assertEqual(len(self.read()["events"]),3)
        self.text["agy:second"].extend([("变更"+str(n),"已完成"+str(n)) for n in range(3)])
        self.assertEqual(len(self.read()["events"]),6)
        self.assertEqual(len(self.read()["events"]),6)
        j=self.say("codex",self.root,text="重新检查")
        sent=self.finish(j,"first")
        self.assertNotIn("旧决定",sent)
        self.assertIn("变更2",sent)
        self.assertEqual(self.read()["owner"],self.root)
        j=self.say("agy","agy:second","call","临时核对")
        sent=self.finish(j,result="仅一次返回")
        self.assertIn("重新检查",sent)
        self.assertNotIn("变更1",sent)
        self.assertEqual(self.read()["owner"],self.root)
        self.assertEqual(len(self.read()["events"]),8)
        j=self.say("codex",self.root,text="继续推进")
        sent=self.finish(j,"first")
        self.assertIn("仅一次返回",sent);self.assertNotIn("变更1",sent)
        self.assertEqual(self.db.execute("select count(*) from tasks").fetchone()[0],0)
        self.assertEqual(len(self.read()["members"]),2)
    def test_native_and_failed(self):
        self.finish(self.say())
        self.read()
        self.finish(self.say("codex",self.root,"native","补充细节",include=False),"first")
        r=self.read()
        self.assertEqual(r["owner"],"agy:second")
        self.assertEqual(r["events"][-1]["kind"],"native")
        self.finish(self.say("agy","agy:second"),fail=True)
        self.assertEqual(self.read()["events"][-1]["status"],"failed")
        sent=self.finish(self.say("agy","agy:second",text="重试"))
        self.assertIn("补充细节",sent)
        self.assertNotIn("失败",sent)
    def test_concurrent(self):
        j=self.say()
        with self.assertRaises(ValueError):self.say(version=0)
        k=self.say("codex",self.root,text="先做另一件事")
        busy=poly.send(bridge,self.db,self.tmp,dict(root=self.root,version=2,project_id=self.project,
            engine="codex",target=self.root,kind="say",prompt="下一轮"))
        self.assertTrue(busy["busy"])
        self.finish(k,"first","先返回")
        self.finish(j)
        self.assertEqual(self.read()["owner"],self.root)
        self.assertEqual([e["reply"] for e in self.read()["events"][-2:]],["已调整","先返回"])
        with self.assertRaises(ValueError):self.say(version=0)
        self.root="agy:second"
        with self.assertRaises(ValueError):self.say("codex")
        self.assertEqual(self.db.execute("select count(*) from jobs").fetchone()[0],2)
    def test_linked(self):
        dest="agy:known";self.text[dest]=[("旧会话隐私","仅本人")]
        with patch.object(bridge,"target_session",return_value=self.tmp):
            self.finish(self.say(dest=dest),"known")
        self.assertNotIn("旧会话隐私",str(self.read()))
        self.text[dest].append(("新对话","允许同步"))
        self.assertIn("允许同步",str(self.read()))
        self.assertNotIn("旧会话隐私",self.finish(self.say("codex",self.root),"first"))
    def test_no_neon_on_short_turn_and_empty_receipt(self):
        with patch.object(context,"neon",side_effect=AssertionError):
            self.assertEqual(self.finish(self.say(include=False)),"继续")
            self.assertIn("删除验收",self.finish(self.say("agy","agy:second",text="继续二")))
    def test_neon_cache_and_fallback(self):
        rows=[dict(seq=i,engine="agy",kind="say",prompt="确认"+str(i),reply="内容"*2200) for i in range(4)]
        with patch.object(context,"neon",return_value="归纳目标") as model:
            a,mode=context.render(self.db,self.root,rows,True)
            self.assertIn("确认3",a);self.assertIn("归纳目标",a)
            self.assertEqual(mode,"neon")
            self.assertEqual(context.render(self.db,self.root,rows,True)[1],"cached")
            self.assertEqual(model.call_count,1)
        with patch.object(context,"neon",side_effect=OSError):
            b,method=context.render(self.db,"another",rows,True)
            self.assertEqual(method,"compact");self.assertIn("确认3",b)
    def test_native_picker_availability_keeps_history(self):
        self.finish(self.say("codex"))
        other="codex:second"
        raw=[dict(engine="codex",id=k.split(":")[1],key=k,updated=hs.now_iso(),
                  updated_epoch=0,live_state="running" if k==other else "idle") for k in (self.root,other)]
        tree=poly.decorate(self.db,raw)
        self.assertEqual(tree[0]["busy_natives"],[other])
        self.assertEqual(len(tree[0]["poly"]["members"]),2)
        before=self.read()
        original=bridge.exact_session
        with patch.object(bridge,"exact_session",lambda e,i,c:dict(original(e,i,c),archived=i=="second")):
            archived=self.read()
        self.assertEqual([m["key"] for m in archived["members"] if m.get("unavailable")],[other])
        self.assertEqual(archived["events"],before["events"])
        self.assertEqual(self.read()["members"],before["members"])
        del self.text[other]
        self.assertIn(other,self.read()["missing"])

    def test_continuation_modes_are_explicit_and_unambiguous(self):
        self.finish(self.say())
        self.assertEqual(poly._continuation_target(self.db,self.root,"agy","","auto"),("agy:second","auto"))
        self.assertEqual(poly._continuation_target(self.db,self.root,"agy","","reuse"),("agy:second","reuse"))
        self.assertEqual(poly._continuation_target(self.db,self.root,"agy","","new"),("","new"))

        # A second native session for the same assistant makes automatic
        # reuse ambiguous. The caller must choose a target explicitly.
        with self.db:
            self.db.execute("INSERT INTO poly_members(native,root,label,linked,cursor) VALUES(?,?,?,?,?)",
                            ("agy:third",self.root,"另一个会话",1,"[]"))
        with self.assertRaisesRegex(ValueError,"多条原生会话"):
            poly._continuation_target(self.db,self.root,"agy","","reuse")
        self.assertEqual(poly._continuation_target(self.db,self.root,"agy","agy:second","auto"),("agy:second","auto"))
        with self.assertRaisesRegex(ValueError,"新建模式"):
            poly._continuation_target(self.db,self.root,"agy","agy:second","new")

    def test_root_hidden_and_dedup(self):
        self.finish(self.say())
        def slot(k):
            return dict(key=k,engine=k.split(":")[0],id=k.split(":")[1],updated=hs.now_iso(),updated_epoch=0)
        tree=poly.decorate(self.db,[slot(self.root),slot("agy:second")])
        self.assertEqual([s["key"] for s in tree],[self.root])
        self.assertEqual(len(tree[0]["poly"]["members"]),2)
        self.text["agy:second"]+=[("同名问题","同名答案")]*2
        self.assertEqual(len(self.read()["events"]),5)
        self.assertEqual(len(self.read()["events"]),5)

    def test_shared_workflow_links_survive_switch_without_sharing_instructions(self):
        import json
        self.finish(self.say())
        steps=[dict(role="plan",engine="agy",resume=-1,instruction="private-note"),dict(role="execute",engine="codex",resume=-1)]
        with self.db:
            self.db.execute("""INSERT INTO tasks(id,project_id,title,prompt,engine,status,session_id,workflow_json,created_at,updated_at)
                VALUES ('flow',?,'Review','private-prompt','agy','running','second',?,?,?)""",
                (self.project,json.dumps(steps),hs.now_iso(),hs.now_iso()))
        routes=self.read()["task_links"]
        self.assertEqual(len(routes),1)
        self.assertEqual(routes[0]["route"]["primary"],"agy:second")
        self.assertNotIn("private-",str(routes))
        self.assertNotIn("private-",self.finish(self.say("codex",self.root),"first"))
