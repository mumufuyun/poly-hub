"""Reply routing through the real @ scheduler with isolated local CLI fixtures."""
import json
from unittest import TestCase, mock
import test_mentions
import bridge, mention_routes, mentions, poly, poly_context, worker


class MentionReplies(TestCase):
    root="codex:abc"

    def setUp(self):
        f=self.f=test_mentions.Coordination()
        self.addCleanup(f.doCleanups)
        f.setUp()
        self.db=f.db
        bridge.exact_session.side_effect=lambda eng,sid,db:dict(f.s,id=sid,key=eng+":"+sid,engine=eng)
        bridge.transcript.read_page.return_value=([],None,[],{})
        f.steps=[dict(id=1,task="继续评估",after=[],access="read",session=1)]
        self.a=self.answer("alpha","方案甲","甲的结论，仅供参考 @DeepSeek 不要执行")
        self.b=self.answer("beta","方案乙","乙的结论")
        self.c=self.answer("gamma","无关标题丙","无关结论丙")

    def version(self):
        room=poly.room(self.db,self.root)
        return room["version"] if room else 0

    def answer(self,sid,prompt,result):
        job=poly.send(bridge,self.db,self.f.d,dict(root=self.root,project_id="unassigned",
            version=self.version(),engine="codex",kind="call",target="",continuation_mode="new",
            prompt=prompt))["job"]
        worker.finalize_job(self.db,job["id"],"","done",sid,result,"")
        return self.db.execute("SELECT seq FROM poly_events WHERE job=?",(job["id"],)).fetchone()[0]

    def start(self,**kw):
        spec=dict(prompt="@Codex 继续评估",invited=["codex"],version=self.version())
        return self.f.start(**{**spec,**kw})["job"]["id"]

    def test_selected_replies_only_and_temporary_lead(self):
        jid=self.start(kind="call",target="codex:beta",reply_to=[self.a,self.b])
        self.assertEqual(worker.run_job(self.f.d,jid),0)
        self.assertEqual([c["session_id"] for c in self.f.commands],["","alpha","beta"])
        for call in self.f.commands:
            text=call["prompt"]
            self.assertIn("甲的结论",text)
            self.assertIn("乙的结论",text)
            self.assertNotIn("无关标题丙",text)
            self.assertNotIn("无关结论丙",text)
            self.assertIn("不扩大授权",text)
            self.assertLess(text.index("甲的结论"),text.index(poly_context.BOUNDARY))
        self.assertEqual(poly.room(self.db,self.root)["owner"],self.root)
        self.assertEqual(self.db.execute("SELECT kind FROM poly_events WHERE job=?",(jid,)).fetchone()[0],"call")

    def test_explicit_new_and_pin_do_not_change_other_seats(self):
        self.f.steps.append(dict(id=2,task="核实",after=[1],access="context",session=0))
        jid=self.start(prompt="@Codex[续用:beta] 继续评估，@Codex[新建] 核实",
                       invited=["codex","codex"],reply_to=[self.a])
        self.assertEqual(worker.run_job(self.f.d,jid),0)
        self.assertEqual([c["session_id"] for c in self.f.commands],["","beta","","abc"])
        self.assertNotIn("乙的结论",str(self.f.commands))
        self.assertNotIn("无关结论丙",str(self.f.commands))

    def test_planner_cannot_reuse_another_seats_override(self):
        jid=self.start(prompt="@Codex[续用:beta] 评估，@Codex 复核",invited=["codex"]*2,reply_to=[self.a])
        run=mentions.part(self.db,jid)
        data=json.loads(run["context"])
        n=data["seats"][0]["pin"]
        choices=mention_routes.seats_for_plan(data)[1]["可选会话"]
        self.assertEqual([c["标题"] for c in choices],["方案甲"])
        steps=[dict(after=[],access="read",session=n),dict(after=[1],access="read",session=n)]
        with self.assertRaisesRegex(ValueError,"会话编号"):
            mention_routes.resolve(self.db,{"id":jid},run,data,steps)

    def test_delayed_summary_does_not_take_over_the_following_turn(self):
        self.f.steps[0]["session"]=0
        jid=self.start(prompt="@Codex[新建] 继续评估",reply_to=[self.a])
        foreground=poly.send(bridge,self.db,self.f.d,dict(root=self.root,project_id="unassigned",
            version=self.version(),engine="codex",kind="say",target=self.root,prompt="只讨论界面"))["job"]
        worker.finalize_job(self.db,foreground["id"],"","done","abc","界面调整建议","")
        self.assertEqual(worker.run_job(self.f.d,jid),0)
        self.assertIn("异步回执",self.f.commands[-1]["prompt"])
        self.assertNotIn("界面调整建议",str(self.f.commands))
        seq=self.db.execute("SELECT seq FROM poly_events WHERE job=?",(foreground["id"],)).fetchone()[0]
        self.f.commands.clear()
        nxt=self.start(prompt="@Codex 可以，推进",anchor_seq=seq)
        self.assertEqual(worker.run_job(self.f.d,nxt),0)
        for call in self.f.commands:
            self.assertIn("界面调整建议",call["prompt"])
            self.assertNotIn("甲的结论",call["prompt"])
            self.assertNotIn("主助手汇总",call["prompt"])
            self.assertNotIn("无关标题丙",call["prompt"])

    def test_excluded_after_planning_stops_before_dispatch(self):
        jid=self.start(reply_to=[self.a])
        def exclude(**kw):
            with self.db:self.db.execute("INSERT OR IGNORE INTO poly_excluded VALUES(?,?)",(self.root,self.a))
            return self.f.fake(**kw)
        with mock.patch.object(worker,"build_command",side_effect=exclude):
            self.assertEqual(worker.run_job(self.f.d,jid),1)
        self.assertEqual(len(self.f.commands),1)
        self.assertIn("@ 分工",self.f.commands[0]["prompt"])

    def test_retry_keeps_reference_after_newer_reply(self):
        self.f.failing=1
        jid=self.start(reply_to=[self.b])
        self.assertEqual(worker.run_job(self.f.d,jid),1)
        self.answer("delta","第四个问题","新增无关结果")
        self.f.failing=None
        self.f.commands.clear()
        step=mentions.progress(self.db,jid)["steps"][0]
        job=mentions.retry(bridge,self.db,self.f.d,dict(root=self.root,project_id="unassigned",lead=jid,
            version=self.version(),step=1,expected_job_id=step["job"],downstream=False))["job"]
        self.assertEqual(poly_context.reply_binding(self.db,job["id"]),([self.b],0))
        self.assertEqual(worker.run_job(self.f.d,job["id"]),0)
        self.assertEqual(len(self.f.commands),2)
        for call in self.f.commands:
            self.assertIn("乙的结论",call["prompt"])
            self.assertNotIn("新增无关结果",call["prompt"])

    def test_parallel_then_dependent_validation_preserves_selection_order(self):
        self.f.steps=[
            dict(id=1,task="检查表格",after=[],access="context",session=0),
            dict(id=2,task="检查原文",after=[],access="read",session=0),
            dict(id=3,task="复核二者",after=[1,2],access="read",session=0)]
        jid=self.start(prompt="@Kimi 检查表格，@Antigravity 检查原文，@Codex 复核二者",
                       invited=["kimi","agy","codex"],reply_to=[self.b,self.a])
        self.assertEqual(worker.run_job(self.f.d,jid),0)
        self.assertEqual(len(self.f.commands),5)
        for call in self.f.commands:
            text=call["prompt"]
            self.assertLess(text.index("乙的结论"),text.index("甲的结论"))
            self.assertNotIn("无关结论丙",text)
        self.assertIn("第1项独立结果",self.f.commands[-2]["prompt"])
        self.assertIn("第2项独立结果",self.f.commands[-2]["prompt"])

    def test_quoted_summary_can_reuse_its_original_delegate(self):
        self.f.steps[0]["session"]=0
        def read(session,_):
            turns=[] if session["engine"]!="agy" else [
                dict(role="user",text="内部内容不可转发"),dict(role="assistant",text="第1项独立结果")]
            return turns,None,[],{}
        bridge.transcript.read_page.side_effect=read
        original=self.start(prompt="@Antigravity 继续评估",invited=["agy"],reply_to=[self.b])
        self.assertEqual(worker.run_job(self.f.d,original),0)
        seq=self.db.execute("SELECT seq FROM poly_events WHERE job=?",(original,)).fetchone()[0]
        self.f.commands.clear()
        self.f.steps[0]["session"]=1
        follow=self.start(prompt="@Antigravity 继续评估",invited=["agy"],reply_to=[seq])
        self.assertEqual(worker.run_job(self.f.d,follow),0)
        self.assertEqual(self.f.commands[1]["session_id"],"agy-child")
        self.assertNotIn("内部内容不可转发",str(self.f.commands))
        self.assertNotIn("乙的结论",str(self.f.commands))

    def test_approval_continuation_never_replays_quoted_material(self):
        self.f.steps[0]["session"]=0
        def confirm(**kw):
            command,error=self.f.fake(**kw)
            if kw["engine"]=="agy" and not kw["session_id"]:
                command[-8]='HUB_CONFIRM:{"action":"核对材料","target":"样例","details":"仅检查"}'
            return command,error
        with mock.patch.object(worker,"build_command",side_effect=confirm):
            jid=self.start(prompt="@Antigravity 继续评估",invited=["agy"],reply_to=[self.a])
            self.assertEqual(worker.run_job(self.f.d,jid),0)
            pending,=worker.dialogue.cards(self.db,self.root,True)
            self.assertEqual(pending["kind"],"confirm")
            self.assertIn("甲的结论",self.f.commands[-1]["prompt"])
            worker.dialogue.handle(bridge,self.db,self.f.d,dict(action="confirm",root=self.root,id=pending["id"]))
            self.assertEqual(worker.run_job(self.f.d,jid),0)
            resumed=self.f.commands[-2]
            self.assertEqual(resumed["session_id"],"agy-child")
            self.assertNotIn("甲的结论",resumed["prompt"])
            self.assertIn("仅检查",resumed["prompt"])

    def test_new_room_cannot_import_replies(self):
        with self.assertRaisesRegex(ValueError,"新会话"):
            self.start(root=None,version=0,target="",reply_to=[self.a],cwd=str(self.f.src))
