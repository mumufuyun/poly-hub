"""End-to-end worker tests with local stub CLIs. No real session or project is touched."""
import json
from pathlib import Path
import sys
from unittest import TestCase,mock
import test_mentions
import agy_review as review
import mentions,bridge,worker,poly

class Recovery(TestCase):
    def setUp(self):
        self.case=test_mentions.Coordination()
        self.case.setUp()
        self.addCleanup(self.case.doCleanups)
        c=self.case
        c.steps[0]["access"]="edit"
        c.steps.append(dict(id=4,task="测试",after=[3],access="read"))
        self.db=c.db
        self.store=c.base/"native"
        c.patch(review.transcript.ar,"AGY_STORES",new=[("agy-cli",self.store)])
        self.mode="complete"
        self.sid="agy-reviewed"
        self.history=[]
        self.count=0
        original=c.fake
        def command(**kwargs):
            prompt=kwargs["prompt"]
            if kwargs["engine"]!="agy" or (not prompt.endswith(c.steps[2]["task"]) and prompt!=review.FOLLOWUP):
                return original(**kwargs)
            self.history.append(kwargs)
            self.assertEqual(kwargs["agy_mode"],"isolated_plan" if prompt==review.FOLLOWUP else "execute")
            response=dict(status="SUCCESS",conversation_id=self.sid,response="")
            path=self.store/"brain"/self.sid/".system_generated/logs/transcript.jsonl"
            path.parent.mkdir(parents=True,exist_ok=True)
            rows=[dict(type="USER_INPUT",content="<USER_REQUEST>\n"+prompt+"\n</USER_REQUEST>")]
            warning=""
            if prompt==review.FOLLOWUP:
                self.assertEqual(kwargs["session_id"],self.sid)
                rows.append(dict(type="PLANNER_RESPONSE",tool_calls=[dict(name="run_command")] if self.mode=="tools" else []))
                response["response"]=json.dumps(dict(complete=self.mode!="blocked",result="审核有结论",evidence="页面文件的按钮",limitations="未核对辅助资料"))
                if self.mode=="second":response["denied_actions"]=[dict(action="command")]
                if self.mode=="empty":response["response"]=""
                if self.mode=="mismatch":response["conversation_id"]="wrong"
                if self.mode=="malformed":response["response"]="ok"
                if self.mode=="cancel":
                    db=worker.hs.open_db(c.d)
                    try:
                        jid=db.execute("select job from studio_parts where role='lead'").fetchone()[0]
                        bridge.cmd_cancel_job(db,test_mentions.SimpleNamespace(job_id=jid))
                    finally:db.close()
            elif self.mode in ("ok","missing"):
                response["response"]="审核已完成" if self.mode=="ok" else "HUB_BLOCKED: 未取得必需文档"
            else:
                command='find "'+str(c.src)+'" -maxdepth 3 -iname "*任务*"'
                if self.mode=="other":command="unspecified"
                if self.mode=="runtime":command="which node python3; node -v; python3 --version"
                if self.mode!="no-read":
                    rows.extend([dict(type="PLANNER_RESPONSE",tool_calls=[dict(name="read_file")]),dict(type="GENERIC",status="DONE")])
                rows.extend([dict(type="PLANNER_RESPONSE",tool_calls=[dict(name="run_command",args=dict(CommandLine=json.dumps(command)))]),
                    dict(type="GENERIC",status="ERROR",error="permission check failed for command x\n"+command+"\n")])
                response["denied_actions"]=[dict(action="mcp" if self.mode=="mcp" else "command",display_name="Bash")]
                if self.mode!="silent":warning="jetski: no output produced — a tool required the command permission that headless mode cannot prompt for, so it was auto-denied."
            code=("import sys; print(sys.argv[1],file=sys.stderr); "
                  "open(sys.argv[3],sys.argv[4]).write(sys.argv[5]); print(sys.argv[2])")
            return [sys.executable,"-c",code,warning,json.dumps(response),str(path),
                    "a" if prompt==review.FOLLOWUP else "w","".join(json.dumps(r)+"\n" for r in rows)],None
        worker.build_command.side_effect=command

    def run_case(self,mode="complete"):
        self.mode=mode
        c=self.case
        jid=c.start(prompt="@Codex 设计 @Antigravity 文案 @Antigravity 审核 @Kimi 测试",
            invited=["codex","agy","agy","kimi"])["job"]["id"]
        worker.run_job(c.d,jid)
        return mentions.progress(self.db,jid)

    def args(self,progress,index=3):
        return dict(lead=progress["lead"],step=index,expected_job_id=progress["steps"][index-1]["job"],
            root="codex:abc",project_id="unassigned",version=poly.room(self.db,"codex:abc")["version"],downstream=True)

    def retry(self,p):
        self.mode="ok"
        jid=mentions.retry(bridge,self.db,self.case.d,p)["job"]["id"]
        worker.run_job(self.case.d,jid)
        return mentions.progress(self.db,jid)

    def test_automatic_recovery_once(self):
        p=self.run_case()
        self.assertEqual([s["status"] for s in p["steps"]],["done"]*4,p)
        self.assertEqual(len(self.history),2)
        self.assertIn("未核对辅助资料",p["steps"][2]["output"])
        self.assertIn("审核有结论",next(c["prompt"] for c in self.case.commands if c["engine"]=="kimi"))
        self.assertFalse(p["steps"][2]["retry"])

    def test_retry_with_dependents_no_redo(self):
        p=self.run_case("blocked")
        self.assertEqual([s["status"] for s in p["steps"]],["done","done","failed","skipped"])
        self.assertEqual(p["steps"][2]["retry"],[3,4])
        self.assertEqual(p["steps"][3]["retry"],[])
        self.assertFalse(any(j["engine"]=="kimi" for j in self.case.commands))
        request=self.args(p)
        self.case.commands.clear()
        with mock.patch.object(review,"approved_names",side_effect=AssertionError("not approved")):
            after=self.retry(request)
        self.assertEqual([s["status"] for s in after["steps"]],["done"]*4,after)
        self.assertEqual([c["engine"] for c in self.case.commands],["kimi","codex"])
        self.assertEqual([s["job"] for s in after["steps"][:2]],[s["job"] for s in p["steps"][:2]])
        self.assertEqual(mentions.progress(self.db,p["lead"])["steps"][2]["status"],"failed")
        self.assertEqual(mentions.progress(self.db,p["lead"])["steps"][2]["retry"],[])
        with self.assertRaises(ValueError):self.retry(request)
        with self.assertRaises(ValueError):self.retry(self.args(p))

    def test_retry_one_then_continue(self):
        p=self.run_case("second")
        self.assertEqual(len(self.history),2)
        a=self.retry(dict(self.args(p),downstream=False))
        self.assertEqual([s["status"] for s in a["steps"]],["done"]*3+["skipped"])
        self.assertEqual(a["steps"][3]["retry"],[4])
        b=self.retry(self.args(a,4))
        self.assertEqual([s["status"] for s in b["steps"]],["done"]*4)
        self.assertEqual(len(self.history),3)

    def test_scoped_confirmation(self):
        p=self.run_case("blocked")
        r=p["steps"][2]["search"]
        self.assertTrue(r)
        for diff in (dict(root="codex:other"),dict(step=2),dict(project_id="other"),dict(search="0"*64),
                     dict(expected_job_id="other"),dict(version=9),dict(step=4,expected_job_id="")):
            with self.assertRaises(ValueError):self.retry(dict(self.args(p),**diff))
        src=self.case.src
        for name in ("子目录/任务.md","子目录/二/三/过深任务.md",".隐藏任务","普通"):
            f=src/name;f.parent.mkdir(parents=True,exist_ok=True);f.write_text("绝不应返回文件内容")
        (src/"任务链接").symlink_to(src/"子目录")
        a=self.retry(dict(self.args(p),search=r["signature"]))
        self.assertEqual([s["status"] for s in a["steps"]],["done"]*4,a)
        text=self.history[-1]["prompt"]
        self.assertIn("子目录/任务.md",text)
        for t in ("绝不应返回文件内容","过深任务","隐藏任务","任务链接"):self.assertNotIn(t,text)

    def test_unsafe_lookups(self):
        job=dict(id="a",cwd=str(self.case.src))
        for text in ("find / -maxdepth 2 -name a","find . -maxdepth 8 -name a","find . -maxdepth 3 -iname '*'",
                     "find . -maxdepth 2 -name a -delete","find . -maxdepth 2 -name 'a;ls'","whoami","find ../ -maxdepth 1 -name x"):
            self.assertIsNone(review.search_request(job,dict(command=text)))

    def test_no_edit_retry(self):
        self.case.steps[2]["access"]="edit"
        p=self.run_case()
        self.assertEqual(len(self.history),1)
        self.assertIsNone(p["steps"][2]["search"])
        self.assertEqual(p["steps"][3]["status"],"skipped")

    def test_edit_runtime_block_retry_preserves_first_two_steps(self):
        self.case.steps[2]["access"]="edit"
        p=self.run_case("runtime")
        third=p["steps"][2]
        self.assertTrue(third["runtime"])
        self.assertIn("Node 和 Python",third["error"])
        self.assertEqual(third["retry"],[3,4])
        self.assertEqual(p["steps"][3]["status"],"skipped")
        self.assertEqual(len(self.history),1)
        self.case.commands.clear()
        after=self.retry(self.args(p))
        self.assertEqual([x["status"] for x in after["steps"]],["done"]*4)
        self.assertEqual([x["job"] for x in p["steps"][:2]],[x["job"] for x in after["steps"][:2]])
        self.assertEqual([c["engine"] for c in self.case.commands],["kimi","codex"])
        self.assertNotIn("不要调用终端",self.history[-1]["prompt"])
        self.assertNotIn("which node",self.history[-1]["prompt"])
        self.assertIn("审核已完成",self.case.commands[0]["prompt"])
        self.assertEqual(len(self.history),2)
        with self.assertRaises(ValueError):self.retry(self.args(p))

    def test_edit_blocked_result_never_advances(self):
        self.case.steps[2]["access"]="edit"
        p=self.run_case("missing")
        self.assertEqual([x["status"] for x in p["steps"]],["done","done","failed","skipped"])
        self.assertEqual(len(self.history),1)
        self.assertFalse(any(c["engine"]=="kimi" for c in self.case.commands))

    def test_cancel_race(self):
        p=self.run_case("cancel")
        self.assertEqual(p["phase"],"cancelled")
        self.assertFalse(any(c["engine"]=="kimi" for c in self.case.commands))
        self.assertFalse(p["steps"][2]["retry"])

    def failure(self,mode,turns):
        p=self.run_case(mode)
        self.assertEqual(len(self.history),turns)
        self.assertEqual([s["status"] for s in p["steps"]],["done","done","failed","skipped"],p)
        self.assertFalse(any(c["engine"]=="kimi" for c in self.case.commands))

