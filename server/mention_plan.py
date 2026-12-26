"""Validate @ plans before dispatch. Keep only structural & security invariants;
let the lead model and user confirmation govern natural-language orchestration."""
import json
import re

MAX_STEPS = 8
PHASES = ("task", "verify", "fix", "retest")
ACCESS = ("context", "read", "edit", "native")
BAD_PLAN = "主助手未返回可执行的 @ 分工，未派发子任务。请明确每位助手的具体任务。"


class MissingStages(ValueError):
    """Retained for import compatibility."""


def _extract_json(text):
    clean = re.sub(r'^```(?:json)?\s*|\s*```$', '', text.strip(), flags=re.I)
    try:
        return json.loads(clean)
    except ValueError:
        pass
    match = re.search(r'\{[\s\S]*\}', clean)
    if not match:
        raise ValueError(BAD_PLAN)
    try:
        return json.loads(match.group(0))
    except ValueError:
        raise ValueError(BAD_PLAN) from None


def parse_plan(text, seats, prompt=""):
    doc = _extract_json(text)
    items = doc.get("steps") if isinstance(doc, dict) and isinstance(doc.get("steps"), list) else None
    if not items or not 1 <= len(seats) <= len(items) <= MAX_STEPS:
        raise ValueError(BAD_PLAN)
    legacy_one_to_one = not any(isinstance(item, dict) and "seat" in item for item in items)
    if legacy_one_to_one and len(items) != len(seats):
        raise ValueError(BAD_PLAN)
    steps = []
    for i, item in enumerate(items, 1):
        if not isinstance(item, dict) or "engine" in item:
            raise ValueError(BAD_PLAN)
        if not {"id", "task", "after"} <= set(item):
            raise ValueError(BAD_PLAN)
        task, after = item["task"], item["after"]
        access = item.get("access", "native")
        seat = item.get("seat", i)
        phase = item.get("phase", "task")
        session = item.get("session", 0)
        resume = item.get("resume", 0)
        if (type(item["id"]) != int or item["id"] != i
                or not isinstance(task, str) or not 1 <= len(task.strip()) <= 1800 or '\0' in task
                or access not in ACCESS
                or not isinstance(after, list)
                or any(type(k) != int or not 1 <= k <= len(items) or k == i for k in after)
                or len(set(after)) != len(after)
                or type(session) != int or session < 0
                or type(seat) != int or not 1 <= seat <= len(seats)
                or phase not in PHASES
                or type(resume) != int or not 0 <= resume < i
                or (resume and (session or steps[resume - 1]["seat"] != seat))):
            raise ValueError(BAD_PLAN)
        steps.append(dict(seat=seat, phase=phase, resume=resume, session=session,
                          task=task.strip(), after=after, access=access))
    if set(s["seat"] for s in steps) != set(range(1, len(seats) + 1)):
        raise ValueError("分工遗漏了被 @ 的助手，未派发")
    ancestors = {}
    while len(ancestors) < len(steps):
        for i, step in enumerate(steps, 1):
            deps = set(step["after"])
            if i not in ancestors and deps <= ancestors.keys():
                ancestors[i] = deps.union(*(ancestors[p] for p in deps))
                break
        else:
            raise ValueError("分工出现循环依赖，已停止派发")
    last = {}
    for i, step in enumerate(steps, 1):
        seat, resume = step["seat"], step["resume"]
        prev = last.get(seat)
        if (prev and prev not in ancestors[i]) or (resume and resume not in ancestors[i]):
            raise ValueError("同一 @ 的后续步骤须依赖前一步，续接只能指向已完成的前序")
        last[seat] = i
    return steps


def bind(data, steps):
    """Materialize one dispatch choice per step, retaining the original immutable selection."""
    seats = data["seats"]
    choices, seen = [], set()
    for step in steps:
        index = step["seat"]
        choice = dict(seats[index - 1])
        if index in seen:
            # A chip authorizes exactly one invocation. Never replay it on a follow-up.
            choice.pop("skill", None)
        seen.add(index)
        if step["resume"]:
            choice.pop("pin", None)
            choice.pop("require_reuse", None)
        choices.append(choice)
    data.update(invited_seats=seats, seats=choices, steps=steps)


def instruction(step):
    return "报告实际结果、依据及未完成项。"


def receipt_error(graph, position, output):
    return ""


def clean_review_tail(steps, jobs, index):
    return []
