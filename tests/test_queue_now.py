"""Queue → live-turn handoff through app_dispatch, using only temporary DBs."""
import os
import time
import unittest
from concurrent.futures import ThreadPoolExecutor
from contextlib import closing
from unittest.mock import patch

import test_followups as fixtures
import test_reply_context
from test_followups import bridge, hs, poly, turns
import steer


class SendNow(unittest.TestCase):
    def setUp(self):
        self.f=fixtures.FollowUps()
        self.f.setUp()
        self.addCleanup(self.f.doCleanups)
        self.db=self.f.db
        self.pool=ThreadPoolExecutor(3)
        self.addCleanup(self.pool.shutdown)

    def running(self,sid='A'):
        job=self.f.op(self.f.args("seed",sid))['job']
        return job,self.live(job,sid)

    def live(self,job,sid='A',turn='one'):
        with self.db:
            self.db.execute("UPDATE jobs SET resolved_session_id=? WHERE id=?",(sid,job['id']))
        channel=steer.Channel(self.db,job['id'],job['engine'],sid,turn)
        self.addCleanup(channel.close)
        return channel

    def items(self,**scope):
        return self.f.op(dict(action='turns',op='list',**(scope or dict(target='codex:A'))))['items']

    def click(self,q):
        return dict(action='turns',op='send_now',id=q['id'],revision=q['revision'],**q['now'])

    def remote(self,packet):
        with closing(hs.open_db(self.f.path)) as db:
            return self.f.op(packet,db)

    def claim(self,channel,future):
        deadline=time.monotonic()+2
        while time.monotonic()<deadline:
            prompt=channel.claim()
            if prompt:return prompt
            if future.done():self.fail(future.result())
            time.sleep(.01)
        self.fail("No request received by the live worker")

    def test_edited_second_row_steered_once_preserves_first_fifo(self):
        job,ch=self.running()
        self.f.op(self.f.args("first waiting"))
        self.f.op(self.f.args("original"))
        first,second=self.items()
        self.assertEqual(first['now'],second['now'])
        edited='  补充要求\n保证原文  '
        self.f.change("edit",second,prompt=edited)
        with self.assertRaises(ValueError):self.f.op(self.click(second))
        packet=dict(self.click(self.items()[1]),prompt='ignored')
        clients=[self.pool.submit(self.remote,packet) for _ in range(2)]
        self.assertEqual(self.claim(ch,clients[0]),edited)
        busy=self.items()[1]
        self.assertEqual(busy['status'],'steering')
        for op in ('cancel','edit','resume'):
            with self.assertRaises(ValueError):self.f.change(op,busy,prompt='no')
        ch.finish('accepted')
        for result in [f.result() for f in clients]+[self.f.op(packet)]:
            self.assertEqual(result,dict(ok=True,status='accepted'))
        self.assertEqual(self.db.execute("SELECT count(*) FROM steer_receipts").fetchone()[0],1)
        self.assertEqual([q['id'] for q in self.items()],[first['id']])
        self.f.finish(job)
        self.assertEqual(self.f.sent,[('A','seed'),('A','first waiting')])
        self.assertEqual(self.items(),[])

    def test_native_rejection_pauses_until_explicit_resume(self):
        job,ch=self.running()
        self.f.op(self.f.args("queued"))
        packet=self.click(self.items()[0])
        future=self.pool.submit(self.remote,packet)
        self.assertEqual(self.claim(ch,future),'queued')
        ch.finish('rejected','本轮未接收')
        self.assertEqual(future.result(),dict(ok=True,status='rejected',error='本轮未接收'))
        self.f.finish(job)
        q=self.items()[0]
        self.assertEqual(q['status'],'paused')
        self.assertEqual(len(self.f.sent),1)
        edited=self.f.change('edit',q,prompt='confirmed')
        self.f.change('resume',edited)
        turns.drain(bridge,self.db,self.f.path)
        self.assertEqual(self.f.sent[-1],('A','confirmed'))
        self.assertEqual(self.f.op(packet)['status'],'rejected')
        self.assertEqual(len(self.f.sent),2)

    def test_expired_claim_quarantined_while_late_ack_is_possible(self):
        job,ch=self.running()
        self.f.op(self.f.args("one"))
        packet=self.click(self.items()[0])
        future=self.pool.submit(self.remote,packet)
        self.assertEqual(self.claim(ch,future),'one')
        with self.db:self.db.execute("UPDATE steer_receipts SET expires=0")
        self.assertEqual(future.result()['status'],'unknown')
        q=self.items()[0]
        self.assertEqual(q['status'],'unknown')
        for op in ('edit','resume'):
            with self.assertRaises(ValueError):self.f.change(op,q,prompt='try again')
        self.f.finish(job)
        self.assertEqual(len(self.f.sent),1)
        ch.finish('accepted')
        self.assertEqual(self.items(),[])
        self.assertEqual(self.f.op(packet)['status'],'accepted')

    def test_unknown_only_removes_local_copy(self):
        job,ch=self.running()
        self.f.op(self.f.args('one'))
        future=self.pool.submit(self.remote,self.click(self.items()[0]))
        self.claim(ch,future)
        ch.close()
        self.assertEqual(future.result()['status'],'unknown')
        self.f.change('cancel',self.items()[0])
        self.f.finish(job)
        self.assertEqual(self.items(),[])
        self.assertEqual(len(self.f.sent),1)
        self.assertEqual(self.db.execute('SELECT status FROM steer_receipts').fetchone()[0],'unknown')

    def test_requester_crash_recovers_before_and_after_claim(self):
        job,ch=self.running()
        self.f.op(self.f.args('one'))
        for claimed in [False,True]:
            packet=self.click(self.items()[0])
            with patch.object(steer,'wait',side_effect=RuntimeError('lost client')):
                with self.assertRaises(RuntimeError):self.f.op(packet)
            if claimed:self.assertEqual(ch.claim(),'one')
            with self.db:self.db.execute("UPDATE steer_receipts SET expires=0")
            q=self.items()[0]
            self.assertEqual(q['status'],'unknown' if claimed else 'paused')
            if not claimed:
                self.assertIsNone(ch.claim())
                self.f.change('resume',q)
        ch.finish('accepted')
        self.assertEqual(self.items(),[])
        self.f.finish(job)
        self.assertEqual(len(self.f.sent),1)

    def test_wrong_thread_or_new_turn_cannot_retarget(self):
        job,ch=self.running()
        other,_=self.running('B')
        self.f.op(self.f.args('one'))
        packet=self.click(self.items()[0])
        with self.assertRaises(ValueError):self.f.op(dict(packet,job_id=other['id']))
        ch.close()
        self.live(job,turn='later')
        self.assertNotIn('now',self.items()[0])
        self.assertEqual(self.f.op(packet)['status'],'rejected')
        self.assertEqual(self.items()[0]['status'],'paused')
        self.f.finish(job)
        self.assertEqual(self.f.sent,[('A','seed'),('B','seed')])

    def test_draining_queue_wins_race_and_old_click_cannot_resend(self):
        job,ch=self.running()
        self.f.op(self.f.args("queued"))
        packet=self.click(self.items()[0])
        self.f.finish(job)
        with self.assertRaises(ValueError):self.f.op(packet)
        self.assertEqual(len(self.f.sent),2)
        self.assertIsNone(ch.claim())

    def test_hold_for_permission_changes_and_incompatible_options(self):
        job,ch=self.running()
        self.f.op(self.f.args('wait',after=job['id']))
        for opts in [dict(model='other'),dict(reasoning_effort='high'),dict(permission_mode='read'),
                     dict(extra_dirs=[self.f.path]),dict(prompt='x'*24001)]:
            req=self.f.args('different')
            req['args'].update(opts)
            self.f.op(req)
        self.assertFalse(any(q.get('now') for q in self.items()))
        self.f.op(self.f.args('one'))
        packet=self.click(self.items()[-1])
        with self.db:self.db.execute("UPDATE jobs SET native_json='{}'")
        self.assertNotIn('now',self.items()[-1])
        self.assertEqual(self.f.op(packet)['status'],'rejected')
        self.assertIsNone(ch.claim())

    def test_new_main_room_queue_before_live_connection(self):
        start=poly.create(bridge,self.db,self.f.path,
            dict(engine='codex',prompt='seed',cwd=self.f.path,project_id='unassigned'))
        root=start['root']
        packet=dict(method='app_poly_send',action='turns',op='submit',token='main',args=dict(
            root=root,target='',kind='say',prompt='follow',engine='codex',version=1,project_id='unassigned'))
        self.f.op(packet)
        self.assertNotIn('now',self.items(root=root)[0])
        ch=self.live(start['job'])
        q=self.items(root=root)[0]
        future=self.pool.submit(self.remote,self.click(q))
        self.assertEqual(self.claim(ch,future),'follow')
        ch.finish('accepted')
        self.assertEqual(future.result()['status'],'accepted')
        self.assertEqual(self.items(root=root),[])
        self.f.op(dict(packet,token='other',args=dict(packet['args'],prompt='@Codex test')))
        self.assertNotIn('now',self.items(root=root)[0])

    def test_main_implicit_anchor_can_send_while_explicit_reply_stays_in_queue(self):
        room=test_reply_context.ReplyContext()
        self.addCleanup(room.doCleanups)
        room.setUp()
        job=room.send(prompt='running')
        with room.db:
            room.db.execute("""UPDATE jobs SET status='running',worker_pid=?,resolved_session_id='first'
                                WHERE id=?""",(os.getpid(),job['id']))
        channel=steer.Channel(room.db,job['id'],'codex','first','turn')
        self.addCleanup(channel.close)
        room.queue(prompt='correction',anchor_seq=room.anchor,model='',reasoning_effort='')
        room.queue(prompt='explicit',reply_to=[room.anchor])
        room.queue(prompt='branch',kind='call')
        ordinary,quoted,branch=turns.listing(room.db,dict(root=room.root))['items']
        self.assertEqual(ordinary['now'],dict(job_id=job['id'],turn_id='turn'))
        self.assertNotIn('now',quoted)
        self.assertNotIn('now',branch)
        with room.db:room.db.execute("UPDATE jobs SET permission_mode='full' WHERE id=?",(job['id'],))
        self.assertNotIn('now',turns.listing(room.db,dict(root=room.root))['items'][0])

    def test_agy_live_channel_works_until_lease_or_worker_changes(self):
        def request(prompt):
            req=self.f.args(prompt)
            req['args']['engine']='agy'
            return self.f.op(req)
        job=request('seed')['job']
        ch=self.live(job)
        request('correction')
        first=self.items(target='agy:A')[0]
        future=self.pool.submit(self.remote,self.click(first))
        self.assertEqual(self.claim(ch,future),'correction')
        ch.finish('accepted')
        self.assertEqual(future.result()['status'],'accepted')
        request('second')
        with self.db:self.db.execute('UPDATE steer_live SET seen=0')
        self.assertNotIn('now',self.items(target='agy:A')[0])
        with self.db:self.db.execute('UPDATE steer_live SET seen=?,pid=pid+1',(time.time(),))
        self.assertNotIn('now',self.items(target='agy:A')[0])
