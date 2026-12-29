"""Regression tests for native defaults, permissions, result semantics and context."""
from pathlib import Path
import json,sys,tempfile,threading,time
from unittest import TestCase,mock
sys.path.insert(0,str(Path(__file__).resolve().parents[1]/"server"))
import codex_rpc, codex_native, live_input, worker, poly, hub_store, dialogue, dispatch_events, workflow, mentions, mention_routes, room_docs

class Capabilities(TestCase):
    def setUp(self):
        d=tempfile.TemporaryDirectory()
        self.addCleanup(d.cleanup)
        self.dir=Path(d.name)
        self.db=hub_store.open_db(d.name)
        self.addCleanup(self.db.close)
        with self.db:
            self.db.execute("INSERT INTO jobs(id,engine,session_id,cwd,prompt,status,created_at) VALUES ('j','codex','test',?,'a','running',?)",
                (d.name,hub_store.now_iso()))
    def command(self,engine,mode="execute",text="/review",sid=""):
        with mock.patch.object(worker.ar,"find_bin",return_value=engine):
            cmd,err=worker.build_command(engine,text,sid,self.dir,"","","",self.dir/"last",agy_mode=mode)
        self.assertFalse(err)
        return cmd
    def test_public_reasoning_summary_never_reads_raw_thought(self):
        self.assertEqual(codex_rpc.public_reasoning_summary({
            "type":"reasoning",
            "summary":[{"text":"先核对数据来源"},{"text":"再验证结论"}],
            "text":"这是不应读取的原始推理"}), "先核对数据来源\n再验证结论")
        self.assertEqual(codex_rpc.public_reasoning_summary({
            "type":"reasoning", "text":"只有原始推理，没有公开摘要"}), "")

    def test_defaults_do_not_replace_native_configuration(self):
        for engine in ('codex','agy','kimi','deepseek'):
            for sid in ("","history"):
                cmd=self.command(engine,sid=sid)
                self.assertFalse(set(cmd)&{"--sandbox","--mode","--agent-file","--disable-slash-commands",
                  "--approval-policy","--permission-mode","-m","--model","-c","--auto","-y"})
        self.assertEqual(["deepseek","--profile","acp"],self.command("deepseek"))
        self.assertEqual(["kimi","acp"],self.command("kimi"))
    def test_typed_stream(self):
        s=dispatch_events.DeepSeekStream("")
        for event in [dict(type="session",sessionId="session-abc"),dict(type="thinking",text="private"),
                      dict(type="tool_result",text="internal"),dict(type="final",sessionId="session-abc",
                          reason=dict(kind="completed"),text="answer")]:
            s.feed(json.dumps(event))
        self.assertEqual(s.result(0),(True,"session-abc","answer",""))
        s.feed(json.dumps(dict(type="session",sessionId="session-def")))
        self.assertFalse(s.result(0)[0])
    def test_partial_deepseek_run_cannot_succeed(self):
        s=dispatch_events.DeepSeekStream("session-test")
        s.feed('{"type":"text","text":"partial"}')
        self.assertFalse(s.result(0)[0])
    def test_negative_and_normal_reply(self):
        for text in ["**飞书文档暂未创建成功。**","HUB_BLOCKED: Cannot read","本次未执行。","文件上传失败。"]:
            self.assertTrue(dispatch_events.blocked(text),text)
        for text in ["以下是权限不足的排查方法","重试后已完成","之前创建失败，最终已成功","已按要求完成测试"]:
            self.assertFalse(dispatch_events.blocked(text),text)
    def test_binding_tags_and_language(self):
        for prompt in ["@Codex 解释新建会话按钮","@Codex 不要独立验证","@Codex 复用和新建会话有什么区别？"]:
            self.assertEqual(mention_routes.instructions(prompt,mentions.MARKS),[""])
        self.assertEqual(mention_routes.instructions("@Codex[新建] test @Codex[续用] test",mentions.MARKS),["new","reuse"])
    def test_context_labels_do_not_select_tooling(self):
        for access in ("context","edit","read","native"):
            msg=mentions.delegate_prompt({"prompt":"修复并验证"},
                  {"steps":[{"access":access,"task":"修复并验证","after":[]}],"shared":{},"seats":[{"engine":"agy"}]},1,{})
            self.assertNotIn("不要调用终端",msg)
            self.assertNotIn("不得自行调用其他助手",msg)
    def test_material_remains_visible(self):
        link="https://example.invalid/guide"
        text="a"*3000+" "+link+" /tmp/source.md "+"z"*3000
        out=workflow.compact(text,1800)
        self.assertLessEqual(len(out),1800)
        self.assertIn(link,out)
        self.assertIn("/tmp/source.md",out)
    def test_role_evidence_required(self):
        for text in ["数据吻合\n**HUB_CHECK: PASS**","全部三项符合\n验证结论：通过","2 checks\nhub_check: pass"]:
            self.assertFalse(workflow.check("verify",text))
        for text in ["HUB_CHECK: PASS","误差\n验证结论：未通过","通过","标记冲突\nHUB_CHECK: FAIL\n验证结论：通过"]:
            self.assertTrue(workflow.check("verify",text))
    def test_large_confirm_is_not_truncated(self):
        payload=dict(action="更新",target="示例",details="文"*5000)
        self.assertEqual(dialogue.decode('HUB_CONFIRM:'+json.dumps(payload))[1]['details'],payload["details"])
        self.assertNotIn("手动保存",dialogue.STEP_GUIDE)
    def test_live_reply_no_stale_token_or_duplicate(self):
        results=[]
        def work():
            db=hub_store.open_db(self.dir)
            try:results.append(live_input.ask(db,"j","核对范围",kind="ask",timeout=5))
            finally:db.close()
        t=threading.Thread(target=work)
        t.start()
        for _ in range(100):
            rows=live_input.pending(self.db)
            if rows:break
            time.sleep(.02)
        self.assertEqual(len(rows),1)
        req=dict(choice="yes",text="测试",token=rows[0]["token"],job="j")
        with self.assertRaises(ValueError):live_input.answer(self.db,dict(req,token="invalid"))
        live_input.answer(self.db,req)
        with self.assertRaises(ValueError):live_input.answer(self.db,req)
        t.join(6)
        self.assertEqual(results,["测试"])
        self.assertFalse(live_input.pending(self.db))
    def test_rpc_user_decision_is_bound_to_a_single_turn(self):
        x=object.__new__(codex_rpc.Session)
        x.sid='s';x.turn='t';x.db=self.db;x.jid='j';x.denied=False;x.items={}
        params=dict(threadId='s',turnId='t',command='pwd',cwd=str(self.dir))
        with mock.patch.object(codex_rpc,"ask",return_value=True) as ask:
            with self.assertRaises(codex_native.NativeError):x.request('item/commandExecution/requestApproval',dict(params,turnId="old"))
            ask.assert_not_called()
            self.assertEqual(x.request('item/commandExecution/requestApproval',params),{'decision':'accept'})
            ask.return_value=False
            self.assertEqual(x.request('item/commandExecution/requestApproval',params),{'decision':'decline'})
            self.assertTrue(x.denied)
    def test_unscoped_native_approval_never_prompted(self):
        x=object.__new__(codex_rpc.Session)
        x.sid='s';x.turn='t';x.db=self.db;x.jid='j';x.denied=False;x.items={}
        params=dict(threadId='s',turnId='t',reason='reason only',cwd=str(self.dir),itemId="item")
        with mock.patch.object(codex_rpc,"ask",return_value=True) as ask:
            for typ in ['fileChange','permissions','commandExecution']:
                with self.assertRaises(codex_native.NativeError):
                    x.request('item/'+typ+'/requestApproval',params)
            ask.assert_not_called()
            x.items['item']={'changes':[dict(path="demo.md",diff="example")]}
            self.assertEqual(x.request('item/fileChange/requestApproval',params),dict(decision='accept'))
            self.assertIn("demo.md",ask.call_args.args[-1])
            perm={'network':{'enabled':True}}
            self.assertEqual(x.request('item/permissions/requestApproval',dict(params,permissions=perm)),dict(permissions=perm,scope='turn'))

    def test_new_native_approval_suffix_is_prompted_without_protocol_failure(self):
        """An approval method added by Codex must remain in this job's flow."""
        x=object.__new__(codex_rpc.Session)
        x.sid='s';x.turn='t';x.db=self.db;x.jid='j';x.denied=False;x.items={}
        params=dict(threadId='s',turnId='t',reason='new native capability',cwd=str(self.dir),itemId='item')
        with mock.patch.object(codex_rpc,"ask",return_value=True) as ask:
            self.assertEqual(x.request('item/mcpTool/requestApproval',params),{'decision':'accept'})
            ask.assert_called_once()
            self.assertIn('new native capability',ask.call_args.args[-1])
            self.assertEqual(x.request('item/commandExecution/requestApproval',
                dict(params,command='printf ok',availableDecisions=['acceptForSession'])),
                {'decision':'acceptForSession'})
            amendment={'applyNetworkPolicyAmendment':{'host':'example.com','action':'allow'}}
            self.assertEqual(x.request('item/commandExecution/requestApproval',
                dict(params,command='curl https://example.com',availableDecisions=[amendment])),
                {'decision':amendment})

    def test_mcp_elicitation_uses_pending_job_input(self):
        x=object.__new__(codex_rpc.Session)
        x.sid='s';x.turn='t';x.db=self.db;x.jid='j';x.denied=False;x.items={}
        params=dict(threadId='s',turnId=None,serverName='feishu',mode='form',message='需要文档名',
                    requestedSchema={'type':'object','properties':{'title':{'type':'string'}}})
        with mock.patch.object(codex_rpc,"ask",return_value='{"title":"季度报告"}') as ask:
            self.assertEqual(x.request('mcpServer/elicitation/request',params),
                             {'action':'accept','content':{'title':'季度报告'}})
            ask.assert_called_once()
            self.assertIn('feishu',ask.call_args.args[-1])
        with mock.patch.object(codex_rpc,"ask",return_value='季度报告'):
            self.assertEqual(x.request('mcpServer/elicitation/request',params),
                             {'action':'accept','content':{'title':'季度报告'}})

    def test_mcp_empty_schema_device_access_and_other_servers_still_prompt(self):
        x=object.__new__(codex_rpc.Session)
        x.sid='s';x.turn='t';x.db=self.db;x.jid='j';x.denied=False;x.items={}
        params=dict(threadId='s',turnId=None,serverName='cua_repl',mode='form',
                    message='Allow Computer Use to use "Google Chrome"?',
                    requestedSchema={'type':'object','properties':{}})
        x.full_access=True
        with mock.patch.object(live_input,"ask",return_value=False) as ask:
            self.assertEqual(x.request('mcpServer/elicitation/request',params),{'action':'decline'})
            ask.assert_called_once()
        other=dict(params,serverName='feishu')
        with mock.patch.object(live_input,"ask",return_value=True) as ask:
            self.assertEqual(x.request('mcpServer/elicitation/request',other),
                             {'action':'accept','content':{}})
            ask.assert_called_once()
            self.assertEqual(ask.call_args.kwargs.get('kind'),'confirm')
            self.assertIn('feishu',ask.call_args.args[3])
        constrained=dict(params,requestedSchema={'type':'object','properties':{},'minProperties':1})
        with mock.patch.object(codex_rpc,"ask",return_value='{"ok":true}') as ask:
            self.assertEqual(x.request('mcpServer/elicitation/request',constrained),
                             {'action':'accept','content':{'ok':True}})
            self.assertEqual(ask.call_args.kwargs.get('kind'),'ask')
    def test_feishu_host_priority_and_network_guard(self):
        url="https://sample.feishu.cn/docx/ExampleDoc123456"
        docs=[dict(url=url,revision=4,title="问卷",text="问题")]
        with mock.patch.object(worker.room_docs,"prefetch",return_value=docs):
            got,error=worker.host_feishu_material("请读取 "+url)
        self.assertEqual(got,docs)
        self.assertIsNone(error)
        self.assertFalse(worker.harness_network_permission("agy",["agy","-p","x","--sandbox","--mode","plan"]))
        self.assertFalse(worker.harness_network_permission("codex",["codex","exec","--sandbox","read-only"]))
        self.assertFalse(worker.harness_network_permission("kimi",["kimi","--agent-file","review.md"]))
        self.assertTrue(worker.harness_network_permission("agy",["agy","-p","x"]))
        self.assertFalse(codex_rpc.network_access({"sandboxPolicy":{"type":"workspaceWrite"}}))
        self.assertFalse(codex_rpc.network_access({"sandbox":{"networkAccess":False}}))
        self.assertTrue(codex_rpc.network_access({"sandbox":{"type":"dangerFullAccess"}}))

    def test_feishu_network_error_is_not_silenced(self):
        error=room_docs.CliNetworkError("DNS")
        with mock.patch.object(worker.room_docs,"prefetch",side_effect=error):
            got,failed=worker.host_feishu_material("请读取 https://sample.feishu.cn/docx/ExampleDoc123456")
        self.assertEqual(got,[])
        self.assertIs(failed,error)

    def test_profile_comparison(self):
        cwd=str(self.dir)
        prev=dict(policy=('workspacewrite',True),approval='onrequest',cwd=cwd,model='m',effort='high')
        current=dict(sandbox=dict(type='workspaceWrite',networkAccess=True),approvalPolicy='on-request',
                cwd=cwd,model='m',reasoningEffort='high')
        self.assertFalse(codex_rpc.changes(prev,current,"","",cwd,[]))
        current["sandbox"]["networkAccess"]=False
        self.assertIn('网络受限',codex_rpc.changes(prev,current,"","",cwd,[]))
        self.assertIn('无法核实',codex_rpc.changes(None,current,"","",cwd,[]))
    def test_no_unverified_access_across_projects(self):
        with self.db:
            self.db.execute("UPDATE jobs SET project_id='x',status='done',extra_dirs_json='[\"/test\"]' WHERE id='j'")
            self.db.execute("""INSERT INTO poly_events(root,native,engine,kind,prompt,job,status,stamp)
                              VALUES('x','codex:test','codex','say','hi','j','done','now')""")
        self.assertEqual(poly.inherited_dirs(self.db,"x","x",str(self.dir)),["/test"])
        self.assertEqual(poly.inherited_dirs(self.db,"x","z",str(self.dir)),[])
        self.assertEqual(poly.inherited_dirs(self.db,"x","x","/other"),[])
