"""End-to-end local stop receipts. Only the adapter child process is simulated."""
import json
import sys
import tempfile
import time
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path
from types import SimpleNamespace
from unittest import TestCase, mock

sys.path.insert(0,str(Path(__file__).resolve().parents[1]/"server"))
import agy_acp,bridge,codex_rpc,execution_control as control,hub_store as hs,live_input,worker


FIXTURE=r'''
import json,sys,time
from pathlib import Path
engine,case=json.loads(Path("config").read_text())
codex=engine=="codex"
sid={"kimi":"session_","deepseek":"session-"}.get(engine,"")+"12345678-1234-1234-1234-123456789abc"
tid="turn-001"
def emit(**msg):print(json.dumps(msg),flush=True)
def answer(m,**kw):emit(id=m["id"],result=kw)
def terminal(status,turn=tid,thread=sid):
    emit(method="turn/completed",params=dict(threadId=thread,turn=dict(id=turn,status=status)))
def block():
    deadline=time.monotonic()+6
    while not Path("release").exists() and time.monotonic()<deadline:time.sleep(.02)
def read():
    s=sys.stdin.readline()
    with open("wire","a") as wire:wire.write(s)
    return json.loads(s)
while True:
    m=read()
    op=m.get("method")
    if op=="initialize":
        names={"agy":"Antigravity ACP Server","kimi":"Kimi Code CLI","deepseek":"deepseek-harness-acp"}
        if codex:answer(m)
        else:answer(m,protocolVersion=1,agentInfo=dict(name=names[engine],version="1.6.1"))
    elif op=="initialized":continue
    elif op=="thread/start":answer(m,thread=dict(id=sid))
    elif op=="session/new":answer(m,sessionId=sid,modes=dict(currentModeId="default"),models={})
    elif op in ("turn/start","session/prompt"):
        if codex:answer(m,turn=dict(id=tid))
        else:prompt_id=m["id"]
        if case=="outside":
            if codex:terminal("interrupted")
            else:emit(id=prompt_id,result=dict(stopReason="cancelled"))
            break
        if case=="approval":
            if codex:emit(id=801,method="item/commandExecution/requestApproval",
                params=dict(threadId=sid,turnId=tid,command="pwd",availableDecisions=["accept","decline"]))
            else:emit(id=801,method="session/request_permission",params=dict(sessionId=sid,
                toolCall=dict(toolCallId="tool",title="Fixture",rawInput=dict(command="pwd")),
                options=[dict(kind=k,optionId=k) for k in ("allow_once","reject_once")]))
        elif case=="elicitation":
            emit(id=801,method="elicitation/create",params=dict(sessionId=sid,
                 requestedSchema=dict(type="object",properties=dict(choice=dict(type="string",enum=["A","B"])))))
        Path("started").touch()
    elif op in ("turn/interrupt","session/cancel"):
        if codex:
            assert op=="turn/interrupt" and m["params"]==dict(threadId=sid,turnId=tid)
            if case=="rejected":emit(id=m["id"],error=dict(code=-32600,message="already ended"))
            else:answer(m)
            terminal("interrupted",turn="unrelated")
            terminal("interrupted",thread="unrelated")
        else:
            assert op=="session/cancel" and m["params"]==dict(sessionId=sid) and "id" not in m
            if case in ("approval","elicitation"):
                reply=read()
                assert reply["id"]==801
                assert reply["result"]==({"action":"cancel"} if case=="elicitation" else {"outcome":{"outcome":"cancelled"}})
            emit(id=999,result=dict(stopReason="cancelled"))
        Path("received").touch()
        if case=="lost":break
        block()
        if case in ("completed","rejected"):
            if codex:
                emit(method="item/completed",params=dict(threadId=sid,turnId=tid,
                    item=dict(type="agentMessage",text="result")))
                terminal("completed")
            else:
                emit(method="session/update",params=dict(sessionId=sid,update=dict(sessionUpdate="agent_message_chunk",
                    content=dict(type="text",text="result"))))
                emit(id=prompt_id,result=dict(stopReason="end_turn"))
        elif codex:terminal("interrupted")
        else:emit(id=prompt_id,result=dict(stopReason="cancelled"))
        break
    else:raise AssertionError(op)
'''

