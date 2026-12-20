"""Concurrency regressions against the actual store and workers in a temporary workspace.

Only the Harness executables and session index are fixtures. Never start a
real assistant or use private user sessions in this test.
"""
from concurrent.futures import ThreadPoolExecutor
from types import SimpleNamespace
import json, os, sys, threading, time, unittest
from pathlib import Path
from unittest.mock import patch
sys.path.insert(0,str(Path(__file__).resolve().parent))
sys.path.insert(0,str(Path(__file__).resolve().parents[1]/"server"))
import bridge, dialogue, hub_store as hs, mentions, poly, poly_context, studio, worker
import test_mentions, test_poly


def fixture(case, cls):
    f=cls()
    case.addCleanup(f.doCleanups)
    f.setUp()
    return f


class ParallelContext(unittest.TestCase):
    def setUp(self):
        self.f=fixture(self,test_poly.Shared)
        self.db=self.f.db

    def test_late_reply_not_borrowed_or_skipped(self):
        f=self.f
        # B takes its snapshot with A still active. B starts its worker after
        # A finishes, then C needs to see A despite B's later send sequence.
        a=f.say("agy",text="这条任务仍在执行 https://example.test/only-a")
        b=f.say("codex",f.root,text="独立核算")
        self.assertNotIn("only-a",str(dialogue.inputs(self.db,b["id"])))
        f.finish(a,"source",result="结果A")
        sent=f.finish(b,"first",result="结果B")
        self.assertNotIn("结果A",sent)
        self.assertNotIn("only-a",sent)
        self.assertEqual(f.read()["owner"],f.root)
        c=f.say("codex",f.root,text="继续核对")
        sent=f.finish(c,"first",result="结果C")
        self.assertEqual(sent.count("结果A"),1)
        self.assertNotIn("结果B",sent)
        self.assertEqual(f.finish(f.say("codex",f.root,text="结束"),"first"),"结束")
        self.assertEqual(self.db.execute("SELECT count(*) FROM poly_gaps").fetchone()[0],0)

    def test_out_of_order_completion_stays_under_question_and_does_not_switch_owner(self):
        f=self.f
        old=f.say("agy",text="老任务")
        new=f.say("codex",f.root,text="另一项")
        f.finish(new,"first",result="先完成")
        self.assertEqual(len(f.read()["events"]),4)
        f.finish(old,"slow",result="后完成")
        detail=f.read()
        self.assertEqual(detail["owner"],f.root)
        self.assertEqual([(r["prompt"],r["reply"]) for r in detail["events"][-2:]],
                         [("老任务","后完成"),("另一项","先完成")])
        other=f.say("codex",f.root,text="拿到后另行核查")
        self.assertIn("后完成",f.finish(other,"first"))

    def test_after_public_dependency_but_never_cross_room_or_on_native(self):
        f=self.f
        a=f.say("codex",f.root,text="原设想")
        f.finish(a,"first","交付物 alpha")
        def send(kind,include=True):
            job=poly.send(bridge,self.db,f.tmp,dict(root=f.root,version=f.count,project_id=f.project,
                engine="codex",kind=kind,target=f.root,prompt="总结",after_job=a["id"],include=include))["job"]
            f.count+=1
            return f.finish(job,"first","已收到")
        self.assertIn("交付物 alpha",send("say"))
        self.assertEqual(send("native"),"总结")
        self.assertEqual(send("say",False),"总结")
        self.assertIsNone(poly_context.dependency(self.db,"codex:other",a["id"],1000))
        with self.db:self.db.execute("INSERT INTO poly_excluded SELECT root,seq FROM poly_events WHERE job=?",(a["id"],))
        self.assertNotIn("交付物 alpha",send("say"))

    def test_compressed_dependency_and_delayed_results_survive_history_window(self):
        f=self.f
        source=f.say("codex",f.root,text="绑定前序")
        f.finish(source,"first","前序-保留")
        with self.db:
            self.db.executemany("""INSERT INTO poly_events(root,native,engine,kind,prompt,reply,stamp)
                VALUES(?,'agy:work','agy','native',?,?,?)""",
                [(f.root,"长历史"+str(i),"报告"+str(i)+"="+"长"*1200,hs.now_iso()) for i in range(32)])
            seqs=[r[0] for r in self.db.execute("SELECT seq FROM poly_events WHERE native='agy:work' ORDER BY seq LIMIT 3")]
            self.db.executemany("INSERT INTO poly_gaps VALUES(?,?,?)",[(f.root,f.root,n) for n in seqs])
        j=poly.send(bridge,self.db,f.tmp,dict(root=f.root,version=f.count,project_id=f.project,
            engine="codex",kind="say",target=f.root,prompt="汇总",after_job=source["id"]))["job"]
        f.count+=1
        with patch.object(poly_context,"neon",return_value="历史概要"):
            sent=f.finish(j,"first","ok")
        self.assertIn("前序-保留",sent)
        self.assertIn("报告0=",sent)
        self.assertIn("报告1=",sent)
        self.assertLessEqual(len(sent),poly_context.HARD+150)
        self.assertEqual([r[0] for r in self.db.execute("SELECT seq FROM poly_gaps")],[seqs[2]])
        next_turn=f.finish(f.say("codex",f.root),"first")
        self.assertIn("报告2=",next_turn)
        self.assertNotIn("报告1=",next_turn)
        self.assertFalse(self.db.execute("SELECT 1 FROM poly_gaps").fetchone())

    def test_steered_echo_consumed_only_for_matching_reply(self):
        f=self.f
        a=f.say("codex",f.root,text="最初问题")
        with self.db:
            self.db.executemany("""INSERT INTO steer_receipts(token,job_id,turn_id,prompt,status,expires)
                VALUES(?,?,'turn-1',?,?,0)""",[("a",a["id"],"记得看下异常用户","accepted"),
                ("b",a["id"],"未送达内容","unknown")])
        f.finish(a,"first","核对完毕")
        # Assistant answer appears paired with the last user input in a native log.
        f.text[f.root][-1]=("记得看下异常用户","核对完毕")
        self.assertEqual(len(f.read()["events"]),3)
        f.text[f.root].append(("记得看下异常用户","新的回答"))
        self.assertEqual(len(f.read()["events"]),4)
        pending=f.finish(f.say(text="切换助手"))
        self.assertIn("用户在执行中补充",pending)
        self.assertIn("记得看下异常用户",pending)
        self.assertNotIn("未送达内容",pending)
        self.assertEqual(pending.count("核对完毕"),1)

    def test_pending_approval_only_stops_its_actual_target(self):
        f=self.f
        a=f.say("codex",f.root,text="A 有个问题")
        with self.db:self.db.execute("UPDATE jobs SET status='running' WHERE id=?",(a["id"],))
        job=self.db.execute("SELECT * FROM jobs WHERE id=?",(a["id"],)).fetchone()
        scope=dialogue.binding(self.db,job,None)
        dialogue.wait_for(self.db,scope,"first","ask",dict(question="请选择范围",post_model=True))
        self.assertEqual(poly.session_busy(self.db,"codex","first")["id"],a["id"])
        b=f.say("agy",text="另一个独立任务")
        self.assertNotIn("A 有个问题",f.finish(b))
        self.assertEqual(dialogue.cards(self.db,f.root,True)[0]["state"],"open")
        self.assertEqual(poly.session_busy(self.db,"codex","first")["status"],"waiting")


