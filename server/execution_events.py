"""Public, job-scoped execution progress shared by native transports and Poly Hub."""
from __future__ import annotations

import json
import re
import sqlite3
import time
from typing import Any

import hub_store as hs

MAX_FIELD = 12000
MAX_EVENTS = 160
_BROKEN = re.compile(r"[\ud800-\udfff]")

# Codex emits a lifecycle item named ``userMessage`` for the submitted turn.
# It is an internal transport marker, not an execution result.  The user
# prompt already lives in the Poly timeline and must not be shown again in
# the progress card.
_INPUT_EVENT_NAME = re.compile(r"^user[ _-]?message$", re.I)
_ENGINE_EVENT_NAMES = {"codex", "antigravity", "kimi code", "deepseek harness"}
_PRIVATE = re.compile(r"reasoning|thinking|thought|raw[_-]?input", re.I)

def _compact(value: Any) -> str:
    return re.sub(r"\s+", " ", str(value or "")).strip()

def _job_prompt(db: sqlite3.Connection, job: str) -> str:
    try:
        row = db.execute("SELECT prompt FROM jobs WHERE id=?", (job,)).fetchone()
    except sqlite3.Error:
        return ""
    if not row:
        return ""
    try:
        return str(row["prompt"] or "")
    except (KeyError, TypeError, IndexError):
        return str(row[0] or "")

def _is_internal_input(event: dict[str, Any], prompt: str = "") -> bool:
    name = _compact(event.get("name"))
    if _INPUT_EVENT_NAME.fullmatch(name):
        return True
    # Older rows can contain the prompt as a completed Codex status item.
    # Filter only exact prompt echoes from a known harness status event so a
    # real assistant result containing similar text is retained.
    if (prompt and event.get("kind") == "status" and
            _compact(event.get("status")).lower() in {"completed", "done"} and
            name.lower() in _ENGINE_EVENT_NAMES and
            _compact(event.get("text") or event.get("output")) == _compact(prompt)):
        return True
    return False

def _visible_events(db: sqlite3.Connection, job: str, events: list[dict[str, Any]], limit: int) -> list[dict[str, Any]]:
    prompt = _job_prompt(db, job)
    return [event for event in events
            if not _PRIVATE.search(str(event.get("kind") or ""))
            and not _is_internal_input(event, prompt)][:limit]


def _private_event(item: dict) -> bool:
    return any(_PRIVATE.search(str(item.get(key, ""))) for key in ("kind", "type", "step_type", "role"))


def _public_payload(value: Any) -> Any:
    """Remove private provider fields before serializing nested tool results."""
    if isinstance(value, dict):
        if _private_event(value):
            return None
        return {key: _public_payload(part) for key, part in value.items() if not _PRIVATE.search(str(key))}
    if isinstance(value, list):
        return [_public_payload(part) for part in value]
    return value


def _text(value: Any, limit: int = MAX_FIELD) -> str:
    if value in (None, "", [], {}):
        return ""
    if isinstance(value, str) and value.lstrip().startswith(("{", "[")) and _PRIVATE.search(value):
        try:
            value = json.loads(value)
        except (ValueError, RecursionError):
            return ""
    if isinstance(value, (dict, list)):
        try:
            value = _public_payload(value)
            if not value:
                return ""
            value = json.dumps(value, ensure_ascii=False, indent=2)
        except (TypeError, ValueError, RecursionError):
            return ""
    value = _BROKEN.sub("\ufffd", str(value))
    return value if len(value) <= limit else value[:limit] + "\n\n〔执行内容过长，已截断〕"


def append(db: sqlite3.Connection, job: str, *, source: str, kind: str,
           name: str = "", status: str = "", text: Any = "",
           input_value: Any = "", output: Any = "", path: Any = "") -> int:
    """Keep the legacy input argument for compatibility, never persist tool arguments."""
    if not job or not kind or _PRIVATE.search(kind):
        return 0
    if kind == "status" and _INPUT_EVENT_NAME.fullmatch(_compact(name)):
        return 0
    row = (
        job, hs.now_iso(), _text(source, 80), _text(kind, 80), _text(name, 240),
        _text(status, 120), _text(text), "", _text(output), _text(path, 2000),
    )
    with db:
        cur = db.execute(
            """INSERT INTO execution_events
               (job,at,source,kind,name,status,text,input,output,path)
               VALUES (?,?,?,?,?,?,?,?,?,?)""", row)
        return int(cur.lastrowid or 0)