class StopTransports(TestCase):
    def setUp(self):
        tmp=tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.root=Path(tmp.name).resolve()
        self.db=hs.open_db(str(self.root))
        self.addCleanup(self.db.close)
        self.exe=self.root/"test-adapter"
        self.exe.write_text("#!"+sys.executable+"\n"+FIXTURE)
        self.exe.chmod(0o700)

    def wait(self,condition):
        end=time.monotonic()+5
        while time.monotonic()<end:
            if condition():return
            if self.task.done():self.fail(dict(self.job()))
            time.sleep(.015)
        self.fail("not reached: "+str(dict(self.job())))

    def job(self):
        return self.db.execute("SELECT * FROM jobs WHERE id=?",(self.jid,)).fetchone()

    def stop(self):
        return bridge.cmd_cancel_job(self.db,SimpleNamespace(job_id=self.jid))

    def exercise(self,engine,case):
        (self.root/"config").write_text(json.dumps([engine,case]))
        mode={"deepseek":"interactive","kimi":"manual","agy":"interactive"}.get(engine,"")
        with mock.patch.object(bridge,"launch",side_effect=lambda db,d,jid,cwd:dict(job=jid)):
            self.jid=bridge.cmd_dispatch(self.db,str(self.root),dict(engine=engine,session_id="",
               project_id="unassigned",permission_mode=mode,prompt="test",cwd=str(self.root)))["job"]
        with mock.patch.object(worker.ar,"find_bin",return_value=str(self.exe)), \
             mock.patch.object(agy_acp,"compatible",return_value=True), \
             mock.patch.object(agy_acp,"CANCEL_WAIT",.55),mock.patch.object(codex_rpc,"INTERRUPT_WAIT",.55), \
             ThreadPoolExecutor(max_workers=1) as pool:
            self.task=pool.submit(worker.run_job,str(self.root),self.jid)
            try:
                if case!="outside":
                    self.wait(lambda:(self.root/"started").exists())
                    card=None
                    if case in ("approval","elicitation"):
                        self.wait(lambda:live_input.pending(self.db))
                        card,=live_input.pending(self.db)
                    self.assertEqual(self.stop()["stop_state"],"stopping")
                    if card:
                        self.assertFalse(live_input.pending(self.db))
                        with self.assertRaises(ValueError):
                            live_input.answer(self.db,dict(job=self.jid,choice="yes",text="A",token=card["token"]))
                    if case!="lost":
                        self.wait(lambda:(self.root/"received").exists())
                        if case in ("slow","rejected"):
                            self.wait(lambda:self.job()["stop_state"]=="unconfirmed")
                        else:
                            self.assertEqual(self.stop()["stop_state"],"stopping")
                            time.sleep(.05)
                        self.assertEqual(self.job()["status"],"running")
            finally:
                (self.root/"release").touch()
                if not self.task.done() and case!="outside" and not control.requested(self.db,self.jid):self.stop()
            self.task.result(8)
        row=self.job()
        if case=="lost":
            self.assertEqual((row["status"],row["stop_state"]),("failed","unconfirmed"))
        elif case in ("completed","rejected"):
            self.assertEqual((row["status"],row["output"],row["stop_state"]),("done","result",""),dict(row))
        else:
            self.assertEqual((row["status"],row["stop_state"]),("cancelled","stopped"),dict(row))
        wire=[json.loads(s) for s in (self.root/"wire").read_text().splitlines()]
        self.assertEqual(sum(m.get("method") in ("turn/interrupt","session/cancel") for m in wire),
                         int(case!="outside"))
        self.assertEqual(sum(m.get("method") in ("turn/start","session/prompt") for m in wire),1)
        self.assertFalse(live_input.pending(self.db))

    def test_codex_wrong_thread_and_turn_ignored_during_approval(self):
        self.exercise("codex","approval")

    def test_codex_ack_without_terminal_stays_unknown(self):
        self.exercise("codex","lost")

    def test_codex_late_cancel_after_timeout(self):
        self.exercise("codex","slow")

    def test_codex_natural_completion_after_rejected_interrupt(self):
        self.exercise("codex","rejected")

    def test_codex_actual_external_stop_receipt(self):
        self.exercise("codex","outside")

    def test_agy_cancel_outstanding_permission(self):
        self.exercise("agy","approval")

    def test_agy_late_cancel_after_timeout(self):
        self.exercise("agy","slow")

    def test_agy_closed_pipe_not_cancelled(self):
        self.exercise("agy","lost")

    def test_kimi_cancel_form(self):
        self.exercise("kimi","elicitation")

    def test_deepseek_cancel_permission(self):
        self.exercise("deepseek","approval")

    def test_deepseek_natural_completion_wins(self):
        self.exercise("deepseek","completed")
