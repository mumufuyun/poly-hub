"""Integration tests limited to disposable data, synthetic turns and local fixtures."""
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path
from types import SimpleNamespace
from unittest import TestCase,mock
from tempfile import TemporaryDirectory
import sys,uuid,json
sys.path.insert(0,str(Path(__file__).resolve().parents[1]/'server'))
import studio,worker,bridge,hub_store as hs

class Studio(TestCase):
    def setUp(self):
        tmp=TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.d=str(Path(tmp.name).resolve()/'db')
        self.source=Path(tmp.name).resolve()/'source'
        self.source.mkdir()
        self.db=hs.open_db(self.d)
        self.addCleanup(self.db.close)
        self.root='codex:sample'
        self.enrich=bridge.enrich_sessions
        self.s=dict(id='sample',engine='codex',key=self.root,cwd=str(self.source),project_id='unassigned',
                    title='例子',live_state='idle',store='local')
        self.turns=[dict(role=role,text=text) for role,text in [('user','原始问题'),('assistant','第一轮回复'),('user','后来的要求')]]
        for obj,key,val in [(bridge,'exact_session',self.s),(bridge,'enrich_sessions',[self.s]),
                         (bridge.transcript,'read_page',(self.turns,None,[],{})),(bridge,'launch',None)]:
            p=mock.patch.object(obj,key,return_value=val)
            p.start()
            self.addCleanup(p.stop)
        detail=bridge.cmd_session_detail(self.db,SimpleNamespace(engine='codex',session_id='sample',turns=16))
        self.defaults=dict(root=self.root,project_id='unassigned',timeline=False,revision=detail['revision'],limit=16,
                           mode='empty',prompt='本次指令',choices=[dict(engine='codex'),dict(engine='agy')])
    def call(self,action,**fields):
        p=dict(self.defaults,action=action,token=uuid.uuid4().hex)
        p.update(fields)
        return studio.handle(bridge,self.db,self.d,p)
    def jobs(self):
        return [dict(r) for r in self.db.execute('SELECT * FROM jobs ORDER BY rowid')]
    def finish(self,j,output,status='done'):
        return worker.finalize_job(self.db,j['id'],j['task_id'],status,'id-'+j['id'],output,
                                   '模拟失败' if status=='failed' else '',self.d)
    def prompt(self,j):
        return studio.prepare_prompt(self.db,j,j['prompt'])
    def room(self):
        with self.db:
            self.db.execute("INSERT INTO poly_rooms VALUES(?, 'unassigned','例子',?,'codex',2,?)",
                            (self.root,str(self.source),hs.now_iso()))
            for q,a in [('问题一','回复一'),('问题二','回复二')]:
                self.db.execute("INSERT INTO poly_events(root,native,engine,kind,prompt,reply,stamp) VALUES(?,?,'codex','call',?,?,?)",
                                (self.root,self.root,q,a,hs.now_iso()))
        self.defaults.update(timeline=True,version=2)
    def test_branch_groups_with_source_but_respects_pin_alias_and_project(self):
        self.call('branch',anchor='n:1',choices=[dict(engine='agy')],prompt='改用第二个方案')
        job=self.jobs()[0]
        self.finish(job,'答复')
        sid='id-'+job['id']
        key='agy:'+sid
        raw=[dict(engine='agy',id=sid,cwd=job['cwd'],title='内部指令')]
        with self.db:
            self.db.execute("UPDATE studio_runs SET project='alpha'")
        projects=[dict(id=pid,name=pid,sort_order=1,cwds=[],keywords=[],agy_projects=[]) for pid in ['alpha','beta']]
        s=self.enrich(self.db,raw,projects,{})[0]
        self.assertEqual((s['title'],s['project_id'],s['fork_parent']),('改用第二个方案','alpha',self.root))
        with self.db:
            self.db.execute("INSERT INTO session_preferences(session_key,alias,pinned) VALUES(?,?,1)",(key,'用户重命名'))
        moved=self.enrich(self.db,raw,projects,{key:{'project_id':'beta','hidden':0}})[0]
        self.assertTrue(moved['pinned'])
        self.assertEqual((moved['title'],moved['project_id']),('用户重命名','beta'))
        self.assertFalse(self.enrich(self.db,raw,projects,{key:{'project_id':'beta','hidden':1}}))
    def test_native_prefix_new_conversation_and_dedup(self):
        self.call('save',category='决定',content='后续决定')
        args=dict(anchor='n:1',choices=[dict(engine='codex')],token='dedup-once')
        run=self.call('branch',**args)['id']
        j=self.jobs()[0]
        text=self.prompt(j)
        self.assertIn('原始问题',text)
        self.assertIn('第一轮回复',text)
        self.assertNotIn('后来的',text)
        self.assertNotIn('后续决定',text)
        self.assertFalse(j['session_id'])
        self.assertNotEqual(j['cwd'],str(self.source))
        self.finish(j,'第一条分支')
        parent=studio.overview(self.db,'codex:id-'+j['id'],'unassigned')['parent']
        self.assertEqual(parent,dict(root=self.root,id=run))
        with self.assertRaisesRegex(ValueError,'已提交'):self.call('branch',**args)
        self.turns[1]['text']='已编辑'
        with self.assertRaisesRegex(ValueError,'已更新'):self.call('branch',anchor='n:0',choices=[dict(engine='agy')])
        self.assertEqual(len(self.jobs()),1)
    def test_timeline_user_anchor_excludes_answer_and_future(self):
        self.room()
        self.call('branch',anchor='p:1:q',choices=[dict(engine='agy')])
        text=self.prompt(self.jobs()[0])
        self.assertIn('问题一',text)
        self.assertNotIn('回复一',text)
        self.assertNotIn('问题二',text)
        with self.assertRaisesRegex(ValueError,'已更新'):self.call('parallel',version=1)
        self.assertEqual(1,len(self.call('notes',query='回复二')['history']))
    def test_replace_history_and_scope(self):
        a=self.call('save',category='决定',content='过期的决定',anchor='n:1')['notes'][0]
        self.assertIn('第一轮回复',a['source'])
        b=self.call('save',category='要求',content='使用新方案',note=a['id'])['notes'][0]
        with self.assertRaises(ValueError):self.call('retire',note=a['id'])
        self.assertEqual(self.call('notes',query='过期')['notes'][0]['active'],0)
        self.assertIn('第一轮回复',self.call('notes',query='第一轮')['history'][0]['reply'])
        self.assertEqual(studio.memory(self.db,self.root,'another'),[])
        self.assertEqual(studio.memory(self.db,'codex:another','unassigned'),[])
        direct=dict(id='test',task_id='',engine='codex',session_id='sample',project_id='unassigned',prompt='继续')
        self.assertEqual('继续',self.prompt(direct))
        self.assertNotIn('过期',self.prompt(direct))
        self.call('parallel')
        self.call('retire',note=b['id'])
        self.assertEqual('继续',self.prompt(direct))
        self.assertIn('使用新方案',self.prompt(self.jobs()[0]))
        self.assertNotIn('过期',self.prompt(self.jobs()[0]))
        with self.assertRaises(ValueError):self.call('notes',project_id='other')
    def test_only_automatic_parallel_workers_group(self):
        self.call('parallel',summary='codex')
        for j in self.jobs():self.finish(j,'已答复')
        self.finish(self.jobs()[-1],'已汇总')
        links=studio.execution_links(self.db)
        self.assertEqual(len(links),3)
        self.assertEqual({v['role'] for v in links.values()},{'summary','answer'})
        projects=[dict(id='p',name='产品',sort_order=1,cwds=[],keywords=[],agy_projects=[])]
        with self.db:self.db.execute("UPDATE studio_runs SET project='p'")
        raw=[dict(engine=v['engine'],id=v['sid'],title="【Poly Hub 共享资料】",cwd=str(self.source)) for v in links.values()]
        raw.append(dict(raw[0],id='independent'))
        details=self.enrich(self.db,raw,projects,{})
        self.assertEqual(sum('execution_root' in s for s in details),3)
        self.assertEqual([s['project_id'] for s in details if 'execution_root' in s],['p']*3)
        self.assertTrue(all('共享资料' not in s['title'] for s in details if 'execution_root' in s))
        k=next(iter(links))
        with self.db:self.db.execute("INSERT INTO session_preferences(session_key,alias,pinned) VALUES(?,?,1)",(k,"独立工作"))
        self.assertEqual(sum('execution_root' in s for s in self.enrich(self.db,raw,projects,{})),2)
        self.assertEqual(sum('execution_root' in s for s in self.enrich(self.db,raw,projects,{key:dict(project_id='p',hidden=0) for key in links})),0)
        with self.db:self.db.execute("UPDATE jobs SET session_id='existing'")
        self.assertFalse(studio.execution_links(self.db))

    def test_workflow_link_and_result(self):
        r=self.call('flow',mode='copy',steps=[dict(role='execute',engine='codex'),dict(role='verify',engine='codex')])
        t=self.db.execute("SELECT * FROM tasks WHERE id=?",(r['task'],)).fetchone()
        self.assertEqual(t['handoff_from_session'],self.root)
        self.assertIn('后来的要求',self.prompt(self.jobs()[0]))
        self.finish(self.jobs()[0],'已执行')
        self.assertIn('已执行',self.prompt(self.jobs()[1]))
        self.finish(self.jobs()[1],'已检查\nHUB_CHECK: PASS')
        data=self.call('report',run=r['id'])
        links=studio.execution_links(self.db)
        self.assertEqual(len(links),2)
        self.assertTrue(all(v['root']==self.root for v in links.values()))
        self.assertEqual(data['stage'],'done')
        self.assertIn('已检查',data['output'])
        self.assertNotEqual(data['workspace'],str(self.source))
    def test_failed_sibling_and_manual_summary(self):
        run=self.call('parallel',summary='codex')['id']
        a,b=self.jobs()
        self.finish(a,'正确答案')
        with self.assertRaisesRegex(ValueError,'正在执行'):self.call('combine',run=run,summary='codex',selected=[a['id']])
        self.finish(b,'不可信答案','failed')
        self.assertEqual(len(self.jobs()),2)
        for bad in [[],[b['id']],['foreign'],[a['id'],a['id']]]:
            with self.assertRaises(ValueError):self.call('combine',run=run,summary='codex',selected=bad)
        self.call('combine',run=run,summary='codex',selected=[a['id']])
        j=self.jobs()[-1]
        self.assertIn('正确答案',self.prompt(j))
        self.assertNotIn('不可信答案',self.prompt(j))
        self.finish(j,'部分汇总')
        with self.assertRaisesRegex(ValueError,'已汇总'):self.call('combine',run=run,summary='codex',selected=[a['id']])
    def test_parallel_real_subprocess_barrier(self):
        run=self.call('parallel',choices=[dict(engine='kimi'),dict(engine='deepseek')],summary='kimi')['id']
        a,b=self.jobs()
        self.assertEqual(bridge.task_totals(self.db,hs.now_iso())['running_tasks'],1)
        def fake(**kwargs):
            code="""from pathlib import Path
import sys,time
if '独立结果' in sys.argv[1]:
 assert '独立回复kimi' in sys.argv[1] and '独立回复deepseek' in sys.argv[1]
 print('完成汇总')
else:
 Path('same.txt').write_text(sys.argv[2])
 for _ in range(300):
  if len(list(Path('..').glob('*/same.txt')))==2:break
  time.sleep(.01)
 else: raise AssertionError('did not run concurrently')
 print('独立回复'+sys.argv[2])
"""
            return [sys.executable,'-c',code,kwargs['prompt'],kwargs['engine']],None
        with mock.patch.object(worker,'build_command',side_effect=fake),ThreadPoolExecutor(2) as pool:
            result=list(pool.map(lambda j:worker.run_job(self.d,j['id']),[a,b]))
        report=self.call('report',run=run)
        self.assertEqual(result,[0,0],[(x['status'],x['error']) for x in report['jobs']])
        self.assertEqual(len(report['jobs']),3)
        self.assertEqual(report['jobs'][-1]['output'],'完成汇总')
        self.assertEqual(report['compare']['conflicts'],1)
        self.assertEqual(len({j['cwd'] for j in self.jobs()}),3)
        self.assertFalse((self.source/'same.txt').exists())
        self.assertEqual(bridge.task_totals(self.db,hs.now_iso()),dict(running_tasks=0,ended_today=1))
    def test_workspace_snapshot_and_overlap(self):
        f=self.source/'shared.txt'
        f.write_text('initial')
        (self.source/'.env').write_text('fixture')
        (self.source/'link').symlink_to(f)
        r=self.call('parallel',mode='copy')
        a,b=[Path(j['cwd']) for j in self.jobs()]
        self.assertFalse((a/'.env').exists() or (b/'link').exists())
        for folder in (a,b):
            self.assertEqual((folder/f.name).read_text(),'initial')
            (folder/f.name).write_text('same')
        self.assertEqual(f.read_text(),'initial')
        self.assertIsNone(self.call('report',run=r['id'])['compare'])
        for job in self.jobs():self.finish(job,'已修改')
        diff=self.call('report',run=r['id'])['compare']
        self.assertTrue(diff['files'][0]['overlap'])
        self.assertFalse(diff['conflicts'])
        f.write_text('本机修改')
        diff=self.call('report',run=r['id'])['compare']
        self.assertEqual(1,diff['conflicts'])
        self.assertTrue(diff['files'][0]['source_changed'])
        self.assertEqual(f.read_text(),'本机修改')
        with self.db:self.db.execute("UPDATE jobs SET status='queued',worker_pid=NULL")
        with self.db:self.db.execute("UPDATE jobs SET extra_dirs_json=?",(json.dumps([str(self.source)]),))
        self.call('parallel',mode='copy')
        self.assertEqual(len(self.jobs()),4)

    def test_shared_parallel_and_branch_use_origin_without_comparing_it(self):
        run=self.call('parallel',mode='shared')
        self.call('branch',mode='shared',anchor='n:1',choices=[dict(engine='agy')])
        self.assertEqual([job['cwd'] for job in self.jobs()],[str(self.source)]*3)
        for job in self.jobs():self.finish(job,'已完成')
        self.assertIsNone(self.call('report',run=run['id'])['compare'])
