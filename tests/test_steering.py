"""Offline cross-process handoff tests. All connections reference a temporary hub."""
import json
import os
from contextlib import closing
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path
import sys
import tempfile
import time
from unittest import TestCase,mock

sys.path.insert(0,str(Path(__file__).resolve().parents[1]/'server'))
import agy_acp,codex_rpc,hub_store as hs,steer


class Steer(TestCase):
    def setUp(self):
        root=tempfile.TemporaryDirectory()
        self.addCleanup(root.cleanup)
        self.work=root.name
        self.db=hs.open_db(self.work)
        self.addCleanup(self.db.close)
        self.engine='codex'
        self.job='job-test'
        self.sid='00000000-0000-4000-8000-000000000001'
        self.turn='turn-001'
        self.prompt='  临时调整核算目标为第二列。\n不要重算。  '
        with self.db:
            self.db.execute("""INSERT INTO jobs(id,engine,resolved_session_id,cwd,prompt,status,created_at)
                  VALUES(?,?,?,?,?,'running','2026-12-20')""",
                  (self.job,self.engine,self.sid,self.work,'fixture'))
        self.pool=ThreadPoolExecutor(3)
        self.addCleanup(self.pool.shutdown)

    def submit(self,token='once',turn=None):
        with closing(hs.open_db(self.work)) as db:
            return steer.send(db,self.job,turn or self.turn,self.prompt,token)

    def channel(self):
        stream=steer.Channel(self.db,self.job,self.engine,self.sid,self.turn)
        self.addCleanup(stream.close)
        return stream

    def wait(self,check):
        end=time.monotonic()+3
        while time.monotonic()<end:
            value=check()
            if value:return value
            time.sleep(.01)
        self.fail("timed out waiting for test stream")

    def test_exact_text_and_idempotency_across_hosts(self):
        c=self.channel()
        f=self.pool.submit(self.submit)
        second=self.pool.submit(self.submit)
        self.assertEqual(self.wait(c.claim),self.prompt)
        self.assertIsNone(c.claim())
        self.assertEqual(self.submit('concurrent')['status'],'rejected')
        c.finish('accepted')
        self.assertTrue(f.result(3)['ok'])
        self.assertEqual(second.result(),f.result())
        self.assertIsNone(c.claim())
        c.close()
        self.assertEqual(self.submit(),f.result())
        self.assertFalse(steer.send(self.db,self.job,self.turn,'other','once')['ok'])
        self.assertFalse(self.submit('late')['ok'])
        self.assertEqual(steer.history(self.db,[self.job]),[dict(job_id=self.job,token='once',
            prompt=self.prompt,status='accepted')])
        self.assertEqual(steer.history(self.db,['other']),[])

    def test_claim_uses_job_session_and_turn(self):
        c=self.channel()
        self.assertEqual(steer.capabilities(self.db,[self.job]),
            [dict(job_id=self.job,turn_id=self.turn,engine=self.engine)])
        self.assertFalse(self.submit(turn='stale')['ok'])
        with self.db:
            self.db.execute("UPDATE jobs SET resolved_session_id='other'")
        self.assertFalse(self.submit('mismatch')['ok'])
        self.assertEqual(steer.capabilities(self.db,[self.job]),[])
        with self.db:
            self.db.execute("UPDATE jobs SET resolved_session_id=?,native_json=?",(self.sid,'{"phase":"input"}'))
        self.assertEqual(steer.capabilities(self.db,[self.job]),[])
        self.assertFalse(self.submit('permission')['ok'])
        with self.db:self.db.execute("UPDATE jobs SET native_json=''")
        f=self.pool.submit(self.submit)
        self.wait(lambda:steer.history(self.db,[self.job]))
        with self.db:self.db.execute("UPDATE jobs SET status='cancelled'")
        self.assertIsNone(c.claim())
        c.close()
        self.assertEqual(f.result()['status'],'rejected')

    def test_expired_and_uncertain_are_not_replayed(self):
        c=self.channel()
        with mock.patch.object(steer,'TIMEOUT',.15):
            self.assertEqual(self.submit('expired')['status'],'rejected')
            self.assertIsNone(c.claim())
            f=self.pool.submit(self.submit)
            self.assertIsNotNone(self.wait(c.claim))
            self.assertEqual(f.result()['status'],'unknown')
        self.assertFalse(steer.capabilities(self.db,[self.job]))
        c.close()
        self.assertEqual(self.submit()['status'],'unknown')
        self.assertIsNone(c.claim())
        self.assertEqual([h["status"] for h in steer.history(self.db,[self.job])],["rejected","unknown"])

    def test_late_ack_updates_ambiguous_receipt_only(self):
        c=self.channel()
        with mock.patch.object(steer,'TIMEOUT',.2):
            f=self.pool.submit(self.submit)
            self.wait(c.claim)
            self.assertEqual(f.result()['status'],'unknown')
        c.finish("accepted")
        self.assertTrue(self.submit()['ok'])
        self.assertFalse(c.claim())

    def test_stale_unattended_worker_and_private_planner(self):
        self.channel()
        with self.db:self.db.execute("UPDATE steer_live SET seen=0")
        self.assertFalse(self.submit()['ok'])
        with self.db:
            self.db.execute("UPDATE steer_live SET seen=?",(time.time(),))
            self.db.execute("INSERT INTO studio_parts(job,run,position,role) VALUES(?,?,-1,'planner')",
                            (self.job,"r1"))
        self.assertFalse(steer.capabilities(self.db,[self.job]))
        self.assertFalse(self.submit()['ok'])

    def codex_result(self,reply):
        # Real pipe reader and message matching. Only the app-server executable is replaced.
        mockpath=Path(self.work,'mock-app')
        mockpath.write_text('#!'+sys.executable+'\n'+'''
import json,sys
msg=json.loads(sys.stdin.readline())
assert msg['method']=='turn/start'
print(json.dumps({'id':msg['id'],'result':{'turn':{'id':'turn-001'}}}),flush=True)
msg=json.loads(sys.stdin.readline())
assert msg['method']=='turn/steer'
assert msg['params']['expectedTurnId']=='turn-001'
assert msg['params']['threadId']==''' + repr(self.sid) + '''
assert msg['params']['input']==[dict(type='text',text='''+repr(self.prompt)+''')]
print(json.dumps(dict(id=msg['id'],**'''+repr(reply)+''')),flush=True)
print(json.dumps(dict(method='item/completed',params=dict(threadId=msg['params']['threadId'],
    turnId='turn-001',item=dict(type='agentMessage',phase='final_answer',text='answer')))),flush=True)
print(json.dumps(dict(method='turn/completed',params=dict(threadId=msg['params']['threadId'],
    turn=dict(id='turn-001',status='completed')))),flush=True)
assert sys.stdin.read()==''
''')
        mockpath.chmod(0o700)
        def worker():
            with closing(hs.open_db(self.work)) as db:
                session=codex_rpc.Session(str(mockpath),self.work,db,self.job)
                try:
                    session.sid=self.sid
                    return session.run('initial','','')
                finally:session.close()
        f=self.pool.submit(worker)
        self.wait(lambda:steer.capabilities(self.db,[self.job]))
        result=self.submit()
        self.assertEqual(f.result(5),'answer')
        self.assertFalse(steer.capabilities(self.db,[self.job]))
        return result

    def test_native_ack_only_with_matching_turn(self):
        self.assertEqual(self.codex_result(dict(result=dict(turnId=self.turn)))['status'],'accepted')

    def test_unrelated_ack_not_success(self):
        self.assertEqual(self.codex_result(dict(result=dict(turnId='other')))['status'],'unknown')

    def test_rpc_rejection_preserves_current_task(self):
        self.assertEqual(self.codex_result(dict(error=dict(message='no steer')))['status'],'rejected')

    def test_acp_no_project_or_sandbox_regression(self):
        for flag in ('--project','--sandbox','--mode','--json-schema'):
            self.assertFalse(agy_acp.compatible(['agy','-p','task',flag],'','task',self.work))
        self.assertFalse(agy_acp.compatible(['agy','-p','/status'],'','/status',self.work))

    def test_acp_permission_scoped_to_one_action(self):
        obj=object.__new__(agy_acp.Session)
        obj.db=self.db
        obj.jid=self.job
        obj.channel=None
        obj.sid=self.sid
        obj.denied=False
        obj.write=mock.Mock()
        options=[dict(kind='allow_once',optionId='once'),dict(kind='allow_always',optionId='always'),
                 dict(kind='reject_once',optionId='reject')]
        tool=dict(toolCallId="id1",title="fixture",rawInput=dict(CommandLine='pwd'))
        msg=dict(id='auth',params=dict(sessionId=self.sid,options=options,toolCall=tool))
        with mock.patch.object(agy_acp.live_input,'ask',return_value=True) as ask:
            obj.permission(msg)
            self.assertEqual(ask.call_args.kwargs['scope'],'once')
            self.assertEqual(obj.write.call_args.kwargs['result']['outcome']['optionId'],'once')
            msg['params']['options']=options[1:]
            obj.permission(msg)
            self.assertTrue(obj.denied)
            self.assertEqual(obj.write.call_args.kwargs['result']['outcome']['optionId'],'reject')
            self.assertEqual(ask.call_count,1)

    def test_acp_no_replay_after_connection_drop(self):
        with mock.patch.object(agy_acp,'compatible',return_value=True),mock.patch.object(agy_acp,'Session') as client:
            session=client.return_value
            session.sid=self.sid
            session.run.side_effect=agy_acp.ConnectionError("lost connection")
            job=dict(id=self.job,cwd=self.work)
            session.sent=False
            pre=agy_acp.execute(self.db,job,[],'','prompt','','',[])
            self.assertFalse(pre[2][0])
            self.assertIn("未发送",pre[2][3])
            session.sent=True
            result=agy_acp.execute(self.db,job,[],'','prompt','','',[])
            self.assertFalse(result[2][0])
            self.assertIn('未重发',result[2][3])

    def acp_handoff(self,ordering):
        with self.db:self.db.execute("UPDATE jobs SET engine='agy'")
        session=object.__new__(agy_acp.Session)
        session.sid,session.jid,session.channel=self.sid,self.job,None
        session.proc=mock.Mock(pid=os.getpid())
        session.denied=session.sent=False
        session.tools=set()
        session.handoff=True
        session.completed=set()
        session.seq=0
        sent=[]
        def write(**p):sent.append(p)
        session.write=write
        def update(kind,**kw):
            return dict(method='session/update',params=dict(sessionId=self.sid,
                      update=dict(sessionUpdate=kind,**kw)))
        def finish(num):return dict(id=num,result=dict(stopReason='end_turn'))
        tool=update('tool_call',toolCallId='one',status='in_progress')
        done=update('tool_call_update',toolCallId='one',status='completed')
        message=update('agent_message_chunk',content=dict(type='text',text='only result'))
        start=[dict(method='session/update',params=dict(sessionId='other',update=tool['params']['update'])),
               dict(),update('tool_call',toolCallId='one',status='pending'),dict(),tool]
        paths={'accepted':[finish(1),done,message,finish(2)],
               'unknown':[done,finish(1),message,finish(2)],
               'rejected':[dict(id=2,error={"code":-1}),done,message,finish(1)]}
        after=paths[ordering]
        def event(end):
            if start:return start.pop(0)
            if len(sent)==1:
                time.sleep(.01)
                if time.monotonic()>timeout:raise TimeoutError('steer not received')
                return {}
            return after.pop(0)
        session.next_event=event
        timeout=time.monotonic()+5
        def run():
            with closing(hs.open_db(self.work)) as db:
                session.db=db
                try:return session.run('initial')
                finally:session.close_channel()
        task=self.pool.submit(run)
        cap,=self.wait(lambda:steer.capabilities(self.db,[self.job]))
        self.assertEqual(cap['engine'],'agy')
        self.assertFalse(start)
        self.assertEqual(self.submit(turn=cap['turn_id'])['status'],ordering)
        self.assertEqual(task.result(5),'only result')
        self.assertEqual(len(sent),2)
        self.assertTrue(all(s['method']=='session/prompt' and s['params']['sessionId']==self.sid for s in sent))
        self.assertEqual(sent[1]['params']['prompt'],[{"type":"text","text":self.prompt}])
        self.assertFalse(self.submit(token='third',turn=cap['turn_id'])['ok'])
        self.assertFalse(steer.capabilities(self.db,[self.job]))

    def test_acp_only_accept_explicit_handoff_while_same_tool_running(self):
        self.acp_handoff('accepted')

    def test_acp_tool_finished_before_handoff_is_uncertain(self):
        self.acp_handoff('unknown')

    def test_acp_rejected_replacement_does_not_abort_initial(self):
        self.acp_handoff('rejected')
