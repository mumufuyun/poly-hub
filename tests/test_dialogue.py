"""Isolated conversation and document authorization regressions."""
from __future__ import annotations
import sys,json,tempfile
from pathlib import Path
from unittest import TestCase,mock
sys.path.insert(0,str(Path(__file__).resolve().parents[1]/"server"))
import bridge,worker,dialogue,room_docs as docs,poly,poly_context,hub_store as hs

class Rooms(TestCase):
    def setUp(self):
        folder=tempfile.TemporaryDirectory();self.addCleanup(folder.cleanup)
        self.folder=folder.name;self.db=hs.open_db(self.folder);self.addCleanup(self.db.close)
        p=mock.patch.object(bridge,"launch",side_effect=lambda db,d,jid,cwd:dict(ok=True,job=dict(db.execute("SELECT * FROM jobs WHERE id=?",(jid,)).fetchone())))
        self.launch=p.start();self.addCleanup(p.stop)
        self.account={"account":"Test","identity":"profile1"}
        p=mock.patch.object(docs,"account",return_value=self.account)
        self.identity=p.start();self.addCleanup(p.stop)
        self.url="https://sample.feishu.cn/docx/ExampleDoc123456"
    def start(self,prompt="咨询"):
        a=bridge.cmd_dispatch(self.db,self.folder,dict(prompt=prompt,engine="codex",project_id="unassigned",cwd=self.folder))
        self.root=a["root"];self.j=a["job"]["id"]
        self.scope=dict(lead=self.j,job=self.j,root=self.root,engine="codex",step=0)
        return a
    def action(self,action,db=None,**args):
        return bridge.cmd_dispatch(db or self.db,self.folder,dict(engine="poly",prompt="",session_id=json.dumps(dict(action=action,root=self.root,**args))))
    def pause(self,kind="ask",sid="thread1"):
        with self.db:self.db.execute("UPDATE jobs SET status='running' WHERE id=?",(self.j,))
        dialogue.wait_for(self.db,self.scope,sid,kind,dict(question="统计周期？",post_model=True))
        return self.pending()["id"]
    def pending(self):
        return dialogue.cards(self.db,self.root,True)[0]
    def done(self):
        with self.db:self.db.execute("UPDATE jobs SET status='running' WHERE id=?",(self.j,))
        worker.finalize_job(self.db,self.j,"","done","thread1","回复","",self.folder)
    def legacy_material(self,sid=""):
        with self.db:self.db.execute("UPDATE jobs SET status='running' WHERE id=?",(self.j,))
        dialogue.wait_for(self.db,self.scope,sid,"material",dict(question="旧版本的材料问题"))
        return self.pending()["id"]
    def simulate(self,out,rc=0,prefetch=None):
        # A real, isolated subprocess stands in for the Codex CLI. Never use a live provider.
        root=Path(self.folder)
        fake=root/"fake"
        fake.write_text("#!"+sys.executable+"\n"+"""import json,sys
from pathlib import Path
p=Path(__file__).parent
args=sys.argv[1:]
(p/'args').write_text(json.dumps(args))
Path(args[args.index('-o')+1]).write_text((p/'answer').read_text())
print(json.dumps({'type':'thread.started','thread_id':'local-abc'}))
sys.exit("""+str(rc)+")")
        fake.chmod(0o700)
        (root/"answer").write_text(out)
        if prefetch is None: prefetch=[]
        with mock.patch.object(worker.ar,"find_bin",return_value=str(fake)),              mock.patch.object(docs,"cli",side_effect=AssertionError("unexpected service call")),              mock.patch.object(worker.room_docs,"prefetch",return_value=prefetch):
            code=worker.run_job(self.folder,self.j)
        self.assertEqual(code,0 if not rc else 1)
        return json.loads((root/"args").read_text())
    def proposal(self):
        return dict(action="新建文档",target="示例目录",details="只写入本次摘要，不分享")
    def propose(self):
        self.start("分析这周的报表")
        self.simulate("HUB_CONFIRM:"+dialogue.pack(self.proposal()))
        pending=self.pending()
        self.assertEqual(pending["kind"],"confirm")
        self.assertEqual(pending["target"],"示例目录")
        self.assertTrue(pending["ready"])
        return pending["id"]
    def test_room_and_single_child(self):
        a=self.start()
        self.assertTrue(poly.virtual(self.root));self.assertEqual(a["room"]["members"],[])
        cid=a["room"]["conversation_id"];self.assertEqual(len(cid),32)
        self.done()
        with mock.patch.object(poly,"snapshot",return_value=None):
            m=poly.detail(bridge,self.db,dict(root=self.root))["poly"]
        self.assertEqual(m["conversation_id"],cid)
        self.assertEqual(m["owner"],"codex:thread1")
        self.assertEqual(m["missing"],["codex:thread1"])
        self.assertEqual(m["events"][0]["reply"],"回复")
    def test_old_native_history_explicit(self):
        self.root="codex:abc"
        source=dict(engine="codex",title="原生",project_id="unassigned",cwd=self.folder)
        with mock.patch.object(poly,"snapshot",return_value=(source,[["一","甲"],["二","乙"]])),mock.patch.object(bridge,"enrich_sessions",return_value=[source]):
            r=self.action("attach",project="unassigned",count=1)
            with self.assertRaises(ValueError):self.action("attach",project="unassigned",count=1)
            self.assertEqual(poly.detail(bridge,self.db,r)["poly"]["events"][0]["prompt"],"二")
            self.assertEqual(self.db.execute("SELECT count(*) FROM poly_events").fetchone()[0],1)
    def test_native_group_preference_never_creates_a_job(self):
        self.root=""
        def fold(key,on):
            return self.action("native-fold",group=key,open=on)
        self.assertTrue(fold("@native",True)["ok"])
        fold("@native/codex",True)
        fold("@native/kimi",True)
        fold("@native/kimi",False)
        pid=self.db.execute("SELECT id FROM projects WHERE hidden=0 LIMIT 1").fetchone()[0]
        fold("@native/project/"+pid,True)
        fold("@native/project/unassigned",True)
        for group,on in [("@native/project/missing",True),("@native/project/",True),(None,True),("@native/wrong",True),("unassigned",True),("@native/codex","True")]:
            with self.assertRaises(ValueError):fold(group,on)
        from types import SimpleNamespace
        q=hs.open_db(self.folder)
        try:
            with mock.patch.object(bridge,"fetch_all_sessions",return_value=([],{})),mock.patch.object(bridge,"probe_engines",return_value={}):
                r=bridge.cmd_dashboard(q,SimpleNamespace(project_id="all",compact=True,engine="all",query="",limit=100))
                self.assertEqual(set(r["native_expanded"]),{"@native","@native/codex","@native/project/"+pid,"@native/project/unassigned"})
                self.assertEqual(r["jobs"],[])
        finally:q.close()
    def test_mac_temp_project_alias_preserves_path(self):
        with mock.patch.object(sys,"platform","darwin"):
            source=dict(engine="codex",id="temp",title="sample",cwd="/private/var/folders/qa/project")
            project=dict(id="qa",cwds=["/var/folders/qa"],agy_projects=[],codex_projects=[],keywords=[])
            self.assertEqual(bridge.classify_session(source,[project],{}),("qa",False))
            self.assertEqual(source["cwd"],"/private/var/folders/qa/project")
            self.assertEqual(bridge.classify_session(source,[project],{"codex:temp":{"project_id":"other","hidden":0}}),("other",False))
    def test_join_existing_room_keeps_owner_version_and_cursor(self):
        self.start();self.done()
        dest=self.root
        room=poly.room(self.db,dest)
        self.root="codex:other"
        source=dict(engine="codex",title="原生",project_id="unassigned",cwd=self.folder)
        options=dict(project="unassigned",count=1,room=dest,version=room["version"])
        with mock.patch.object(poly,"snapshot",return_value=(source,[["旧","甲"],["新","乙"]])),mock.patch.object(bridge,"enrich_sessions",return_value=[source]):
            for kw in [dict(version=-1),dict(destination="gone")]:
                with self.assertRaises(ValueError):self.action("attach",**{**options,**kw})
            r=self.action("attach",**options)
            self.assertEqual((r["root"],r["room"]["owner"],r["room"]["version"]),(dest,room["owner"],room["version"]+1))
            self.assertEqual(poly.member(self.db,self.root)["root"],dest)
            self.assertEqual(self.db.execute("SELECT count(*) FROM poly_rooms").fetchone()[0],1)
            self.assertEqual([tuple(x) for x in self.db.execute("select kind,prompt from poly_events where native=?",(self.root,))],[("native","新")])
            with self.assertRaises(ValueError):self.action("attach",**options)
    def test_attach_into_new_project_private_history(self):
        self.root="codex:abc"
        source=dict(engine="codex",title="会话",project_id="unassigned",cwd=self.folder)
        with mock.patch.object(poly,"snapshot",return_value=(source,[["私有","文字"]])),mock.patch.object(bridge,"enrich_sessions",return_value=[source]),mock.patch.object(bridge,"load_projects",return_value=[dict(id="qa")]):
            r=self.action("attach",project="unassigned",destination="qa",count=0)
            room=poly.room(self.db,r["root"])
            self.assertEqual((room["project"],room["cwd"]),("qa",self.folder))
            self.assertEqual(poly.detail(bridge,self.db,r)["poly"]["events"],[])
    def test_attach_busy_existing_and_running_native_refused(self):
        self.start()
        root=self.root
        self.root="agy:other"
        source=dict(engine="agy",title="原生",project_id="unassigned",cwd=self.folder)
        with mock.patch.object(poly,"snapshot",return_value=(source,[])),mock.patch.object(bridge,"enrich_sessions",return_value=[source]):
            with self.assertRaises(ValueError):self.action("attach",project="unassigned",room=root,version=poly.room(self.db,root)["version"])
            source.update(live_state="running",is_active=True)
            with self.assertRaises(ValueError):self.action("attach",project="unassigned")
        self.assertIsNone(poly.member(self.db,self.root))
    def test_one_answer_survives_reopen(self):
        self.start();key=self.pause()
        with self.assertRaises(ValueError):self.action("allow",id=key)
        second=hs.open_db(self.folder)
        try:
            self.action("answer",db=second,id=key,answer="自然周")
            with self.assertRaises(ValueError):self.action("answer",id=key,answer="滚动七天")
        finally:second.close()
        self.assertEqual(self.launch.call_count,2)
        a=dialogue.answers(self.db,self.j)
        p=dialogue.prepare(self.db,self.scope,"不得重发的任务",a)
        self.assertNotIn("不得重发的任务",p)
        self.assertIn("自然周",p)
        self.done()
        self.assertEqual(poly.member(self.db,"codex:thread1")["root"],self.root)
    def test_preflight_existing_session_retains_original(self):
        self.start("核查昨晚的两篇报告")
        with self.db:self.db.execute("UPDATE jobs SET session_id='old' WHERE id=?",(self.j,))
        self.action("answer",id=self.legacy_material("old"),answer="原文摘录")
        text=dialogue.prepare(self.db,self.scope,"原始任务",dialogue.answers(self.db,self.j))
        self.assertIn("原始任务",text)
        self.assertIn("原文摘录",text)
    def test_pre_model_legacy_card_keeps_original_until_click(self):
        msg="把前面完整分析，建成飞书文档！！！"
        self.start(msg)
        with self.db:self.db.execute("UPDATE jobs SET status='running',worker_pid=NULL WHERE id=?",(self.j,))
        dialogue.wait_for(self.db,self.scope,"","material",dict(question="需要哪几篇原文？可从当前会话选择或在飞书查找。"))
        card=self.pending()
        self.assertEqual(card["kind"],"resume")
        self.assertNotIn("choices",card)
        self.assertTrue(card["ready"])
        for op in ("answer","confirm","allow","choose","lookup"):
            with self.assertRaises(ValueError):self.action(op,id=card["id"])
        self.assertEqual(self.launch.call_count,1)
        before=dict(self.db.execute("SELECT * FROM jobs WHERE id=?",(self.j,)).fetchone())
        self.action("resume",id=card["id"],answer="不要发原来的话",prompt="篡改")
        self.assertEqual(self.launch.call_count,2)
        after=self.db.execute("SELECT * FROM jobs WHERE id=?",(self.j,)).fetchone()
        for k in ("id","engine","prompt","session_id","cwd","model"):self.assertEqual(before[k],after[k])
        self.assertEqual(dialogue.answers(self.db,self.j),[])
        with self.assertRaises(ValueError):self.action("resume",id=card["id"])
        args=self.simulate("已交付")
        self.assertIn(msg,args[-1])
        self.assertNotIn("篡改",args[-1])
        self.assertFalse(dialogue.cards(self.db,self.root,True))
        self.identity.assert_not_called()

    def test_cannot_skip_a_genuine_question_with_identical_words(self):
        self.start()
        self.simulate('HUB_MATERIAL:{"question":"需要哪几篇原文？可从当前会话选择或在飞书查找。"}')
        card=self.pending()
        self.assertEqual(card["kind"],"material")
        with self.assertRaises(ValueError):self.action("resume",id=card["id"])
        self.assertEqual(self.launch.call_count,1)

    def test_stopped_preflight_is_click_only_and_preserves_the_old_event(self):
        from types import SimpleNamespace
        self.start("把前面完整分析，建成飞书文档！！！")
        with self.db:self.db.execute("UPDATE jobs SET status='running',worker_pid=NULL WHERE id=?",(self.j,))
        dialogue.wait_for(self.db,self.scope,"","material",dict(question=dialogue.LEGACY_QUESTION))
        bridge.cmd_cancel_job(self.db,SimpleNamespace(job_id=self.j))
        poly.settle(self.db)
        r=poly.detail(bridge,self.db,dict(root=self.root))["poly"]
        self.assertTrue(r["events"][-1]["can_continue"])
        self.assertFalse(r["requests"][0]["state"]=="open")
        self.assertEqual(self.launch.call_count,1)
        with self.assertRaises(ValueError):self.action("continue-stopped",job=self.j,version=r["version"]-1)
        a=self.action("continue-stopped",job=self.j,version=r["version"],prompt="无效覆盖")
        self.assertEqual(a["job"]["prompt"],"把前面完整分析，建成飞书文档！！！")
        self.assertNotEqual(a["job"]["id"],self.j)
        with self.assertRaises(ValueError):self.action("continue-stopped",job=self.j,version=r["version"])
        self.assertEqual(self.launch.call_count,2)
        self.assertEqual(self.db.execute("select status from jobs where id=?",(self.j,)).fetchone()[0],"cancelled")

    def test_policy_expiration_and_rejection(self):
        self.start();key=self.legacy_material()
        self.action("choose",id=key,links=self.url)
        key=self.pending()["id"]
        with self.db:self.db.execute("UPDATE poly_requests SET created=1 WHERE id=?",(key,))
        with mock.patch.object(docs,"fetch") as reader:
            with self.assertRaises(ValueError):self.action("answer",id=key,answer="同意")
            with self.assertRaises(ValueError):self.action("allow",id=key)
            self.action("deny",id=key)
            reader.assert_not_called()
        self.assertEqual(self.launch.call_count,1)
        self.assertFalse(poly.active(self.db,self.root))
    def test_old_read_can_finish_without_a_save(self):
        self.start();key=self.legacy_material()
        self.action("choose",id=key,links=self.url)
        item=dict(url=self.url,title="样例",token="ExampleDoc123456",text="测试",revision=5)
        with mock.patch.object(docs,"fetch",return_value=item):
            self.action("allow",id=self.pending()["id"])
        self.done()
        self.assertEqual(dialogue.assets(self.db,self.root)[0]["revision"],5)
        self.assertEqual(dialogue.cards(self.db,self.root,True),[])

    def test_explicit_feishu_url_prefers_host_material_before_native(self):
        prompt="读取问卷 "+self.url+"，只根据原文回答"
        self.start(prompt)
        item=dict(url=self.url,revision=4,title="问卷",token="ExampleDoc123456",text="第一题")
        args=self.simulate("已根据第一题回答",prefetch=[item])
        self.assertIn("Poly Hub 主机侧飞书材料",args[-1])
        self.assertIn("第一题",args[-1])
        self.assertNotIn("不要自行调用飞书",args[-1])

    def test_main_without_material_keeps_original_including_spacing(self):
        msg="  \n\t请保留格式，勿读取或分析链接 "+self.url+"  \n"
        self.start(msg)
        with mock.patch.object(worker,"host_feishu_material") as read:
            self.assertEqual(self.simulate("完成")[-1],msg)
            read.assert_not_called()

    def test_main_explicit_read_failure_does_not_add_local_errors(self):
        msg="读取 "+self.url
        self.start(msg)
        with mock.patch.object(worker,"host_feishu_material",return_value=([],"DNS failure")) as read:
            self.assertEqual(self.simulate("收到")[-1],msg)
            read.assert_called_once_with(msg)

    def test_direct_request_reaches_native_without_material_gate(self):
        prompt="核查昨晚的两篇报告，更新飞书文档 "+self.url+"，再给出一份飞书文档报告"
        self.start(prompt)
        args=self.simulate("已创建 "+self.url)
        self.assertIn(prompt,args[-1])
        self.assertNotIn("不要自行调用飞书",args[-1])
        self.assertNotIn("--sandbox",args)
        self.assertEqual(prompt,args[-1])
        self.assertNotIn("HUB_CONFIRM:",args[-1])
        self.assertEqual(dialogue.cards(self.db,self.root),[])
        self.assertIn(self.url,self.db.execute("select reply from poly_events where job=?",(self.j,)).fetchone()[0])
        self.identity.assert_not_called()

    def test_draft_requested_not_auto_saved(self):
        self.start("只给我看报告草稿，先不要创建飞书文档")
        args=self.simulate("这是一份草稿")
        self.assertIn("先不要创建",args[-1])
        self.assertEqual(dialogue.cards(self.db,self.root),[])
        self.identity.assert_not_called()
        with self.assertRaises(ValueError):self.action("draft",job=self.j,title="旧面板",draft="正文")
        self.assertFalse(hasattr(docs,"write"))

    def test_retired_legacy_requests_remain_readable_but_inert(self):
        self.start();self.done()
        with self.db:
            token=dialogue.make(self.db,**self.scope,sid="thread1",kind="write",body=dict(draft="仍可查看"))
        self.assertEqual(dialogue.cards(self.db,self.root,True),[])
        self.assertEqual(dialogue.cards(self.db,self.root)[0]["draft"],"仍可查看")
        for op in ("allow","confirm","answer"):
            with self.assertRaises(ValueError):self.action(op,id=token)
        self.identity.assert_not_called()

    def test_generic_material_is_supplied_to_same_native_worker(self):
        self.start("核查昨晚的两篇报告 "+self.url)
        self.simulate('HUB_MATERIAL:{"question":"还缺哪一份？"}')
        req=self.pending()
        self.assertTrue(req["references"])
        self.assertEqual(req["choices"][0]["url"],self.url)
        with self.assertRaises(ValueError):self.action("choose",id=req["id"],links=self.url)
        self.action("answer",id=req["id"],answer="资料在示例目录")
        args=self.simulate("已核对")
        self.assertIn("local-abc",args)
        self.assertNotIn("--sandbox",args)
        self.assertIn("资料在示例目录",args[-1])
        self.assertNotIn("核查昨晚",args[-1])
        self.identity.assert_not_called()

    def test_proposal_requires_user_click_scoped_once(self):
        token=self.propose()
        for op in ("allow","answer","choose"):
            with self.assertRaises(ValueError):self.action(op,id=token,answer="同意")
        self.assertEqual(self.launch.call_count,1)
        self.action("confirm",id=token,target="被替换目标",answer="附加操作")
        with self.assertRaises(ValueError):self.action("confirm",id=token)
        self.assertEqual(self.launch.call_count,2)
        args=self.simulate("已交付")
        self.assertIn("resume",args)
        self.assertIn("local-abc",args)
        self.assertIn(dialogue.pack(self.proposal()),args[-1])
        for text in ("被替换目标","附加操作","分析这周的报表"):
            self.assertNotIn(text,args[-1])
        self.assertEqual(dialogue.cards(self.db,self.root,True),[])
        self.identity.assert_not_called()

    def test_denied_proposal_not_resubmitted(self):
        key=self.propose()
        self.action("deny",id=key)
        with self.assertRaises(ValueError):self.action("confirm",id=key)
        self.assertEqual(self.launch.call_count,1)
        self.assertEqual(self.db.execute("select status from jobs where id=?",(self.j,)).fetchone()[0],"cancelled")
        self.assertFalse(poly.active(self.db,self.root))

    def test_native_denial_not_replaced_by_another_question(self):
        self.start("更新这篇飞书文档 "+self.url)
        self.simulate("HUB_BLOCKED: 飞书拒绝权限",rc=1)
        self.assertEqual(dialogue.cards(self.db,self.root),[])
        self.assertEqual(self.launch.call_count,1)

    def test_malformed_proposals_are_not_approvals(self):
        for data in (dict(action="发送"),dict(self.proposal(),allow=True),dict(self.proposal(),details=""),dict(self.proposal(),target="a"*48001)):
            with self.assertRaises(ValueError):dialogue.decode("HUB_CONFIRM:"+dialogue.pack(data))
        text="```json\nHUB_CONFIRM:"+dialogue.pack(self.proposal())+"\n```"
        self.assertTrue(dialogue.is_control(text))
        self.assertEqual(dialogue.decode(text)[0],"confirm")
        self.assertIsNone(dialogue.decode("原文中有 "+text))
    def test_deepseek_native_approval_inherited(self):
        with mock.patch.object(worker.ar,"find_bin",return_value="/fake/dsh"):
            cmd,err=worker.build_command("deepseek","任务","",Path(self.folder),"","","",Path("unused"))
        self.assertIsNone(err)
        self.assertNotIn("--approval-policy",cmd)
        self.assertNotIn("--permission-mode",cmd)
    def test_ignore_hidden_native_content(self):
        self.start();self.done()
        with self.db:poly.append_native(self.db,self.root,"codex:thread1",[("补充",self.url)])
        seq=self.db.execute("SELECT max(seq) FROM poly_events").fetchone()[0]
        self.action("exclude",seqs=[seq],exclude=True,version=1)
        self.assertTrue(dialogue.assets(self.db,self.root)[0]["excluded"])
        self.assertNotIn(self.url,str(poly_context.pending(self.db,self.root,"",seq)))
        self.assertEqual(poly.assets_for_send(self.db,self.root,seq),[])
    def test_request_is_never_a_permission(self):
        self.assertIsNone(dialogue.decode('HUB_WRITE:{"url":"test"}'))
        self.assertEqual(dialogue.decode('HUB_ASK:{"question":"为什么","allow":true}')[1]["question"],"为什么")
        self.assertEqual(docs.links("https://feishu.cn.bad.cn/docx/ExampleDoc12345"),[])
