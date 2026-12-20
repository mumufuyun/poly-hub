"""Local delivery uses a client UUID, not prompt text, time or the newest reply."""
from contextlib import nullcontext
from pathlib import Path
import sys
import tempfile
from unittest import TestCase, mock

sys.path.insert(0,str(Path(__file__).resolve().parents[1]/'server'))
import bridge
import codex_native as native
import hub_store as hs


class QueueTests(TestCase):
    def setUp(self):
        folder=tempfile.TemporaryDirectory()
        self.addCleanup(folder.cleanup)
        self.db=hs.open_db(folder.name)
        self.addCleanup(self.db.close)
        self.sid="abcdef10-0001-4023-bcd1-111111111111"
        with self.db:
            self.db.execute("INSERT INTO jobs(id,engine,session_id,cwd,prompt,status,created_at) VALUES ('a','codex',?,?,?,'running',?)",
                            (self.sid,folder.name,"same","2026-12-14"))
        self.job=self.db.execute("SELECT * FROM jobs WHERE id='a'").fetchone()
        self.settings=dict(model="sample",effort="high",cwd=str(Path(folder.name).resolve()),previous="prev",provider="p")
    def test_config(self):
        def diff(*args):return native.differences(self.settings,*args)
        here=self.settings["cwd"]
        self.assertFalse(diff("sample","high",here,[]))
        self.assertIn("推理强度",diff("sample","low",here,[]))
        self.assertIn("模型",diff("other","high",here,[]))
        self.assertIn("工作目录",diff("sample","high","/tmp",[]))
        self.assertIn("额外",diff("sample","high",here,["/tmp"]))
    def test_dispatch_requires_bound_confirmation(self):
        self.assertTrue(native.change(self.db,"a",{},dict(phase="confirm",token="a"*64)))
        def submit(token):
            return bridge.cmd_dispatch(self.db,"unused",dict(engine="codex",return_job_id="a",workspace_approval=token,prompt=""))
        with self.assertRaises(ValueError):submit("0"*64)
        self.assertTrue(submit("a"*64)["ok"])
        with self.assertRaises(ValueError):submit("a"*64)
        self.assertEqual(self.db.execute("SELECT count(*) FROM jobs").fetchone()[0],1)
    def test_config_changed_does_not_send(self):
        rpc=mock.Mock()
        with mock.patch.object(native,"server",return_value=nullcontext(rpc)), mock.patch.object(native,"snapshot",side_effect=[self.settings,dict(self.settings,effort="low")]):
            with self.assertRaisesRegex(native.NativeError,"已更新"):
                native.deliver(self.db,self.job,"cli","same","sample","high",[])
        rpc.assert_not_called()
    def test_active_or_existing_queue_never_enqueued(self):
        for q in ([{"id":"not-mine"}],[]):
            rpc=mock.Mock(side_effect=[dict(thread=dict(id=self.sid)),dict(data=q),dict(data=[{"status":"inProgress"}])])
            with self.assertRaisesRegex(native.NativeError,"未发送"):native.snapshot(rpc,self.sid)
            self.assertNotIn("thread/queue/add",[c.args[0] for c in rpc.call_args_list])
    def test_verified_completion_leaves_room_for_question_and_second_turn(self):
        def enqueue(method,**kwargs):
            self.assertEqual(method,"thread/queue/add")
            return dict(queuedSubmission=dict(id='q',clientUserMessageId=kwargs['clientUserMessageId']))
        def completed(rpc,db,jid,sid,cid,qid,prev):
            self.assertTrue(native.change(db,jid,native.read(db,jid),dict(phase="active",client=cid,turn="t")))
            return "HUB_ASK: question"
        with mock.patch.object(native,"server",return_value=nullcontext(enqueue)),mock.patch.object(native,"snapshot",return_value=self.settings),mock.patch.object(native,"track",side_effect=completed):
            for text in ["first","answer"]:
                self.assertEqual(native.deliver(self.db,self.job,"cli",text,"sample","high",[]),"HUB_ASK: question")
                self.assertEqual(native.read(self.db,"a"),{})
    def test_lost_ack_does_not_retry(self):
        rpc=mock.Mock(side_effect=OSError("transport"))
        with mock.patch.object(native,"server",return_value=nullcontext(rpc)),mock.patch.object(native,"snapshot",return_value=self.settings):
            with self.assertRaisesRegex(native.NativeError,"核对"):
                native.deliver(self.db,self.job,"cli","same","sample","high",[])
        self.assertEqual(rpc.call_count,1)
        self.assertEqual(rpc.call_args.args[0],"thread/queue/add")
    def test_turn_mapping_and_concurrent_user(self):
        other={"id":"other","items":[{"type":"userMessage","clientId":"other"}]}
        ours={"id":"target","items":[{"type":"userMessage","clientId":"unique"},{"type":"agentMessage","phase":"final_answer","text":"ok"},{"type":"agentMessage","phase":"commentary","text":"noise"}],"status":"completed"}
        rpc=mock.Mock(side_effect=[dict(data=[other],nextCursor="previous"),dict(data=[ours])])
        self.assertEqual(native.final_answer(native.find_turn(rpc,self.sid,"prev","unique")),"ok")
        self.assertIsNone(native.find_turn(mock.Mock(return_value=dict(data=[other])),self.sid,"prev","unique"))
    def test_withdraw_race_keeps_tracking_matching_turn(self):
        native.change(self.db,"a",{},dict(phase="withdraw"))
        rpc=mock.Mock(side_effect=[dict(data=[dict(id="q",clientUserMessageId="c")]),dict(deleted=False)])
        turn=dict(id="t",items=[dict(type="agentMessage",text="done")],status="completed",completedAt=1)
        with mock.patch.object(native,"find_turn",return_value=turn):
            self.assertEqual(native.track(rpc,self.db,"a",self.sid,"c","q","prev"),"done")
    def test_timeout_removes_only_our_pending_message(self):
        native.change(self.db,"a",{},dict(phase="pending"))
        rpc=mock.Mock(side_effect=[dict(data=[dict(id="other",clientUserMessageId="d"),dict(id="q",clientUserMessageId="c")]),dict(deleted=True)])
        with mock.patch.object(native,"PICKUP_SECONDS",0),self.assertRaisesRegex(native.NativeError,"已撤回"):
            native.track(rpc,self.db,"a",self.sid,"c","q","prev")
        rpc.assert_called_with("thread/queue/delete",threadId=self.sid,queuedSubmissionId="q")
    def test_stop_never_kills_native_process(self):
        native.change(self.db,"a",{},dict(phase="active"))
        with mock.patch.object(hs,"terminate_process_group") as kill:
            r=bridge.cmd_cancel_job(self.db,mock.Mock(job_id="a"))
            self.assertIn("原会话",r["message"])
            kill.assert_not_called()
        self.assertEqual(native.read(self.db,"a")["phase"],"active")
