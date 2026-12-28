"""Read local harness session indexes without writing to the source stores."""
from __future__ import annotations
from contextlib import closing
from datetime import datetime, timezone
import json
import os
from pathlib import Path
import re
import shutil
import sqlite3
import tempfile
import time
import sys
from urllib.parse import unquote

HOME = Path.home()
CODEX_HOME = Path(os.getenv("CODEX_HOME") or HOME / ".codex").expanduser().resolve()
CODEX_STATE_DB = CODEX_HOME / "state_5.sqlite"
CODEX_DEFAULT_MODEL = os.getenv("CODEX_DEFAULT_MODEL", "")
CODEX_DEFAULT_REASONING_EFFORT = os.getenv("CODEX_DEFAULT_REASONING_EFFORT", "")
KIMI_HOME = Path(os.getenv("KIMI_HOME") or HOME / ".kimi-code").expanduser()
KIMI_SESSION_INDEX = KIMI_HOME / "session_index.jsonl"
DSH_HOME = Path(os.getenv("DSH_HOME") or HOME / ".dsh").expanduser()


AGY_STORES = [
    ("agy-cli", HOME / ".gemini" / "antigravity-cli"),
    ("agy-app", HOME / ".gemini" / "antigravity"),
]


AGY_PROJECTS_DIR = HOME / ".gemini" / "config" / "projects"


DSH_SESSION_CACHE_DIR = DSH_HOME / "storages" / "session_projcache" / "sessions"


AGY_BIN_CANDIDATES = [
    str(HOME / ".local" / "bin" / "agy"),
    "/opt/homebrew/bin/agy",
    "/usr/local/bin/agy",
]


CODEX_BIN_CANDIDATES = [
    "/Applications/ChatGPT.app/Contents/Resources/codex-cli/CodexCLI.app/Contents/MacOS/codex",
    "/Applications/Codex.app/Contents/Resources/codex",
]


KIMI_BIN_CANDIDATES = [
    str(KIMI_HOME / "bin" / "kimi"),
    str(HOME / ".local" / "bin" / "kimi"),
    "/opt/homebrew/bin/kimi",
]


DSH_BIN_CANDIDATES = [
    "/Applications/DeepSeek Harness.app/Contents/Resources/runtime/cli/bin/dsh",
    str(HOME / ".local" / "bin" / "dsh"),
]


ENGINE_LABELS = {
    "agy": "Antigravity",
    "codex": "Codex",
    "kimi": "Kimi Code",
    "deepseek": "DeepSeek Harness",
}


def find_bin(name: str, candidates: list[str]) -> str | None:
    found = shutil.which(name)
    if found:
        return found
    for c in candidates:
        if os.path.isfile(c) and os.access(c, os.X_OK):
            return c
    return None


def parse_timestamp(raw: str | int | float | None) -> float:
    if raw is None or raw == "":
        return 0.0
    if isinstance(raw, (int, float)):
        ts = float(raw)
        return ts / 1000.0 if ts > 1e12 else ts
    s = str(raw).strip().replace("Z", "+00:00")
    s = re.sub(
        r"\.(\d+)(?=[+-]\d{2}:\d{2}|$)",
        lambda m: "." + (m.group(1)[:6].ljust(6, "0")),
        s,
    )
    try:
        dt = datetime.fromisoformat(s)
        if dt.tzinfo is None:
            dt = dt.replace(tzinfo=timezone.utc)
        return dt.timestamp()
    except ValueError:
        return 0.0


def to_local_iso(raw: str | int | float | None) -> str:
    ts = parse_timestamp(raw)
    if ts <= 0:
        return str(raw or "")[:19]
    return datetime.fromtimestamp(ts, tz=timezone.utc).astimezone().strftime("%Y-%m-%d %H:%M")


def decode_workspace_uris(raw: str | None) -> str:
    if not raw:
        return ""
    text = raw.strip()
    items: list[str] = []
    if text.startswith("["):
        try:
            arr = json.loads(text)
            if isinstance(arr, list):
                items = [str(x) for x in arr if x]
        except json.JSONDecodeError:
            items = [text]
    else:
        items = [text]
    cleaned = []
    for item in items:
        s = unquote(item).replace("file://", "").strip()
        if s:
            cleaned.append(s)
    return ", ".join(cleaned)