def read(db: sqlite3.Connection, job: str, limit: int = MAX_EVENTS) -> list[dict[str, Any]]:
    limit = max(1, min(int(limit or MAX_EVENTS), MAX_EVENTS))
    # Read a little extra so old internal markers do not consume the visible
    # event budget.  The final filter also removes exact prompt echoes.
    rows = db.execute(
        """SELECT seq,job,at,source,kind,name,status,text,'' AS input,output,path
           FROM execution_events WHERE job=? ORDER BY seq DESC LIMIT ?""", (job, min(limit * 2, MAX_EVENTS * 2))
    ).fetchall()
    return _visible_events(db, job, [dict(r) for r in reversed(rows)], limit)


def _trace_events(job: str, engine: str, trace: Any, limit: int) -> list[dict[str, Any]]:
    """Adapt an existing native public trace when a job began before the stream store."""
    if not isinstance(trace, list):
        return []
    out = []
    for index, item in enumerate(trace[-limit:], 1):
        if not isinstance(item, dict) or _private_event(item):
            continue
        row = {"seq": -index, "job": job, "at": _text(item.get("at"), 80), "source": _text(item.get("source"), 80) or engine,
               "kind": _text(item.get("kind"), 80) or "status", "name": _text(item.get("name"), 240),
               "status": _text(item.get("status"), 120), "text": _text(item.get("text")),
               "input": "", "output": _text(item.get("output")), "path": _text(item.get("path"), 2000)}
        out.append(row)
    return out


def snapshot(db: sqlite3.Connection, job: str, *, engine: str = "", status: str = "",
             started_at: str = "", limit: int = MAX_EVENTS, trace: Any = None) -> dict[str, Any]:
    events = read(db, job, limit)
    if not events:
        events = _visible_events(db, job, _trace_events(job, engine, trace, limit), limit)
    counts: dict[str, int] = {}
    for event in events:
        counts[event["kind"]] = counts.get(event["kind"], 0) + 1
    last = events[-1] if events else None
    current = ""
    if last:
        current = (last.get("text") or last.get("output") or last.get("name") or "").partition("\n")[0].rstrip("\r")[:180]
    started_epoch = hs.ar.parse_timestamp(started_at)
    elapsed_seconds = max(0, int(time.time() - started_epoch)) if started_epoch else 0
    notice = "" if events else "正在接收原生进度"
    if not events and status in ("queued", "running", "waiting") and elapsed_seconds >= 30:
        minutes, seconds = divmod(elapsed_seconds, 60)
        notice = f"原生进程已运行 {minutes} 分 {seconds:02d} 秒，尚未返回公开事件"
    return {
        "job": job,
        "engine": engine,
        "status": status,
        "started_at": started_at,
        "updated_at": last.get("at", "") if last else "",
        "events": events,
        "total": len(events),
        "counts": counts,
        "current": current,
        "elapsed_seconds": elapsed_seconds,
        "source_available": bool(events),
        "notice": notice,
    }


