"""Only local, synthetic streams. Keep reads bounded without losing user turns."""
import json
from pathlib import Path
import sys
from tempfile import TemporaryDirectory
from types import SimpleNamespace
from unittest import TestCase, mock

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "server"))
import bridge
import hub_store as hs
import transcript as tr


def message(role, text):
    return dict(type="response_item",payload=dict(type="message",role=role,content=text))


def write(path, events):
    path.parent.mkdir(exist_ok=True, parents=True)
    path.write_text("\n".join(json.dumps(e,ensure_ascii=False) for e in events))


class RecentHistory(TestCase):
    def setUp(self):
        temp = TemporaryDirectory()
        self.addCleanup(temp.cleanup)
        self.path = Path(temp.name) / "sample.jsonl"
        self.source = dict(engine="codex",id="local",rollout_path=str(self.path))

    def full(self, source, count):
        return tr._window(source,count,tr.MAX_READ)[:4]

    def test_malformed_field_does_not_hide_adjacent_messages(self):
        # Each source has good data on both sides of a bad record, and
        # an unfinished tail. No rewrite of a harness file is needed.
        d=self.path.parent
        first,last="查阅原文","保留完整答案"
        def verify(source, path, names):
            original=path.read_bytes()
            result,model,tools,page=tr.read_page(source,16)
            self.assertEqual([first,last],[m["text"] for m in result])
            self.assertEqual(names,tools)
            self.assertIsInstance(model,str)
            self.assertEqual((first,last),tr.board_summary(source))
            self.assertEqual(path.read_bytes(),original)

        agy=d/"brain/agy-test/.system_generated/logs/transcript.jsonl"
        write(agy,[dict(type="USER_INPUT",content=first),
                   dict(type="PLANNER_RESPONSE",tool_calls=[{"name":"read_file"}]),
                   dict(type="PLANNER_RESPONSE",content=last,model={"id":1},tool_calls=1),
                   dict(type="PLANNER_RESPONSE",tool_calls={"name":"ignore"})])
        with mock.patch.object(tr.ar,"AGY_STORES",[("agy-cli",d)]):
            verify(dict(engine="agy",store="agy-cli",id="agy-test"),agy,["read_file"])

        wire=d/"agents/main/wire.jsonl"
        write(wire,[dict(type="context.append_message",message=dict(role="user",content=first)),
                    dict(type="agent.message.appended",message={"message":[]}),
                    dict(type="context.append_loop_event",event={"type":"content.part","part":5}),
                    dict(type="context.append_message",message={"role":"user","content":"忽略","origin":"unknown"}),
                    dict(type="profile.bind",modelAlias={"name":"broken"}),
                    dict(type="context.append_message",message=dict(role="assistant",content=last,toolCalls=77)),
                    dict(type="context.append_message",message="broken")])
        verify(dict(engine="kimi",id="test",session_dir=str(d)),wire,[])
        # A broken new-format entry alone cannot suppress older-format text.
        write(wire,[dict(type="context.append_message",message=dict(role="user",content=first)),
                    dict(type="context.append_loop_event",event={"type":"content.part","part":{"type":"text","text":last}}),
                    dict(type="agent.message.appended",message=True)])
        verify(dict(engine="kimi",id="test",session_dir=str(d)),wire,[])

        cache=d/"deepseek.json"
        cache.write_text(json.dumps({"record":{"rows":{"turnOutline":{"val":{
            "turns":[None,"bad",dict(prompt=first,response=last),{},42]}}}}}))
        verify(dict(engine="deepseek",id="test",cache_path=str(cache)),cache,[])

    def test_partial_unicode_is_safe_to_return_and_source_is_not_modified(self):
        rows=[message("user","查阅"),message("assistant","前文\ud800后文 👍")]
        rows[-1]["payload"]["phase"]={"value":"unknown"}
        original="\n".join(json.dumps(r) for r in rows)+'\n{"payload":'
        self.path.write_text(original)
        turns=tr.read_page(self.source,16)[0]
        self.assertEqual(turns[-1]["text"],"前文\ufffd后文 👍")
        self.assertEqual(turns[-1]["phase"],"")
        self.assertEqual(tr.board_summary(self.source)[1],"前文\ufffd后文 👍")
        self.assertTrue(json.dumps(turns,ensure_ascii=False).encode())
        self.assertEqual(self.path.read_text(),original)

    def test_live_status_only_parses_latest_timestamp(self):
        now=1_800_000_000
        self.assertFalse(tr.codex_running(self.path,now))
        def event(tag,seconds=10):
            return dict(type="event_msg",payload=dict(type=tag),timestamp=now-seconds)
        write(self.path,[event("user_message")]+[event("reasoning")]*1800)
        with mock.patch.object(tr.ar,"parse_timestamp",wraps=tr.ar.parse_timestamp) as parse:
            self.assertTrue(tr.codex_running(self.path,now))
            self.assertEqual(parse.call_count,1)
        for tag in ("turn_aborted","task_complete"):
            write(self.path,[event("task_started"),event("reasoning"),event(tag),event("token_count")])
            self.assertFalse(tr.codex_running(self.path,now))
        write(self.path,[event("task_started",1800)])
        self.assertFalse(tr.codex_running(self.path,now))
        write(self.path,[event("task_complete"),event("task_started",1799)])
        self.assertTrue(tr.codex_running(self.path,now))
        write(self.path,[event("user_message"),dict(payload=dict(type="function_call_output",output="x"*(tr.TAIL_BYTES+1))),
                         dict(type="event_msg",payload=None)])
        with self.path.open("ab") as f:
            f.write(b'\ninvalid\n{"type":"event_msg","payload":{"type":"task_complete"')
        self.assertTrue(tr.codex_running(self.path,now))
        write(self.path,[dict(type="event_msg",payload=dict(type="user_message"))])
        self.assertFalse(tr.codex_running(self.path,now))

    def test_rapid_path_equivalent_and_does_not_decode_old_lines(self):
        events=[]
        for i in range(600):
            q="检查"+str(i)
            events.extend([dict(type="event_msg",payload=dict(type="user_message",message=q)),
                           message("user",q),
                           dict(type="response_item",payload=dict(type="function_call",name="read_file")),
                           dict(type="response_item",payload=dict(type="function_call_output",output="x"*1400)),
                           message("assistant","记录"+str(i))])
        write(self.path,events)
        with mock.patch.object(tr.json,"loads",wraps=json.loads) as loads:
            page=tr.read_page(self.source,16)
        self.assertLess(loads.call_count,500)
        self.assertEqual(page,self.full(self.source,16))
        self.assertEqual(page[0][0]["text"],"检查592")
        self.assertEqual(page[2],["read_file"])
        self.assertTrue(page[3]["more"])
        for count in (1,32,48,60):
            older=tr.read_page(self.source,count)
            self.assertEqual(older,self.full(self.source,count))
            if count>16:
                self.assertEqual(older[0][-16:],page[0])
        self.assertEqual(older[3],dict(more=False,limited=True))

    def test_codex_projection_skips_only_recognized_unneeded_records(self):
        ask = dict(timestamp="2026-12-13T00:00:00Z",ordinal=1,**message("user",'示例 {"type":"reasoning"}'))
        output = dict(timestamp="2026-12-13T00:00:01Z",ordinal=2,type="response_item",
                      payload=dict(type="function_call_output",output='{"type":"message"}' * 60000))
        reordered = dict(payload=dict(role="assistant",content="键顺序不固定",type="message"),type="response_item")
        write(self.path,[ask,output,dict(type="turn_context",payload=dict(type="message")),
                         dict(type="response_item",payload=dict(type="custom_tool_call",name="test")),reordered])
        with self.path.open("ab") as f:
            f.write(b'\n{"type":"event_msg","payload":{"type":"agent_\\u006dessage","message":"OK"}}\n')
            f.write(b'{"type":"response_item","payload":'+b'['*5000+b']'*5000+b'}\n')
        original=json.loads
        def check(line):
            self.assertLess(len(line),20000)
            return original(line)
        with mock.patch.object(tr.json,"loads",side_effect=check):
            rows,_,tools,_=tr.read_page(self.source,16)
        self.assertEqual([r["text"] for r in rows],['示例 {"type":"reasoning"}',"键顺序不固定","OK"])
        self.assertEqual(tools,["test"])
        self.assertEqual(len(list(tr.read_events(self.path))),6)

    def test_public_trace_keeps_reasoning_tools_results_and_permission(self):
        write(self.path,[
            dict(type="response_item",payload=dict(type="message",role="user",content="检查")),
            dict(type="response_item",payload=dict(type="reasoning",summary=["先核对公开信息"])),
            dict(type="response_item",payload=dict(type="function_call",name="exec",arguments={"cmd":"pwd","env":["A=B"]})),
            dict(type="response_item",payload=dict(type="function_call_output",output={"stdout":"/tmp/demo","exit_code":0})),
            dict(type="event_msg",payload=dict(type="networkApproval",message="需要联网")),
            dict(type="response_item",payload=dict(type="message",role="assistant",phase="final_answer",content="完成")),
        ])
        rows,page=tr.trace_page(self.source)
        self.assertEqual([r["kind"] for r in rows], ["reasoning","tool_call","tool_result","permission"])
        self.assertEqual(rows[1]["name"],"exec")
        self.assertIn('"stdout": "/tmp/demo"',rows[2]["output"])
        self.assertEqual(rows[3]["text"],"需要联网")
        self.assertFalse(page["more"])

    def test_trace_is_bounded_and_marks_older_evidence(self):
        write(self.path,[dict(type="response_item",payload=dict(type="function_call_output",output="x"*200000)) for _ in range(4)])
        rows,page=tr.trace_page(self.source,limit=2)
        self.assertEqual(rows,[])
        self.assertFalse(page["more"])

    def test_split_utf8_partial_record_sparse_history_and_bad_lines(self):
        write(self.path,[message("user","第一问"),message("assistant","先前证据"),message("user","再检查"),
                         dict(type="response_item",payload=dict(type="function_call_output",output="🍊"*310000)),
                         message("assistant","可见结论")])
        with self.path.open("ab") as f:
            f.write(b'\r\nnot-json\n{"payload":')
        rows,_,_,page=tr.read_page(self.source,16)
        self.assertEqual([t["text"] for t in rows],["第一问","先前证据","再检查","可见结论"])
        self.assertEqual(page,dict(more=False,limited=False))
        self.path.write_bytes(b'garbage\n{"type":"first"}\n{"type":"last"}')
        tail=b'{"type":"first"}\n{"type":"last"}'
        self.assertEqual([t["type"] for t in tr.read_events(self.path,len(tail))],["first","last"])
        self.assertEqual([t["type"] for t in tr.read_events(self.path,len(tail)-2)],["last"])

    def test_older_model_and_latest_tools_survive_growth(self):
        root=self.path.parent
        path=root/"brain/local/.system_generated/logs/transcript.jsonl"
        events=[dict(type="PLANNER_RESPONSE",model="early"),dict(type="TOOL_RESULT",text="x"*220000)]
        for i in range(30):
            events.extend([dict(type="USER_INPUT",content="计划"+str(i)),
                           dict(type="PLANNER_RESPONSE",content="更新",tool_calls=[dict(name="read_file")]),
                           dict(type="PLANNER_RESPONSE",content="完成")])
        write(path,events)
        source=dict(engine="agy",id="local",store="agy-cli")
        with mock.patch.object(tr.ar,"AGY_STORES",[("agy-cli",root)]):
            page=tr.read_page(source,16)
            self.assertEqual(page,self.full(source,16))
        self.assertEqual(page[1:3],("early",["read_file"]))
        self.assertEqual(len(page[0]),18)
        self.assertEqual(page[0][0]["role"],"user")

    def test_kimi_no_old_format_fallback_when_new_format_precedes_tail(self):
        wire=self.path.parent/"agents/main/wire.jsonl"
        events=[dict(type="agent.message.appended",message=dict(role="assistant",content="旧回复")),
                dict(type="padding",text="x"*260000),dict(type="profile.bind",modelAlias="kimi")]
        for i in range(22):
            events.extend([dict(type="context.append_message",message=dict(role="user",content="提问"+str(i))),
                           dict(type="context.append_loop_event",event=dict(type="content.part",part=dict(type="text",text="重复片段")))])
        write(wire,events)
        source=dict(engine="kimi",session_dir=str(self.path.parent))
        page=tr.read_page(source,16)
        self.assertEqual(page,self.full(source,16))
        self.assertNotIn("重复片段",str(page[0]))

    def test_conversation_budget_never_offers_an_empty_page(self):
        write(self.path,[message("user","问"+str(i)+"a"*44999) for i in range(50)])
        messages,_,_,page=tr.read_page(self.source,16)
        self.assertEqual(len(messages),4)
        self.assertEqual(page,dict(more=False,limited=True))

    def test_large_indented_examples_and_injected_suffixes(self):
        text="说明\n```\n"+" "*28000+"缩进\n```"
        suffix="\n<environment_context>omit</environment_context>  \n<hook_result>omit</hook_result>"
        self.assertEqual(tr.clean(text+suffix),text)
        self.assertEqual(tr.clean("<USER_REQUEST>  "+text+"\n </USER_REQUEST>"),text)
        self.assertEqual(tr.clean(text+"\n<oai-mem-citation>omit</oai-mem-citation>","assistant"),text)
        self.assertEqual(tr.clean("Latest user message:\n "+text+"\n\nExecution rules: omit"),text)

    def test_message_revision_cannot_mask_edits_or_hidden_sessions(self):
        db=hs.open_db(str(self.path.parent))
        self.addCleanup(db.close)
        write(self.path,[message("user","提问"),message("assistant","原文")])
        fake_sess=dict(self.source,store="codex",short_id="local",title="标题",cwd=str(self.path.parent),updated="2026-12-13T10:00:00+08:00")
        args=SimpleNamespace(engine="codex",session_id="local",turns=16)
        with mock.patch.object(bridge,"exact_session",return_value=fake_sess):
            first=bridge.cmd_session_detail(db,args)
            args.known_revision=first["revision"]
            second=bridge.cmd_session_detail(db,args)
            self.assertTrue(second["unchanged"])
            self.assertNotIn("turns",second)
            write(self.path,[message("user","提问"),message("assistant","原文"),message("assistant","更新")])
            updated=bridge.cmd_session_detail(db,args)
            self.assertNotEqual(updated["revision"],args.known_revision)
            self.assertEqual(updated["turns"][-1]["text"],"更新")
            args.known_revision=updated["revision"]
            with db:
                db.execute("INSERT OR REPLACE INTO session_overrides(session_key,project_id,hidden,updated_at) VALUES('codex:local','unassigned',1,'')")
            with mock.patch.object(tr,"read_page",side_effect=AssertionError("must check visibility first")):
                self.assertFalse(bridge.cmd_session_detail(db,args)["ok"])

    def test_only_failed_session_needs_the_execution_log_in_the_reader(self):
        db = hs.open_db(str(self.path.parent))
        self.addCleanup(db.close)
        write(self.path,[message("user","核对结果")])
        log = self.path.with_suffix(".log")
        log.write_text("有用的错误详情\n")
        source = dict(self.source,store="codex",title="演示",cwd=str(self.path.parent),updated=hs.now_iso())
        with db:
            db.execute("""INSERT INTO jobs (id,engine,session_id,cwd,prompt,status,created_at,log_path)
                          VALUES ('test','codex','local',?,'核对结果','done',?,?)""",
                       (source["cwd"],hs.now_iso(),str(log)))
        args = SimpleNamespace(engine="codex",session_id="local",turns=16)
        with mock.patch.object(bridge,"exact_session",return_value=source):
            full = bridge.cmd_session_detail(db,args)
            self.assertIn("有用的错误详情",full["log_tail"])
            args.compact = True
            with mock.patch.object(bridge,"read_log_tail",side_effect=AssertionError("unneeded log")):
                short = bridge.cmd_session_detail(db,args)
            for field in ("revision","turns","turn_page","live_activity","task_links"):
                self.assertEqual(short.get(field),full.get(field))
            self.assertEqual(short["log_tail"],"")
            self.assertNotIn("rollout_path", short["session"])
            with db:
                db.execute("UPDATE jobs SET status='failed',error='请重试' WHERE id='test'")
            args.known_revision = short["revision"]
            failed = bridge.cmd_session_detail(db,args)
            self.assertTrue(failed["unchanged"])
            self.assertEqual(failed["jobs"][0]["error"],"请重试")
            self.assertIn("有用的错误详情",failed["log_tail"])

    def test_job_poll_only_reads_diagnostics_for_failures(self):
        db = hs.open_db(str(self.path.parent))
        self.addCleanup(db.close)
        log = self.path.with_suffix(".log")
        log.write_text("旧行\n最后一行\n")
        with db:
            db.execute("""INSERT INTO jobs (id,engine,cwd,prompt,status,created_at,log_path,output)
                          VALUES ('poll','codex',?,'核对任务','queued',?,?,'保留结果')""",
                       (str(self.path.parent),hs.now_iso(),str(log)))
        args = SimpleNamespace(job_id="poll",tail_lines=1,compact=True)
        for status in ("queued","running","done","cancelled","failed"):
            with self.subTest(status=status), db:
                db.execute("UPDATE jobs SET status=? WHERE id='poll'",(status,))
                with mock.patch.object(bridge,"read_log_tail",wraps=bridge.read_log_tail) as tail:
                    short = bridge.cmd_job_status(db,args)["job"]
                    self.assertEqual(tail.call_count, int(status=="failed"))
                self.assertEqual(short["log_tail"],"最后一行" if status=="failed" else "")
                self.assertNotIn("log_path",short)
                self.assertEqual((short["status"],short["prompt"],short["output"]),(status,"核对任务","保留结果"))
                full = bridge.cmd_job_status(db,SimpleNamespace(job_id="poll",tail_lines=1))["job"]
                self.assertEqual((full["log_tail"],full["log_path"]),("最后一行",str(log)))

    def test_job_bodies_load_on_open_and_retry_keeps_the_entire_instruction(self):
        db = hs.open_db(str(self.path.parent))
        self.addCleanup(db.close)
        write(self.path,[message("user","所选记录")])
        src = dict(self.source,store="codex",title="演示",cwd=str(self.path.parent),updated=hs.now_iso())
        prompt="保留指令\n"*1800+"最后一段"
        output="保留结果\n"*2400+"最后一行"
        with db:
            for status in ("done","cancelled","failed"):
                db.execute("""INSERT INTO jobs (id,engine,session_id,cwd,prompt,status,created_at,output,error)
                              VALUES (?,'codex','local',?,?,?,?,?,?)""",
                           (status,src["cwd"],prompt,status,hs.now_iso(),output,hs.WRITER_CONFLICT if status=="failed" else ""))
        args = SimpleNamespace(engine="codex",session_id="local",turns=16,compact=True)
        with mock.patch.object(bridge,"exact_session",return_value=src):
            data=bridge.cmd_session_detail(db,args)
            failed,stopped,done=data["jobs"]
            self.assertEqual(failed["prompt"],prompt)
            self.assertFalse(failed.get("writer_conflict"),"output means work already started")
            self.assertFalse(stopped["prompt"] or done["prompt"])
            self.assertNotIn(output,json.dumps(data,ensure_ascii=False))
            self.assertTrue(all("log_path" not in j and "output" not in j for j in data["jobs"]))
            # Recovery must not substitute a truncated sidebar preview.
            for job in data["jobs"]:
                full=bridge.cmd_job_status(db,SimpleNamespace(job_id=job["id"],tail_lines=120))["job"]
                self.assertEqual((full["prompt"],full["output"]),(prompt,output))
            with db:
                db.execute("UPDATE jobs SET output='' WHERE id='failed'")
            args.known_revision=data["revision"]
            conflict=bridge.cmd_session_detail(db,args)
            self.assertTrue(conflict["unchanged"])
            self.assertTrue(conflict["jobs"][0]["writer_conflict"])
            self.assertTrue(conflict["jobs"][0]["can_fork"])
            self.assertEqual(conflict["jobs"][0]["prompt"],prompt)
        with mock.patch.object(bridge,"fetch_all_sessions",return_value=([src],{})), \
             mock.patch.object(bridge,"read_handoff_context",return_value={}), \
             mock.patch.object(bridge,"probe_engines",return_value={}):
            args=SimpleNamespace(engine="all",project_id="all",query="",limit=250)
            complete=bridge.cmd_dashboard(db,args)
            args.compact=True
            sidebar=bridge.cmd_dashboard(db,args)
            self.assertEqual(sidebar["counts"],complete["counts"])
            self.assertEqual(len(sidebar["jobs"]),3)
            for short,long in zip(sidebar["jobs"],complete["jobs"]):
                self.assertTrue({"prompt","output","log_path","error"}.isdisjoint(short))
                self.assertEqual(short,{k:long[k] for k in short})
                self.assertTrue(long["prompt"])
            self.assertTrue(complete["jobs"][-1]["output"])
