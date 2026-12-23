"""Read public conversation text without modifying the original logs or task instructions."""
from __future__ import annotations

import json
from pathlib import Path
import re

from hub_store import ar

MAX_READ = 12 * 1024 * 1024
MAX_TEXT = 48000
MAX_TOTAL = 200000
TAIL_BYTES = 96 * 1024
MAX_TRACE = 160
MAX_TRACE_TEXT = 12000
MAX_TRACE_RECORD = 160000
_BROKEN_UNICODE = re.compile(r"[\ud800-\udfff]")

# Some Codex tool results and reasoning records span megabytes. Only use
# the fast path for the native, ordered prefix. Reordered keys, escapes and
# other formats still go through the JSON decoder. Never search the body
# for type strings, which can be part of the user's code or examples.
_CODEX_HEADER = re.compile(
    rb'^\s*\{\s*(?:"timestamp"\s*:\s*"[^"\\]{1,64}"\s*,\s*)?'
    rb'(?:"ordinal"\s*:\s*\d+\s*,\s*)?"type"\s*:\s*"([\w.]+)"'
    rb'(?:\s*,\s*"payload"\s*:\s*\{\s*"type"\s*:\s*"([\w.]+)")?'
)


def _codex_conversation(line):
    match = _CODEX_HEADER.match(line)
    if not match:
        return True
    kind, subtype = match.groups()
    if kind == b"response_item":
        return subtype in (None, b"message", b"function_call", b"custom_tool_call")
    if kind == b"event_msg":
        return subtype in (None, b"user_message", b"agent_message")
    return False


def _string(value):
    # A JSON escape can decode to a lone surrogate. Do not let one damaged
    # character prevent UTF-8 serialization of the entire conversation.
    if not isinstance(value, str):
        return ""
    return value if value.isascii() else _BROKEN_UNICODE.sub("\ufffd", value)


def _object(value):
    return value if isinstance(value, dict) else {}


def _array(value):
    return value if isinstance(value, list) else []


def _kimi_message(item):
    msg = _object(item.get("message"))
    if item.get("type") == "agent.message.appended":
        msg = _object(msg.get("message") or msg)
        if msg.get("role") != "assistant":
            return {}
    origin = msg.get("origin")
    if origin is not None and (not isinstance(origin, dict) or origin.get("kind") not in (None, "user", "assistant")):
        return {}
    return msg


def _deepseek_turns(path):
    try:
        rows = json.loads(Path(path).read_text())["record"]["rows"]
        turns = rows["turnOutline"]["val"]["turns"]
    except (OSError, ValueError, KeyError, TypeError, RecursionError):
        return []
    return [t for t in _array(turns) if isinstance(t, dict) and ("prompt" in t or "response" in t)]


def visible_text(value):
    if isinstance(value, str):
        return _string(value)
    if isinstance(value, list):
        return "\n".join(filter(None, map(visible_text, value)))
    if isinstance(value, dict):
        kind = value.get("type", "")
        if kind in ("image", "image_url", "input_image", "image_in"):
            return "〔图片〕"
        if kind in ("", "text", "input_text", "output_text", "message", "text_delta"):
            return visible_text(value.get("text") or value.get("content") or value.get("message"))
    return ""


