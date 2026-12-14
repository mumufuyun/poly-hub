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
        r=self.start()
        job=r["job"]["id"]
        self.assertEqual(mentions.progress(self.db,job)["phase"],"planning")
        with self.assertRaises(ValueError):self.start(version=1)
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
