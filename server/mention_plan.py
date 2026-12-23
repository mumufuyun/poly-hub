"""Validate @ plans before dispatch. Only frozen seats provide engines, skills or session IDs."""
import json
import re

MAX_STEPS = 8
PHASES = ("task", "verify", "fix", "retest")
FIELDS = {"seat", "phase", "resume"}
BAD_PLAN = "主助手未返回可执行的 @ 分工，未派发子任务。请明确每位助手的具体任务。"


class MissingStages(ValueError):
    """An incomplete but parseable plan may be corrected once before work starts."""


def review_requirements(prompt):
    """Look only for omissions. Never generate work, select an engine or grant an edit."""
    text = re.sub(r'```[\s\S]*?(?:```|$)|`[^`\n]*`|“[^”]*”|「[^」]*」|"[^"]*"', '', prompt)
    if re.search(r"仅讨论|举例|例如|为什么|如何|[?？]|\b(?:example|explain)\b", text, re.I):
        return False, False, False
    deny = r"(?:不要|无需|不用|不必|禁止|不允许|不做|别再|取消|\b(?:not|never|without)\b)"
    text = re.sub(deny + r"[^，。；,;\n]*", "", text, flags=re.I)
    check = re.search(r"(?:单独|独立|另开|独自|independent\w*)[^@＠，。；,;\n]{0,28}?(?:验证|测试|复核|验收|检查|review|test|verif\w*)",
                      text, re.I | re.S)
    if not check:
        return False, False, False
    dev = re.search(r"开干|开发|实现|写代码|编码|\b(?:implement|build)\b", text[:check.start()], re.I)
    repair = re.search(r"(?:然后|随后|再|接着|最后|根据|依据|并|then|and).{0,24}?(?:修复|修正|修补|fix|repair)",
                       text[check.end():], re.I | re.S)
    return True, bool(dev), bool(repair)


def parse_plan(text, seats, prompt=""):
    clean = re.sub(r'^```(?:json)?\s*|\s*```$', '', text.strip(), flags=re.I)
    try:
        doc = json.loads(clean)
    except ValueError:
        raise ValueError(BAD_PLAN) from None
    items = doc.get("steps") if isinstance(doc, dict) and set(doc) == {"steps"} else None
    if not isinstance(items, list) or not 1 <= len(seats) <= len(items) <= MAX_STEPS:
        raise ValueError(BAD_PLAN)
    # Older harnesses may return the positional protocol only for one-to-one plans.
    typed = any(isinstance(item, dict) and FIELDS.intersection(item) for item in items)
    if not typed and len(items) != len(seats):
        raise ValueError(BAD_PLAN)
    fields = {"id", "task", "after", "access"} | (FIELDS if typed else set())
    steps = []
    for i, item in enumerate(items, 1):
        if not isinstance(item, dict) or set(item) - {"session"} != fields:
            raise ValueError(BAD_PLAN)
        task, after = item["task"], item["after"]
        seat, phase = item.get("seat", i), item.get("phase", "task")
        session, resume = item.get("session", 0), item.get("resume", 0)
        if (type(item["id"]) != int or item["id"] != i or not isinstance(task, str)
                or not 1 <= len(task.strip()) <= 1800 or '\0' in task
                or item["access"] not in ("context", "read", "edit", "native")
                or not isinstance(after, list)
                or any(type(k) != int or not 1 <= k <= len(items) or k == i for k in after)
                or len(set(after)) != len(after) or type(session) != int or session < 0
                or type(seat) != int or not 1 <= seat <= len(seats) or phase not in PHASES
                or type(resume) != int or not 0 <= resume < i
                or (resume and (session or steps[resume-1]["seat"] != seat or phase == "verify"))):
            raise ValueError(BAD_PLAN)
        steps.append(dict(seat=seat, phase=phase, resume=resume, session=session,
                          task=task.strip(), after=after, access=item["access"]))
    # First appearances must preserve the user's @ order, even for homonyms.
    if list(dict.fromkeys(s["seat"] for s in steps)) != list(range(1, len(seats)+1)):
        raise ValueError("分工遗漏或调换了 @ 助手，未派发")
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
        seat, phase, resume = step["seat"], step["phase"], step["resume"]
        prev = last.get(seat)
        if (prev and prev not in ancestors[i]) or (resume and resume not in ancestors[i]):
            raise ValueError("同一 @ 的后续步骤须依赖前一步，续接只能指向已完成的前序")
        last[seat] = i
        if phase in ("verify", "retest"):
            step["access"] = "read"
        if phase == "fix":
            if resume and steps[resume-1]["phase"] not in ("task", "fix"):
                raise ValueError("修复不能占用独立验证会话")
            reviews = [p for p in step["after"] if steps[p-1]["phase"] == "verify"]
            if not reviews:
                raise ValueError("根据验证修复时须直接接收验证结果")
            # If this seat developed the product, repairs belong to its developer.
            dev = [p for p in ancestors[i] if steps[p-1]["seat"] == seat and steps[p-1]["phase"] == "task"]
            if dev:
                if resume and resume != max(dev):
                    raise ValueError("修复必须回到开发会话")
                step.update(resume=max(dev), session=0)
            if not any(s["phase"] == "retest" and i in s["after"] for s in steps):
                raise MissingStages("缺少修复后的复测，未派发")
        if phase == "retest" and not any(steps[p-1]["phase"] == "fix" for p in step["after"]):
            raise ValueError("复测必须接收修复结果")
        if phase == "retest" and resume and steps[resume-1]["phase"] != "verify":
            raise ValueError("复测只能续接验证会话")
    verify, dev, repair = review_requirements(prompt)
    if any(s["phase"] == "fix" for s in steps) and re.search(
            r"(?:不要|不用|无需|禁止|不允许|暂不|不得|不可|勿|do not |don't |never )\s*(?:修复|修正|fix\b|repair\b)|(?:严格只读|仅做只读)", prompt, re.I):
        raise ValueError("分工包含用户禁止的修复，未派发")
    if verify and (typed or dev or repair):
        reviews = {i for i, s in enumerate(steps, 1) if s["phase"] == "verify"
                   and (not dev or any(steps[k-1]["phase"] == "task" for k in ancestors[i]))}
        if not reviews or repair and not any(s["phase"] == "fix" and reviews.intersection(s["after"])
                                            for s in steps):
            raise MissingStages("分工遗漏独立验证或其前后依赖，未派发。请重新规划各阶段。")
    return steps


