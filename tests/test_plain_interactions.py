"""Exercise dispatch, worker, Codex stdio and the panel's reply path with no real services."""
from concurrent.futures import ThreadPoolExecutor
import json
from pathlib import Path
import sys
from tempfile import TemporaryDirectory
import time
from unittest import TestCase, mock

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "server"))
import bridge, codex_rpc, hub_store, live_input, worker


# Simulate only the Codex process. Keep the actual RPC reader, request routing,
# SQLite-backed wait and panel answer handling. No shell commands are executed.
SERVER = r"""
import json, sys
from pathlib import Path

def emit(**msg):
    print(json.dumps(msg), flush=True)

assert sys.argv[1:] == ["app-server", "--stdio"]
fixture = json.loads(Path("fixture.json").read_text())
sid = fixture["sid"]
thread = {"id":sid, "path":str(Path("rollout-"+sid+".jsonl").resolve()),
          "cwd":str(Path.cwd()),"model":"fixture"}
client = None
with open("received.jsonl", "a", encoding="utf-8") as trace:
    for line in sys.stdin:
        trace.write(line)
        trace.flush()
        msg = json.loads(line)
        method = msg.get("method")
        if method == "initialized":
            continue
        if method == "initialize":
            result = {}
        elif method == "thread/read":
            result = {"thread":thread}
        elif method == "thread/queue/list":
            result = {"data":[]}
        elif method == "thread/queue/add":
            client = msg["params"]["clientUserMessageId"]
            result = {"queuedSubmission":{"id":"queued","clientUserMessageId":client}}
        elif method == "thread/turns/list":
            result = {"data":[{"id":"previous","status":"completed"}]}
            if client:
                result = {"data":[{"id":"current","status":"completed","completedAt":1,"items":[
                    {"type":"userMessage","clientId":client},{"type":"agentMessage","text":"队列结果"}]}]}
        elif method == "thread/resume":
            if fixture["owner"]:
                emit(id=msg["id"],error={"message":"thread "+sid+" already has an active writer"})
                continue
            result = {"thread":thread,"cwd":str(Path.cwd()),"sandbox":{"type":"workspaceWrite"},
                      "approvalPolicy":"on-request"}
        elif method == "turn/start":
            emit(id=msg["id"], result={"turn":{"id":"current"}})
            for request in fixture["requests"]:
                emit(**request)
                reply = sys.stdin.readline()
                trace.write(reply)
                trace.flush()
                if not reply or "error" in json.loads(reply):
                    sys.exit(0)
            emit(method="item/completed",params={"threadId":sid,"turnId":"current",
                "item":{"type":"agentMessage","phase":"final_answer","text":"样例结果"}})
            emit(method="turn/completed",params={"threadId":sid,"turn":{"id":"current","status":"completed"}})
            continue
        else:
            raise AssertionError(method)
        emit(id=msg["id"], result=result)
"""


