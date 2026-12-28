"""Exercise the installed dispatch path with local fixtures only."""
import concurrent.futures
import json
import os
from pathlib import Path
import sys
import tempfile
import time
from unittest import TestCase, mock

sys.path.insert(0,str(Path(__file__).resolve().parents[1]/"server"))
import agy_policy as policy
import bridge, hub_store as hs, live_input, worker

SID="12345678-1234-1234-1234-123456789abc"
SCRIPT=r'''
from pathlib import Path
import sys,json
args=sys.argv[1:]
if args==["--version"]:
 print("1.6.1")
 sys.exit()
with open("flags","a") as out:print(json.dumps(args),file=out)
sid="12345678-1234-1234-1234-123456789abc"
if args[0]=="-p":
 print(json.dumps(dict(status="SUCCESS",response="finished",conversation_id=sid)))
 sys.exit()
def emit(**obj):
 print(json.dumps(obj),flush=True)
for line in sys.stdin:
 msg=json.loads(line)
 op=msg.get("method")
 if op=="initialize":result=dict(protocolVersion=1,agentInfo=dict(name="Antigravity ACP Server",version="1.6.1"),
                                  agentCapabilities=dict(sessionCapabilities=dict(resume={})))
 elif op in ("session/new","session/resume"):
  assert op!="session/resume" or msg["params"]["sessionId"]==sid
  result=dict(sessionId=sid,modes=dict(currentModeId="default"),models={})
 elif op=="session/prompt":
  with open("received","a") as received:print(msg["id"],file=received)
  Path("delivered").write_text(msg["params"]["prompt"][0]["text"])
  if Path("approval").exists():
   emit(id=900,method="session/request_permission",params=dict(sessionId=sid,
     toolCall=dict(toolCallId="cmd",title="Synthetic operation"),options=[
     dict(kind="allow_once",optionId="allow"),dict(kind="reject_once",optionId="reject")]))
   response=json.loads(sys.stdin.readline())
   assert response["result"]["outcome"]["optionId"]=="allow"
  emit(method="session/update",params=dict(sessionId=sid,update=dict(sessionUpdate="agent_message_chunk",
     content=dict(type="text",text="finished"))))
  result=dict(stopReason="end_turn")
 else:raise AssertionError(op)
 emit(id=msg["id"],result=result)
'''