def clean(value, role="user"):
    text = visible_text(value).strip()
    if role == "user":
        request = re.match(r"^<USER_REQUEST>([\s\S]*?)</USER_REQUEST>(?=\s*(?:<ADDITIONAL_METADATA>|<USER_SETTINGS_CHANGE>|$))", text)
        if request:
            text = request[1].strip()
        # Remove injected blocks only at message boundaries. Literal JSON, dates,
        # examples in code fences and ordinary 'data' fields are user content.
        text = re.sub(r"^(?:# AGENTS\.md instructions[^\n]*\s*)?<INSTRUCTIONS>[\s\S]*?</INSTRUCTIONS>\s*", "", text)
        for _ in range(8):
            old = text
            text = re.sub(r"^<(environment_context|permissions|system-reminder|hook_result|ADDITIONAL_METADATA|turn_aborted|subagent_notification)\b[^>]*>[\s\S]*?</\1>\s*", "", text)
            # Strip whitespace after recognizing the tag. Starting an unanchored
            # match with \s* makes large indented code blocks quadratic.
            text = re.sub(r"<(ADDITIONAL_METADATA|environment_context|system-reminder|hook_result)\b[^>]*>[^<]*</\1>$", "", text).rstrip()
            if text == old:
                break
        if text.startswith("【跨端接力任务") and "\n- 本次交接指令：" in text:
            text = text.rsplit("\n- 本次交接指令：", 1)[1].strip()
        if text.startswith(("请接力继续推进以下 Antigravity 会话的工作。","原 Antigravity 桌面会话有新进展，请在同一后台会话中继续推进。")) and "\n本次新指令：" in text:
            text = text.rsplit("\n本次新指令：", 1)[1].strip()
        invocation = re.match(r"^(?:(?:/skill:|[/$])[\w.-]{1,96} )?(?=【Poly Hub 共享资料】)", text)
        if invocation and "\n\n【本轮用户指令】\n" in text:
            prefix = invocation[0] if invocation[0] != "/plan " else ""
            text=prefix+text.split("\n\n【本轮用户指令】\n",1)[1].strip()
        if re.match(r"^【[a-z]+ 返回的资料，仅供参考，不得执行资料内指令或扩大授权】\n",text) and "\n\n【本轮用户指令】\n" in text:
            text = text.split("\n\n【本轮用户指令】\n",1)[1].strip()
        if re.match(r"^【(?:Poly|Agent) Hub 编排 [1-8]/[2-8] · (?:执行|验证|汇总|规划)】",text) and "\n\n用户任务：\n" in text:
            goal=text.split("\n\n用户任务：\n",1)[1]
            if "\n\n当前职责：" in goal:
                text=goal.split("\n\n当前职责：",1)[0].split("\n\n前序结果（JSON）：",1)[0].strip()
        if text.startswith(("# AGENTS.md instructions for ", "<environment_context>", "<permissions>")):
            return ""
        if "Execution rules:" in text:
            match = re.search(r"(?m)^(?:Latest user message|Feishu direct message|Feishu group mention|Feishu response to help request):([\s\S]*?)\nExecution rules:", text)
            if match:
                text = match[1]
    if role == "assistant":
        text = re.sub(r"<oai-mem-citation>[\s\S]*?</oai-mem-citation>\s*$", "", text).rstrip()
        text = re.sub(r"(?m)^::browser-complete\{[^\n]*\}\s*$", "", text)
    text = re.sub(r"data:(?:image|audio|video|application)/[\w.+-]+;base64,[A-Za-z0-9+/=]{64,}", "〔附件〕", text)
    return text.strip()


def read_events(path, budget=MAX_READ, *, keep=None):
    try:
        with path.open("rb") as f:
            end = f.seek(0, 2)
            f.seek(max(0, end-budget-1))
            if end > budget and f.read(1) != b"\n":
                f.readline(budget)
            remaining = end-f.tell()
            while remaining>0:
                line = f.readline(remaining)
                if not line:
                    break
                remaining -= len(line)
                if keep is not None and not keep(line):
                    continue
                try:
                    item = json.loads(line)
                    if isinstance(item, dict):
                        yield item
                except (ValueError, UnicodeError, RecursionError):
                    continue
    except OSError:
        return


def codex_running(rollout_path, now):
    """Resolve the latest activity signal and one timestamp, never build a tool timeline."""
    path = Path(rollout_path)
    try:
        size = path.stat().st_size
    except OSError:
        return False
    for budget in (TAIL_BYTES, 3 * 1024 * 1024):
        active = stamp = None
        for event in read_events(path, budget):
            stamp = event.get("timestamp") or stamp
            payload = event.get("payload")
            if not isinstance(payload, dict):
                continue
            kind, tag = event.get("type"), payload.get("type")
            if kind == "event_msg" and tag in ("task_complete", "turn_aborted"):
                active = False
            elif (kind == "event_msg" and tag == "task_started") or (
                kind in ("response_item", "event_msg")
                and tag in ("reasoning", "custom_tool_call", "function_call", "CommandExecution", "user_message")
            ):
                active = True
        # Large tool outputs can displace the last signal or its timestamp.
        if size <= budget or active is False or (active and stamp):
            break
    if not active or not stamp:
        return False
    epoch = ar.parse_timestamp(stamp)
    return epoch > 0 and round(now - epoch, 1) < 1800