class ParallelClaims(unittest.TestCase):
    def setUp(self):
        self.f=fixture(self,test_mentions.Coordination)
        self.db=self.f.db
        self.f.steps=[dict(id=1,task="独立校验",after=[],access="read",session=0)]

    def direct(self,v):
        return poly.send(bridge,self.db,self.f.d,dict(root='codex:abc',project_id='unassigned',
            version=v,target='codex:abc',engine='codex',prompt='主线程继续工作',kind='say'))["job"]["id"]

    def wait_until(self,pred):
        deadline=time.monotonic()+12
        while time.monotonic()<deadline:
            if pred():return
            time.sleep(.03)
        self.fail("timed out waiting for worker state")

    def test_two_delegations_and_one_foreground_turn_share_summary_target(self):
        f=self.f
        a=f.start(prompt="@Codex[新建] 核对A",invited=["codex"])["job"]["id"]
        b=f.start(prompt="@Antigravity[新建] 核对B",invited=["agy"],version=1)["job"]["id"]
        self.assertFalse(poly.session_busy(self.db,"codex","abc"))
        j=self.direct(2)
        self.assertEqual(poly.session_busy(self.db,"codex","abc")["id"],j)
        gate=threading.Barrier(2,timeout=7)
        summary=[]
        def overlap(**kw):
            if kw['prompt'].endswith('独立校验'):gate.wait()
            if kw['session_id']=='abc':
                with hs.open_db(f.d) as db:
                    # Exactly one summary has acquired this thread. It cannot
                    # overlap the user's intervening turn or a sibling summary.
                    active=db.execute("""SELECT l.job FROM poly_leads l JOIN jobs j ON j.id=l.job
                        WHERE l.phase='summary' AND j.status='running'""").fetchall()
                    self.assertEqual(len(active),1)
                    self.assertEqual(poly.session_busy(db,"codex","abc")["id"],active[0][0])
                    summary.append(active[0][0])
            return f.fake(**kw)
        with patch.object(worker,'build_command',side_effect=overlap),ThreadPoolExecutor(max_workers=2) as pool:
            todo=[pool.submit(worker.run_job,f.d,jid) for jid in (a,b)]
            try:
                self.wait_until(lambda:all(mentions.progress(self.db,jid)["summary_waiting"] for jid in (a,b)))
                self.assertEqual(gate.n_waiting,0)
                self.assertEqual(sum(c['prompt'].endswith('独立校验') for c in f.commands),2)
                self.assertEqual(summary,[])
                self.assertEqual(poly.session_busy(self.db,"codex","abc")["id"],j)
            finally:
                worker.finalize_job(self.db,j,"","done","abc","前台回复","",f.d)
            self.assertEqual([t.result(timeout=12) for t in todo],[0,0])
        self.assertEqual(sorted(summary),sorted([a,b]))
        self.assertIsNone(poly.session_busy(self.db,"codex","abc"))
        events=self.db.execute("SELECT job,reply FROM poly_events WHERE job IS NOT NULL ORDER BY seq").fetchall()
        self.assertEqual([tuple(x) for x in events],[(a,"主助手汇总"),(b,"主助手汇总"),(j,"前台回复")])
        self.assertIn("上一轮回答",f.commands[0]["prompt"])
        self.assertNotIn("前台回复",str(f.commands))
        self.assertNotIn("主线程继续工作",str(f.commands))

    def test_cancel_summary_while_waiting_does_not_stop_actual_writer(self):
        f=self.f
        a=f.start(prompt="@Codex[新建] 复核",invited=["codex"])["job"]["id"]
        j=self.direct(1)
        with ThreadPoolExecutor(max_workers=1) as pool:
            done=pool.submit(worker.run_job,f.d,a)
            try:
                self.wait_until(lambda:mentions.progress(self.db,a)["summary_waiting"])
            finally:
                bridge.cmd_cancel_job(self.db,SimpleNamespace(job_id=a))
            done.result(timeout=6)
        self.assertEqual(poly.session_busy(self.db,"codex","abc")["id"],j)
        self.assertEqual(self.db.execute("SELECT status FROM jobs WHERE id=?",(a,)).fetchone()[0],"cancelled")
        self.assertFalse([cmd for cmd in f.commands if cmd["session_id"]=="abc"])

    def test_pinned_busy_delegate_keeps_its_target(self):
        f=self.f
        a=f.start(prompt="@Codex[续用:abc] 核对文件",invited=["codex"])["job"]["id"]
        j=self.direct(1)
        with ThreadPoolExecutor(max_workers=1) as pool:
            done=pool.submit(worker.run_job,f.d,a)
            try:
                self.wait_until(lambda:mentions.progress(self.db,a)["phase"]=="working")
                self.assertEqual(len(f.commands),1)
            finally:
                worker.finalize_job(self.db,j,"","done","abc","前台回复","",f.d)
            self.assertEqual(done.result(timeout=10),0)
        self.assertEqual([c['session_id'] for c in f.commands],['','abc','abc'])

    def test_unmarked_legacy_lead_keeps_the_reservation(self):
        f=self.f
        a=f.start(prompt="@Codex[新建] 旧版",invited=["codex"])["job"]["id"]
        self.assertIsNone(poly.session_busy(self.db,"codex","abc"))
        with self.db:self.db.execute("DELETE FROM poly_leads WHERE job=?",(a,))
        self.assertEqual(poly.session_busy(self.db,"codex","abc")["id"],a)

if __name__=='__main__':unittest.main()
