"""Fixture subprocesses use only synthetic protocol messages and a temporary DB."""
import json,os,sys,tempfile,time
from pathlib import Path
from unittest import TestCase,mock
from concurrent.futures import ThreadPoolExecutor
sys.path.insert(0,str(Path(__file__).resolve().parents[1]/'server'))
import hub_store as hs,interactive_acp,live_input,codex_native,bridge,worker,turns
K="session_99326781-2355-4ff1-b8db-9fe3cf3faae2"
D="session-fixture"
C=K[8:]
script=r'''
import json,sys
from pathlib import Path
def send(**k):print(json.dumps(k),flush=True)
def read():
 line=sys.stdin.readline()
 if not line:sys.exit()
 with open("wire","a") as f:f.write(line)
 return json.loads(line)
kim=sys.argv[1:]==["acp"]
assert kim or sys.argv[1:]==["--profile","acp"]
engine="Kimi Code CLI" if kim else "deepseek-harness-acp"
sid="session_99326781-2355-4ff1-b8db-9fe3cf3faae2" if kim else "session-fixture"
while True:
 m=read()
 method=m["method"]
 if method=="initialize":
  assert "form" in m['params']['clientCapabilities']['elicitation']
  result=dict(protocolVersion=1,agentInfo=dict(name=engine),agentCapabilities=dict(sessionCapabilities=dict(resume={},additionalDirectories={})))
 elif method in ("session/new","session/resume"):
  result=dict(modes=dict(currentModeId="default"))
  if method=="session/new":result["sessionId"]=sid
  else:assert m["params"]["sessionId"]==sid
 elif method=="session/set_model":result={}
 elif method=="session/prompt":
  p=m['params']
  assert p["sessionId"]==sid
  if kim:
   options=[{"const":s,"title":s} for s in ["甲","乙","丙"]]
   send(id=41,method="elicitation/create",params=dict(sessionId=sid,toolCallId="ask1",message="问题",mode="form",
      requestedSchema=dict(type="object",properties=dict(q0=dict(type="string",title="选择方案",oneOf=options),
       q1=dict(type="array",title="选择范围",items=dict(anyOf=options))),required=["q0","q1"])))
   assert read()==dict(jsonrpc="2.0",id=41,result=dict(action="accept",content=dict(q0="乙",q1=["甲","丙"])))
  else:
   tool=dict(toolCallId="op1",sessionUpdate="tool_call",title="读取样例",rawInput=dict(path="mock.csv"),status="in_progress")
   send(method="session/update",params=dict(sessionId=sid,update=tool))
   send(id=42,method="session/request_permission",params=dict(sessionId=sid,toolCall=dict(toolCallId="op1"),
        options=[dict(kind=k,optionId=k) for k in ("allow_once","allow_always","reject_once")]))
   assert read()["result"]["outcome"]["optionId"]=="reject_once"
  send(method="session/update",params=dict(sessionId=sid,update=dict(sessionUpdate="agent_message_chunk",content=dict(type="text",text="完成"))))
  result=dict(stopReason="end_turn")
 else:raise AssertionError(method)
 send(id=m["id"],result=result)
'''
class Interactions(TestCase):
 def setUp(self):
    tmp=tempfile.TemporaryDirectory()
    self.addCleanup(tmp.cleanup)
    self.root=Path(tmp.name).resolve()
    self.db=hs.open_db(tmp.name)
    self.addCleanup(self.db.close)
    self.exe=self.root/"fixture"
    self.exe.write_text("#!"+sys.executable+"\n"+script)
    self.exe.chmod(0o700)
    with self.db:
        self.db.execute("INSERT INTO jobs(id,engine,session_id,cwd,prompt,status,created_at) VALUES('a','codex',?,?,'test','running','now')",(C,tmp.name))

 def exchange(self,engine,sid,choices):
    with self.db:self.db.execute("UPDATE jobs SET engine=?,session_id=?,permission_mode=?",(engine,sid,"manual" if engine=="kimi" else "interactive"))
    def work():
        db=hs.open_db(str(self.root))
        try:
            job=db.execute("SELECT * FROM jobs").fetchone()
            return interactive_acp.execute(db,job,[str(self.exe)],sid,"  literal @abc  ","alias" if engine=="kimi" else "",[str(self.root)] if not sid else [])
        finally:db.close()
    original=live_input.ask
    with mock.patch.object(live_input,"ask",side_effect=lambda *a,**kw:original(*a,**kw,timeout=4)),ThreadPoolExecutor(1) as pool:
        future=pool.submit(work)
        cards=[]
        while not future.done():
            for card in live_input.pending(self.db):
                choice,text=choices[len(cards)]
                cards.append(card)
                if card.get("fixed"):
                    with self.assertRaises(ValueError):live_input.answer(self.db,dict(job="a",choice="yes",text="不在选项",token=card["token"]))
                answer=dict(job="a",token=card["token"],choice=choice,text=text)
                live_input.answer(self.db,answer)
                with self.assertRaises(ValueError):live_input.answer(self.db,answer)
            time.sleep(.02)
        rc=future.result()
    wire=list(map(json.loads,(self.root/"wire").read_text().splitlines()))
    prompt,=[m for m in wire if m.get("method")=="session/prompt"]
    self.assertEqual(prompt["params"]["prompt"][0]["text"],"  literal @abc  ")
    self.assertFalse(live_input.pending(self.db))
    return rc,cards,wire

 def test_kimi_single_multi_resume(self):
    rc,cards,wire=self.exchange("kimi",K,[("yes","乙"),("yes",'["甲","丙"]')])
    self.assertTrue(rc[2][0],rc)
    self.assertEqual([x["multiple"] for x in cards],[False,True])
    self.assertNotEqual(cards[0]["token"],cards[1]["token"])
    self.assertEqual(wire[1]["method"],"session/resume")
    self.assertEqual(wire[2]["params"]["modelId"],"alias")
 def test_kimi_new_dirs(self):
    rc,_,wire=self.exchange("kimi","",[("yes","乙"),("yes",'["甲","丙"]')])
    self.assertTrue(rc[2][0],rc)
    self.assertEqual(wire[1]["params"]["additionalDirectories"],[str(self.root)])
 def test_deepseek_single_reject(self):
    rc,cards,wire=self.exchange("deepseek",D,[("no","")])
    resume,=[m for m in wire if m.get("method")=="session/resume"]
    self.assertEqual(resume["params"]["sessionId"],D)
    self.assertFalse(rc[2][0],rc)
    self.assertIn("mock.csv",cards[0]["detail"])
    self.assertEqual(cards[0]["scope"],"once")
 def test_owner_pending_and_clear(self):
    state=dict(phase="active",turn="a")
    self.assertTrue(codex_native.change(self.db,"a",{},state))
    flags=[]
    def rpc(method,**args):return dict(thread=dict(id=C,status=dict(type="active",activeFlags=flags)))
    for flag,text in (("waitingOnUserInput","回答"),("waitingOnApproval","批准")):
        flags[:]=[flag]
        codex_native.owner_status(rpc,self.db,"a",C,codex_native.read(self.db,"a"))
        card,=live_input.pending(self.db)
        self.assertIn(text,card["question"])
        with self.assertRaises(ValueError):live_input.answer(self.db,dict(job="a",token=card["token"],choice="yes"))
        with mock.patch.object(codex_native.subprocess,"run") as open_app:
            codex_native.open_owner(self.db,dict(job="a",token=card["token"]))
            self.assertEqual(open_app.call_args.args[0],["/usr/bin/open","codex://threads/"+C])
    flags.clear()
    codex_native.owner_status(rpc,self.db,"a",C,codex_native.read(self.db,"a"))
    self.assertFalse(live_input.pending(self.db))
    with self.assertRaises(ValueError):codex_native.open_owner(self.db,dict(job="a",token=card["token"]))
 def test_form_text_and_choice(self):
    props=dict(summary=dict(type="string",title="描述"),scope=dict(type="string",enum=["周","月"]))
    form=dict(requestedSchema=dict(type="object",properties=props,required=list(props)))
    with mock.patch.object(live_input,"ask",side_effect=["本周的新增流量","周"]) as ask:
        result=live_input.form(self.db,"a",form,"模拟助手",allow_text=True)
        self.assertEqual(result,dict(action="accept",content={"summary":"本周的新增流量","scope":"周"}))
        self.assertEqual([call.kwargs["fixed"] for call in ask.call_args_list],[False,True])

 def test_secret_never_reaches_form(self):
    props=dict(safe=dict(type="string"),key=dict(type="string",writeOnly=True))
    form=dict(requestedSchema=dict(type="object",properties=props))
    with mock.patch.object(live_input,"ask") as ask:
        with self.assertRaises(ValueError):live_input.form(self.db,"a",form,"模拟助手",allow_text=True)
        ask.assert_not_called()

 def test_bad_permissions_never_enqueued(self):
    for engine,mode in [("kimi","read"),("codex","typo"),("agy","read"),("deepseek","read")]:
        with self.assertRaises(ValueError):turns.check_args("app_dispatch",dict(engine=engine,permission_mode=mode,prompt="p",project_id="x"))
