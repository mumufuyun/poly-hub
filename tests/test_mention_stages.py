"""Natural-language @ orchestration invariants & interactive plan confirmation/revision."""
from concurrent.futures import ThreadPoolExecutor
import json
from pathlib import Path
import sys
import time
from unittest import TestCase, mock

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "server"))
import test_mentions
import bridge
import live_input
import mention_plan
import mentions
import poly
import worker

_REAL_CONFIRM_PLAN = mentions.confirm_plan


def cycle():
    return [dict(id=i, seat=1, phase=phase, after=[] if i == 1 else [i - 1],
                 access=access, task=task, session=0, resume=resume)
            for i, (phase, task, access, resume) in enumerate([
                ("task", "实现示例", "edit", 0),
                ("verify", "独立验证", "read", 0),
                ("fix", "根据缺陷修复", "edit", 1),
                ("retest", "复测", "read", 2)], 1)]


def parse(steps, prompt="", count=1):
    return mentions.parse_plan(json.dumps(dict(steps=steps)), [dict(engine="codex")] * count, prompt)


class Stages(TestCase):
    def test_structural_and_security_invariants(self):
        for patch in [dict(seat=True), dict(seat=0), dict(seat=2), dict(engine="agy"),
                      dict(resume=False), dict(phase="publish"), dict(after=[99]), dict(after=[True])]:
            steps = cycle()
            steps[0].update(patch)
            with self.assertRaises(ValueError, msg=str(patch)):
                parse(steps)
        steps = cycle()
        with self.assertRaises(ValueError):
            parse(steps, count=2)
        steps = [dict(cycle()[0], id=i, after=[i - 1] if i > 1 else []) for i in range(1, 10)]
        with self.assertRaises(ValueError):
            parse(steps)

    def test_same_seat_dependency_and_resume_invariants(self):
        for index, patch in [(1, dict(after=[])), (2, dict(session=1)), (1, dict(after=[4]))]:
            steps = cycle()
            steps[index].update(patch)
            with self.assertRaises(ValueError, msg=str(patch)):
                parse(steps)
        # Resume must target the same seat.
        steps = cycle()
        steps[1]["seat"] = 2
        steps[3]["seat"] = 2
        self.assertEqual([s["seat"] for s in parse(steps, count=2)], [1, 2, 1, 2])
        steps[2]["resume"] = 2  # seat 1 resuming seat 2 -> invalid
        with self.assertRaises(ValueError):
            parse(steps, count=2)

    def test_natural_language_plans_are_not_blocked_by_brittle_rules(self):
        # 1. Parallel independent review across 4 assistants with phase="task".
        parallel_review = [dict(id=i, seat=i, phase="task", after=[], access="read",
                                task="独立评审架构、前端交互与后端实现", session=0, resume=0)
                           for i in range(1, 5)]
        for prompt in [
            "@Codex @Antigravity @Kimi @DeepSeek 你们四个同时独立 review 一下目前 poly hub 的架构设计，前端交互和后端实现，并给出你们评估建议和改进意见。",
            "@Codex @Antigravity @Kimi @DeepSeek 你们四个对目前 poly hub 的后端实现做独立 review，并给出修复建议。",
        ]:
            self.assertEqual(len(parse(parallel_review, prompt, count=4)), 4)

        # 2. Lead model may reorder seats based on logical order (@Codex @Kimi -> Kimi first, Codex second).
        reordered = [
            dict(id=1, seat=2, task="先调研方案", after=[], access="read"),
            dict(id=2, seat=1, task="基于调研实现", after=[1], access="edit"),
        ]
        parsed = parse(reordered, "@Codex @Kimi 先让 Kimi 调研，再让 Codex 实现", count=2)
        self.assertEqual([s["seat"] for s in parsed], [2, 1])

        # 3. Harmless extra metadata fields (e.g., title/reason) and markdown prose wrapper are tolerated.
        wrapped = '规划如下：\n```json\n' + json.dumps(dict(steps=[
            dict(id=1, seat=1, task="审阅并修复", after=[], title="审阅", reason="用户要求")
        ])) + '\n```'
        parsed = mentions.parse_plan(wrapped, [dict(engine="codex")], "")
        self.assertEqual(parsed[0]["access"], "native")
        self.assertEqual(parsed[0]["phase"], "task")

        # 4. Fix without forced retest is allowed when the model/user chose it.
        no_retest = [
            dict(id=1, seat=1, phase="task", task="审阅问题", after=[], access="read"),
            dict(id=2, seat=1, phase="fix", task="直接修复", after=[1], access="edit", resume=1),
        ]
        self.assertEqual(len(parse(no_retest, "@Codex 审阅并修复")), 2)

        # 5. Natural-language outputs without magic HUB_STEP/HUB_CHECK tags are never rejected.
        graph = dict(steps=parse(cycle()))
        self.assertEqual(mention_plan.receipt_error(graph, 2, "已完整审阅全部代码，建议优化三处。"), "")
        self.assertEqual(mention_plan.receipt_error(graph, 3, "未执行线上部署（仅本地修改），测试全部通过。"), "")


