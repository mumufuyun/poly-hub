"""A cancelled turn needs a receipt and cannot be silently reassigned to another writer."""
import json,os,sys,time,unittest
from contextlib import closing
from pathlib import Path
from types import SimpleNamespace
from unittest import mock
import test_followups
import test_native_queue

from test_followups import bridge,hs,turns
import execution_control as control
import codex_native,steer,worker

class Owner(unittest.TestCase):
    def setUp(self):
        q=test_native_queue.QueueTests()
        q.setUp()
        self.addCleanup(q.doCleanups)
        self.db=q.db
        self.sid=q.sid

    def cancel(self):
        return bridge.cmd_cancel_job(self.db,SimpleNamespace(job_id='a'))

    def test_direct_link_is_live_only_and_never_interrupts_the_other_client(self):
        req=dict(action="open_owner",job="a",for_stop=True)
        with mock.patch.object(codex_native.subprocess,'run') as launch:
            with self.assertRaises(ValueError):codex_native.open_owner(self.db,req)
            codex_native.change(self.db,'a',{},dict(phase="active",turn="T"))
            with self.assertRaises(ValueError):codex_native.open_owner(self.db,dict(req,for_stop=False))
            self.assertEqual(self.cancel()['stop_state'],'external')
            self.assertEqual(self.cancel()['job']['status'],'running')
            self.assertTrue(codex_native.open_owner(self.db,req)['ok'])
            launch.assert_called_once_with(['/usr/bin/open','codex://threads/'+self.sid],check=True,timeout=5)
            with self.db:control.finish(self.db,'a')
            with self.assertRaises(ValueError):codex_native.open_owner(self.db,req)

    def test_withdraw_pickup_race_only_terminal_owner_interrupt_is_a_receipt(self):
        codex_native.change(self.db,'a',{},dict(phase='pending',client='C',queue='Q'))
        self.assertEqual(self.cancel()['stop_state'],'stopping')
        turn=dict(id='T',status='interrupted',completedAt=None)
        finished=dict(turn,completedAt=123)
        remote=mock.Mock(side_effect=[dict(data=[]),dict(data=[finished])])
        with mock.patch.object(codex_native,'find_turn',side_effect=[turn,finished]),mock.patch.object(codex_native.time,'sleep'):
            with self.assertRaises(control.Interrupted):codex_native.track(remote,self.db,"a",self.sid,'C','Q','prev')
        self.assertEqual(remote.call_count,2)
        self.assertEqual(codex_native.read(self.db,'a')['phase'],'active')
        self.assertEqual(self.cancel()['stop_state'],'external')
        with self.db:control.finish(self.db,'a')
        self.assertEqual(self.cancel()['job']['status'],'cancelled')

    def test_resume_external_only_after_committed_terminal(self):
        for stamp in (None,123):
            rpc=mock.Mock(side_effect=[
                dict(thread=dict(id=self.sid,cwd="/tmp")),
                dict(data=[]),dict(data=[dict(status="interrupted",id="T",completedAt=stamp)])])
            if stamp is None:
                with self.assertRaises(codex_native.NativeError):codex_native.snapshot(rpc,self.sid)
            else:self.assertEqual(codex_native.snapshot(rpc,self.sid)["previous"],"T")

    def test_open_resolved_owner_when_session_started_here(self):
        with self.db:
            self.db.execute("UPDATE jobs SET resolved_session_id=session_id,session_id='' WHERE id='a'")
        codex_native.change(self.db,'a',{},dict(phase="active",turn="T"))
        with mock.patch.object(codex_native.subprocess,'run') as launch:
            codex_native.open_owner(self.db,dict(job="a",for_stop=True))
            launch.assert_called_once_with(['/usr/bin/open','codex://threads/'+self.sid],check=True,timeout=5)

    def test_jump_to_imported_active_thread_uses_exact_codex_lookup(self):
        def jump(sid):
            return bridge.cmd_dispatch(self.db,"",dict(engine="poly",prompt="",session_id=json.dumps(dict(
                action="open-owner",sid=sid,for_stop=True))))
        with mock.patch.object(codex_native.subprocess,"run") as launch, mock.patch.object(bridge,"exact_session") as find:
            with self.assertRaises(ValueError):jump("other://unsafe")
            find.return_value=None
            with self.assertRaises(ValueError):jump(self.sid)
            launch.assert_not_called()
            find.return_value=dict(engine="codex",id=self.sid)
            self.assertTrue(jump(self.sid)["ok"])
            launch.assert_called_once_with(["/usr/bin/open","codex://threads/"+self.sid],check=True,timeout=5)

    def test_normal_completion_wins(self):
        codex_native.change(self.db,'a',{},dict(phase='active',turn='T'))
        self.cancel()
        worker.finalize_job(self.db,'a','','done',self.sid,'完成','')
        done=self.cancel()
        self.assertEqual((done['job']['status'],done['stop_state']),('done',''))

class DurableControl(unittest.TestCase):
    def setUp(self):
        q=self.q=test_followups.FollowUps()
        q.setUp()
        self.addCleanup(q.doCleanups)
        self.db=q.db
        self.jid=q.op(q.args('active'))['job']['id']
        with self.db:
            self.db.execute("UPDATE jobs SET dispatch_state='submitted',resolved_session_id='A' WHERE id=?",(self.jid,))
        self.channel=steer.Channel(self.db,self.jid,'codex','A','current')
        self.addCleanup(self.channel.close)
    def cancel(self):
        return bridge.cmd_cancel_job(self.db,SimpleNamespace(job_id=self.jid))

    def test_stop_closes_input_and_pauses_every_queued_revision_on_this_lane(self):
        q=self.q
        for msg in ('1','2','3'):q.op(q.args(msg))
        snapshot=q.op(dict(action="turns",op="list",target="codex:A"))
        self.assertTrue(all('now' in r for r in snapshot["items"]))
        with mock.patch.object(hs,"terminate_process_group") as kill:
            self.assertEqual(self.cancel()['stop_state'],'stopping')
            self.assertEqual(self.cancel()['job']['status'],'running')
            kill.assert_not_called()
        self.assertIsNone(self.channel.claim())
        self.assertEqual(steer.capabilities(self.db,[self.jid]),[])
        with self.db:control.finish(self.db,self.jid)
        turns.drain(bridge,self.db,q.path)
        self.assertEqual([r['status'] for r in q.op(dict(action="turns",op="list",target="codex:A"))["items"]],['paused']*3)
        self.assertEqual(len(q.sent),1)

    def test_no_ack_stays_running_until_real_exit(self):
        self.cancel()
        with self.db:self.db.execute("UPDATE jobs SET stop_requested_at=? WHERE id=?",(time.time()-30,self.jid))
        hs.reconcile_stale_jobs(self.db)
        self.assertEqual(self.cancel()['stop_state'],'unconfirmed')
        self.assertEqual(self.cancel()['job']['status'],'running')
        worker.finalize_job(self.db,self.jid,'','done','A','正常完成','')
        self.assertEqual(self.cancel()['job']['status'],'done')

    def test_lost_owner_is_not_cancelled_or_replayed(self):
        self.cancel()
        worker.finalize_job(self.db,self.jid,'','failed','A','','连接中断')
        reply=self.cancel()
        self.assertEqual(reply['job']['status'],'failed')
        self.assertEqual(reply['stop_state'],'unconfirmed')
        self.assertEqual(reply['job']['delivery_state'],'unknown')
        self.assertEqual(len(self.q.sent),1)