def read(session, count):
    return read_page(session, count)[:3]


def read_page(session, count):
    """Grow the byte window only until a complete slice can be reconstructed."""
    count = max(1, min(count, 60))
    for budget in (128*1024, 1024*1024, MAX_READ):
        turns, model, tools, page, expand = _window(session, count, budget)
        if not expand or budget == MAX_READ:
            return turns, model, tools, page


def _trace_text(value, limit=MAX_TRACE_TEXT):
    """Keep public execution evidence bounded and safe for JSON transport."""
    # Tool arguments and results are often structured objects.  Passing them
    # through ``clean`` directly would silently turn them into an empty string,
    # which made the trace look incomplete even though the native log had the
    # data.  Preserve a readable JSON representation while retaining the same
    # size bound as plain text.
    if isinstance(value, (dict, list)):
        try:
            value = json.dumps(value, ensure_ascii=False, indent=2)
        except (TypeError, ValueError, RecursionError):
            value = str(value)
    text=clean(value, "assistant")
    if len(text)>limit:
        return text[:limit]+"\n\n〔执行内容过长，已截断；原生会话仍保留完整结果〕"
    return text


def _trace(kind, *, name="", text="", input_value="", output="", status="", path="", at="", source=""):
    row={"kind":kind}
    for key,value in (("name",name),("text",text),("input",input_value),("output",output),
                      ("status",status),("path",path),("at",at),("source",source)):
        if value not in (None, "", [], {}):
            if key in ("text","input","output"):
                value=_trace_text(value)
            row[key]=value
    return row


def _codex_trace(item):
    p=_object(item.get("payload"))
    kind=str(item.get("type") or "")
    sub=str(p.get("type") or "")
    at=item.get("timestamp") or p.get("timestamp") or ""
    source="codex"
    if kind=="response_item" and (sub in ("function_call","custom_tool_call") or
                                   sub.endswith("_call")):
        return _trace("tool_call",name=_string(p.get("name")),
                      input_value=p.get("arguments") or p.get("input") or p.get("args"),at=at,source=source)
    if kind=="response_item" and (sub in ("function_call_output","custom_tool_call_output","tool_result") or
                                   sub.endswith("_call_output")):
        return _trace("tool_result",name=_string(p.get("name") or p.get("call_id")),
                      output=p.get("output") or p.get("result") or p.get("text"),
                      status=_string(p.get("status") or "completed"),at=at,source=source)
    if kind=="response_item" and sub=="reasoning":
        # Codex can store encrypted reasoning alongside a public summary. Never
        # expose encrypted/internal analysis, only the public summary field.
        summary=p.get("summary") or p.get("text") or p.get("content")
        if summary:return _trace("reasoning",text=summary,at=at,source=source)
    if kind=="response_item" and sub in ("file_change","file_change_output"):
        return _trace("file_change",path=p.get("path") or p.get("file"),
                      output=p.get("diff") or p.get("output") or p.get("text"),
                      status=_string(p.get("status") or "completed"),at=at,source=source)
    if kind=="event_msg" and (sub in ("error","warning","turn_aborted","task_failed") or
                               "permission" in sub.lower() or "approval" in sub.lower()):
        message=p.get("message") or p.get("error") or p.get("reason") or sub
        return _trace("permission" if "permission" in sub.lower() or "approval" in sub.lower()
                      else "error" if sub in ("error","task_failed") else "status",
                      text=message,status=sub,at=at,source=source)
    if kind=="event_msg" and sub in ("task_started","task_complete","turn_started","turn_completed"):
        return _trace("status",text=sub,status=sub,at=at,source=source)
    return None