def load_agy_projects() -> dict[str, dict]:
    projects: dict[str, dict] = {}
    if not AGY_PROJECTS_DIR.exists():
        return projects
    for p in AGY_PROJECTS_DIR.glob("*.json"):
        try:
            d = json.loads(p.read_text(encoding="utf-8"))
        except (OSError, json.JSONDecodeError):
            continue
        pid = d.get("id") or p.stem
        projects[pid] = {
            "id": pid,
            "name": d.get("name") or pid,
            "is_sidecar": bool(d.get("sidecar")),
        }
    return projects


def resolve_agy_project(project_hint: str | None) -> dict | None:
    if not project_hint:
        return None
    projects = load_agy_projects()
    if project_hint in projects:
        return projects[project_hint]
    low = project_hint.strip().lower()
    for p in projects.values():
        if p["name"].lower() == low:
            return p
    for p in projects.values():
        if low in p["name"].lower():
            return p
    return None


def match_query(haystack: str, query: str) -> bool:
    q_terms = [t.lower() for t in re.split(r"[\s,，]+", query.strip()) if t]
    if not q_terms:
        return True
    low = haystack.lower()
    return all(t in low for t in q_terms)


class AgyIndexUnavailable(RuntimeError):
    """An unreadable index is not an empty search."""


def _query_agy_index(db_path: Path, *, snapshot: bool = False) -> list[sqlite3.Row]:
    # Only private copies may need to rebuild SQLite WAL metadata.
    mode = "rw" if snapshot else "ro"
    with closing(sqlite3.connect(db_path.as_uri() + "?mode=" + mode, uri=True, timeout=2)) as conn:
        conn.row_factory = sqlite3.Row
        conn.execute("PRAGMA query_only=ON")
        if snapshot and conn.execute("PRAGMA quick_check(1)").fetchone()[0] != "ok":
            raise sqlite3.DatabaseError("Antigravity index snapshot failed quick_check")
        return conn.execute(
            """SELECT conversation_id, title, preview, step_count, last_modified_time,
                      workspace_uris, status, project_id, not_fully_idle, killed
               FROM conversation_summaries
               WHERE parent_conversation_id = '' AND killed = 0
               ORDER BY last_modified_time DESC
               LIMIT 200"""
        ).fetchall()


def _agy_file_stamp(path: Path) -> tuple | None:
    try:
        s = path.stat()
    except FileNotFoundError:
        return None
    return s.st_dev, s.st_ino, s.st_size, s.st_mtime_ns, s.st_ctime_ns


def _read_agy_index(db_path: Path) -> list[sqlite3.Row]:
    try:
        return _query_agy_index(db_path)
    except sqlite3.OperationalError:
        # A read-only WAL database can fail to open after its last writer closes.
        # Never open the live file as immutable or writable.
        pass

    wal = Path(str(db_path) + "-wal")
    journal = Path(str(db_path) + "-journal")
    for attempt in range(3):
        if attempt:
            time.sleep(0.05 * attempt)
        before = tuple(_agy_file_stamp(p) for p in (db_path, wal, journal))
        if not before[0] or (before[2] and before[2][2]):
            continue
        with tempfile.TemporaryDirectory(prefix="poly-agy-index-") as tmp:
            copy = Path(tmp) / db_path.name
            try:
                shutil.copyfile(db_path, copy)
                if before[1]:
                    shutil.copyfile(wal, Path(str(copy) + "-wal"))
            except FileNotFoundError:
                continue
            if before != tuple(_agy_file_stamp(p) for p in (db_path, wal, journal)):
                continue
            return _query_agy_index(copy, snapshot=True)
    raise sqlite3.OperationalError("Antigravity index changed during snapshot")


