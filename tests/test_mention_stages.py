"""One @ can cover several ordered jobs. No real account or application data."""
import json
from pathlib import Path
import sys
from unittest import TestCase, mock

sys.path.insert(0, str(Path(__file__).resolve().parents[1]/"server"))
import test_mentions
import bridge
import mention_plan
import mentions
import poly
import worker

REQUEST = "先开发目录选择器，请 @Codex 单独做一轮验证测试，然后修复发现的问题并复测。"


def cycle():
    return [dict(id=i, seat=1, phase=phase, after=[] if i == 1 else [i-1],
                 access=access, task=task, session=0, resume=resume)
            for i, (phase, task, access, resume) in enumerate([
                ("task", "实现示例", "edit", 0),
                ("verify", "独立验证", "read", 0),
                ("fix", "根据缺陷修复", "edit", 1),
                ("retest", "复测", "read", 2)], 1)]


def parse(steps, prompt=REQUEST, count=1):
    return mentions.parse_plan(json.dumps(dict(steps=steps)), [dict(engine="codex")]*count, prompt)


class Stages(TestCase):
    def test_reject_unbound_mixed_or_missing_seats(self):
        for patch in [dict(seat=True), dict(seat=0), dict(seat=2), dict(engine='agy'),
                      dict(resume=False), dict(phase='publish'), dict(after=[99]), dict(after=[True])]:
            steps = cycle()
            steps[0].update(patch)
            with self.assertRaises(ValueError, msg=str(patch)):
                parse(steps)
        steps = cycle()
        with self.assertRaises(ValueError):
            parse(steps, count=2)
        del steps[1]["seat"]
        with self.assertRaises(ValueError):
            parse(steps)
        steps = [dict(cycle()[0], id=i, after=[i-1] if i > 1 else []) for i in range(1, 10)]
        with self.assertRaises(ValueError):
            parse(steps, "")

    def test_only_same_seat_dependencies_may_resume(self):
        for index, patch in [(1, dict(after=[])), (1, dict(resume=1)), (2, dict(resume=2)),
                             (2, dict(after=[1])), (3, dict(resume=3)), (3, dict(after=[2])),
                             (2, dict(session=1)), (1, dict(after=[4]))]:
            steps = cycle()
            steps[index].update(patch)
            with self.assertRaises(ValueError, msg=str(patch)):
                parse(steps)
        steps = cycle()
        steps[1]["seat"] = 2
        with self.assertRaises(ValueError):
            parse(steps, count=2)
        steps[3]["seat"] = 2
        self.assertEqual([s["seat"] for s in parse(steps, count=2)], [1,2,1,2])
        steps[2]["resume"] = 0
        self.assertEqual(parse(steps, count=2)[2]["resume"], 1)
        with self.assertRaises(ValueError):
            parse(steps[:-1], count=2)

    def test_omission_guard_and_no_inference_from_quoted_material(self):
        old = [dict(id=1, task="开发、独立验证、修复", after=[], access="native")]
        for prompt in [REQUEST, REQUEST+"不要发布。", "@Codex 开发后独立验证再修复。",
                       "Implement it, have @Codex independently verify and fix issues."]:
            with self.assertRaises(mention_plan.MissingStages):
                parse(old, prompt)
        for prompt in ["@Codex 不要独立验证，只解释代码。", "@Codex 只做一次自测。",
                       "@Codex 说明“独立验证再修复”的含义", "@Codex 分析 `独立验证再修复`"]:
            self.assertEqual(len(parse(old, prompt)), 1)
        with self.assertRaises(ValueError):
            parse(cycle(), "@Codex 独立验证，不要修复")

    def test_evidence_is_required_and_unambiguous(self):
        graph = dict(receipts=True, steps=parse(cycle()))
        for answer in ("PASS", "HUB_CHECK: PASS", "无结论", "HUB_BLOCKED: 权限\nHUB_CHECK: PASS",
                       "冲突\nHUB_CHECK: FAIL\nHUB_CHECK: PASS", "未运行\nHUB_STEP: DONE"):
            self.assertTrue(mention_plan.receipt_error(graph, 2, answer), answer)
        fail = "边界用例报错\nHUB_CHECK: FAIL"
        self.assertFalse(mention_plan.receipt_error(graph, 2, fail))
        self.assertTrue(mention_plan.receipt_error(graph, 4, fail))
        self.assertTrue(mention_plan.receipt_error(graph, 3, "稍后修复"))
        self.assertFalse(mention_plan.receipt_error(graph, 4, "用例通过\n**HUB_CHECK: PASS**"))