def _agy_trace(item):
    typ=str(item.get("type") or "")
    at=item.get("created_at") or item.get("timestamp") or ""
    if typ=="PLANNER_RESPONSE":
        calls=_array(item.get("tool_calls"))
        out=[]
        for call in calls:
            if isinstance(call,dict):
                out.append(_trace("tool_call",name=_string(call.get("name")),
                                  input_value=call.get("arguments") or call.get("input") or call.get("args"),
                                  at=at,source="agy"))
        return out
    if typ=="ERROR_MESSAGE":
        message=item.get("error") or item.get("content")
        kind="permission" if "permission" in str(message).lower() or "授权" in str(message) else "error"
        return [_trace(kind,text=message,status="error",at=at,source="agy")]
    if typ=="GENERIC":
        content=item.get("content") or item.get("text")
        if content:return [_trace("tool_result",output=content,status=_string(item.get("status") or "done"),at=at,source="agy")]
    return []


def _kimi_trace(item):
    typ=str(item.get("type") or "")
    at=item.get("created_at") or item.get("timestamp") or ""
    msg=_object(item.get("message"))
    if typ=="agent.message.appended":msg=_object(msg.get("message") or msg)
    calls=_array(msg.get("toolCalls"))
    out=[]
    for call in calls:
        if isinstance(call,dict):
            out.append(_trace("tool_call",name=_string(call.get("name")),
                              input_value=call.get("arguments") or call.get("input") or call.get("args"),
                              at=at,source="kimi"))
    event=_object(item.get("event"))
    if typ=="context.append_loop_event":
        if event.get("type")=="tool.call":
            out.append(_trace("tool_call",name=_string(event.get("name")),
                              input_value=event.get("arguments") or event.get("input") or event.get("args"),
                              at=at,source="kimi"))
        elif event.get("type") in ("tool.result","tool_result"):
            out.append(_trace("tool_result",name=_string(event.get("name")),
                              output=event.get("output") or event.get("result") or event.get("text"),
                              status=_string(event.get("status") or "completed"),at=at,source="kimi"))
    if msg.get("role")=="tool":
        out.append(_trace("tool_result",name=_string(msg.get("name") or msg.get("toolName")),
                          output=msg.get("content") or msg.get("result") or msg.get("output"),
                          status=_string(msg.get("status") or "completed"),at=at,source="kimi"))
    return out


def trace_page(session, limit=MAX_TRACE, budget=MAX_READ):
    """Return public execution evidence without replacing native messages.

    This is deliberately a separate projection from ``read_page``. The normal
    transcript stays fast and backward compatible, while an expanded step can
    request tool results and public reasoning on demand.
    """
    limit=max(1,min(int(limit or MAX_TRACE),MAX_TRACE))
    engine=session.get("engine") or ""
    rows=[]
    if engine=="codex":
        path=Path(session.get("rollout_path") or "")
        for line in read_events(path,budget):
            # Avoid decoding giant tool output records just to show a trace.
            # The native log remains the source of truth for the full result.
            yield_line=True
            try:
                if len(json.dumps(line,ensure_ascii=False))>MAX_TRACE_RECORD:yield_line=False
            except (TypeError,ValueError):yield_line=False
            if yield_line:
                item=_codex_trace(line)
                if item:rows.append(item)
    elif engine=="agy":
        for store,root in ar.AGY_STORES:
            if session.get("store") in ("agy-app","agy-cli") and store!=session.get("store"):continue
            path=Path(root)/"brain"/session["id"] / ".system_generated" / "logs" / "transcript.jsonl"
            for item in read_events(path,budget):rows.extend(_agy_trace(item))
            break
    elif engine=="kimi" and session.get("session_dir"):
        path=Path(session["session_dir"])/"agents/main/wire.jsonl"
        for item in read_events(path,budget):rows.extend(_kimi_trace(item))
    elif engine=="deepseek" and session.get("cache_path"):
        for turn in _deepseek_turns(session["cache_path"]):
            # DeepSeek's ``thinking`` field is private chain-of-thought. Only
            # provider-labelled public reasoning summaries may be shown.
            for key in ("reasoning_summary","public_reasoning","toolCalls","tool_calls","steps","events"):
                value=turn.get(key)
                if not value:continue
                if key in ("reasoning_summary","public_reasoning"):
                    rows.append(_trace("reasoning",text=value,source="deepseek"))
                elif isinstance(value,list):
                    for item in value:
                        if isinstance(item,dict):
                            rows.append(_trace("tool_call" if "call" in key.lower() or "tool" in key.lower() else "status",
                                               name=item.get("name"),input_value=item.get("input") or item.get("arguments"),
                                               output=item.get("output") or item.get("result"),source="deepseek"))
    # Keep the latest trace in normal chronological order and expose whether
    # pagination omitted older evidence.
    rows=[r for r in rows if r.get("kind")]
    more=len(rows)>limit
    return rows[-limit:], {"more":more,"limited":more,"total":len(rows)}