def stream_event(db: sqlite3.Connection, job: str, engine: str, item: Any) -> None:
    """Project a provider stream packet without persisting private reasoning."""
    if not isinstance(item, dict) or _private_event(item):
        return
    kind = str(item.get("type") or item.get("event") or "")
    if engine == "agy":
        nested = item.get("step_update") if isinstance(item.get("step_update"), dict) else {}
        event_type = str(item.get("event") or "")
        if event_type == "init":
            append(db, job, source=engine, kind="status", name="Antigravity", status="connected", text="已接收原生会话")
        elif event_type == "step_update":
            if _private_event(nested):
                return
            state = _text(nested.get("state"), 120)
            step_type = str(nested.get("step_type") or "").lower()
            text = nested.get("text_delta") or nested.get("text") or ""
            if step_type in ("tool_call", "tool_use", "tool"):
                append(db, job, source=engine, kind="tool_call", name=step_type or "工具调用", status=state or "in_progress")
            # Unknown steps can carry tool arguments or private model text.
            # Only the public message variants expose their text deltas.
            elif step_type in ("agent_response", "agent_message", "assistant_message") and text:
                append(db, job, source=engine, kind="status", name="Antigravity", status=state or "in_progress", text=text)
            elif state:
                append(db, job, source=engine, kind="status", name=step_type or "执行步骤", status=state)
        elif event_type == "result":
            result = item.get("result") if isinstance(item.get("result"), dict) else {}
            ok = result.get("status") == "SUCCESS"
            append(db, job, source=engine, kind="status", name="Antigravity",
                   status="completed" if ok else "failed", text=result.get("response") or result.get("error") or "本轮已结束")
    elif engine == "deepseek":
        if isinstance(item.get("tool_calls"), list):
            for call in item.get("tool_calls")[:40]:
                if isinstance(call, dict):
                    append(db, job, source=engine, kind="tool_call",
                           name=call.get("name") or call.get("tool") or "工具调用", status="in_progress")
        elif kind in ("tool_call", "tool_start", "tool_use"):
            append(db, job, source=engine, kind="tool_call", name=item.get("name") or item.get("tool") or "工具调用",
                   status=item.get("status") or "in_progress")
        elif kind in ("tool_result", "tool_end"):
            append(db, job, source=engine, kind="tool_result", name=item.get("name") or item.get("tool") or "工具结果",
                   status=item.get("status") or "completed", output=item.get("output") or item.get("result") or item.get("text"))
        elif kind in ("error", "approval_request", "permission_request", "user_input_request"):
            append(db, job, source=engine, kind="error" if kind == "error" else "permission",
                   status=item.get("status") or kind, text=item.get("message") or item.get("error") or kind)
        elif kind in ("assistant", "message") and item.get("text"):
            append(db, job, source=engine, kind="status", name="DeepSeek Harness", status="in_progress", text=item.get("text"))
        elif kind == "final":
            append(db, job, source=engine, kind="status", status="completed", text="本轮已完成")
    elif engine == "kimi":
        event = item.get("event") if isinstance(item.get("event"), dict) else item
        if _private_event(event):
            return
        ekind = str(event.get("type") or "") if isinstance(event, dict) else ""
        role = event.get("role") if isinstance(event, dict) else ""
        if role == "meta" and ekind == "session.resume_hint":
            append(db, job, source=engine, kind="status", name="Kimi Code", status="connected", text="已接收原生会话")
        elif role == "assistant" and isinstance(event.get("tool_calls"), list):
            for call in event.get("tool_calls")[:40]:
                if isinstance(call, dict):
                    append(db, job, source=engine, kind="tool_call",
                           name=call.get("name") or call.get("tool") or "工具调用", status="in_progress")
        elif role == "tool":
            append(db, job, source=engine, kind="tool_result", name=event.get("name") or "工具结果",
                   status=event.get("status") or "completed", output=event.get("content") or event.get("output"))
        elif role == "assistant" and isinstance(event.get("content"), str) and event.get("content"):
            append(db, job, source=engine, kind="status", name="Kimi Code", status="in_progress", text=event.get("content"))
        elif ekind in ("tool.call", "tool_call"):
            append(db, job, source=engine, kind="tool_call", name=event.get("name") or "工具调用", status="in_progress")
        elif ekind in ("tool.result", "tool_result"):
            append(db, job, source=engine, kind="tool_result", name=event.get("name") or "工具结果",
                   status=event.get("status") or "completed", output=event.get("output") or event.get("result") or event.get("text"))
        elif ekind == "content.part":
            part = event.get("part") if isinstance(event.get("part"), dict) else {}
            if part.get("type") == "text" and part.get("text"):
                append(db, job, source=engine, kind="status", text=part.get("text"))
    elif engine == "codex":
        # Codex CLI --json is line-delimited, but unlike app-server it reports
        # public lifecycle items as top-level packets. Keep this fallback on
        # the same event contract so a CLI turn does not become a silent gap.
        packet_type = str(item.get("type") or "")
        if packet_type == "thread.started":
            append(db, job, source=engine, kind="status", name="Codex",
                   status="connected", text="已接收原生会话")
            return
        if packet_type == "turn.started":
            append(db, job, source=engine, kind="status", name="Codex",
                   status="in_progress", text="本轮已开始")
            return
        if packet_type == "turn.completed":
            turn = item.get("turn") if isinstance(item.get("turn"), dict) else {}
            status = _text(turn.get("status"), 120) or "completed"
            append(db, job, source=engine, kind="status", name="Codex",
                   status=status, text="本轮已完成" if status == "completed" else "本轮已结束")
            return
        if packet_type not in ("item.started", "item.completed"):
            return
        entry = item.get("item") if isinstance(item.get("item"), dict) else {}
        entry_type = str(entry.get("type") or "")
        started = packet_type == "item.started"
        status = _text(entry.get("status"), 120) or ("in_progress" if started else "completed")
        if entry_type == "command_execution":
            output = "" if started else (entry.get("aggregated_output") or entry.get("output") or "")
            append(db, job, source=engine,
                   kind="tool_call" if started else "tool_result", name="执行命令",
                   status=status, output=output)
        elif entry_type == "file_change":
            changes = entry.get("changes") if isinstance(entry.get("changes"), list) else []
            paths = []
            for change in changes[:80]:
                if isinstance(change, dict):
                    path = change.get("path") or change.get("filePath") or change.get("file")
                    if isinstance(path, str) and path:
                        paths.append(path)
            append(db, job, source=engine, kind="file_change", name="文件变更",
                   status=status, path="\n".join(paths))
        elif entry_type == "agent_message":
            text = entry.get("text") or ""
            if text:
                append(db, job, source=engine, kind="status", name="Codex",
                       status=status, text=text)
        elif entry_type == "error":
            append(db, job, source=engine, kind="error", name="Codex",
                   status=status, text=entry.get("message") or "Codex 返回错误")