def bind(data, steps):
    """Materialize one dispatch choice per step, retaining the original immutable selection."""
    seats = data["seats"]
    choices, seen = [], set()
    for step in steps:
        index = step["seat"]
        choice = dict(seats[index-1])
        repeated = index in seen
        if repeated:
            # A chip authorizes exactly one invocation. Never replay it on a follow-up.
            choice.pop("skill", None)
        seen.add(index)
        if step["resume"]:
            choice.pop("pin", None)
            choice.pop("require_reuse", None)
        elif step["phase"] in ("verify", "retest"):
            # An explicitly chosen existing session must never be silently replaced.
            if repeated or not (choice.get("pin") or choice.get("require_reuse")):
                choice.pop("require_reuse", None)
                choice["pin"] = 0
        choices.append(choice)
    data.update(invited_seats=seats, seats=choices, steps=steps)
    if len(steps) > len(seats) or any(s["phase"] != "task" for s in steps):
        data["receipts"] = True


def instruction(step):
    phase = step["phase"]
    if phase in ("verify", "retest"):
        return ("独立验证当前产物，不改实现。列出实测范围、结果和证据。通过则末行写 HUB_CHECK: PASS，"
                "测出问题写 HUB_CHECK: FAIL。未实际完成验证时用 HUB_BLOCKED: 原因，勿给出通过结论。")
    prefix = "只修复验证指出且已获授权的问题，记录改动。验证通过时禁止改动。" if phase == "fix" else ""
    return prefix + "报告实际产物和证据，完成本步后末行写 HUB_STEP: DONE。无法完成用 HUB_BLOCKED: 原因。"


def receipt_error(graph, position, output):
    if not graph.get("receipts"):
        return ""
    step = graph["steps"][position-1]
    phase = step["phase"]
    lines = [line.strip(" *`\t") for line in output.strip().splitlines()]
    if not lines or not any(lines[:-1]) or sum(bool(re.match(r"HUB_(?:STEP|CHECK|BLOCKED)\s*[:：]", line, re.I))
                                               for line in lines) != 1:
        return "缺少本步执行证据或结论不唯一，请核对后重试"
    marker = lines[-1].upper()
    if re.search(r"(?m)^(?:本步|本次|实际|当前|目前)?(?:未执行|尚未执行|未运行|尚未验证|未实际验证|无法验证|未完成验证|未开展验证|未实际修复|未修复)[。，\s：:]|^独立验证(?:尚未|未|待)执行", output):
        return "本步报告未实际执行，请核对证据后重试"
    if phase in ("verify", "retest"):
        if marker == "HUB_CHECK: PASS":
            return ""
        if marker == "HUB_CHECK: FAIL":
            if phase == "verify" and any(s["phase"] == "fix" and position in s["after"] for s in graph["steps"]):
                return ""
            return "验证未通过，请查看实测结果"
        return "缺少验证结论，未确认通过"
    return "" if marker == "HUB_STEP: DONE" else "缺少本步完成回执，未继续执行"


def clean_review_tail(steps, jobs, index):
    """Only elide a terminal fix/retest pair with no defects and no other work depending on it."""
    fix = steps[index-1]
    if fix.get("phase") != "fix" or index in jobs or not fix["after"]:
        return []
    reviews = [p for p in fix["after"] if steps[p-1]["phase"] == "verify"]
    if not reviews or not all(jobs[p]["output"].strip().splitlines()[-1].strip(" *`\t").upper() == "HUB_CHECK: PASS"
                              for p in reviews):
        return []
    children = [i for i, s in enumerate(steps, 1) if index in s["after"]]
    if len(children) != 1:
        return []
    end = children[0]
    test = steps[end-1]
    if (end in jobs or test["phase"] != "retest" or test["after"] != [index]
            or any(end in s["after"] for s in steps)):
        return []
    return [index, end]