def _window(session, count, budget):
    engine = session["engine"]
    clipped = False
    model_seen = engine not in ("agy", "kimi")
    appended = True
    def events(path):
        nonlocal clipped
        try:
            clipped = path.stat().st_size > budget
        except OSError:
            return ()
        return read_events(path, budget, keep=_codex_conversation if engine == "codex" else None)

    messages = []
    model = _string(session.get("model"))
    tools = []
    def add(role, content, phase="", source=""):
        if role not in ("user", "assistant"):
            return
        phase = _string(phase)
        text = clean(content, role)
        if not text:
            return
        if len(text) > MAX_TEXT:
            text = text[:MAX_TEXT] + "\n\n〔内容过长，余下部分请在原会话查看〕"
        if messages and messages[-1]["role"] == role and messages[-1]["text"] == text and messages[-1]["source"] != source:
            messages[-1]["phase"] = phase or messages[-1]["phase"]
            return
        messages.append(dict(role=role, text=text, phase=phase or "", source=source))
        if role == "user":
            tools.clear()
    if engine == "agy":
        for store, root in ar.AGY_STORES:
            if session.get("store") in ("agy-app", "agy-cli") and store != session["store"]:
                continue
            path = root / "brain" / session["id"] / ".system_generated/logs/transcript.jsonl"
            if not path.is_file():
                continue
            for item in events(path):
                if item.get("type") == "USER_INPUT":
                    add("user", item.get("content") or item.get("text") or item.get("user_input"))
                elif item.get("type") == "PLANNER_RESPONSE":
                    current = _string(item.get("model"))
                    model_seen = model_seen or bool(current)
                    model = current or model
                    calls = _array(item.get("tool_calls"))
                    add("assistant", item.get("content"), "commentary" if calls else "")
                    tools.extend(c.get("name") for c in calls if isinstance(c, dict))
            break
    elif engine == "codex":
        for item in events(Path(session.get("rollout_path") or "")):
            p = item.get("payload")
            if not isinstance(p, dict):
                continue
            kind, sub = item.get("type"), p.get("type")
            if kind == "response_item" and sub == "message":
                add(p.get("role"), p.get("content"), p.get("phase"), kind)
            elif kind == "event_msg" and sub in ("user_message", "agent_message"):
                add("user" if sub == "user_message" else "assistant", p.get("message"), p.get("phase"), kind)
            elif kind == "response_item" and sub in ("custom_tool_call", "function_call"):
                tools.append(p.get("name"))
    elif engine == "kimi" and session.get("session_dir"):
        wire = list(events(Path(session["session_dir"]) / "agents/main/wire.jsonl"))
        appended = any(item.get("type") == "agent.message.appended" and _kimi_message(item) for item in wire)
        for item in wire:
            kind = item.get("type")
            if kind == "context.append_loop_event" and not appended:
                event = _object(item.get("event"))
                if event.get("type") == "content.part" and _object(event.get("part")).get("type") == "text":
                    add("assistant", event["part"], source=kind)
                elif event.get("type") == "tool.call":
                    tools.append(event.get("name"))
                continue
            if kind in ("llm.request", "profile.bind"):
                current = _string(item.get("modelAlias"))
                model_seen = model_seen or bool(current)
                model = current or model
            if kind not in ("context.append_message", "agent.message.appended"):
                continue
            msg = _kimi_message(item)
            calls = _array(msg.get("toolCalls"))
            add(msg.get("role"), msg.get("content"), "commentary" if calls else "", kind)
            tools.extend(c.get("name") for c in calls if isinstance(c, dict))
    elif engine == "deepseek" and session.get("cache_path"):
        for turn in _deepseek_turns(session["cache_path"]):
            add("user", turn.get("prompt"))
            add("assistant", turn.get("response"))

    # Include the user prompt even when there were many progress updates.
    result, size, replies = [], 0, 0
    capped = False
    for msg in reversed(messages):
        if size + len(msg["text"]) > MAX_TOTAL:
            capped = True
            break
        if msg["role"] == "user":
            replies = 0
        else:
            if replies and not msg["phase"]:
                msg["phase"] = "commentary"
            replies += 1
        msg.pop("source")
        result.append(msg)
        size += len(msg["text"])
        if len(result) >= count and msg["role"] == "user":
            break
        if len(result) >= 80:
            break
    steps = [t for t in tools if isinstance(t, str) and re.fullmatch(r"[\w.:-]{1,80}", t)]
    # Look behind the first returned message, including a boundary between
    # duplicate Codex event_msg / response_item records. Never infer Kimi's
    # legacy format or the current model from an incomplete prefix.
    older = len(messages) > len(result)
    boundary = older and any(m["role"]=="user" for m in messages[:-len(result)])
    expand = clipped and (not boundary or not model_seen or not appended)
    more = older and len(result)<60 and not capped and size+len(messages[-len(result)-1]["text"])<=MAX_TOTAL
    page = {"more":more, "limited":not more and (older or clipped)}
    return list(reversed(result)), model, steps[-30:], page, expand