def list_agy_sessions(query: str = "", limit: int = 15, include_sidecars: bool = False) -> list[dict]:
    projects = load_agy_projects()
    seen_ids: set[str] = set()
    collected: list[dict] = []
    failures: list[str] = []
    opened = 0

    for store_name, store_dir in AGY_STORES:
        db_path = store_dir / "conversation_summaries.db"
        try:
            if not db_path.exists():
                continue
            rows = _read_agy_index(db_path)
            opened += 1
        except (sqlite3.Error, OSError) as exc:
            failures.append(f"{store_name} ({type(exc).__name__})")
            continue

        for r in rows:
            cid = r["conversation_id"]
            if cid in seen_ids:
                continue
            pid = r["project_id"] or ""
            pinfo = projects.get(pid, {})
            if not include_sidecars and pinfo.get("is_sidecar"):
                continue
            pname = pinfo.get("name") or ""
            title = (r["title"] or "").strip() or (r["preview"] or "").strip()[:50] or cid[:8]
            preview = re.sub(r"\s+", " ", (r["preview"] or "").strip())[:160]
            ws = decode_workspace_uris(r["workspace_uris"])
            if not match_query(f"{cid} {title} {pname} {preview} {ws}", query):
                continue
            seen_ids.add(cid)
            ts = parse_timestamp(r["last_modified_time"])
            collected.append(
                {
                    "engine": "agy",
                    "store": store_name,
                    "id": cid,
                    "short_id": cid[:8],
                    "title": title,
                    "project": pname,
                    "project_id": pid,
                    "updated": to_local_iso(r["last_modified_time"]),
                    "_ts": ts,
                    "steps": r["step_count"],
                    "busy": bool(r["not_fully_idle"]) or ("RUNNING" in (r["status"] or "")),
                    "status": r["status"] or "",
                    "workspace": ws,
                    "preview": preview,
                }
            )

    if failures:
        print("Antigravity 会话索引读取不完整：" + ", ".join(failures), file=sys.stderr)
    if failures and (not opened or not collected):
        raise AgyIndexUnavailable("Antigravity 会话索引暂时无法完整读取，请稍后重试。")
    collected.sort(key=lambda x: x["_ts"], reverse=True)
    for item in collected:
        item.pop("_ts", None)
    return collected[:limit]


def list_kimi_sessions(query: str = "", limit: int = 15, include_archived: bool = False) -> list[dict]:
    if not KIMI_SESSION_INDEX.exists():
        return []
    seen: set[str] = set()
    collected: list[dict] = []
    try:
        lines = KIMI_SESSION_INDEX.read_text(encoding="utf-8", errors="ignore").splitlines()
    except OSError as exc:
        raise OSError("Kimi Code 会话索引读取失败") from exc

    for line in lines:
        line = line.strip()
        if not line:
            continue
        try:
            idx = json.loads(line)
        except json.JSONDecodeError:
            continue
        sid = idx.get("sessionId") or ""
        sdir = Path(idx.get("sessionDir") or "")
        if not sid or sid in seen:
            continue
        state_file = sdir / "state.json"
        state = {}
        if state_file.exists():
            try:
                state = json.loads(state_file.read_text(encoding="utf-8"))
            except (OSError, json.JSONDecodeError):
                pass
        if not include_archived and state.get("archived"):
            continue
        cwd = state.get("cwd") or idx.get("workDir") or ""
        title = (state.get("title") or "").strip() or (state.get("lastPrompt") or "").strip()[:50] or sid[:16]
        preview = re.sub(r"\s+", " ", (state.get("lastPrompt") or "").strip())[:160]
        if not match_query(f"{sid} {title} {cwd} {preview}", query):
            continue
        seen.add(sid)
        ts = parse_timestamp(state.get("updatedAt") or state.get("createdAt"))
        if ts == 0 and state_file.exists():
            ts = state_file.stat().st_mtime
        collected.append(
            {
                "engine": "kimi",
                "store": "kimi-code",
                "id": sid,
                "short_id": sid.replace("session_", "")[:8],
                "title": title,
                "cwd": cwd,
                "updated": to_local_iso(ts),
                "_ts": ts,
                "session_dir": str(sdir),
                "preview": preview,
            }
        )

    collected.sort(key=lambda x: x["_ts"], reverse=True)
    for item in collected:
        item.pop("_ts", None)
    return collected[:limit]