class Policy(TestCase):
    def setUp(self):
        tmp=tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.base=Path(tmp.name).resolve()
        self.root=self.base/"example workspace"
        self.root.mkdir()
        self.store=str(self.base/"store")
        self.local=mock.patch.dict(os.environ,HOME=str(self.base))
        self.local.start()
        self.addCleanup(self.local.stop)
        self.db=hs.open_db(self.store)
        self.addCleanup(self.db.close)
        conf=self.base/".gemini/config"
        self.projects=conf/"projects"
        self.projects.mkdir(parents=True)
        self.file=conf/"config.json"
        self.cli=self.base/".gemini/antigravity-cli/settings.json"
        self.cli.parent.mkdir()
        self.setup_desktop()
        self.exe=self.base/"agy"
        self.exe.write_text("#!"+sys.executable+"\n"+SCRIPT)
        self.exe.chmod(0o700)

    def setup_desktop(self,**kw):
        data=dict(permissionPreset=policy.TURBO,enableTerminalSandbox=False,globalPermissionGrants={"allow":["read_file(./*)"]})
        data.update(kw)
        self.file.write_text(json.dumps(dict(userSettings=data)))

    def project(self,workspace,**options):
        d=dict(id="sample",projectResources={"resources":[{"folderUri":workspace.as_uri()}]})
        d.update(options)
        (self.projects/"sample.json").write_text(json.dumps(d))

    def test_stricter_or_unknown_rules(self):
        self.assertEqual(policy.Native().check(self.root),"")
        for key,value in [("permissionPreset","AGENT_PERMISSION_PRESET_DEFAULT"),("enableTerminalSandbox",True),
                          ("globalPermissionGrants",{"deny":["command(*)"]}),("globalPermissionGrants",{"ask":["command(*)"]}),
                          ("autoExecutionPolicy","DISABLED")]:
            self.setup_desktop(**{key:value})
            self.assertTrue(policy.Native().check(self.root))
        for doc in ['{"userSettings":42}','x','{"userSettings":{},"userSettings":{}}']:
            self.file.write_text(doc)
            self.assertEqual(policy.Native().reason,policy.UNKNOWN)
        self.file.unlink()
        self.assertTrue(policy.Native().reason)

    def test_cli_override(self):
        for settings in ({"permissions":{"ask":["command(*)"]}},{"permissions":{"deny":["x"]}},
                         {"toolPermission":"strict"},{"agentMode":"plan"},{"sandbox":True},
                         {"unknownPermissionMode":"deny"},{"toolPermission":"request-review"}):
            self.cli.write_text(json.dumps(settings))
            self.assertEqual(policy.Native().reason,policy.CONFLICT)
        self.cli.write_text('{"theme":"dark"}')
        self.assertFalse(policy.Native().reason)

    def test_project_rule_only_restricts_matching_folders(self):
        self.project(self.root,permissionGrants=dict(permissionGrants={"ask":["command(*)"]}))
        native=policy.Native()
        self.assertEqual(native.check(self.root),policy.PROJECT)
        self.assertEqual(native.check(self.root/"child"),policy.PROJECT)
        self.assertFalse(native.check(self.base/"another"))
        self.assertEqual(native.check(self.base/"another","sample"),policy.PROJECT)
        self.project(self.root,settings={"permissionPreset":"strict"})
        self.assertTrue(policy.Native().check(self.root))
        self.project(self.root,permissionGrants=dict(permissionGrants={"allow":["command(echo)"]}))
        self.assertFalse(policy.Native().check(self.root,"sample"))
        self.assertTrue(policy.Native().check(self.root,"missing"))

    def test_unmapped_project_does_not_imply_permission_restriction(self):
        self.project(self.root)
        # Remove the resource declaration while keeping the native project
        # entry. Poly Hub must distinguish incomplete mapping from a project
        # that explicitly carries restrictive permission metadata.
        (self.projects/"sample.json").write_text(json.dumps({"id":"sample"}))
        native=policy.Native()
        self.assertEqual(native.check(self.root,"sample"),policy.PROJECT_UNMAPPED)
        cmd=[str(self.exe),"-p","test","--output-format","json","--project","sample"]
        self.assertEqual(policy.conflict(cmd,self.root,"",[],native,worker.ar),policy.PROJECT_UNMAPPED)

    def test_folders_are_not_prompts(self):
        policy.remember(self.db,self.root,"follow")
        self.assertEqual(policy.preference(self.db,self.base),"")
        hint=policy.describe(self.db,[dict(cwds=[str(self.root)])],[])
        self.assertEqual(hint["workspaces"][str(self.root)]["choice"],"follow")
        self.root.rename(self.base/"old")
        self.root.mkdir()
        self.assertEqual(policy.preference(self.db,self.root),"")
        self.assertTrue(policy.conflict([str(self.exe),"-p","test"],self.root,"",["/tmp"],policy.Native(),worker.ar))

    def test_turbo_allows_explicit_additional_directories(self):
        extra=self.base/"reference"
        extra.mkdir()
        job={"id":"turbo-extra","permission_mode":"turbo"}
        cmd=[str(self.exe),"-p","test","--output-format","json","--add-dir",str(extra)]
        check=policy.resolve(self.db,job,cmd,self.root,"",[str(extra)],worker.ar,True,lambda _:None)
        check(cmd,"")

    def test_turbo_checks_every_directory_project_and_session(self):
        extra=[self.base/"reference",self.base/"another"]
        for path in extra:path.mkdir()
        dirs=list(map(str,extra))
        cmd=[str(self.exe),"-p","test","--add-dir",dirs[0],"--add-dir",dirs[1]]
        def conflict(*args,sid=""):
            return policy.conflict(cmd+list(args),self.root,sid,dirs,policy.Native(),worker.ar,explicit=True)
        for path in (self.root,*extra):
            self.project(path,settings={"permissionPreset":"strict"})
            self.assertEqual(conflict(),policy.PROJECT)
        self.project(self.root,projectResources={})
        self.assertFalse(conflict("--project","sample"))
        self.assertTrue(conflict("--project","missing"))
        self.assertTrue(conflict("--sandbox"))
        self.assertTrue(conflict("--add-dir",str(self.base)))
        self.project(self.base)
        self.assertTrue(conflict("--project","sample"))
        target=dict(id=SID,store="agy-cli",workspace=str(self.root))
        with mock.patch.object(worker.ar,"find_session_by_ref",return_value=[target]):
            def resume():return conflict("--conversation",SID,sid=SID)
            self.assertFalse(resume())
            target["workspace"]+=", "+str(self.base)
            self.assertTrue(resume())
            target.update(workspace=str(self.root),project_id="sample")
            self.assertTrue(resume())
            target.update(project_id="",busy=True)
            self.assertTrue(resume())

    def test_turbo_rechecks_extra_directories_before_delivery(self):
        extra=self.base/"reference"
        extra.mkdir()
        job={"id":"turbo-extra","permission_mode":"turbo"}
        cmd=[str(self.exe),"-p","test","--add-dir",str(extra)]
        check=policy.resolve(self.db,job,cmd,self.root,"",[str(extra)],worker.ar,True,lambda _:None)
        self.project(extra,settings={"permissionPreset":"strict"})
        with self.assertRaisesRegex(ValueError,policy.PROJECT):check(cmd,"")
        (self.projects/"sample.json").unlink()
        extra.rename(self.base/"previous")
        extra.mkdir()
        with self.assertRaisesRegex(ValueError,"授权已变化"):check(cmd,"")

    def test_explicit_turbo_additions_and_once_approval_on_164(self):
        self.cli_version("1.6.4")
        self.exe.write_text(self.exe.read_text().replace('title="Synthetic operation"','title="Bash",kind="execute"'))
        (self.root/"approval").touch()
        extra=self.base/"reference"
        extra.mkdir()
        row=self.run_turn("turbo",sid=SID,extra_dirs=[str(extra)])
        self.assertEqual(row["status"],"done",row["error"])
        self.assertEqual(self.flags(),[["acp","--stdio","--add-dir",str(extra),policy.SWITCH]])
        self.assertFalse(self.cards)
        self.assertEqual(len((self.root/"received").read_text().splitlines()),1)

    def test_saved_turbo_and_interactive_override(self):
        self.cli_version("1.6.4")
        self.exe.write_text(self.exe.read_text().replace('title="Synthetic operation"','title="Bash",kind="execute"'))
        (self.root/"approval").touch()
        worker.mentions.configure(self.db,self.store,dict(revision=0,
            permissions=[dict(engine="agy",permission_mode="turbo")]))
        row=self.run_turn()
        self.assertEqual(row["status"],"done",row["error"])
        self.assertFalse(self.cards)
        self.assertEqual(self.flags(),[["acp","--stdio",policy.SWITCH]])
        row=self.run_turn("interactive",sid=SID,answers=[True])
        self.assertEqual(row["status"],"done",row["error"])
        self.assertEqual(self.cards,["Antigravity 请求执行一次操作"])
        self.assertEqual(self.flags()[-1],["acp","--stdio"])
        self.assertEqual(worker.mentions.default_permission(self.db,"agy"),"turbo")

    def test_turbo_does_not_answer_unknown_requests(self):
        (self.root/"approval").touch()
        row=self.run_turn("turbo",answers=[True])
        self.assertEqual(row["status"],"done",row["error"])
        self.assertEqual(self.cards,["Antigravity 请求执行一次操作"])

    def test_turbo_never_grants_invalid_requests_or_persistent_rules(self):
        session=object.__new__(worker.agy_acp.Session)
        session.db,session.jid,session.sid=self.db,"fixture",SID
        session.channel=None
        session.write=mock.Mock()
        session.turbo=session.explicit_turbo=True
        options=[dict(kind="allow_once",optionId="ok"),dict(kind="reject_once",optionId="no"),
                 dict(kind="allow_always",optionId="always",name="Remember this command")]
        tool=dict(toolCallId="op",title="Bash",kind="execute")
        params=dict(sessionId=SID,options=options,toolCall=tool)
        for updates,denied,expected in [({},False,"ok"),({},True,"no"),({"sessionId":"other"},False,"no"),
                (dict(toolCall=dict(tool,toolCallId=" ")),False,"no"),(dict(options=options[1:]),False,"no")]:
            session.denied=denied
            session.permission(dict(id=1,params={**params,**updates}))
            self.assertEqual(session.write.call_args.kwargs["result"]["outcome"]["optionId"],expected)

    def test_protected_roles_and_scopes(self):
        values=dict(access="",role="",step="",protected=False,workspace="shared",agy_mode="execute")
        self.assertTrue(policy.ordinary(**values))
        for k,choices in dict(access=["read","context"],role=["lead","planner","summary"],step=["plan","verify","summary"],
                       protected=[True],workspace=["copy","empty"],agy_mode=["isolated","isolated_plan"]).items():
            for value in choices:self.assertFalse(policy.ordinary(**{**values,k:value}))

    def dispatch(self,mode="",sid="",prompt="test",extra_dirs=()):
        with mock.patch.object(bridge,"launch",side_effect=lambda db,d,jid,cwd:dict(job=jid)):
            return bridge.cmd_dispatch(self.db,self.store,dict(engine="agy",session_id=sid,
             project_id="unassigned",permission_mode=mode,prompt=prompt,cwd=str(self.root),extra_dirs=list(extra_dirs)))["job"]

    def run_turn(self,mode="",sid="",answers=(),prompt="test",use_cli=False,extra_dirs=()):
        target=dict(id=sid,store="agy-cli",workspace=str(self.root),project_id="default-cli-project")
        self.cards=[]
        self.answers=list(answers)
        def answer(db,jid,question,*a,**kw):
            self.cards.append(question)
            return self.answers.pop(0) if self.answers else None
        with mock.patch.object(worker.ar,"find_bin",return_value=str(self.exe)), \
             mock.patch.object(worker.ar,"find_session_by_ref",return_value=[target] if sid else []), \
             mock.patch.object(live_input,"ask",side_effect=answer):
            jid=self.dispatch(mode,sid,prompt,extra_dirs)
            if use_cli:
                with mock.patch.object(worker.agy_acp,"compatible",return_value=False):
                    worker.run_job(self.store,jid)
            else:worker.run_job(self.store,jid)
        return dict(self.db.execute("select * from jobs where id=?",(jid,)).fetchone())

    def flags(self):
        f=self.root/"flags"
        return [json.loads(line) for line in f.read_text().splitlines()] if f.exists() else []

    def test_follow_after_single_consent_and_resume(self):
        first=self.run_turn(answers=[policy.FOLLOW])
        self.assertEqual(first['status'],'done',first["error"])
        self.assertEqual(len(self.cards),1)
        self.assertEqual(self.flags(),[["acp","--stdio",policy.SWITCH]])
        second=self.run_turn(sid=SID)
        self.assertEqual(second['status'],'done',second['error'])
        self.assertFalse(self.cards)
        self.assertEqual(self.flags()[-1],["acp","--stdio",policy.SWITCH])
        self.setup_desktop(enableTerminalSandbox=True)
        third=self.run_turn(sid=SID)
        self.assertEqual(third["status"],"done",third['error'])
        self.assertEqual(self.flags()[-1],["acp","--stdio"])

    def test_default_does_not_silently_allow_and_cli_remembers(self):
        r=self.run_turn(answers=[policy.CLI],prompt=policy.SWITCH)
        self.assertEqual(r["status"],"done",r["error"])
        self.assertNotIn(policy.SWITCH,self.flags()[0])
        self.assertEqual((self.root/"delivered").read_text(),policy.SWITCH)
        r=self.run_turn(sid=SID)
        self.assertFalse(self.cards)
        self.assertNotIn(policy.SWITCH,self.flags()[-1])

    def test_explicit_once_and_interactive_override(self):
        r=self.run_turn(mode="turbo")
        self.assertEqual(r["status"],"done",r["error"])
        self.assertFalse(self.cards)
        self.assertIn(policy.SWITCH,self.flags()[0])
        self.assertFalse(policy.preference(self.db,self.root))
        policy.remember(self.db,self.root,"follow")
        self.run_turn(mode="interactive",sid=SID)
        self.assertEqual(self.flags()[-1],["acp","--stdio"])
        self.assertFalse(self.cards)
        self.run_turn(mode="workspace",sid=SID,answers=[policy.CLI])
        self.assertEqual(policy.preference(self.db,self.root),"cli")
        self.assertNotIn(policy.SWITCH,self.flags()[-1])

    def test_no_consent_no_delivery(self):
        r=self.run_turn()
        self.assertEqual(r["status"],"failed")
        self.assertIn("未确认",r["error"])
        self.assertFalse(self.flags())
        self.cli.write_text('{"permissions":{"deny":["command(*)"]}}')
        r=self.run_turn("turbo",answers=[True])
        self.assertEqual(r["status"],"failed")
        self.assertFalse(self.cards)
        self.assertFalse(self.flags())

    def test_print_fallback_and_sandbox(self):
        r=self.run_turn(answers=[policy.FOLLOW],use_cli=True)
        self.assertEqual(r["status"],"done",r["error"])
        self.assertEqual(self.flags()[0].count(policy.SWITCH),1)
        self.assertEqual(self.flags()[0][0],"-p")
        r=self.run_turn("sandbox",sid=SID,use_cli=True)
        self.assertIn("--sandbox",self.flags()[-1])
        self.assertNotIn(policy.SWITCH,self.flags()[-1])

    def test_acp_still_asks_for_a_native_request(self):
        policy.remember(self.db,self.root,"follow")
        (self.root/"approval").touch()
        r=self.run_turn(answers=[True])
        self.assertEqual(r["status"],"done",r["error"])
        self.assertEqual(self.cards,["Antigravity 请求执行一次操作"])

    def test_parallel_first_use_only_one_choice(self):
        jids=[self.dispatch(prompt="fixture "+str(i)) for i in range(2)]
        def choose(jid):
            db=hs.open_db(self.store)
            try:
                with db:db.execute("UPDATE jobs SET status='running' WHERE id=?",(jid,))
                return policy._choose_once(db,jid,self.root,policy.key(self.root),False)
            finally:db.close()
        def answer(*a,**kw):
            time.sleep(.18)
            return policy.FOLLOW
        with mock.patch.object(live_input,"ask",side_effect=answer) as ask, concurrent.futures.ThreadPoolExecutor(2) as pool:
            self.assertEqual(list(pool.map(choose,jids)),["follow","follow"])
            self.assertEqual(ask.call_count,1)

    def test_mode_mismatch_cannot_downgrade_to_unchecked_print(self):
        policy.remember(self.db,self.root,"follow")
        self.exe.write_text(self.exe.read_text().replace('currentModeId="default"','currentModeId="plan"'))
        r=self.run_turn()
        self.assertEqual(r["status"],"failed")
        self.assertIn("规划",r["error"])
        self.assertEqual(len(self.flags()),1)
        self.assertFalse((self.root/"delivered").exists())

    def test_authorization_revoked_before_fallback(self):
        policy.remember(self.db,self.root,"follow")
        def revoke(*args,**kw):
            policy.remember(self.db,self.root,"cli")
            return None
        with mock.patch.object(worker.agy_acp,"execute",side_effect=revoke):
            r=self.run_turn()
        self.assertIn("授权已变化",r["error"])
        self.assertFalse(self.flags())

    def test_changed_settings_during_approval(self):
        def reject(*args,**kw):
            self.setup_desktop(enableTerminalSandbox=True)
            return None
        policy.remember(self.db,self.root,"follow")
        with mock.patch.object(worker.agy_acp,"execute",side_effect=reject):
            r=self.run_turn()
        self.assertEqual(r["status"],"failed")
        self.assertFalse(self.flags())

    def test_higher_cli_cannot_replace_restricted_desktop(self):
        self.cli.write_text('{"toolPermission":"always-proceed"}')
        self.setup_desktop(enableTerminalSandbox=True)
        policy.remember(self.db,self.root,"follow")
        r=self.run_turn()
        self.assertEqual(r["status"],"failed")
        self.assertFalse(self.flags())
        r=self.run_turn(mode="interactive")
        self.assertEqual(r["status"],"failed")
        self.assertFalse(self.flags())
        self.cli.unlink()
        self.run_turn(mode="workspace",answers=[True])
        self.assertEqual(policy.preference(self.db,self.root),"cli")
        self.assertEqual(self.flags()[0],["acp","--stdio"])

    def test_settings_tightened_while_queued(self):
        policy.remember(self.db,self.root,"follow")
        with mock.patch.object(worker.ar,"find_bin",return_value=str(self.exe)):
            jid=self.dispatch()
            self.cli.write_text('{"permissions":{"ask":["command(*)"]}}')
            self.assertEqual(worker.run_job(self.store,jid),0)
            self.assertEqual(self.flags(),[["acp","--stdio"]])

    def test_real_answer_channel_then_two_calls_preserve_user_choice(self):
        original={"id":SID,"store":"agy-cli","workspace":str(self.root),"project_id":"default-cli-project"}
        with mock.patch.object(worker.ar,"find_bin",return_value=str(self.exe)), \
             mock.patch.object(worker.ar,"find_session_by_ref",return_value=[original]), \
             concurrent.futures.ThreadPoolExecutor(1) as pool:
            first=self.dispatch(sid=SID)
            pending=pool.submit(worker.run_job,self.store,first)
            limit=time.monotonic()+7
            try:
                while not live_input.pending(self.db) and time.monotonic()<limit and not pending.done():
                    time.sleep(.03)
                card,=live_input.pending(self.db)
                self.assertEqual(card["options"],[policy.CLI,policy.FOLLOW])
                self.assertFalse(self.flags())
                msg=dict(job=first,choice="yes",token=card["token"],text=policy.FOLLOW)
                with self.assertRaises(ValueError):live_input.answer(self.db,{**msg,"text":"allow"})
                self.assertTrue(live_input.answer(self.db,msg)["ok"])
                self.assertEqual(pending.result(8),0)
                with self.assertRaises(ValueError):live_input.answer(self.db,msg)
                second=self.dispatch(sid=SID,prompt="resume now")
                subsequent=pool.submit(worker.run_job,self.store,second)
                self.assertEqual(subsequent.result(8),0)
                self.assertFalse(live_input.pending(self.db))
                self.assertEqual(self.flags(),[["acp","--stdio",policy.SWITCH]]*2)
            finally:
                for item in live_input.pending(self.db):
                    live_input.answer(self.db,dict(job=item["id"],choice="no",token=item["token"]))

    def cli_version(self, version, *, server=None):
        code=SCRIPT.replace('print("1.6.1")','print("'+version+'")')
        code=code.replace('version="1.6.1"','version="'+(server or version)+'"')
        self.exe.write_text("#!"+sys.executable+"\n"+code)

    def test_162_follow_resume_and_native_approval(self):
        self.cli_version("1.6.2")
        policy.remember(self.db,self.root,"follow")
        (self.root/"approval").touch()
        row=self.run_turn(sid=SID,answers=[True])
        self.assertEqual(row["status"],"done",row["error"])
        self.assertEqual(self.flags(),[["acp","--stdio",policy.SWITCH]])
        self.assertEqual(self.cards,["Antigravity 请求执行一次操作"])
        self.assertEqual(len((self.root/"received").read_text().splitlines()),1)

    def test_164_follow_uses_native_turbo(self):
        self.cli_version("1.6.4")
        policy.remember(self.db,self.root,"follow")
        row=self.run_turn(sid=SID)
        self.assertEqual(row["status"],"done",row["error"])
        self.assertEqual(self.flags(),[["acp","--stdio",policy.SWITCH]])

    def test_new_patch_approvals_independent_of_turbo(self):
        self.cli_version("1.6.99")
        policy.remember(self.db,self.root,"follow")
        (self.root/"approval").touch()
        for sid in ("",SID):
            row=self.run_turn(sid=sid,answers=[True])
            self.assertEqual(row["status"],"done",row["error"])
            self.assertEqual(self.cards,["Antigravity 请求执行一次操作"])
        row=self.run_turn(mode="turbo",answers=[True])
        self.assertIn("未验证",row["error"])
        self.assertFalse(self.cards)
        self.assertEqual(self.flags(),[["acp","--stdio"]]*2)

    def test_approval_rejected_with_progress_and_no_replay(self):
        self.cli_version("1.6.2")
        (self.root/"approval").touch()
        code=self.exe.read_text().replace('title="Synthetic operation"','title="Bash",kind="execute"')
        code=code.replace('=="allow"','=="reject"')
        code=code.replace('  if Path("approval").exists():','''  for _ in range(2):
   emit(method="session/update",params=dict(sessionId=sid,update=dict(
     sessionUpdate="tool_call_update",toolCallId="one",status="completed")))
  if Path("approval").exists():''')
        self.exe.write_text(code)
        row=self.run_turn(mode="interactive",sid=SID,answers=[None])
        self.assertEqual(row["status"],"failed")
        for part in ("已拒绝","Bash","已完成 1 次","未重发"):
            self.assertIn(part,row["error"])
        self.assertEqual(self.flags(),[["acp","--stdio"]])
        self.assertEqual(len((self.root/"received").read_text().splitlines()),1)

    def test_unknown_server_cannot_inherit_turbo(self):
        self.cli_version("1.6.2",server="1.6.99")
        policy.remember(self.db,self.root,"follow")
        row=self.run_turn(sid=SID)
        self.assertEqual(row["status"],"failed")
        self.assertIn("未发送",row["error"])
        self.assertFalse((self.root/"delivered").exists())
        self.assertEqual(len(self.flags()),1)

    def test_invalid_handshake_never_silently_starts_print(self):
        for change in (('protocolVersion=1','protocolVersion=2'),
                       ('Antigravity ACP Server','Other server'),
                       ('resume={}','resume=False'),
                       ('version="1.6.1"','version=""')):
            self.exe.write_text("#!"+sys.executable+"\n"+SCRIPT.replace(*change))
            policy.remember(self.db,self.root,"cli")
            row=self.run_turn(sid=SID)
            self.assertIn("未发送",row["error"])
            self.assertFalse((self.root/"received").exists())
        self.assertEqual(self.flags(),[["acp","--stdio"]]*4)
        self.assertFalse((self.root/"delivered").exists())

    def test_162_real_pending_card_and_response(self):
        self.cli_version("1.6.2")
        (self.root/"approval").touch()
        with mock.patch.object(worker.ar,"find_bin",return_value=str(self.exe)), \
                concurrent.futures.ThreadPoolExecutor(1) as pool:
            jid=self.dispatch(mode="interactive")
            task=pool.submit(worker.run_job,self.store,jid)
            until=time.monotonic()+6
            try:
                while not live_input.pending(self.db) and not task.done() and time.monotonic()<until:
                    time.sleep(.03)
                card,=live_input.pending(self.db)
                self.assertEqual((card["kind"],card["scope"],card["id"]),("confirm","once",jid))
                self.assertIn("Synthetic operation",card["detail"])
                request=dict(job=jid,choice="yes",token=card["token"])
                live_input.answer(self.db,request)
                self.assertEqual(task.result(8),0)
                with self.assertRaises(ValueError):live_input.answer(self.db,request)
            finally:
                for card in live_input.pending(self.db):
                    live_input.answer(self.db,dict(job=jid,choice="no",token=card["token"]))
            self.assertEqual(self.flags(),[["acp","--stdio"]])

    def test_background_denial_is_scoped_to_matching_turn(self):
        review=worker.agy_review
        rows=[dict(type="USER_INPUT",content="<USER_REQUEST>\nedit\n</USER_REQUEST>",
                   created_at="2026-01-01T00:00:00Z"),
              dict(type="PLANNER_RESPONSE",tool_calls=[dict(name="edit_file")]),
              dict(type="GENERIC",status="DONE",content="Applied 2 edits (2 replacements) in private_file"),
              dict(type="PLANNER_RESPONSE",tool_calls=[dict(name="run_command",args=dict(
                   BypassSandbox="true",CommandLine="private_cmd"))]),
              dict(type="GENERIC",status="ERROR")]
        with mock.patch.object(review,"events",return_value=rows):
            progress=review.turn_progress(SID,"edit",1767225600)
            msg=review.denial_message([dict(action="command",display_name="private")],
                                      background=True,progress=progress)
            for token in ("Bash","自动拒绝","本地文件编辑","沙箱外"):
                self.assertIn(token,msg)
            self.assertNotIn("private",msg)
            self.assertEqual(review.turn_progress(SID,"other",1767225600),"")
            self.assertEqual(review.turn_progress(SID,"edit",1767225610),"")
            rows.append(dict(type="USER_INPUT"))
            self.assertEqual(review.turn_progress(SID,"edit",1767225600),"")

    def test_ui_and_dispatch_reprobe_changed_cli(self):
        policy.remember(self.db,self.root,"follow")
        with mock.patch.object(worker.ar,"find_bin",return_value=str(self.exe)):
            def describe():
                return policy.describe(self.db,[dict(cwds=[str(self.root)])],[])["reason"]
            self.cli_version("1.6.2")
            self.assertEqual(describe(),"")
            self.cli_version("1.6.100")
            self.assertIn("未验证",describe())
            self.cli_version("1.6.2")
            self.assertEqual(describe(),"")

    def test_unverified_ordinary_resume_never_uses_background(self):
        row=self.run_turn(sid=SID,use_cli=True,mode="interactive")
        self.assertIn("未发送",row["error"])
        self.assertFalse(self.flags())