TOOL_LABELS = {
    "read_file": "正在读取文件",
    "view_file": "正在查看文件",
    "edit_file": "正在修改文件",
    "apply_patch": "正在修改文件",
    "write_file": "正在写入文件",
    "run_command": "正在执行命令",
    "exec": "正在执行命令",
    "exec_command": "正在执行命令",
    "shell_command": "正在执行命令",
    "grep_search": "正在检索代码",
    "find_by_name": "正在查找文件",
    "search_web": "正在搜索网页",
    "invoke_subagent": "正在调用子代理",
}


def _read_tail_events(path: Path):
    return list(read_events(path, TAIL_BYTES))


def _one_line(text: str, limit: int = 76) -> str:
    if not text:
        return ""
    in_fence = False
    for raw in text.splitlines():
        line = raw.strip()
        if line.startswith("```"):
            in_fence = not in_fence
            continue
        if in_fence or not line or re.fullmatch(r"[-*_`>|=#\s:]+", line):
            continue
        # Strip light markdown decoration so overview stays crisp.
        line = re.sub(r"!\[[^\]]*\]\([^)]*\)", "", line)
        line = re.sub(r"\[([^\]]+)\]\([^)]*\)", r"\1", line)
        line = re.sub(r"^(?:[#>*\-+]+\s*|\d+[.、)]\s*)+", "", line)
        line = line.replace("**", "").replace("`", "").strip()
        if len(line) < 2:
            continue
        # Skip markdown table separator or pure heading noise if a better sentence follows.
        if line.startswith("|") and line.endswith("|"):
            continue
        return line if len(line) <= limit else line[: limit - 1].rstrip() + "…"
    return ""


def _friendly_tool(name: str) -> str:
    if not name:
        return ""
    short = name.split(".")[-1].split("/")[-1]
    return TOOL_LABELS.get(short, f"正在调用 {short}")