def list_dsh_sessions(query: str = "", limit: int = 15) -> list[dict]:
    if not DSH_SESSION_CACHE_DIR.exists():
        return []
    collected: list[dict] = []
    for p in DSH_SESSION_CACHE_DIR.glob("*.json"):
        try:
            data = json.loads(p.read_text(encoding="utf-8"))
        except OSError as exc:
            raise OSError("DeepSeek 会话索引读取失败") from exc
        except json.JSONDecodeError:
            continue
        sid = p.stem
        rec = data.get("record") or {}
        ident = rec.get("identity") or {}
        rows = rec.get("rows") or {}
        cwd = ident.get("cwd") or ((rows.get("workingDirectory") or {}).get("val")) or ""
        title_val = (rows.get("title") or {}).get("val") or ""
        turns = ((rows.get("turnOutline") or {}).get("val") or {}).get("turns") or []
        first_prompt = ((((rows.get("titleInput") or {}).get("val") or {}).get("first") or {}).get("text")) or ""
        last_prompt = turns[-1].get("prompt", "") if turns else first_prompt
        title = re.sub(r"\s+", " ", str(title_val or first_prompt)).strip()[:60] or sid[:8]
        preview = re.sub(r"\s+", " ", str(last_prompt)).strip()[:160]
        if not match_query(f"{sid} {title} {cwd} {preview}", query):
            continue
        mtime = p.stat().st_mtime
        ts = max(parse_timestamp(ident.get("createdAt")), mtime)
        collected.append(
            {
                "engine": "deepseek",
                "store": "dsh",
                "id": sid,
                "short_id": sid.replace("session-", "")[:8],
                "title": title,
                "cwd": cwd,
                "updated": to_local_iso(ts),
                "_ts": ts,
                "turns": len(turns),
                "cache_path": str(p),
                "preview": preview,
            }
        )

    collected.sort(key=lambda x: x["_ts"], reverse=True)
    for item in collected:
        item.pop("_ts", None)
    return collected[:limit]


def list_codex_sessions(query: str = "", limit: int = 15, include_archived: bool = False) -> list[dict]:
    """Public Codex index entry used by the bridge and compatibility callers."""
    from bridge import codex_threads
    rows = codex_threads(250, archived=include_archived)
    return [r for r in rows if match_query(" ".join((r["title"], r["preview"], r["cwd"], r["id"])), query)][:limit]


def list_sessions_for_engine(engine: str, query: str = "", limit: int = 15, include_extra: bool = False) -> list[dict]:
    if engine == "agy":
        return list_agy_sessions(query=query, limit=limit, include_sidecars=include_extra)
    if engine == "codex":
        return list_codex_sessions(query=query, limit=limit, include_archived=include_extra)
    if engine == "kimi":
        return list_kimi_sessions(query=query, limit=limit, include_archived=include_extra)
    if engine == "deepseek":
        return list_dsh_sessions(query=query, limit=limit)
    return []


def read_agy_last_model(conv_id: str) -> str:
    """从 Antigravity transcript.jsonl 提取该会话最近一次使用的模型 ID，以便接力时沿用原模型。"""
    for _, store_dir in AGY_STORES:
        cand = store_dir / "brain" / conv_id / ".system_generated" / "logs" / "transcript.jsonl"
        if not cand.exists():
            continue
        try:
            lines = cand.read_text(encoding="utf-8", errors="ignore").splitlines()
            for line in reversed(lines):
                line = line.strip()
                if not line:
                    continue
                try:
                    ev = json.loads(line)
                except json.JSONDecodeError:
                    continue
                m = ev.get("model")
                if isinstance(m, str) and m.strip():
                    return m.strip()
        except OSError:
            continue
    return ""


def find_session_by_ref(ref: str, engine: str) -> list[dict]:
    ref_clean = ref.strip()
    pool = list_sessions_for_engine(engine, query="", limit=300, include_extra=True)
    exact = [
        s
        for s in pool
        if s["id"] == ref_clean
        or s["id"].startswith(ref_clean)
        or s.get("short_id") == ref_clean
    ]
    if exact:
        return exact
    low = ref_clean.lower()
    exact_title = [s for s in pool if s["title"].lower() == low]
    if exact_title:
        return exact_title
    title_hits = [s for s in pool if low in s["title"].lower()]
    if title_hits:
        return title_hits[:10]
    return list_sessions_for_engine(engine, query=ref_clean, limit=10, include_extra=False)