class StagedRun(TestCase):
    def setUp(self):
        f = self.f = test_mentions.Coordination()
        f.setUp()
        self.addCleanup(f.doCleanups)
        f.steps = cycle()
        self.output = ["开发产物 A\nHUB_STEP: DONE", "缺陷 B\nHUB_CHECK: FAIL",
                       "修复记录 C\nHUB_STEP: DONE", "复测证据 D\nHUB_CHECK: PASS"]
        self.ids = ["dev", "review", "dev", "review"]
        self.plans = []
        self.history = {}
        f.patch(worker, "build_command", side_effect=self.fake)
        f.patch(bridge, "exact_session", side_effect=lambda eng, sid, db: dict(f.s, id=sid, key=eng+":"+sid))
        f.patch(poly, "snapshot", side_effect=self.snapshot)

    def snapshot(self, api, db, key):
        if key == "codex:abc":
            return self.f.s, [["上一轮问题","上一轮回答"]]
        sid = key.split(":")[1]
        return dict(self.f.s, id=sid, key=key), self.history.get(sid, [])

    def fake(self, **kw):
        cmd, error = self.f.fake(**kw)
        if "【Poly Hub · @ 分工】" in kw["prompt"] and self.plans:
            cmd[-8] = json.dumps(dict(steps=self.plans.pop(0)))
        n = int(cmd[-6])
        if n:
            answer = self.output[n-1]
            sid = self.ids[n-1]
            cmd[-8], cmd[-2] = answer, sid
            self.history.setdefault(sid, []).append([kw["prompt"], answer])
        return cmd, error

    def start(self, **kwargs):
        f = self.f
        jid = f.start(invited=["codex"], **dict({"prompt":REQUEST}, **kwargs))["job"]["id"]
        return jid, worker.run_job(f.d, jid)

    def test_four_native_calls_and_receipts(self):
        f = self.f
        f.steps[1]["session"] = 1
        jid, rc = self.start()
        progress = mentions.progress(f.db, jid)
        self.assertEqual(rc, 0, progress)
        self.assertEqual(progress["phase"], "done")
        self.assertEqual([s["verdict"] for s in progress["steps"]], ["","issues","","pass"])
        self.assertEqual([s["stage"] for s in progress["steps"]], ["task","verify","fix","retest"])
        self.assertEqual([s["sid"] for s in progress["steps"]], self.ids)
        self.assertEqual([c["session_id"] for c in f.commands], ["","","","dev","review","abc"])
        for call, token in zip(f.commands[2:], ["开发产物 A","缺陷 B","修复记录 C","复测证据 D"]):
            self.assertIn(token, call["prompt"])
        self.assertIn("只汇总", f.commands[-1]["prompt"])

    def test_one_replan_does_not_duplicate_development(self):
        self.plans = [[self.f.steps[0]]]
        jid, rc = self.start()
        self.assertEqual(rc, 0, mentions.progress(self.f.db,jid))
        self.assertEqual(len(self.f.commands), 7)
        self.assertIn("上次分工遗漏",self.f.commands[1]["prompt"])
        self.assertEqual(sum(c["prompt"].endswith("实现示例") for c in self.f.commands), 1)

    def test_collapsed_twice_blocks_every_action(self):
        self.plans = [[self.f.steps[0]]]*2
        jid, rc = self.start()
        self.assertEqual(rc, 1)
        self.assertEqual(len(self.f.commands), 2)
        self.assertEqual(mentions.progress(self.f.db, jid)["phase"], "failed")

    def test_unverified_output_cannot_trigger_repair_or_false_success(self):
        self.output[1] = "开发自测通过，独立验证待执行"
        jid, rc = self.start()
        self.assertEqual(rc, 1)
        self.assertEqual([s["status"] for s in mentions.progress(self.f.db, jid)["steps"]],
                         ["done","failed","skipped","skipped"])
        self.assertEqual(len(self.f.commands), 4)
        self.assertEqual(self.f.db.execute("SELECT status FROM poly_events WHERE job=?", (jid,)).fetchone()[0], "failed")

    def test_clean_result_does_not_dispatch_edits_or_count_unrun_retest(self):
        self.output[1] = "全部用例通过，无改动建议\nHUB_CHECK: PASS"
        jid, rc = self.start()
        self.assertEqual(rc, 0)
        self.assertEqual(len(self.f.commands), 4)
        steps = mentions.progress(self.f.db,jid)["steps"]
        self.assertEqual([s["status"] for s in steps], ["done","done","unneeded","unneeded"])
        self.assertEqual(steps[1]["verdict"], "pass")
        self.assertNotIn("HUB_CHECK", steps[1]["output"])
        self.assertTrue(all(not s["job"] and not s["retry"] for s in steps[2:]))
        self.assertIn("无需修复", self.f.commands[-1]["prompt"])

    def test_permission_block_prevents_repair(self):
        self.output[1] = "HUB_BLOCKED: 读取权限被拒绝"
        jid, rc = self.start()
        self.assertEqual(rc, 1)
        steps = mentions.progress(self.f.db, jid)["steps"]
        self.assertIn("读取权限被拒绝", steps[1]["error"])
        self.assertEqual(steps[1]["retry"], [2,3,4])
        self.assertFalse(steps[2]["job"] or steps[3]["job"])

    def test_two_explicit_identical_targets_rejected_before_execution(self):
        f = self.f
        f.steps[1]["seat"] = f.steps[3]["seat"] = 2
        jid = f.start(prompt="@Codex[续用:abc] 开发，@Codex[续用:abc] 独立验证，然后修复并复测",
                      invited=["codex","codex"])["job"]["id"]
        self.assertEqual(worker.run_job(f.d, jid), 1)
        self.assertEqual(len(f.commands), 1)
        self.assertIn("同一会话", f.db.execute("select error from jobs where id=?",(jid,)).fetchone()[0])

    def test_two_codex_mentions_keep_separate_skills_across_phases(self):
        f = self.f
        f.steps[1]["seat"] = f.steps[3]["seat"] = 2
        picks = [f.skill("codex",1,"builddemo"),f.skill("codex",2,"reviewdemo")]
        jid = f.start(prompt="@Codex【技能 builddemo】 开发，@Codex【技能 reviewdemo】 独立验证，然后修复并复测",
                      invited=["codex","codex"],skills=picks)["job"]["id"]
        self.assertEqual(worker.run_job(f.d,jid), 0, mentions.progress(f.db,jid))
        self.assertEqual([call["prompt"].split()[0] for call in f.commands if call["prompt"].startswith("$")],
                         ["$builddemo","$reviewdemo"])
        self.assertEqual([c["session_id"] for c in f.commands], ["","","","dev","review","abc"])

    def test_reused_developer_id_rejected(self):
        self.ids[1] = "dev"
        jid, rc = self.start()
        self.assertEqual(rc, 1)
        self.assertEqual(mentions.progress(self.f.db, jid)["steps"][1]["status"], "failed")
        self.assertEqual(len(self.f.commands), 4)

    def test_failed_retest_keeps_evidence_retry_only_last_step(self):
        f = self.f
        self.output[-1] = "边界仍失败\nHUB_CHECK: FAIL"
        jid, rc = self.start()
        self.assertEqual(rc, 1)
        last = mentions.progress(f.db, jid)["steps"][-1]
        self.assertEqual(last["retry"], [4])
        self.assertIn("边界仍失败",last["output"])
        self.output[-1] = "重新检查通过\nHUB_CHECK: PASS"
        f.commands.clear()
        root = f.s["key"]
        retry = mentions.retry(bridge,f.db,f.d,dict(root=root,project_id="unassigned",lead=jid,
            version=poly.room(f.db,root)["version"],step=4,expected_job_id=last["job"],downstream=False))
        current = retry["job"]["id"]
        self.assertEqual(worker.run_job(f.d,current),0,mentions.progress(f.db,current))
        self.assertEqual([c["session_id"] for c in f.commands], ["review","abc"])
        self.assertTrue(all(s["reused"] for s in mentions.progress(f.db,current)["steps"][:3]))

    def test_selected_skill_only_invoked_once(self):
        pick = self.f.skill("codex",1,"localcheck")
        jid, rc = self.start(prompt=REQUEST.replace("@Codex", "@Codex【技能 localcheck】"),skills=[pick])
        self.assertEqual(rc, 0)
        self.assertEqual([c["prompt"].startswith("$localcheck ") for c in self.f.commands],
                         [False,True,False,False,False,False])