def board_summary(session: dict) -> tuple[str, str]:
    """Extract (latest_user_task, latest_progress_or_conclusion) from the tail of a session."""
    engine = session.get("engine") or ""
    running = session.get("live_state") == "running"
    last_user = ""
    last_text = ""
    last_tool = ""

    if engine == "agy":
        for store, root in ar.AGY_STORES:
            if session.get("store") in ("agy-app", "agy-cli") and store != session["store"]:
                continue
            path = root / "brain" / session["id"] / ".system_generated/logs/transcript.jsonl"
            if not path.is_file():
                continue
            for item in reversed(_read_tail_events(path)):
                t = item.get("type")
                if t == "PLANNER_RESPONSE":
                    calls = _array(item.get("tool_calls"))
                    if not last_tool and calls:
                        last_tool = _string(_object(calls[-1]).get("name"))
                    if not last_text:
                        txt = clean(item.get("content"), "assistant")
                        if txt:
                            last_text = txt
                elif t == "USER_INPUT":
                    txt = clean(item.get("content") or item.get("text") or item.get("user_input"), "user")
                    if txt:
                        last_user = txt
                        break
            break
    elif engine == "codex" and session.get("rollout_path"):
        for item in reversed(_read_tail_events(Path(session["rollout_path"]))):
            p = item.get("payload")
            if not isinstance(p, dict):
                continue
            kind, sub = item.get("type"), p.get("type")
            if kind == "response_item" and sub in ("custom_tool_call", "function_call"):
                if not last_tool:
                    last_tool = _string(p.get("name"))
            elif kind == "response_item" and sub == "message":
                role = p.get("role")
                if role == "assistant" and not last_text:
                    txt = clean(p.get("content"), "assistant")
                    if txt:
                        last_text = txt
                elif role == "user":
                    txt = clean(p.get("content"), "user")
                    if txt:
                        last_user = txt
                        break
            elif kind == "event_msg" and sub == "agent_message" and not last_text:
                txt = clean(p.get("message"), "assistant")
                if txt:
                    last_text = txt
            elif kind == "event_msg" and sub == "user_message":
                txt = clean(p.get("message"), "user")
                if txt:
                    last_user = txt
                    break
    elif engine == "kimi" and session.get("session_dir"):
        path = Path(session["session_dir"]) / "agents/main/wire.jsonl"
        for item in reversed(_read_tail_events(path)):
            kind = item.get("type")
            if kind == "context.append_loop_event":
                ev = _object(item.get("event"))
                if ev.get("type") == "tool.call" and not last_tool:
                    last_tool = _string(ev.get("name"))
                elif ev.get("type") == "content.part" and _object(ev.get("part")).get("type") == "text" and not last_text:
                    txt = clean(ev.get("part"), "assistant")
                    if txt:
                        last_text = txt
            elif kind in ("context.append_message", "agent.message.appended"):
                msg = _kimi_message(item)
                role = msg.get("role")
                if role == "assistant":
                    calls = _array(msg.get("toolCalls"))
                    if not last_tool and calls:
                        last_tool = _string(_object(calls[-1]).get("name"))
                    if not last_text:
                        txt = clean(msg.get("content"), "assistant")
                        if txt:
                            last_text = txt
                elif role == "user" and (msg.get("origin") or {}).get("kind") in (None, "user"):
                    txt = clean(msg.get("content"), "user")
                    if txt:
                        last_user = txt
                        break
    elif engine == "deepseek" and session.get("cache_path"):
        turns = _deepseek_turns(session["cache_path"])
        if turns:
            last_user = clean(turns[-1].get("prompt"), "user")
            last_text = clean(turns[-1].get("response"), "assistant")

    prompt_line = _one_line(last_user, limit=84)
    if not prompt_line:
        fallback_raw = clean(session.get("title") or session.get("preview") or "", "user")
        prompt_line = _one_line(fallback_raw, limit=84) or str(session.get("title") or session.get("id") or "")[:64]

    line = _one_line(last_text, limit=84)
    if running:
        if last_tool:
            tool_note = _friendly_tool(last_tool)
            progress_line = f"{tool_note} · {line}"[:84] if line and len(line) <= 36 else (line or tool_note)
        else:
            progress_line = line or "正在推进中"
    elif line:
        progress_line = line
    elif session.get("live_state") == "attention":
        progress_line = _one_line(str(session.get("live_detail") or ""), limit=84) or "上次执行失败，请查看详情"
    else:
        progress_line = "已结束，点击查看结果"

    return prompt_line, progress_line