class StagedRun(TestCase):
    def setUp(self):
        f = self.f = test_mentions.Coordination()
        f.setUp()
        self.addCleanup(f.doCleanups)
        f.steps = cycle()
        self.output = ["开发产物 A", "发现 1 个边界问题 B", "已修复问题 C", "复测全部通过 D"]
        self.ids = ["dev", "review", "dev", "review"]
        self.plans = []
        self.history = {}
        f.patch(worker, "build_command", side_effect=self.fake)
        f.patch(bridge, "exact_session", side_effect=lambda eng, sid, db: dict(f.s, id=sid, key=eng + ":" + sid))
        f.patch(poly, "snapshot", side_effect=self.snapshot)

    def snapshot(self, api, db, key):
        if key == "codex:abc":
            return self.f.s, [["上一轮问题", "上一轮回答"]]
        sid = key.split(":")[1]
        return dict(self.f.s, id=sid, key=key), self.history.get(sid, [])

    def fake(self, **kw):
        cmd, error = self.f.fake(**kw)
        if "【Poly Hub · @ 分工】" in kw["prompt"] and self.plans:
            cmd[-8] = json.dumps(dict(steps=self.plans.pop(0)), ensure_ascii=False)
        n = int(cmd[-6])
        if n:
            answer = self.output[n - 1]
            sid = self.ids[n - 1]
            cmd[-8], cmd[-2] = answer, sid
            self.history.setdefault(sid, []).append([kw["prompt"], answer])
        return cmd, error

    def start(self, **kwargs):
        f = self.f
        jid = f.start(invited=["codex"], **dict(prompt="@Codex 开发、验证、修复并复测", **kwargs))["job"]["id"]
        return jid, worker.run_job(f.d, jid)

    def test_four_natural_steps_without_magic_receipt_tags(self):
        f = self.f
        jid, rc = self.start()
        progress = mentions.progress(f.db, jid)
        self.assertEqual(rc, 0, progress)
        self.assertEqual(progress["phase"], "done")
        self.assertEqual([s["sid"] for s in progress["steps"]], self.ids)
        self.assertEqual([c["session_id"] for c in f.commands], ["", "", "", "dev", "review", "abc"])
        for call, token in zip(f.commands[2:], self.output):
            self.assertIn(token, call["prompt"])
        self.assertIn("只汇总", f.commands[-1]["prompt"])

    def test_two_codex_mentions_keep_separate_skills_across_steps(self):
        f = self.f
        f.steps[1]["seat"] = f.steps[3]["seat"] = 2
        picks = [f.skill("codex", 1, "builddemo"), f.skill("codex", 2, "reviewdemo")]
        jid = f.start(prompt="@Codex【技能 builddemo】 开发，@Codex【技能 reviewdemo】 评审，然后修复并复测",
                      invited=["codex", "codex"], skills=picks)["job"]["id"]
        self.assertEqual(worker.run_job(f.d, jid), 0, mentions.progress(f.db, jid))
        self.assertEqual([call["prompt"].split()[0] for call in f.commands if call["prompt"].startswith("$")],
                         ["$builddemo", "$reviewdemo"])
        self.assertEqual([c["session_id"] for c in f.commands], ["", "", "", "dev", "review", "abc"])

    def test_permission_block_prevents_downstream_steps(self):
        self.output[1] = "HUB_BLOCKED: 读取权限被拒绝"
        jid, rc = self.start()
        self.assertEqual(rc, 0)
        steps = mentions.progress(self.f.db, jid)["steps"]
        self.assertEqual(steps[1]["status"], "failed")
        self.assertIn("读取权限被拒绝", steps[1]["error"])
        self.assertEqual(steps[1]["retry"], [2, 3, 4])
        self.assertFalse(steps[2]["job"] or steps[3]["job"])

    def test_planner_error_surfaces_underlying_failure_from_log(self):
        f = self.f
        log_path = f.base / "planner.log"
        log_path.write_text('{"type":"turn.started"}\n{"type":"turn.failed","error":{"message":"workspace routing discovery failed"}}\n')
        with f.db:
            f.db.execute("INSERT INTO jobs(id,engine,project_id,cwd,prompt,status,created_at,log_path) VALUES('p1','codex','unassigned',?,'x','failed','now',?)",
                         (str(f.src), str(log_path)))
        self.assertEqual(mentions._planner_error(f.db, dict(id="p1", error="进程退出码 1")),
                         "workspace routing discovery failed")


