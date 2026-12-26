"""Offline coordination, actual worker scheduling with mock command-line harnesses."""
import json,sys,uuid
from pathlib import Path
from types import SimpleNamespace
from tempfile import TemporaryDirectory
from unittest import TestCase,mock
sys.path.insert(0,str(Path(__file__).resolve().parents[1]/"server"))
import bridge,worker,hub_store as hs,poly,mentions,studio

class Coordination(TestCase):
    def setUp(self):
        root=TemporaryDirectory()
        self.addCleanup(root.cleanup)
        self.base=Path(root.name).resolve()
        self.src=self.base/"sample";self.src.mkdir()
        self.d=str(self.base/"data")
        self.db=hs.open_db(self.d)
        self.addCleanup(self.db.close)
        self.s=dict(id="abc",engine="codex",title="例子",project_id="unassigned",cwd=str(self.src),key="codex:abc")
        self.turns=[dict(role="user",text="上一轮问题"),dict(role="assistant",text="上一轮回答")]
        self.patch(bridge,"launch",side_effect=lambda c,d,jid,folder:dict(ok=True,job=dict(c.execute("select * from jobs where id=?",(jid,)).fetchone())))
        self.patch(bridge,"exact_session",return_value=self.s)
        self.patch(bridge,"enrich_sessions",return_value=[self.s])
        self.patch(bridge.transcript,"read_page",return_value=(self.turns,None,[],{}))
        self.commands=[]
        self.steps=[dict(id=1,task="给出方案",after=[],access="context"),
                    dict(id=2,task="独立分析",after=[],access="context"),
                    dict(id=3,task="复核前两步",after=[1,2],access="read")]
        self.failing=None
        self.patch(worker,'build_command',side_effect=self.fake)
        self.patch(mentions,'confirm_plan',return_value=(True,""))
    def patch(self,obj,key,**kw):
        p=mock.patch.object(obj,key,**kw)
        self.addCleanup(p.stop)
        return p.start()
    def fake(self,**kw):
        p=kw["prompt"]
        self.commands.append(kw)
        # A short local process stands in for each CLI. No external dispatch.
        step=next((s["id"] for s in self.steps if f'第 {s["id"]} 步' in p and p.endswith(s["task"])),0)
        if '【Poly Hub · @ 分工】' in p:out=json.dumps(dict(steps=self.steps),ensure_ascii=False)
        elif step:out=f"第{step}项独立结果"
        else:out="主助手汇总"
        script=self.base/('cli-'+uuid.uuid4().hex)
        script.write_text('#!'+sys.executable+'\n'+'''import time,os,json,sys
from pathlib import Path
if '--json-schema' in sys.argv:
 assert 'steps' in json.loads(sys.argv[-1])['properties']
 del sys.argv[-2:]
if '--output-schema' in sys.argv:
 assert '--ephemeral' in sys.argv
 assert 'steps' in json.loads(Path(sys.argv[sys.argv.index('--output-schema')+1]).read_text())['properties']
out,eng,step,fail,target,folder,sid,paired=sys.argv[-8:]
if step in ('1','2') and paired=='yes':
 root=Path(folder)
 (root/step).touch()
 for i in range(300):
  if (root/'1').exists() and (root/'2').exists():break
  time.sleep(.01)
 else:sys.exit(27)
if fail==step:sys.exit(7)
if eng=='codex':
 Path(target).write_text(out)
 print(json.dumps(dict(type="thread.started",thread_id=sid or "fresh")))
elif eng=='agy':print(json.dumps(dict(conversation_id="agy-child",response=out)))
else:print(out)
''')
        script.chmod(0o700)
        return [str(script),"exec",out,kw["engine"],str(step),str(self.failing),str(kw["last_msg_file"]),str(self.base),
                kw["session_id"],"yes" if self.steps and len(self.steps)>1 and not self.steps[1]["after"] else "no"],None
    def start(self,**kw):
        p=dict(root="codex:abc",engine="codex",target="codex:abc",project_id="unassigned",include=True,
               version=0,token=uuid.uuid4().hex,prompt="请@Kimi 给出方案，@DeepSeek 独立分析，然后交给 @Codex 复核",
               invited=["kimi","deepseek","codex"],action="run")
        return mentions.handle(bridge,self.db,self.d,{**p,**kw})
    def skill(self,engine,seat,name):
        folder=self.src/".agents/skills"/name
        folder.mkdir(parents=True,exist_ok=True)
        (folder/"SKILL.md").write_text("---\nname: "+name+"\ndescription: test\n---\ninternal")
        items=worker.skill_catalog.catalog(engine,self.src)["items"]
        item=next(i for i in items if i["name"]==name)
        return dict(seat=seat,engine=engine,id=item["id"],name=name)

    def test_skill_seats_survive_planner_and_same_engine(self):
        picks=[self.skill("kimi",1,"first"),self.skill("deepseek",2,"second"),self.skill("kimi",3,"third")]
        lead=self.start(prompt="@Kimi[新建]【技能 first】 给出方案 @DeepSeek【技能 second】 独立分析 @Kimi【技能 third】 复核",
                        invited=["kimi","deepseek","kimi"],skills=picks)["job"]["id"]
        self.assertEqual(worker.run_job(self.d,lead),0)
        self.assertEqual(len(self.commands),5)
        planner,*jobs,summary=self.commands
        self.assertNotIn("【技能",planner["prompt"])
        for call in (planner,summary):
            self.assertFalse(call["prompt"].startswith(("/","$")))
        self.assertEqual({(j["engine"],j["prompt"].split(" ",1)[0]) for j in jobs},
                         {("kimi","/skill:first"),("deepseek","/second"),("kimi","/skill:third")})
        for j in jobs:
            self.assertEqual(j["prompt"].count("/skill:")+j["prompt"].count("/second"),1)
            self.assertNotIn("【技能",j["prompt"])
        self.assertEqual([step["skill"] for step in mentions.progress(self.db,lead)["steps"]],picks)

    def test_single_skill_worker_preserves_argument_and_unselected_text(self):
        for eng,prefix in (("agy","/"),("codex","$"),("deepseek","/"),("kimi","/skill:")):
            pick=self.skill(eng,0,"example")
            args=dict(engine=eng,prompt="【技能 example】 内容 /file/a",project_id="unassigned",cwd=str(self.src))
            result=bridge.cmd_dispatch(self.db,self.d,dict(args,skills=[pick]))
            self.assertEqual(worker.run_job(self.d,result["job"]["id"]),0)
            self.assertEqual(self.commands[-1]["prompt"],prefix+"example 内容 /file/a")
            plain=bridge.cmd_dispatch(self.db,self.d,args)
            self.assertEqual(worker.run_job(self.d,plain["job"]["id"]),0)
            self.assertEqual(self.commands[-1]["prompt"],args["prompt"])

    def test_native_delegate_executes_then_only_summarizes(self):
        self.steps=[dict(id=1,task="核查昨晚的两篇报告，更新飞书文档",access="native",after=[],session=0)]
        lead=self.start(prompt="@Antigravity 核查昨晚的两篇报告，更新飞书文档",invited=["agy"])["job"]["id"]
        self.assertEqual(worker.run_job(self.d,lead),0)
        self.assertEqual([c["engine"] for c in self.commands],["codex","agy","codex"])
        planner,delegate,summary=self.commands
        self.assertIn("native",planner["prompt"])
        self.assertIn("核查昨晚的两篇报告",delegate["prompt"])
        self.assertNotIn("不要自行调用飞书",delegate["prompt"])
        self.assertNotIn("只做分析",delegate["prompt"])
        self.assertNotIn("不要调用终端",delegate["prompt"])
        self.assertEqual(delegate["agy_mode"],"execute")
        self.assertEqual(delegate["cwd"],self.src)
        self.assertIn("只汇总",summary["prompt"])
        self.assertEqual(summary["agy_mode"],"execute")
        self.assertEqual(worker.dialogue.cards(self.db,"codex:abc"),[])

    def test_native_proposal_resumes_only_the_asking_delegate(self):
        self.steps=[dict(id=1,task="核查项目现状",access="read",after=[],session=0),
                    dict(id=2,task="查询在线资料",access="native",after=[1],session=0)]
        def fake(**kw):
            cmd,error=self.fake(**kw)
            if kw["engine"]=="agy":
                if not kw["session_id"]:cmd[-8]='HUB_CONFIRM:{"action":"更新文档","target":"样例","details":"补充分析结论"}'
                else:cmd[-8]="文档已更新"
            return cmd,error
        with mock.patch.object(worker,"build_command",side_effect=fake):
            lead=self.start(prompt="@Codex 核查项目，@Antigravity 查询在线资料",invited=["codex","agy"])["job"]["id"]
            self.assertEqual(worker.run_job(self.d,lead),0)
            r,=worker.dialogue.cards(self.db,"codex:abc",True)
            self.assertEqual((r["kind"],r["step"],r["ready"]),("confirm",2,True))
            self.assertEqual([c["engine"] for c in self.commands],["codex","codex","agy"])
            payload=dict(action="confirm",root="codex:abc",id=r["id"])
            worker.dialogue.handle(bridge,self.db,self.d,payload)
            self.assertEqual(worker.run_job(self.d,lead),0)
            self.assertEqual([c["engine"] for c in self.commands],["codex","codex","agy","agy","codex"])
            self.assertIn("已更新",self.commands[-1]["prompt"])
            self.assertEqual(self.commands[-2]["session_id"],"agy-child")
            self.assertIn("补充分析结论",self.commands[-2]["prompt"])
            self.assertNotIn("核查项目现状",self.commands[-2]["prompt"])
            self.assertEqual(self.commands[-2]["agy_mode"],"execute")
            self.assertFalse(worker.dialogue.cards(self.db,"codex:abc",True))
            with self.assertRaises(ValueError):worker.dialogue.handle(bridge,self.db,self.d,payload)

    def test_native_denial_not_reinterpreted_as_material(self):
        self.steps=[dict(id=1,task="更新飞书文档",access="native",after=[]),
                    dict(id=2,task="检查",access="read",after=[1])]
        def denied(**kw):
            cmd,error=self.fake(**kw)
            if kw["engine"]=="agy":cmd[-8]="HUB_BLOCKED: 飞书文档权限被拒绝"
            return cmd,error
        with mock.patch.object(worker,"build_command",side_effect=denied):
            lead=self.start(prompt="@Antigravity 更新飞书文档，@Codex 检查",invited=["agy","codex"])["job"]["id"]
            self.assertEqual(worker.run_job(self.d,lead),1)
        self.assertEqual(len(self.commands),2)
        self.assertFalse(worker.dialogue.cards(self.db,"codex:abc"))
        steps=mentions.progress(self.db,lead)["steps"]
        self.assertEqual([s["status"] for s in steps],["failed","skipped"])
        self.assertIn("权限被拒绝",steps[0]["error"])

    def test_plan_selects_existing_worker_and_owner_summarizes(self):
        self.steps=[dict(id=1,task="继续校对",after=[],access="read",session=1)]
        lead=self.start(prompt="@Codex 继续",invited=["codex"])["job"]["id"]
        self.assertEqual(worker.run_job(self.d,lead),0)
        self.assertIn('可选会话',self.commands[0]['prompt'])
        self.assertEqual([cmd['session_id'] for cmd in self.commands],['','abc','abc'])
        self.assertEqual(mentions.progress(self.db,lead)['steps'][0]['route'],'resume')
        self.assertEqual(poly.room(self.db,'codex:abc')['owner'],'codex:abc')

    def test_same_assistant_separate_explicit_choices(self):
        self.steps=[dict(id=1,task="修订",after=[],access="edit",session=0),
                    dict(id=2,task="核验",after=[1],access="read",session=1)]
        lead=self.start(prompt="@Codex[续用:abc] 修订，@Codex[新建] 复核",invited=["codex"]*2)["job"]["id"]
        self.assertEqual(worker.run_job(self.d,lead),0)
        self.assertEqual([c['session_id'] for c in self.commands],['','abc','','abc'])
        self.assertIn('第1项独立结果',self.commands[2]['prompt'])

    def test_parallel_and_independent(self):
        self.steps=[dict(id=i,task="校对",after=[],access="read",session=1) for i in [1,2]]
        lead=self.start(prompt="@Codex 核验 A，@Codex 核验 B",invited=["codex"]*2)["job"]["id"]
        self.assertEqual(worker.run_job(self.d,lead),0)
        self.assertEqual(sorted(c["session_id"] for c in self.commands[1:3]),["","abc"])
        self.steps=[dict(id=1,task="检查代码",after=[],access="read",session=1)]
        lead=self.start(prompt="@Codex[新建] 独立验证",invited=["codex"],version=1)["job"]["id"]
        self.assertEqual(worker.run_job(self.d,lead),0)
        self.assertEqual(self.commands[-2]["session_id"],"")

    def test_mismatched_step_cannot_reuse_other_assistant(self):
        self.steps=[dict(id=1,task="核对",after=[],access="read",session=1)]
        lead=self.start(prompt="@Antigravity 核对",invited=["agy"])["job"]["id"]
        self.assertEqual(worker.run_job(self.d,lead),1)
        self.assertEqual(len(self.commands),1)

    def test_explicit_invalid_aborts_before_delegate(self):
        with self.assertRaisesRegex(ValueError,"已变化"):
            self.start(prompt="@Codex[续用:foreign] 继续",invited=["codex"])
        self.db.rollback()
        self.assertEqual(self.db.execute("SELECT count(*) FROM jobs").fetchone()[0],0)
        self.steps=[dict(id=i,task="修改",after=[],access="edit",session=0) for i in [1,2]]
        lead=self.start(prompt="@Codex[续用:abc] A，@Codex[续用:abc] B",invited=["codex"]*2)["job"]["id"]
        self.assertEqual(worker.run_job(self.d,lead),1)
        self.assertEqual(len(self.commands),1)

    def test_user_precedence_and_privacy(self):
        import mention_routes as routes
        for text,expected in [("@Codex 分析新建会话按钮报错",""),("@Codex 不要独立验证，只解释代码",""),
                ("@Codex 沿用原会话，讨论新建会话",""),("@Codex[新建] 验证","new"),
                ("@Codex[续用] 核算","reuse"),("@Codex[续用:abc] 独立验证","abc")]:
            self.assertEqual(routes.instructions(text,mentions.MARKS),[expected],text)
        self.steps=[dict(id=1,task="检查代码",after=[],access="read",session=1)]
        lead=self.start(prompt="@Codex 核对",invited=["codex"],include=False)["job"]["id"]
        self.assertEqual(worker.run_job(self.d,lead),0)
        self.assertNotIn(self.s["title"],self.commands[0]['prompt'])
        self.assertEqual(self.commands[1]['session_id'],"")

    def test_long_native_receipt_and_repeated_link(self):
        import dialogue
        self.steps=[dict(id=1,task="校对报告",after=[],access="read",session=0)]
        lead=self.start(prompt="@Antigravity 核对",invited=["agy"])["job"]["id"]
        self.assertEqual(worker.run_job(self.d,lead),0)
        run=mentions.part(self.db,lead)
        jid=mentions.job_list(self.db,run["id"])[1]["id"]
        left,right="a"*2048,"b"*2048
        reply=left+"报告"*3500+right
        clipped=left+"\n<truncated 21000 bytes>\n"+right
        self.assertTrue(poly.reply_matches("agy",clipped,reply))
        self.assertFalse(poly.reply_matches("codex",clipped,reply))
        self.assertFalse(poly.reply_matches("agy",clipped,reply+"!"))
        self.assertFalse(poly.reply_matches("agy",clipped.replace("21000","20999"),reply))
        self.assertFalse(poly.reply_matches("agy","a\n<truncated 1 bytes>\nb","acb"))
        with self.db:self.db.execute("UPDATE jobs SET output=? WHERE id=?",(reply,jid))
        j=self.db.execute("SELECT * FROM jobs WHERE id=?",(jid,)).fetchone()
        scope=dialogue.binding(self.db,j,mentions.part(self.db,jid))
        sid=j["resolved_session_id"]
        pairs=[["internal",clipped]]
        with mock.patch.object(poly,"snapshot",return_value=({"id":sid,"engine":"agy"},pairs)):
            for bad in [dict(scope,root="codex:wrong"),dict(scope,lead="x"),dict(scope,step=2)]:
                self.assertFalse(poly.link_step(self.db,bad,sid,reply))
            self.assertFalse(poly.link_step(self.db,scope,"bad-id",reply))
            self.assertTrue(poly.link_step(self.db,scope,sid,reply))
            self.assertFalse(poly.link_step(self.db,scope,sid,reply))
            m=poly.member(self.db,"agy:"+sid)
            self.assertEqual(m["label"],"校对报告")
            self.assertEqual(json.loads(m["cursor"]),poly.signatures(pairs))
            self.assertEqual(m["root"],"codex:abc")
        self.assertFalse(self.db.execute("SELECT 1 FROM poly_events WHERE prompt='internal'").fetchone())

    def test_fresh_then_resume_agy_no_private_turn_leaks(self):
        # The fake CLI returns the same AGY id on the two runs. The second
        # planner must actually pass it as --conversation, not create a sibling.
        original=poly.snapshot
        def read(api,db,key):
            if key!="agy:agy-child":return original(api,db,key)
            completed=db.execute("SELECT count(*) FROM jobs WHERE engine='agy' AND status='done'").fetchone()[0]
            return dict(id="agy-child",engine="agy"),[["保密分工"+str(i),"第1项独立结果"] for i in range(completed)]
        self.patch(poly,"snapshot",side_effect=read)
        self.patch(bridge,"exact_session",side_effect=lambda engine,sid,db:self.s if engine=="codex" else
                   dict(engine="agy",id=sid,store="agy-cli",cwd=str(self.src)))
        for turn in (0,1):
            self.steps=[dict(id=1,task="检查指标",access="read",after=[],session=turn)]
            lead=self.start(prompt="@Antigravity 继续处理指标",invited=["agy"],version=turn)["job"]["id"]
            self.assertEqual(worker.run_job(self.d,lead),0)
            self.assertEqual(self.commands[-2]["session_id"],"agy-child" if turn else "")
            self.assertEqual(self.commands[-1]["session_id"],"abc")
            before=self.db.execute("select count(*) from poly_events").fetchone()[0]
            info=poly.detail(bridge,self.db,dict(root="codex:abc"))["poly"]
            self.assertEqual(len(info["members"]),2)
            self.assertEqual(info["owner"],"codex:abc")
            self.assertEqual(len(info["events"]),before)
            self.assertNotIn("保密分工",str(info["events"]))
        self.assertEqual(len(json.loads(poly.member(self.db,"agy:agy-child")["cursor"])),2)

    def test_lexer(self):
        self.assertEqual(mentions.names('请@Codex检查，＠Kimi Code 查资料，@AGY 和 @DeepSeek Harness，再 @codex。'),
                         ["codex","kimi","agy","deepseek","codex"])
        self.assertEqual(mentions.names('x@codex.org hello@kimi `@Codex` ```\n@AGY\n``` https://a.cn/@codex \\@Codex @codexine @Other'),[])
        self.assertEqual(mentions.names('参考 ```py\n@Kimi\n```，~~~\n@AGY\n~~~ 由 @Codex 检查'),["codex"])
        self.assertEqual(mentions.names('``包含` @Codex`` ＠Kimi Code @＠Codex \n`未写完 @DeepSeek'),["kimi"])
        self.assertEqual(mentions.names('访问 https://example.org?q=@Codex　请＠AGY 复核'),["agy"])
        with self.assertRaises(ValueError):self.start(invited=["agy"])
        self.assertEqual(self.db.execute("select count(*) from jobs").fetchone()[0],0)
    def test_existing_owner_parallel_then_verify(self):
        token=uuid.uuid4().hex
        r=self.start(token=token)
        job=r["job"]["id"]
        self.assertEqual(mentions.progress(self.db,job)["phase"],"planning")
        with self.assertRaises(ValueError):self.start(version=0)
        self.assertEqual(self.start(version=1,token=token)["job"]["id"],job)
        self.assertEqual(worker.run_job(self.d,job),0,mentions.job_list(self.db,mentions.part(self.db,job)["id"]))
        p=mentions.progress(self.db,job)
        self.assertEqual([x['status'] for x in p["steps"]],["done"]*3)
        self.assertIn('上一轮回答',self.commands[0]["prompt"])
        self.assertNotIn('独立结果',self.commands[1]["prompt"])
        self.assertNotIn('独立结果',self.commands[2]["prompt"])
        self.assertIn("第1项独立结果",self.commands[3]['prompt'])
        self.assertIn("第2项独立结果",self.commands[3]['prompt'])
        self.assertEqual(self.commands[3]['session_id'],'')
        self.assertEqual(self.commands[3]['cwd'],self.src)
        self.assertIn("第3项独立结果",self.commands[4]['prompt'])
        self.assertEqual(self.commands[4]["session_id"],"abc")
        self.assertEqual(poly.room(self.db,r['root'])['owner'],r['root'])
        events=self.db.execute("select * from poly_events where root=?",(r['root'],)).fetchall()
        self.assertEqual(len(events),2)
        self.assertEqual(events[-1]["reply"],"主助手汇总")
        self.assertEqual(bridge.task_totals(self.db,hs.now_iso())["ended_today"],1)
    def test_existing_kimi_lead_reuses_native_cursor(self):
        self.s.update(engine="kimi",key="kimi:abc")
        root=self.s["key"]
        r=self.start(root=root,engine="kimi",target=root)
        lead=r["job"]["id"]
        ack=poly.member(self.db,root)["ack"]
        self.assertEqual(worker.run_job(self.d,lead),0)
        parts=mentions.job_list(self.db,mentions.part(self.db,lead)["id"])
        self.assertNotIn(-2,parts)
        summary=self.commands[-1]
        self.assertEqual((summary["engine"],summary["agy_mode"],summary["session_id"]),("kimi","execute","abc"))
        self.assertIn("第3项独立结果",summary["prompt"])
        self.assertEqual(summary["cwd"],self.src)
        self.assertEqual(poly.room(self.db,root)["owner"],root)
        event=self.db.execute("SELECT * FROM poly_events WHERE job=?",(lead,)).fetchone()
        self.assertEqual((event["reply"],event["native"]),("主助手汇总",root))
        self.assertGreater(poly.member(self.db,root)["ack"],ack)

    def test_retry_preserves_kimi_lead_and_original_task(self):
        self.s.update(engine="kimi",key="kimi:abc")
        self.failing=3
        root=self.s["key"]
        r=self.start(root=root,engine="kimi",target=root)
        lead=r["job"]["id"]
        self.assertEqual(worker.run_job(self.d,lead),0)
        steps=mentions.progress(self.db,lead)["steps"]
        self.assertEqual(steps[2]["status"],"failed")
        self.failing=None
        self.commands.clear()
        retry=mentions.retry(bridge,self.db,self.d,dict(root=root,project_id="unassigned",lead=lead,
            version=poly.room(self.db,root)["version"],step=3,expected_job_id=steps[2]["job"],downstream=False))
        current=retry["job"]["id"]
        self.assertEqual(retry["job"]["session_id"],"abc")
        self.assertEqual(worker.run_job(self.d,current),0)
        self.assertEqual([c["engine"] for c in self.commands],["codex","kimi"])
        self.assertIn("请@Kimi 给出方案",self.commands[-1]["prompt"])
        self.assertEqual(mentions.progress(self.db,current)["steps"][2]["status"],"done")

    def test_blocked_kimi_read_does_not_advance(self):
        self.steps=[dict(id=1,task="验证页面",after=[],access="read"),
                    dict(id=2,task="依据核验结果更新说明",after=[1],access="edit")]
        def blocked(**kw):
            cmd,error=self.fake(**kw)
            if kw["engine"]=="kimi":
                cmd[-8]="HUB_BLOCKED: 缺少浏览器运行结果"
            return cmd,error
        with mock.patch.object(worker,"build_command",side_effect=blocked):
            r=self.start(prompt="请 @Kimi 验证页面，@Codex 根据结果更新说明",invited=["kimi","codex"])
            lead=r["job"]["id"]
            self.assertEqual(worker.run_job(self.d,lead),1)
        steps=mentions.progress(self.db,lead)["steps"]
        self.assertEqual([s["status"] for s in steps],["failed","skipped"])
        self.assertIn("缺少浏览器运行结果",steps[0]["error"])
        self.assertEqual(len(self.commands),2)

    def test_native_index_outage_keeps_answer_and_steps(self):
        jid=self.start(engine="agy",target="")["job"]["id"]
        self.assertEqual(worker.run_job(self.d,jid),0)
        unavailable=getattr(hs.ar,"AgyIndexUnavailable",OSError)
        with mock.patch.object(bridge,"exact_session",side_effect=unavailable("offline")):
            r=poly.detail(bridge,self.db,dict(root="codex:abc"))["poly"]
        self.assertIn("agy:agy-child",r["missing"])
        self.assertEqual(r["events"][-1]["reply"],"主助手汇总")
        self.assertEqual(r["events"][-1]["coordination"]["phase"],"done")
    def test_no_false_summary_when_all_failed(self):
        self.steps=self.steps[:1]
        self.failing=1
        jid=self.start(prompt="请 @Codex 分析",invited=["codex"])["job"]["id"]
        self.assertEqual(worker.run_job(self.d,jid),1)
        self.assertEqual(len(self.commands),2)
        self.assertEqual(mentions.progress(self.db,jid)["steps"][0]["status"],"failed")
        self.assertEqual(mentions.progress(self.db,jid)["phase"],"failed")
        self.assertEqual(poly.room(self.db,"codex:abc")["owner"],"codex:abc")
    def test_execution_navigation(self):
        self.failing=2
        r=self.start()
        self.assertEqual(worker.run_job(self.d,r["job"]["id"]),0)
        steps=mentions.progress(self.db,r["job"]["id"])["steps"]
        self.assertEqual([s["status"] for s in steps],["done","failed","skipped"])
        root=r["root"]
        # Use distinct fake handles even when the fake CLI returns a fixed id.
        for i,step in enumerate(steps[:2]):
            self.db.execute("UPDATE jobs SET resolved_session_id=? WHERE id=?",("native"+str(i),step["job"]))
        links=studio.execution_links(self.db)
        self.assertEqual({s["root"] for s in links.values()},{root})
        self.assertEqual(len(links),2)
        topic=dict(key=root,engine="codex",title="主题",project_id="unassigned",is_active=False,live_state="idle",pinned=False)
        workers=[dict(key=k,engine=v["engine"],execution_root=root,project_id="elsewhere",
                      is_active=True,live_state="running") for k,v in links.items()]
        before=self.db.total_changes
        self.assertEqual(studio.group_executions([topic,*workers],{}),[topic])
        self.assertEqual(topic["live_state"],"running")
        for w in workers:
            self.assertEqual(bridge.search_scope([topic],[],"all",w["engine"],"")[0],[topic])
        self.assertEqual(studio.group_executions(workers,{}),workers)
        self.assertEqual(studio.group_executions(workers,{root:{"hidden":True}}),[])
        self.assertEqual(before,self.db.total_changes)
        self.assertEqual(len(poly.participants(self.db,root)),1)

    def test_partial_and_share_off(self):
        self.failing=2
        jid=self.start(include=False)["job"]["id"]
        self.assertEqual(worker.run_job(self.d,jid),0)
        self.assertTrue(all('上一轮回答' not in c['prompt'] for c in self.commands))
        self.assertEqual([x['status'] for x in mentions.progress(self.db,jid)["steps"]],["done","failed","skipped"])
        self.assertIn('skipped',self.commands[-1]['prompt'])
    def test_duplicate_engine_and_new_room(self):
        self.steps=self.steps[:2]
        self.steps[1]["after"]=[1]
        self.steps[0]['access']="edit"
        r=self.start(root=None,target="",prompt="先@Codex 写代码，再@Codex 验证",invited=["codex","codex"],cwd=str(self.src))
        self.assertTrue(poly.virtual(r["root"]))
        self.assertEqual(worker.run_job(self.d,r['job']['id']),0)
        self.assertIn("第1项独立结果",self.commands[2]['prompt'])
        self.assertEqual(self.commands[1]['cwd'],self.src)
        self.assertEqual(poly.room(self.db,r["root"])["owner"],"codex:fresh")
        self.assertEqual(len(poly.participants(self.db,r["root"])),1)
        bridge.cmd_assign_session(self.db, SimpleNamespace(engine="codex",session_id=r["root"].split(":")[1],
                                  project_id="group-workspace",hidden=False,note=""))
        self.assertEqual(poly.room(self.db,r["root"])["project"],"group-workspace")
    def test_malformed_dependency_and_no_uninvited_calls(self):
        self.steps[0]['after']=[3]
        jid=self.start()['job']['id']
        self.assertEqual(worker.run_job(self.d,jid),1)
        self.assertEqual(len(self.commands),1)
        self.assertEqual(mentions.progress(self.db,jid)["phase"],"failed")
        for msg in ['plain response','[]','{"steps":[]}',json.dumps(dict(steps=[dict(self.steps[0],agent="other")]))]:
            with self.assertRaises(ValueError):mentions.parse_plan(msg,[{}])
    def test_prefs_frozen_and_cancellation(self):
        self.patch(mentions.options,'validate',return_value=True)
        agents=[dict(engine='kimi',model='test-model')]
        mentions.configure(self.db,self.d,dict(revision=0,agents=agents))
        with self.assertRaises(ValueError):mentions.configure(self.db,self.d,dict(revision=0,agents=[]))
        jid=self.start()['job']['id']
        mentions.configure(self.db,self.d,dict(revision=1,agents=[dict(engine="kimi")]))
        self.assertFalse(mentions.prefs(self.db)['agents'])
        self.assertEqual(mentions.progress(self.db,jid)["steps"][0]['model'],'test-model')
        with self.db:
            parent=self.db.execute('select * from jobs where id=?',(jid,)).fetchone()
            child=mentions.enqueue(self.db,self.d,parent,mentions.part(self.db,jid),-1,dict(engine='codex'),'plan','context')
        bridge.cmd_cancel_job(self.db,SimpleNamespace(job_id=jid))
        self.assertEqual(self.db.execute('select status from jobs where id=?',(child,)).fetchone()[0],'cancelled')
        self.assertEqual(worker.run_job(self.d,jid),0)
        self.assertFalse(self.commands)

    def test_independent_editors_share_directory_before_verification(self):
        # The two local CLI fixtures wait for one another. Serial execution fails.
        for step in self.steps[:2]:step["access"]="edit"
        jid=self.start()["job"]["id"]
        self.assertEqual(worker.run_job(self.d,jid),0)
        self.assertEqual([x["status"] for x in mentions.progress(self.db,jid)["steps"]],["done"]*3)
        self.assertEqual([x["cwd"] for x in self.commands[1:4]],[self.src]*3)
        self.assertIn("第1项独立结果",self.commands[3]["prompt"])
        self.assertIn("第2项独立结果",self.commands[3]["prompt"])