class PlainInteractions(TestCase):
    sid = "11111111-2222-4333-8444-555555555555"
    prompt = "  请保留这个链接和缩进\n\n    https://sample.feishu.cn/docx/ExampleDoc123456\n下一行 🚀  \n"

    def setUp(self):
        temp = TemporaryDirectory()
        self.addCleanup(temp.cleanup)
        self.root = Path(temp.name).resolve()
        self.db = hub_store.open_db(str(self.root))
        self.addCleanup(self.db.close)
        self.exe = self.root / "codex-fixture"
        self.exe.write_text("#!/usr/bin/env python3\n" + SERVER)
        self.exe.chmod(0o700)
        context = dict(cwd=str(self.root),sandbox_policy={"type":"workspace-write"},approval_policy="on-request")
        (self.root / ("rollout-"+self.sid+".jsonl")).write_text(json.dumps(dict(type="turn_context",payload=context)))

    def exchange(self, requests, choices, *, owner=False, mode="", submitted=True):
        (self.root / "fixture.json").write_text(json.dumps(dict(sid=self.sid,requests=requests,owner=owner)))
        with mock.patch.object(bridge, "launch", side_effect=lambda db,d,jid,cwd: jid):
            jid = bridge.cmd_dispatch(self.db, str(self.root), dict(engine="codex", session_id=self.sid, permission_mode=mode,
                cwd=str(self.root), project_id="unassigned", prompt=self.prompt))
        cards = []
        with mock.patch.object(worker.ar,"find_bin",return_value=str(self.exe)), \
             mock.patch.object(worker.room_docs,"prefetch",return_value=[]) as prefetch, \
             mock.patch.object(codex_rpc,"ask",side_effect=lambda *a,**kw: live_input.ask(*a,**kw,timeout=5)), \
             ThreadPoolExecutor(max_workers=1) as pool:
            future = pool.submit(worker.run_job,str(self.root),jid)
            deadline = time.monotonic() + 8
            while not future.done() and time.monotonic() < deadline:
                for card in live_input.pending(self.db):
                    self.assertEqual(card["id"],jid)
                    self.assertLess(len(cards),len(choices),card)
                    choice, text = choices[len(cards)]
                    cards.append(card)
                    answer = dict(action="answer_native",job=jid,token=card["token"],choice=choice,text=text)
                    result = bridge.cmd_dispatch(self.db,str(self.root),
                        dict(engine="poly",prompt="",session_id=json.dumps(answer)))
                    self.assertTrue(result["ok"])
                time.sleep(.015)
            rc = future.result(timeout=2)
        job = self.db.execute("SELECT * FROM jobs WHERE id=?",(jid,)).fetchone()
        log = self.root / "received.jsonl"
        self.assertTrue(log.exists(),job["error"])
        wire = [json.loads(line) for line in log.read_text().splitlines()]
        turns = [m for m in wire if m.get("method") in ("turn/start","thread/queue/add")]
        if not submitted:
            self.assertEqual(turns,[])
            self.assertEqual((rc,job["status"]),(1,"failed"))
            self.assertFalse(live_input.pending(self.db))
            self.assertEqual(len(cards),len(choices))
            return rc,job,cards,[]
        self.assertEqual([m["method"] for m in turns],["thread/queue/add" if owner else "turn/start"],job["error"])
        self.assertEqual(turns[0]["params"]["threadId"],self.sid)
        self.assertEqual(turns[0]["params"]["input"],[dict(type="text",text=self.prompt)])
        self.assertEqual(job["prompt"],self.prompt)
        self.assertEqual(job["resolved_session_id"],self.sid)
        self.assertEqual(len(cards),len(choices),job["error"])
        self.assertFalse(live_input.pending(self.db))
        prefetch.assert_not_called()
        replies = [m for m in wire if "method" not in m]
        self.assertEqual([x["id"] for x in replies],[x["id"] for x in requests])
        return rc,job,cards,replies

    def request(self, rid, method, **params):
        return dict(id=rid, method=method, params={"threadId":self.sid,"turnId":"current",**params})

    def test_held_session_delivers_original_prompt_once_to_owner_queue(self):
        rc,job,_,_ = self.exchange([],[],owner=True)
        self.assertEqual((rc,job["status"],job["output"]),(0,"done","队列结果"))

    def test_question_then_approval_without_replaying_prompt(self):
        question = dict(id="format",question="输出格式？",options=[{"label":"表格"},{"label":"文本"}])
        requests = [self.request(1,"item/tool/requestUserInput",questions=[question]),
                    self.request(2,"item/commandExecution/requestApproval",command="pwd",
                                 availableDecisions=["acceptForSession","accept","decline"])]
        rc,job,cards,replies = self.exchange(requests,[("yes","表格"),("yes","")])
        self.assertEqual((rc,job["status"],job["output"]),(0,"done","样例结果"))
        self.assertEqual([c["kind"] for c in cards],["ask","confirm"])
        self.assertEqual(cards[0]["options"],["表格","文本"])
        self.assertIn("pwd",cards[1]["detail"])
        self.assertNotIn(cards[1].get("scope"),("session","policy"))
        self.assertNotEqual(cards[0]["token"],cards[1]["token"])
        self.assertEqual(replies[0]["result"],{"answers":{"format":{"answers":["表格"]}}})
        self.assertEqual(replies[1]["result"],{"decision":"accept"})

    def test_decline_prevents_false_success(self):
        req = self.request(1,"item/commandExecution/requestApproval",command="pwd")
        rc,job,_,replies = self.exchange([req],[("no","")])
        self.assertEqual(replies[0]["result"],{"decision":"decline"})
        self.assertEqual((rc,job["status"]),(1,"failed"))
        self.assertIn("拒绝",job["error"])

    def test_session_only_approval_reports_actual_scope(self):
        req = self.request(1,"item/commandExecution/requestApproval",command="pwd",
                           availableDecisions=["acceptForSession","decline"])
        rc,job,cards,replies = self.exchange([req],[("yes","")])
        self.assertEqual((rc,job["status"]),(0,"done"))
        self.assertEqual((cards[0]["kind"],cards[0]["scope"]),("confirm","session"))
        self.assertEqual(replies[0]["result"],{"decision":"acceptForSession"})

    def test_policy_only_approval_discloses_rule_and_returns_exact_decision(self):
        amendment = {"applyNetworkPolicyAmendment":{"host":"fixture.invalid","action":"allow"}}
        req = self.request(1,"item/commandExecution/requestApproval",command="fixture command",
                           availableDecisions=[amendment,"decline"])
        rc,job,cards,replies = self.exchange([req],[("yes","")])
        self.assertEqual((rc,job["status"]),(0,"done"))
        self.assertEqual((cards[0]["kind"],cards[0]["scope"]),("confirm","policy"))
        self.assertIn("fixture.invalid",cards[0]["detail"])
        self.assertEqual(replies[0]["result"],{"decision":amendment})

    def test_mcp_form_and_permission_are_separate_turn_scoped_replies(self):
        permissions = {"network":{"enabled":True}}
        requests = [self.request(1,"mcpServer/elicitation/request",turnId=None,mode="form",
                                 serverName="fixture",message="文件名",requestedSchema={
                                     "type":"object","properties":{"name":{"type":"string"}}}),
                    self.request(2,"item/permissions/requestApproval",permissions=permissions)]
        rc,job,cards,replies = self.exchange(requests,[("yes","demo.txt"),("yes","")])
        self.assertEqual((rc,job["status"]),(0,"done"))
        self.assertEqual([c["kind"] for c in cards],["ask","confirm"])
        self.assertEqual(replies[0]["result"],{"action":"accept","content":{"name":"demo.txt"}})
        self.assertEqual(replies[1]["result"],{"scope":"turn","permissions":permissions})

    def test_mcp_empty_schema_elicitation_prompts_confirm_and_returns_empty_object(self):
        requests = [self.request(1,"mcpServer/elicitation/request",turnId=None,mode="form",
                                 serverName="cua_repl",message='Allow Computer Use to use "Google Chrome"?',
                                 requestedSchema={"type":"object","properties":{}}),
                    self.request(2,"mcpServer/elicitation/request",turnId=None,mode="form",
                                 serverName="cua_repl",message='Allow Computer Use to use "Safari"?',
                                 requestedSchema={"type":"object","properties":{}})]
        rc,job,cards,replies = self.exchange(requests,[("yes",""),("no","")])
        self.assertEqual((rc,job["status"]),(0,"done"))
        self.assertEqual([c["kind"] for c in cards],["confirm","confirm"])
        self.assertNotIn("JSON Schema",cards[0]["detail"])
        self.assertEqual(replies[0]["result"],{"action":"accept","content":{}})
        self.assertEqual(replies[1]["result"],{"action":"decline"})

    def test_other_turn_cannot_request_approval(self):
        req = self.request(1,"item/commandExecution/requestApproval",command="pwd",turnId="previous")
        rc,job,_,replies = self.exchange([req],[])
        self.assertEqual((rc,job["status"]),(1,"failed"))
        self.assertNotIn("result",replies[0])
        self.assertIn("本轮不符",replies[0]["error"]["message"])

    def test_full_access_cannot_preapprove_permanent_change(self):
        amendment = {"applyNetworkPolicyAmendment":{"host":"fixture.invalid","action":"allow"}}
        request = self.request(1,"item/commandExecution/requestApproval",command="pwd",
                               availableDecisions=[amendment,"decline"])
        rc,job,cards,replies=self.exchange([request],[("no","")],mode="full")
        self.assertEqual((rc,job["status"]),(1,"failed"))
        self.assertEqual(cards[0]["scope"],"policy")
        self.assertEqual(replies[0]["result"],{"decision":"decline"})

    def test_selected_policy_must_not_fall_back_to_owner_queue(self):
        _,job,_,_=self.exchange([],[],owner=True,mode="read",submitted=False)
        self.assertIn("无法应用所选权限",job["error"])

    def test_turn_read_only_policy(self):
        rc,j,_,_=self.exchange([],[],mode="read")
        self.assertEqual((rc,j["permission_mode"]),(0,"read"))
        msgs=[json.loads(line) for line in (self.root/"received.jsonl").read_text().splitlines()]
        turn,=[m["params"] for m in msgs if m.get("method")=="turn/start"]
        self.assertEqual(turn["sandboxPolicy"],dict(type="readOnly",networkAccess=False))
        self.assertEqual(turn["approvalPolicy"],"never")
        self.assertTrue(next(m for m in msgs if m.get("method")=="thread/resume")["params"]["config"]["features.default_mode_request_user_input"])

    def test_turn_workspace_policy(self):
        rc,_,_,_=self.exchange([],[],mode="ask")
        self.assertEqual(rc,0)
        msgs=map(json.loads,(self.root/"received.jsonl").read_text().splitlines())
        turn,=[m["params"] for m in msgs if m.get("method")=="turn/start"]
        self.assertEqual(turn["sandboxPolicy"]["type"],"workspaceWrite")
        self.assertEqual(turn["approvalPolicy"],"on-request")

    def test_selected_full_access_handles_turn_without_second_decision(self):
        request = self.request(1,"item/commandExecution/requestApproval",command="pwd")
        rc,_,cards,replies=self.exchange([request],[],mode="full")
        self.assertEqual(rc,0)
        self.assertEqual(cards,[])
        self.assertEqual(replies[0]["result"],{"decision":"accept"})
        msgs=map(json.loads,(self.root/"received.jsonl").read_text().splitlines())
        turn,=[m["params"] for m in msgs if m.get("method")=="turn/start"]
        self.assertEqual(turn["sandboxPolicy"]["type"],"dangerFullAccess")