class PlanConfirmationFlow(TestCase):
    def setUp(self):
        f = self.f = test_mentions.Coordination()
        f.setUp()
        self.addCleanup(f.doCleanups)

    def run_with_live_answers(self, prompt, invited, plans, answers, on_pending=None):
        f = self.f
        f.steps = plans[0]
        queue = list(plans)
        orig_fake = f.fake

        def fake_with_plans(**kw):
            cmd, err = orig_fake(**kw)
            if "【Poly Hub · @ 分工】" in kw["prompt"] and queue:
                current = queue.pop(0)
                f.steps = current
                cmd[-8] = json.dumps(dict(steps=current), ensure_ascii=False)
            return cmd, err

        f.patch(worker, "build_command", side_effect=fake_with_plans)
        orig_ask = live_input.ask
        f.patch(live_input, "ask", side_effect=lambda *a, **kw: orig_ask(*a, **kw, timeout=5))
        f.patch(mentions, "confirm_plan", side_effect=_REAL_CONFIRM_PLAN)
        lead = f.start(prompt=prompt, invited=invited)["job"]["id"]
        cards = []
        pending_answers = list(answers)
        with ThreadPoolExecutor(1) as pool:
            fut = pool.submit(worker.run_job, f.d, lead)
            deadline = time.monotonic() + 10
            while not fut.done() and time.monotonic() < deadline:
                for card in live_input.pending(f.db):
                    if card["id"] == lead and card["token"] not in {c["token"] for c in cards}:
                        cards.append(card)
                        if on_pending:on_pending(mentions.progress(f.db, lead))
                        choice, text = pending_answers.pop(0)
                        live_input.answer(f.db, dict(job=card["id"], token=card["token"], choice=choice, text=text))
                time.sleep(0.05)
            rc = fut.result(timeout=10)
        return lead, rc, cards

    def test_plan_confirmation_is_a_distinct_phase_before_dispatch(self):
        plan = [
            dict(id=1, seat=1, task="查看架构设计", after=[], access="read"),
            dict(id=2, seat=2, task="查看前端交互", after=[], access="read"),
        ]
        phases=[]
        lead, rc, cards = self.run_with_live_answers(
            "@Codex @Antigravity 评审架构和前端",
            ["codex", "agy"],
            [plan],
            [("yes", mentions.PLAN_CONFIRM)],
            on_pending=lambda data: phases.append(data["phase"]),
        )
        self.assertEqual(phases, ["confirm"])
        self.assertEqual(rc, 0, mentions.progress(self.f.db, lead))
        self.assertEqual(len(cards), 1)

    def test_plan_confirm_then_execute(self):
        plan = [
            dict(id=1, seat=1, task="独立评审架构设计", after=[], access="read"),
            dict(id=2, seat=2, task="独立评审前端交互", after=[], access="read"),
        ]
        lead, rc, cards = self.run_with_live_answers(
            "@Codex @Antigravity 你们两个同时独立 review 架构和前端",
            ["codex", "agy"],
            [plan],
            [("yes", mentions.PLAN_CONFIRM)],
        )
        self.assertEqual(rc, 0, mentions.progress(self.f.db, lead))
        self.assertEqual(len(cards), 1)
        self.assertEqual(cards[0]["question"], "请确认编排方案")
        self.assertEqual(cards[0]["options"], [mentions.PLAN_CONFIRM])
        self.assertIn("独立评审架构设计", cards[0]["detail"])
        self.assertIn("独立评审前端交互", cards[0]["detail"])
        self.assertEqual(mentions.progress(self.f.db, lead)["phase"], "done")

    def test_plan_feedback_revises_plan_before_dispatch(self):
        plan_v1 = [
            dict(id=1, seat=1, task="并行看架构", after=[], access="read"),
            dict(id=2, seat=2, task="并行看前端", after=[], access="read"),
        ]
        plan_v2 = [
            dict(id=1, seat=2, task="先完整看前端交互", after=[], access="read"),
            dict(id=2, seat=1, task="结合前端结果再评审架构", after=[1], access="read"),
        ]
        lead, rc, cards = self.run_with_live_answers(
            "@Codex @Antigravity 评审一下架构和前端",
            ["codex", "agy"],
            [plan_v1, plan_v2],
            [("yes", "改成先让 Antigravity 看前端，再让 Codex 基于结果看架构"),
             ("yes", mentions.PLAN_CONFIRM)],
        )
        self.assertEqual(rc, 0, mentions.progress(self.f.db, lead))
        self.assertEqual(len(cards), 2)
        self.assertIn("并行看架构", cards[0]["detail"])
        self.assertIn("结合前端结果再评审架构", cards[1]["detail"])
        # Second planner prompt received the user's exact revision note.
        planner_calls = [c for c in self.f.commands if "【Poly Hub · @ 分工】" in c["prompt"]]
        self.assertEqual(len(planner_calls), 2)
        self.assertIn("改成先让 Antigravity 看前端", planner_calls[1]["prompt"])
        # Delegates followed revised plan (seat 2 -> agy first, seat 1 -> codex second).
        steps = mentions.progress(self.f.db, lead)["steps"]
        self.assertEqual([s["engine"] for s in steps], ["agy", "codex"])
        self.assertEqual([s["after"] for s in steps], [[], [1]])

    def test_plan_decline_cancels_without_dispatching_delegates(self):
        plan = [
            dict(id=1, seat=1, task="审架构", after=[], access="read"),
            dict(id=2, seat=2, task="审前端", after=[], access="read"),
        ]
        lead, rc, cards = self.run_with_live_answers(
            "@Codex @Antigravity 评审一下架构和前端",
            ["codex", "agy"],
            [plan],
            [("no", "")],
        )
        self.assertEqual(rc, 1)
        self.assertEqual(len(cards), 1)
        # Only the planner ran; zero delegates and no summary ran.
        self.assertEqual(len(self.f.commands), 1)
        err = self.f.db.execute("SELECT error FROM jobs WHERE id=?", (lead,)).fetchone()[0]
        self.assertIn("已取消本次编排", err)

    def test_single_seat_single_step_skips_confirmation(self):
        plan = [dict(id=1, seat=1, task="单独查一下日志", after=[], access="read")]
        lead, rc, cards = self.run_with_live_answers(
            "@Codex 单独查一下日志",
            ["codex"],
            [plan],
            [],
        )
        self.assertEqual(rc, 0, mentions.progress(self.f.db, lead))
        self.assertEqual(cards, [])
