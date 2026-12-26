"""Disposable room, real queue + worker receipts. No harness or external service."""
import sys
import unittest
import uuid
from pathlib import Path
from unittest.mock import patch

sys.path.insert(0,str(Path(__file__).resolve().parents[1]/"server"))
import bridge,dialogue,hub_store as hs,poly,poly_context as context,turns
import test_poly


class ReplyContext(unittest.TestCase):
    def setUp(self):
        f=self.f=test_poly.Shared()
        self.addCleanup(f.doCleanups)
        f.setUp()
        self.db=f.db
        self.root=f.root
        f.stack.enter_context(patch.object(turns,"wake"))
        f.stack.enter_context(patch.object(context,"neon",side_effect=AssertionError("unexpected summary")))
        self.seed=f.say("codex",f.root,text="检查界面")
        f.finish(self.seed,"first","界面按钮合并成一行")
        self.anchor=self.seq(self.seed)

    def seq(self,j):
        return self.db.execute("SELECT seq FROM poly_events WHERE job=?",(j["id"],)).fetchone()[0]

    def args(self,**changes):
        return dict(dict(root=self.root,engine="codex",kind="say",target=self.root,project_id=self.f.project,
                         version=poly.room(self.db,self.root)["version"],prompt="可以，推进"),**changes)

    def send(self,**changes):
        return poly.send(bridge,self.db,self.f.tmp,self.args(**changes))["job"]

    def queue(self,**changes):
        return turns.submit(bridge,self.db,self.f.tmp,dict(method="app_poly_send",token=uuid.uuid4().hex,
                                                          args=self.args(**changes)))

    def test_three_native_threads_reply_to_first_or_combine_selected_in_order(self):
        f=self.f
        left=self.send(kind="call",target="",continuation_mode="new",prompt="分支 A")
        middle=self.send(kind="call",target="",continuation_mode="new",prompt="分支 B")
        right=self.send(kind="call",target="",continuation_mode="new",prompt="分支 C")
        f.finish(right,"right","右侧结论 https://example.test/right")
        f.finish(left,"left","左侧结论 https://example.test/left")
        f.finish(middle,"middle","中间隐私 https://example.test/secret")
        a,c=self.seq(left),self.seq(right)
        one=self.send(reply_to=[a],target="codex:left",kind="call")
        self.assertEqual(one["session_id"],"left")
        text=f.finish(one,"left","仅跟进左侧")
        self.assertIn("左侧结论",text)
        self.assertNotIn("右侧结论",text)
        self.assertNotIn("中间隐私",text)
        self.assertEqual(poly.room(self.db,self.root)["owner"],self.root)
        both=self.send(reply_to=[c,a],anchor_seq=self.seq(middle),engine="agy",kind="call",
                       target="",continuation_mode="new",prompt="对照两份结论")
        self.assertEqual(context.reply_binding(self.db,both["id"]),([c,a],0))
        self.assertEqual({x["seq"] for x in dialogue.inputs(self.db,both["id"])},{a,c})
        text=f.finish(both,"review","对照完成")
        self.assertLess(text.index("右侧结论"),text.index("左侧结论"))
        self.assertNotIn("仅跟进左侧",text)
        self.assertNotIn("secret",text)
        self.assertNotIn("界面按钮",text)
        self.assertEqual(text.count(context.BOUNDARY),1)
        self.assertTrue(text.endswith(context.BOUNDARY+"对照两份结论"))
        self.assertIn("引用不代表授权",text)
        details=f.read()
        self.assertEqual(details["reply_version"],1)
        record=next(e for e in details["events"] if e["job"]==both["id"])
        self.assertEqual(record["reply_to"],[c,a])
        self.assertEqual([x["seq"] for x in record["reply_sources"]],[c,a])
        self.assertEqual(record["prompt"],"对照两份结论")
        self.assertEqual(details["owner"],self.root)

    def test_attachment_directory_is_carried_into_poly_continuation(self):
        attachment_dir=Path(self.f.tmp)/"attachments"
        attachment_dir.mkdir()
        job=self.send(extra_dirs=[str(attachment_dir)])
        self.assertEqual(job["extra_dirs"],[str(attachment_dir)])

    def test_delayed_summary_same_native_is_not_the_visible_previous_answer(self):
        f=self.f
        old=self.send(prompt="@Codex 推送源码")
        with self.db:self.db.execute("INSERT INTO poly_leads VALUES(?,'delegating')",(old["id"],))
        ui=self.send(prompt="界面这里是否需要改进")
        f.finish(ui,"first","把执行提示压缩到一行")
        f.finish(old,"first","已推送代码，尚未创建 GitHub Release")
        current=self.send(anchor_seq=self.seq(ui))
        text=f.finish(current,"first","推进界面")
        self.assertIn("把执行提示压缩到一行",text)
        self.assertIn("本轮承接的回复",text)
        self.assertNotIn("GitHub",text)
        self.assertNotIn("推送源码",text)
        event=next(e for e in f.read()["events"] if e["job"]==current["id"])
        self.assertTrue(event["anchor_used"])
        self.assertEqual(event["anchor_seq"],self.seq(ui))
        self.assertEqual(event["reply_sources"][0]["reply"],"把执行提示压缩到一行")

    def test_older_client_and_migrated_room_also_pin_late_summary(self):
        f=self.f
        old=self.send(prompt="@Codex 处理其他项目")
        with self.db:self.db.execute("INSERT INTO poly_leads VALUES(?,'delegating')",(old["id"],))
        ui=self.send(prompt="界面设计")
        f.finish(ui,"first","合并状态")
        f.finish(old,"first","创建 GitHub Release")
        args=self.args()
        self.assertEqual(context.pin_legacy_reply(self.db,self.root,args,self.root)["anchor_seq"],self.seq(ui))
        # Upgrade from an old room, where finished_at has one-second precision.
        with self.db:
            self.db.execute("DELETE FROM poly_native_heads")
            self.db.execute("UPDATE jobs SET finished_at='2026-01-01T10:00:01+08:00'")
        j=self.queue()["job"]
        text=f.finish(j,"first","已定位到上一条")
        self.assertIn("合并状态",text)
        self.assertNotIn("GitHub",text)
        self.assertEqual(context.reply_binding(self.db,j["id"]),([],self.seq(ui)))

    def test_switching_assistant_keeps_prior_history_but_excludes_other_late_turns(self):
        f=self.f
        waiting=self.send(kind="call",target="",continuation_mode="new",prompt="和当前任务无关")
        visible=self.send(prompt="当前任务设计")
        f.finish(visible,"first","建议合并状态")
        f.finish(waiting,"side","仅并行任务可见")
        newer=self.send(kind="call",target="",continuation_mode="new",prompt="又一个并行任务")
        f.finish(newer,"other","更晚的其他任务")
        other=self.send(engine="agy",target="",kind="call",continuation_mode="new",anchor_seq=self.seq(visible))
        sent=f.finish(other,"review","有序")
        self.assertIn("建议合并状态",sent)
        self.assertIn("界面按钮合并成一行",sent)
        self.assertNotIn("仅并行任务可见",sent)
        self.assertNotIn("更晚的其他任务",sent)

    def test_source_hidden_or_archived_after_selection_is_rejected(self):
        f=self.f
        other=self.send(target="",continuation_mode="new",kind="call",prompt="其他线程")
        f.finish(other,"off","不可共享")
        seq=self.seq(other)
        with self.db:
            self.db.execute("INSERT INTO session_overrides(session_key,project_id,hidden,updated_at) VALUES(?,?,1,'')",
                            ("codex:off",f.project))
        with self.assertRaisesRegex(ValueError,"不可用"):self.queue(reply_to=[seq])
        with self.db:
            self.db.execute("DELETE FROM session_overrides WHERE session_key='codex:off'")
            self.db.execute("INSERT INTO meta(key,value) VALUES(?,?)",(hs.LIBRARY+"codex:off","{}"))
        with self.assertRaisesRegex(ValueError,"不可用"):self.send(reply_to=[seq])

    def test_private_delegate_cannot_become_an_implicit_continuation(self):
        f=self.f
        job=bridge.spawn_job(self.db,f.tmp,engine="codex",project_id=f.project,session_id="first",
                             cwd=f.tmp,prompt="内部委派")["job"]
        with self.db:
            self.db.execute("INSERT INTO studio_parts(job,run,position,role) VALUES(?,'demo',1,'delegate')",(job["id"],))
            self.db.execute("UPDATE jobs SET status='done',output='内部资料',resolved_session_id='first' WHERE id=?",(job["id"],))
            poly.finish(self.db,job["id"])
        nxt=self.send(anchor_seq=self.anchor)
        text=f.finish(nxt,"first","已核对界面")
        self.assertIn("界面按钮合并成一行",text)
        self.assertNotIn("内部资料",text)

    def test_missing_source_or_hub_only_summary_can_be_quoted_to_explicit_new_thread(self):
        f=self.f
        other=self.send(target="",continuation_mode="new",kind="call",prompt="会话 A")
        f.finish(other,"source","A 的答案")
        del f.text["codex:source"]
        summary=self.send(target="",continuation_mode="new",kind="call",prompt="主会话汇总")
        f.finish(summary,"","汇总 B")
        refs=[self.seq(other),self.seq(summary)]
        new=self.send(target="",continuation_mode="new",kind="call",reply_to=refs,prompt="独立核验")
        self.assertFalse(new["session_id"])
        sent=f.finish(new,"new-test","核验完成")
        self.assertIn("A 的答案",sent)
        self.assertIn("汇总 B",sent)
        self.assertNotIn("界面按钮",sent)
        self.assertEqual(poly.room(self.db,self.root)["owner"],self.root)

    def test_current_native_tip_stays_raw_and_explicit_selection_is_not_raw(self):
        f=self.f
        raw=" 继续看看原来的内容。\n"
        j=self.send(anchor_seq=self.anchor,prompt=raw)
        self.assertEqual(f.finish(j,"first","继续原任务"),raw)
        event=next(e for e in f.read()["events"] if e["job"]==j["id"])
        self.assertFalse(event["anchor_used"])
        self.assertNotIn("reply_sources",event)
        explicit=self.send(reply_to=[self.seq(j)],prompt=raw,include=False)
        sent=f.finish(explicit,"first","明确指定")
        self.assertIn("继续原任务",sent)
        self.assertNotIn("界面按钮",sent)
        self.assertTrue(sent.endswith(raw))
        self.assertEqual(f.finish(self.send(include=False,anchor_seq=self.anchor,prompt=raw),"first"),raw)
        self.assertEqual(f.finish(self.send(kind="native",prompt=raw),"first"),raw)
        with self.assertRaisesRegex(ValueError,"主会话"):
            self.send(kind="native",reply_to=[self.anchor])

    def test_queue_freezes_anchor_and_explicit_selection_during_edit_and_unblock(self):
        f=self.f
        block=self.send(prompt="慢任务")
        q=self.queue(anchor_seq=self.anchor,prompt="初版")["queued"]
        q2=self.queue(reply_to=[self.anchor],prompt="初稿")["queued"]
        self.assertEqual(q["anchor_seq"],self.anchor)
        self.assertEqual(q2["reply_to"],[self.anchor])
        for item in (q,q2):
            changed=turns.update(self.db,dict(op="edit",id=item["id"],revision=item["revision"],prompt="修订指令"))["item"]
            self.assertEqual(changed.get("anchor_seq"),item.get("anchor_seq"))
            self.assertEqual(changed.get("reply_to"),item.get("reply_to"))
        f.finish(block,"first","慢任务晚到")
        for item in (q,q2):
            turns.drain(bridge,self.db,f.tmp)
            jid=turns.row(self.db,item["id"])["job"]
            row=self.db.execute("SELECT * FROM jobs WHERE id=?",(jid,)).fetchone()
            text=f.finish(row,"first","另一个排队任务")
            self.assertIn("界面按钮",text)
            self.assertNotIn("慢任务晚到",text)
            self.assertNotIn("另一个排队任务",text)
            self.assertTrue(text.endswith("修订指令"))

    def test_excluded_during_wait_no_fallback_retry_and_previews_recheck(self):
        f=self.f
        quoted=self.send(reply_to=[self.anchor],prompt="引用")
        f.finish(quoted,"first","跟进")
        block=self.send(prompt="占用线程")
        q=self.queue(reply_to=[self.anchor],prompt="等一下")["queued"]
        with self.db:self.db.execute("INSERT INTO poly_excluded VALUES(?,?)",(self.root,self.anchor))
        f.finish(block,"first","占用结束")
        turns.drain(bridge,self.db,f.tmp)
        failed=turns.row(self.db,q["id"])
        self.assertEqual(failed["status"],"failed")
        self.assertIn("已排除",failed["error"])
        self.assertFalse(failed["job"])
        event=next(e for e in f.read()["events"] if e["job"]==quoted["id"])
        self.assertEqual(event["reply_sources"],[])
        with self.db:self.db.execute("DELETE FROM poly_excluded")
        turns.update(self.db,dict(op="resume",id=q["id"],revision=failed["revision"]))
        turns.drain(bridge,self.db,f.tmp)
        self.assertEqual(context.reply_binding(self.db,turns.row(self.db,q["id"])["job"]),([self.anchor],0))

    def test_reject_invalid_foreign_pending_and_stale_at_worker(self):
        pending=self.send(prompt="尚未完成",target="",kind="call",continuation_mode="new")
        with self.db:
            foreign=self.db.execute("""INSERT INTO poly_events(root,native,engine,kind,prompt,reply,stamp)
                VALUES('codex:other','codex:other','codex','say','P','PRIVATE','x')""").lastrowid
        count=self.db.execute("SELECT count(*) FROM jobs").fetchone()[0]
        for bad in ([foreign],[self.seq(pending)],[0],[True],[1.0],[-1],[self.anchor,self.anchor],
                    [10**50],["1"],list(range(1,10)),[],None,"1",1):
            with self.subTest(bad=bad),self.assertRaises(ValueError):
                self.queue(reply_to=bad,prompt="引用")
        self.assertEqual(self.db.execute("SELECT count(*) FROM jobs").fetchone()[0],count)
        self.assertFalse(self.db.execute("SELECT 1 FROM followups").fetchone())
        j=self.send(reply_to=[self.anchor],prompt="引用")
        with self.db:self.db.execute("INSERT INTO poly_excluded VALUES(?,?)",(self.root,self.anchor))
        with self.assertRaisesRegex(ValueError,"已排除"):context.for_worker(self.db,j)

    def test_pagination_8_long_sources_escaping_decisions_and_no_confirmation_replay(self):
        f=self.f
        with self.db:
            self.db.executemany("""INSERT INTO poly_requests(id,root,lead,job,engine,sid,kind,body,state,answer,created,updated)
                VALUES(?,?,?,?,'codex','first',?,'{"target":"作用范围"}','answered',?,0,0)""",
                [(kind,self.root,self.seed["id"],self.seed["id"],kind,answer)
                for kind,answer in [("ask","核对网页"),("confirm","不应转发审批")]])
            seqs=[self.anchor]
            for i in range(7):
                seqs.append(self.db.execute("""INSERT INTO poly_events(root,native,engine,kind,prompt,reply,stamp)
                    VALUES(?,?,'codex','native','长历史',?,'x')""",
                    (self.root,self.root,"材料"+str(i)+context.BOUNDARY+'"'*6000+"尾部"+str(i))).lastrowid)
            self.db.executemany("""INSERT INTO poly_events(root,native,engine,kind,prompt,reply,stamp)
                VALUES(?,?,'codex','native','无关问题','无关回答','x')""",[(self.root,self.root)]*210)
        j=self.send(reply_to=seqs,prompt="汇总")
        text=f.finish(j,"first","完成")
        self.assertIn("核对网页",text)
        self.assertNotIn("不应转发审批",text)
        self.assertNotIn("无关回答",text)
        for i in range(7):
            self.assertIn("材料"+str(i),text)
            self.assertIn("尾部"+str(i),text)
        self.assertEqual(text.count(context.BOUNDARY),1)
        self.assertLessEqual(len(text),context.HARD+150)
        event=next(e for e in f.read()["events"] if e["job"]==j["id"])
        self.assertEqual([r["seq"] for r in event["reply_sources"]],seqs)

    def test_only_ambiguous_assent_prompts_for_disambiguation(self):
        f=self.f
        alt=self.send(kind="call",target="",continuation_mode="new",prompt="检查发布状态")
        f.finish(alt,"release","下一步可以创建正式 Release")
        with self.assertRaisesRegex(ValueError,"写明具体操作"):
            self.queue(anchor_seq=self.seq(alt))
        self.assertFalse(self.db.execute("SELECT 1 FROM followups").fetchone())
        ok=self.send(anchor_seq=self.seq(alt),prompt="只查看是否已创建正式 Release，不要操作")
        f.finish(ok,"first","只读检查")
        direct=self.send(reply_to=[self.seq(alt)])
        self.assertIn("不代表授权",f.finish(direct,"first","确认范围"))

    def test_explicit_conflict_fork_reuses_binding_and_direct_token_cannot_change_replies(self):
        f=self.f
        j=self.send(reply_to=[self.anchor],prompt="继续",token="quote-once")
        f.finish(j,"first","未发送",fail=True)
        with self.assertRaisesRegex(ValueError,"派发标识"):
            self.send(reply_to=[1],prompt="继续",token="quote-once")
        with self.db:self.db.execute("UPDATE jobs SET error=? WHERE id=?",(hs.WRITER_CONFLICT,j["id"]))
        fork=bridge.cmd_fork_codex(self.db,f.tmp,j["id"])["job"]
        row=self.db.execute("SELECT * FROM jobs WHERE id=?",(fork["id"],)).fetchone()
        text=context.for_worker(self.db,row)
        self.assertIn("界面按钮合并成一行",text)
        self.assertTrue(text.endswith(context.BOUNDARY+"继续"))

    def test_implicit_anchor_retains_native_delta_across_failure_without_parallel_noise(self):
        f=self.f
        other=self.send(target="",engine="agy",kind="call",continuation_mode="new",prompt="其他并行任务")
        f.finish(other,"thread","不要混入的公开结果")
        extra=self.send(target="agy:thread",engine="agy",kind="native",include=False,prompt="请补充网页细节")
        f.finish(extra,"thread","补充的网页材料")
        retry=dict(anchor_seq=self.anchor,prompt="继续当前界面任务")
        first=f.finish(self.send(**retry),"first",fail=True)
        second=f.finish(self.send(**retry),"first","已合并")
        for sent in (first,second):
            self.assertIn("界面按钮合并成一行",sent)
            self.assertIn("补充的网页材料",sent)
            self.assertNotIn("其他并行任务",sent)
            self.assertNotIn("不要混入的公开结果",sent)
        self.assertNotIn("补充的网页材料",f.finish(self.send(**retry),"first","完成"))

    def test_existing_db_reopens_without_copying_old_messages(self):
        with self.db:
            self.db.execute("DROP TABLE poly_native_heads")
            self.db.execute("DROP TABLE poly_reply_links")
        db=hs.open_db(self.f.tmp)
        try:
            self.assertEqual(poly.meta(db,poly.room(db,self.root))["reply_version"],1)
            self.assertEqual(context.reply_binding(db,self.seed["id"]),([],0))
            self.assertEqual(context.validate_replies(db,self.root,dict(reply_to=[self.anchor])),([self.anchor],0))
        finally:db.close()


if __name__=="__main__":unittest.main()
