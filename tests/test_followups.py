"""Cross-window admissions against a disposable DB. No CLI starts."""
import os,sys,uuid,tempfile,threading,unittest
from pathlib import Path
from unittest.mock import patch
from concurrent.futures import ThreadPoolExecutor
sys.path.insert(0,str(Path(__file__).resolve().parents[1]/'server'))
import bridge,hub_store as hs,turns,poly

class FollowUps(unittest.TestCase):
    def setUp(self):
        tmp=tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.path=tmp.name
        self.db=hs.open_db(tmp.name)
        self.addCleanup(self.db.close)
        self.sent=[]
        def fake(db,directory,jid,cwd):
            with db:
                db.execute("update jobs set worker_pid=?,status='running',started_at=? where id=?",(os.getpid(),hs.now_iso(),jid))
            row=db.execute("select * from jobs where id=?",(jid,)).fetchone()
            self.sent.append((row['session_id'],row['prompt']))
            return dict(ok=True,job=hs.row_to_job(row))
        for hook in [patch.object(turns,'wake'),patch.object(bridge,'launch',fake)]:
            hook.start()
            self.addCleanup(hook.stop)

    def args(self,txt,sid='A',**kw):
        return dict(action='turns',op='submit',method='app_dispatch',token=uuid.uuid4().hex,
                    args=dict(engine="codex",session_id=sid,project_id='unassigned',cwd=self.path,prompt=txt),**kw)

    def op(self,req,db=None):
        return bridge.cmd_dispatch(db or self.db,self.path,dict(engine="poly",prompt="",session_id=turns.packet(req)))

    def change(self,action,item,**kw):
        return self.op(dict(action="turns",op=action,id=item["id"],revision=item["revision"],**kw))["item"]

    def finish(self,job,status="done",sid=""):
        with self.db:
            self.db.execute("update jobs set status=?,resolved_session_id=?,finished_at=? where id=?",
                            (status,sid or job['session_id'],hs.now_iso(),job['id']))
            poly.finish(self.db,job['id'])
        turns.drain(bridge,self.db,self.path)

    def test_same_thread_fifo_duplicate_token_edit_and_cancel(self):
        first=self.op(self.args("1"))["job"]
        again=self.args("2")
        q=self.op(again)["queued"]
        self.assertEqual(q,self.op(again)["queued"])
        q2=self.op(self.args('3'))["queued"]
        q3=self.op(self.args('4'))["queued"]
        self.assertEqual(self.change("cancel",q2)['status'],'cancelled')
        edited=self.change("edit",q,prompt="  updated  \n保留原文")
        with self.assertRaises(ValueError):self.change("cancel",q)
        self.assertEqual(self.op(again)["queued"],edited)
        self.finish(first)
        self.assertEqual(len(self.sent),2)
        self.assertEqual(self.sent[-1],('A','  updated  \n保留原文'))
        self.finish(self.op(again)['job'])
        self.assertEqual(self.sent[-1],('A','4'))
        self.assertEqual(turns.row(self.db,q3['id'])['status'],'sent')

    def test_skill_queue_keeps_selection_and_revalidates(self):
        from skill_catalog import catalog
        skill=Path(self.path)/".agents/skills/offline/SKILL.md"
        skill.parent.mkdir(parents=True)
        skill.write_text("---\nname: offline\ndescription: example\n---\n")
        items=catalog("codex",self.path)["items"]
        pick=dict(engine="codex",seat=0,name="offline",id=next(x["id"] for x in items if x["name"]=="offline"))
        before=self.op(self.args("running"))["job"]
        req=self.args("【技能 offline】 A")
        req["args"]["skills"]=[pick]
        queue=self.op(req)["queued"]
        with self.assertRaises(ValueError):self.change("edit",queue,prompt="B")
        self.change("edit",queue,prompt="【技能 offline】 B")
        self.finish(before)
        self.assertEqual(self.sent[-1],("A","【技能 offline】 B"))
        job=self.op(req)["job"]
        import json
        self.assertEqual(json.loads(self.db.execute("SELECT skill_json FROM jobs WHERE id=?",(job["id"],)).fetchone()[0]),pick)
        next_req=self.args("【技能 offline】 C")
        next_req["args"]["skills"]=[pick]
        stale=self.op(next_req)["queued"]
        skill.write_text("---\nname: offline\ndescription: replaced\n---\n")
        self.finish(job)
        self.assertEqual(turns.row(self.db,stale["id"])["status"],"failed")
        self.assertEqual(len(self.sent),2)

    def test_concurrent_windows_one_per_target(self):
        def work(request):
            db=hs.open_db(self.path)
            try:
                gate.wait(timeout=15)
                return self.op(request,db)
            finally:db.close()
        gate=threading.Barrier(8)
        requests=[self.args(str(i),('A','B')[i%2]) for i in range(8)]
        with ThreadPoolExecutor(8) as pool:results=list(pool.map(work,requests))
        self.assertEqual(sum('queued' in r for r in results),6)
        self.assertCountEqual([x[0] for x in self.sent],['A','B'])
        for _ in range(4):
            for j in self.db.execute("select * from jobs where status='running'").fetchall():self.finish(j)
        self.assertCountEqual([x[1] for x in self.sent],list(map(str,range(8))))
        self.assertEqual(self.db.execute("select count(distinct idempotency_key) from jobs").fetchone()[0],8)

    def test_stopped_head_pauses_existing_followups_only(self):
        from argparse import Namespace
        first=self.op(self.args('first'))["job"]
        q=self.op(self.args("second"))['queued']
        bridge.cmd_cancel_job(self.db,Namespace(job_id=first['id']))
        turns.drain(bridge,self.db,self.path)
        self.assertEqual(len(self.sent),1)
        paused=turns.row(self.db,q['id'])
        self.assertEqual(paused['status'],'paused')
        self.change("resume",paused)
        turns.drain(bridge,self.db,self.path)
        self.assertEqual(self.sent[-1],("A","second"))

    def test_failed_dependency_and_foreign_job(self):
        j=self.op(self.args('test'))['job']
        with self.assertRaises(ValueError):self.op(self.args('foreign','B',after=j['id']))
        q=self.op(self.args("hold",after=j['id']))['queued']
        self.finish(j,'failed')
        self.assertEqual(self.sent,[('A','test')])
        paused=turns.row(self.db,q['id'])
        self.assertEqual(paused['status'],'paused')
        with self.assertRaises(ValueError):self.change('resume',paused)

    def test_unresolved_native_id_and_waiting_protection(self):
        j=bridge.spawn_job(self.db,self.path,engine='codex',cwd=self.path,prompt="seed",project_id='unassigned')['job']
        raw=self.args("preserved",'',target_job=j["id"])
        self.op(raw)
        with self.db:self.db.execute("UPDATE jobs SET status='waiting' WHERE id=?",(j['id'],))
        turns.drain(bridge,self.db,self.path)
        self.assertEqual(len(self.sent),1)
        self.assertIn("job",self.op(self.args('in parallel','B')))
        self.finish(j,sid='A')
        self.assertEqual(self.sent[-1],('A','preserved'))
        self.assertEqual(len(self.sent),3)

    def test_new_room_first_followup_does_not_fork(self):
        start=poly.create(bridge,self.db,self.path,dict(engine='codex',prompt="seed",cwd=self.path,project_id='unassigned'))
        p=dict(method='app_poly_send',action='turns',op='submit',token='first-followup',args=dict(
            root=start['root'],target="",kind='say',prompt="follow",engine="codex",version=1,project_id="unassigned"))
        q=self.op(p)['queued']
        self.assertEqual(q['target_job'],start['job']['id'])
        other=self.op({**p,'token':'independent','args':{**p['args'],'continuation_mode':'new','kind':'call'}})
        self.assertIn('job',other)
        with patch.object(bridge,'exact_session',return_value=dict(engine="codex",id="A",cwd=self.path,title='test')),patch.object(poly,'sync'):
            self.finish(start['job'],sid='A')
        self.assertEqual(self.sent[-1],('A','follow'))

    def test_agy_alias_is_same_target(self):
        p=self.args("work",'cli')
        p['args']['engine']='agy'
        self.op(p)
        with self.db:self.db.execute("INSERT INTO session_bridges(source_key,source_updated,target_engine,target_session_id,updated_at) VALUES('agy:desktop','now','agy','cli','now')")
        q=self.args("later",'desktop')
        q['args']['engine']='agy'
        self.assertIn('queued',self.op(q))

    def test_no_replay_after_delivery_error(self):
        payload=self.args("x")
        with patch.object(bridge,"launch",side_effect=RuntimeError("host disappeared")):
            outcome=self.op(payload)
        self.assertIn('job',outcome)
        self.assertEqual(outcome['job']['id'],self.op(payload)['job']['id'])
        self.assertEqual(self.db.execute("select count(*) from jobs").fetchone()[0],1)

    def test_waiting_does_not_redirect_or_approve(self):
        first=self.op(self.args("open"))['job']
        with self.db:self.db.execute("UPDATE jobs SET status='waiting' WHERE id=?",(first["id"],))
        self.assertIn("queued",self.op(self.args("yes")))
        self.assertFalse(self.op(dict(action="turns",op="steer",job_id=first["id"],turn_id="unknown",token="unmatched",prompt="yes"))["ok"])
        self.assertEqual(len(self.sent),1)

    def test_reject_unknown_operations_and_nested_control(self):
        for args in [dict(engine='poly'),dict(workspace_approval='forged'),dict(mention='x'),dict(retry_graph={}),dict(prompt=' ')]:
            req=self.args("original")
            req['args'].update(args)
            with self.assertRaises(ValueError):self.op(req)
        self.assertFalse(self.sent)