for case in ("no-read","other","silent","mcp","missing","malformed","tools","empty","mismatch"):
    setattr(Recovery,"test_reject_"+case.replace("-","_"),lambda self,case=case:self.failure(
        case,1 if case in ("no-read","other","silent","mcp","missing") else 2))


class CommandPolicy(TestCase):
    def test_review_command(self):
        with mock.patch.object(worker.ar,"find_bin",return_value="/test/agy"):
            for text in (review.FOLLOWUP,"【Poly Hub 共享资料】资料"):
                cmd,err=worker.build_command("agy",text,"abc",Path.cwd(),"","","",Path("unused"),agy_mode="isolated_plan")
                self.assertIsNone(err)
                self.assertNotIn("--dangerously-skip-permissions",cmd)
                self.assertNotIn("--disable-slash-commands",cmd)
                self.assertIn("--sandbox",cmd)
                self.assertEqual(cmd[cmd.index("--mode")+1],"plan")
                self.assertEqual(cmd[cmd.index("--conversation")+1],"abc")
            cmd,_=worker.build_command("agy","/arbitrary","",Path.cwd(),"","","",Path("unused"),agy_mode="isolated_plan")
            self.assertIn("--disable-slash-commands",cmd)

    def test_edit_uses_native_edit_mode_only_for_wrapped_tasks(self):
        with mock.patch.object(worker.ar,"find_bin",return_value="/test/agy"):
            cmd,_=worker.build_command("agy","【Poly Hub 共享资料】资料","","", "", "", "", Path("unused"),agy_mode="isolated")
            self.assertIn("--sandbox",cmd)
            self.assertNotIn("--mode",cmd)
            self.assertNotIn("--dangerously-skip-permissions",cmd)
            self.assertNotIn("--disable-slash-commands",cmd)
            cmd,_=worker.build_command("agy","/something","","", "", "", "", Path("unused"),agy_mode="isolated")
            self.assertNotIn("--disable-slash-commands",cmd)

    def test_no_placeholders(self):
        for result in ("","HUB_BLOCKED: 缺少资料","请打开原始日志查看引擎输出。"):
            self.assertFalse(review.verdict(json.dumps(dict(complete=True,result=result,evidence="a",limitations="b"))))
