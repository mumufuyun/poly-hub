#!/usr/bin/env python3
"""Shared SQLite state, v2 2-level project taxonomy, and lock helpers for Poly Hub."""
from __future__ import annotations

from contextlib import contextmanager
from datetime import datetime, timedelta, timezone
import fcntl
import json
import os
from pathlib import Path
import signal
import time
import sqlite3
import sys
import re


import local_sessions as ar

LOCAL_TZ = datetime.now().astimezone().tzinfo
DEFAULT_DATA_DIR = Path.home() / ".gemini" / "antigravity" / "plugin_data" / "agent-hub"
DEFAULT_CWD = Path.home() / "PolyHub" / "workspace"
NOISE_DIRS = {"/tmp", "/private/tmp", str(Path.home()), str(Path.home() / "Downloads")}
NOISE_PREFIXES = ("/tmp/", "/private/tmp/", str(Path.home() / ".gemini") + "/")
NOISE_PATH_FRAGMENTS = ("/Library/Application Support/", "/.codex/worktrees/",
                        "/.codex/.chatgpt-projects/", "/.codex-tmp", "/.codex_tmp")


def preset(key, name, order, parent="", *, scheduled=False):
    return dict(id=key, name=name, kind="project" if parent else "group", parent_id=parent,
                cwds=[], agy_projects=[], codex_projects=[], keywords=[], handoff_path="",
                color="#5058E5", source="preset", sort_order=order, match_sidecars=int(scheduled),
                match_feishu=0, description="")


TAXONOMY_PRESETS = [
    preset("group-workspace", "我的项目", 10),
    preset("inbox", "默认项目", 20, "group-workspace"),
    preset("group-personal", "个人空间", 30),
    preset("scheduled", "定时任务", 40, "group-personal", scheduled=True),
]
PRESET_IDS = {p["id"] for p in TAXONOMY_PRESETS}

AUTO_COLORS = [
    "#059669",
    "#7c3aed",
    "#d97706",
    "#0891b2",
    "#db2777",
    "#4f46e5",
    "#65a30d",
]


def now_iso() -> str:
    return datetime.now(LOCAL_TZ).isoformat(timespec="seconds")


def get_paths(data_dir: str | Path | None = None) -> dict[str, Path]:
    base = Path(data_dir or os.environ.get("AGENT_HUB_DATA_DIR") or DEFAULT_DATA_DIR).expanduser().resolve()
    return {
        "root": base,
        "db": base / "agent_hub.sqlite3",
        "logs": base / "logs",
        "locks": base / "locks",
    }


_COLUMNS = {
    "projects": [
        ("parent_id", "TEXT NOT NULL DEFAULT ''"),
        ("kind", "TEXT NOT NULL DEFAULT 'project'"),
        ("codex_projects_json", "TEXT NOT NULL DEFAULT '[]'"),
        ("match_sidecars", "INTEGER NOT NULL DEFAULT 0"),
        ("match_feishu", "INTEGER NOT NULL DEFAULT 0"),
        ("description", "TEXT NOT NULL DEFAULT ''"),
    ],
    "tasks": [
        ("cwd", "TEXT NOT NULL DEFAULT ''"),
        ("extra_dirs_json", "TEXT NOT NULL DEFAULT '[]'"),
        ("workflow_json", "TEXT NOT NULL DEFAULT ''"),
        ("handoff_from_job", "TEXT NOT NULL DEFAULT ''"),
        ("relay_mode", "TEXT NOT NULL DEFAULT ''"),
        ("round_source", "TEXT NOT NULL DEFAULT ''"),
        ("return_job_id", "TEXT NOT NULL DEFAULT ''"),
        ("active_step", "INTEGER DEFAULT 0"),
        ("round_no", "INTEGER DEFAULT 0"),
        # Stable key supplied by a caller when a create/send operation may be
        # retried after a lost acknowledgement. It is deliberately optional
        # so legacy/manual jobs keep their existing behaviour.
        ("idempotency_key", "TEXT NOT NULL DEFAULT ''"),
    ],
    "jobs": [
        ("extra_dirs_json", "TEXT NOT NULL DEFAULT '[]'"),
        ("reply_origin", "TEXT NOT NULL DEFAULT ''"),
        ("fork_from_job", "TEXT NOT NULL DEFAULT ''"),
        ("relay_mode", "TEXT NOT NULL DEFAULT ''"),
        ("round_source", "TEXT NOT NULL DEFAULT ''"),
        ("return_job_id", "TEXT NOT NULL DEFAULT ''"),
        ("step_index", "INTEGER DEFAULT -1"),
        ("worker_pid", "INTEGER DEFAULT NULL"),
        ("stop_state", "TEXT NOT NULL DEFAULT ''"),
        ("stop_requested_at", "REAL NOT NULL DEFAULT 0"),
        ("skill_json", "TEXT NOT NULL DEFAULT ''"),
        ("permission_mode", "TEXT NOT NULL DEFAULT ''"),
        ("native_json", "TEXT NOT NULL DEFAULT ''"),
        ("round_no", "INTEGER DEFAULT 0"),
        ("idempotency_key", "TEXT NOT NULL DEFAULT ''"),
        ("dispatch_state", "TEXT NOT NULL DEFAULT 'created'"),
        ("attention_kind", "TEXT NOT NULL DEFAULT ''"),
        ("attention_message", "TEXT NOT NULL DEFAULT ''"),
        ("delivery_attempt", "INTEGER NOT NULL DEFAULT 0"),
        ("continuation_mode", "TEXT NOT NULL DEFAULT 'auto'"),
    ],
    "poly_events": [
        ("continuation_mode", "TEXT NOT NULL DEFAULT 'auto'"),
    ],
}


def _pending_columns(conn):
    pending = []
    for table, additions in _COLUMNS.items():
        columns = {row["name"] for row in conn.execute(f"PRAGMA table_info({table})")}
        pending.extend(f"ALTER TABLE {table} ADD COLUMN {col} {ddl}"
                       for col, ddl in additions if col not in columns)
        if table == "tasks" and "require_review" in columns and sqlite3.sqlite_version_info >= (3, 35, 0):
            pending.append("ALTER TABLE tasks DROP COLUMN require_review")
    return pending


def _upsert_preset_rows(conn: sqlite3.Connection, ts: str, preserve: bool = False) -> None:
    keep = {r[0] for r in conn.execute("SELECT id FROM projects")} if preserve else set()
    for p in TAXONOMY_PRESETS:
        if p["id"] in keep:
            continue
        conn.execute(
            """
            INSERT INTO projects (
                id, name, cwds_json, agy_projects_json, codex_projects_json, keywords_json,
                handoff_path, color, source, hidden, sort_order,
                parent_id, kind, match_sidecars, match_feishu, description,
                created_at, updated_at
            ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, 0, ?, ?, ?, ?, ?, ?, ?, ?)
            ON CONFLICT(id) DO UPDATE SET
                name = excluded.name,
                cwds_json = excluded.cwds_json,
                agy_projects_json = excluded.agy_projects_json,
                codex_projects_json = excluded.codex_projects_json,
                keywords_json = excluded.keywords_json,
                handoff_path = excluded.handoff_path,
                color = excluded.color,
                source = excluded.source,
                hidden = 0,
                sort_order = excluded.sort_order,
                parent_id = excluded.parent_id,
                kind = excluded.kind,
                match_sidecars = excluded.match_sidecars,
                match_feishu = excluded.match_feishu,
                description = excluded.description,
                updated_at = excluded.updated_at
            """,
            (
                p["id"],
                p["name"],
                json.dumps(p["cwds"], ensure_ascii=False),
                json.dumps(p["agy_projects"], ensure_ascii=False),
                json.dumps(p.get("codex_projects") or [], ensure_ascii=False),
                json.dumps(p["keywords"], ensure_ascii=False),
                p["handoff_path"],
                p["color"],
                p["source"],
                p["sort_order"],
                p["parent_id"],
                p["kind"],
                p["match_sidecars"],
                p["match_feishu"],
                p["description"],
                ts,
                ts,
            ),
        )


def reset_taxonomy(conn: sqlite3.Connection) -> list[dict]:
    """Reset projects table to the clean 2-level v4 taxonomy."""
    ts = now_iso()
    conn.execute("DELETE FROM projects")
    conn.execute("DELETE FROM meta WHERE key GLOB 'harness-projects:*'")
    _upsert_preset_rows(conn, ts)
    conn.execute("INSERT OR REPLACE INTO meta (key, value) VALUES ('taxonomy_version', '4')")
    conn.execute("INSERT OR REPLACE INTO meta (key, value) VALUES ('initial_scan_done', ?)", (ts,))
    conn.commit()
    rows = conn.execute("SELECT * FROM projects WHERE hidden = 0 ORDER BY sort_order ASC, created_at ASC").fetchall()
    return [row_to_project(r) for r in rows]


def migrate_taxonomy_v4(conn: sqlite3.Connection) -> None:
    def version():
        row = conn.execute("SELECT value FROM meta WHERE key = 'taxonomy_version'").fetchone()
        return row["value"] if row else ""

    prior = ("", "1", "2", "3")
    if version() not in prior:
        return
    with conn:
        conn.execute("BEGIN IMMEDIATE")
        # Two hosts can both observe a new database before the first commits.
        # Re-check under the write lock so the second never resets the first.
        ver = version()
        if ver not in prior:
            return
        ts = now_iso()
        if ver in ("", "1"):
            # Automatic initialization must not delete existing custom projects.
            conn.execute("INSERT OR IGNORE INTO meta (key,value) VALUES ('initial_scan_done',?)",(ts,))
        if not ver and not any(conn.execute("SELECT 1 FROM "+table+" LIMIT 1").fetchone()
                               for table in ("projects", "jobs", "tasks", "poly_rooms")):
            conn.execute("""INSERT OR IGNORE INTO meta(key,value) VALUES('setup.v1','{"revision":0}')""")
        _upsert_preset_rows(conn, ts, preserve=True)
        conn.execute("INSERT OR REPLACE INTO meta (key, value) VALUES ('taxonomy_version', '4')")


def open_db(data_dir: str | Path | None = None) -> sqlite3.Connection:
    paths = get_paths(data_dir)
    paths["root"].mkdir(parents=True, exist_ok=True, mode=0o700)
    paths["logs"].mkdir(parents=True, exist_ok=True, mode=0o700)
    paths["locks"].mkdir(parents=True, exist_ok=True, mode=0o700)

    conn = sqlite3.connect(paths["db"], timeout=10)
    try:
        conn.row_factory = sqlite3.Row
        conn.execute("PRAGMA busy_timeout=5000")
        if conn.execute("PRAGMA journal_mode").fetchone()[0] != "wal":
            # SQLite cannot use its busy handler for concurrent mode changes.
            # Serialize only the one-time WAL transition, not normal reads.
            with (paths["locks"] / "journal-mode.lock").open("a") as lock:
                fcntl.flock(lock, fcntl.LOCK_EX)
                if conn.execute("PRAGMA journal_mode").fetchone()[0] != "wal":
                    conn.execute("PRAGMA journal_mode=WAL")
        _initialize(conn)
        import poly,steer,turns
        poly.init_parallel(conn)
        steer.init(conn)
        turns.init(conn)
        import group_control
        group_control.init(conn)
        return conn
    except BaseException:
        conn.close()
        raise


def _initialize(conn):
    conn.executescript(
        """
        CREATE TABLE IF NOT EXISTS meta (
            key TEXT PRIMARY KEY,
            value TEXT NOT NULL
        );

        CREATE TABLE IF NOT EXISTS studio_runs (
            id TEXT PRIMARY KEY, root TEXT NOT NULL, project TEXT NOT NULL, kind TEXT NOT NULL,
            prompt TEXT NOT NULL, context TEXT NOT NULL, anchor TEXT NOT NULL, mode TEXT NOT NULL,
            origin TEXT NOT NULL, baseline TEXT NOT NULL, summary TEXT NOT NULL, created TEXT NOT NULL,
            token TEXT NOT NULL UNIQUE, task TEXT UNIQUE);
        CREATE INDEX IF NOT EXISTS studio_origin ON studio_runs(root,project);
        CREATE TABLE IF NOT EXISTS studio_parts (
            job TEXT PRIMARY KEY, run TEXT NOT NULL, position INTEGER NOT NULL, role TEXT NOT NULL,
            selected TEXT NOT NULL DEFAULT '', UNIQUE(run,position));
        CREATE TABLE IF NOT EXISTS studio_notes (
            id INTEGER PRIMARY KEY, root TEXT NOT NULL, project TEXT NOT NULL, category TEXT NOT NULL,
            content TEXT NOT NULL, source TEXT NOT NULL, replaces INTEGER, active INTEGER NOT NULL DEFAULT 1,
            created TEXT NOT NULL);
        CREATE INDEX IF NOT EXISTS studio_notes_key ON studio_notes(root,project,active);
        CREATE TABLE IF NOT EXISTS poly_rooms (
            root TEXT PRIMARY KEY, project TEXT NOT NULL, title TEXT NOT NULL, cwd TEXT NOT NULL,
            owner TEXT NOT NULL, version INTEGER NOT NULL DEFAULT 0, updated TEXT NOT NULL);
        CREATE TABLE IF NOT EXISTS poly_identity (
            root TEXT PRIMARY KEY, conversation TEXT NOT NULL UNIQUE DEFAULT (lower(hex(randomblob(16)))));
        CREATE TRIGGER IF NOT EXISTS poly_register AFTER INSERT ON poly_rooms BEGIN
            INSERT OR IGNORE INTO poly_identity(root) VALUES(new.root);
        END;
        CREATE TABLE IF NOT EXISTS poly_assets (
            root TEXT NOT NULL, url TEXT NOT NULL, title TEXT NOT NULL, source TEXT NOT NULL,
            revision INTEGER DEFAULT 0, checked TEXT DEFAULT '', seq INTEGER DEFAULT 0,
            PRIMARY KEY(root,url));
        CREATE TABLE IF NOT EXISTS poly_excluded (root TEXT,seq INTEGER,PRIMARY KEY(root,seq));
        CREATE TABLE IF NOT EXISTS poly_requests (
            id TEXT PRIMARY KEY,root TEXT NOT NULL,lead TEXT NOT NULL,job TEXT NOT NULL,
            engine TEXT NOT NULL,sid TEXT NOT NULL,step INTEGER,kind TEXT NOT NULL,
            body TEXT NOT NULL,state TEXT DEFAULT 'open',result TEXT DEFAULT '',answer TEXT DEFAULT '',
            created INTEGER NOT NULL,updated INTEGER NOT NULL);
        CREATE UNIQUE INDEX IF NOT EXISTS poly_once ON poly_requests(job) WHERE state IN ('open','executing');
        CREATE INDEX IF NOT EXISTS poly_inbox ON poly_requests(root,state);
        CREATE TABLE IF NOT EXISTS poly_receipts(job TEXT PRIMARY KEY, prompt TEXT, reply TEXT);
        CREATE TABLE IF NOT EXISTS poly_inputs(job TEXT PRIMARY KEY, payload TEXT NOT NULL);
        CREATE TABLE IF NOT EXISTS poly_note_receipts(job TEXT PRIMARY KEY, version TEXT NOT NULL);
        CREATE TABLE IF NOT EXISTS poly_members (
            native TEXT PRIMARY KEY, root TEXT NOT NULL, label TEXT NOT NULL, linked INTEGER DEFAULT 0,
            cursor TEXT DEFAULT '[]', ack INTEGER DEFAULT 0, last_main INTEGER DEFAULT 0);
        CREATE INDEX IF NOT EXISTS poly_members_root ON poly_members(root);
        CREATE TABLE IF NOT EXISTS poly_events (
            seq INTEGER PRIMARY KEY, root TEXT NOT NULL, native TEXT NOT NULL, engine TEXT NOT NULL,
            kind TEXT NOT NULL, prompt TEXT NOT NULL, reply TEXT DEFAULT '', stamp TEXT NOT NULL,
            job TEXT UNIQUE, status TEXT DEFAULT 'done', until_seq INTEGER DEFAULT 0,
            context_mode TEXT DEFAULT '', echoed INTEGER DEFAULT 0,
            continuation_mode TEXT NOT NULL DEFAULT 'auto');
        CREATE INDEX IF NOT EXISTS poly_events_root ON poly_events(root,seq);
        CREATE TABLE IF NOT EXISTS poly_summaries (
            root TEXT NOT NULL, digest TEXT NOT NULL, summary TEXT NOT NULL, PRIMARY KEY(root,digest));
        CREATE TABLE IF NOT EXISTS poly_internal (sid TEXT PRIMARY KEY);
        CREATE TABLE IF NOT EXISTS projects (
            id TEXT PRIMARY KEY,
            name TEXT NOT NULL,
            cwds_json TEXT NOT NULL DEFAULT '[]',
            agy_projects_json TEXT NOT NULL DEFAULT '[]',
            codex_projects_json TEXT NOT NULL DEFAULT '[]',
            keywords_json TEXT NOT NULL DEFAULT '[]',
            handoff_path TEXT NOT NULL DEFAULT '',
            color TEXT NOT NULL DEFAULT '#3b82f6',
            source TEXT NOT NULL DEFAULT 'manual',
            hidden INTEGER NOT NULL DEFAULT 0,
            sort_order INTEGER NOT NULL DEFAULT 100,
            parent_id TEXT NOT NULL DEFAULT '',
            kind TEXT NOT NULL DEFAULT 'project',
            match_sidecars INTEGER NOT NULL DEFAULT 0,
            match_feishu INTEGER NOT NULL DEFAULT 0,
            description TEXT NOT NULL DEFAULT '',
            created_at TEXT NOT NULL,
            updated_at TEXT NOT NULL
        );

        CREATE TABLE IF NOT EXISTS session_overrides (
            session_key TEXT PRIMARY KEY,
            project_id TEXT NOT NULL,
            hidden INTEGER NOT NULL DEFAULT 0,
            note TEXT NOT NULL DEFAULT '',
            updated_at TEXT NOT NULL
        );

        CREATE TABLE IF NOT EXISTS session_bridges (
            source_key TEXT PRIMARY KEY,
            source_updated TEXT NOT NULL,
            target_engine TEXT NOT NULL,
            target_session_id TEXT NOT NULL,
            updated_at TEXT NOT NULL
        );

        CREATE TABLE IF NOT EXISTS tasks (
            id TEXT PRIMARY KEY,
            project_id TEXT NOT NULL,
            title TEXT NOT NULL,
            prompt TEXT NOT NULL,
            engine TEXT NOT NULL,
            model TEXT NOT NULL DEFAULT '',
            reasoning_effort TEXT NOT NULL DEFAULT '',
            status TEXT NOT NULL DEFAULT 'todo',
            session_id TEXT NOT NULL DEFAULT '',
            job_id TEXT NOT NULL DEFAULT '',
            parent_task_id TEXT NOT NULL DEFAULT '',
            handoff_from_session TEXT NOT NULL DEFAULT '',
            result_summary TEXT NOT NULL DEFAULT '',
            created_at TEXT NOT NULL,
            updated_at TEXT NOT NULL,
            idempotency_key TEXT NOT NULL DEFAULT ''
        );

        CREATE TABLE IF NOT EXISTS jobs (
            id TEXT PRIMARY KEY,
            task_id TEXT NOT NULL DEFAULT '',
            project_id TEXT NOT NULL DEFAULT '',
            engine TEXT NOT NULL,
            session_id TEXT NOT NULL DEFAULT '',
            resolved_session_id TEXT NOT NULL DEFAULT '',
            cwd TEXT NOT NULL,
            prompt TEXT NOT NULL,
            model TEXT NOT NULL DEFAULT '',
            reasoning_effort TEXT NOT NULL DEFAULT '',
            status TEXT NOT NULL DEFAULT 'queued',
            pid INTEGER,
            log_path TEXT NOT NULL DEFAULT '',
            output TEXT NOT NULL DEFAULT '',
            error TEXT NOT NULL DEFAULT '',
            created_at TEXT NOT NULL,
            started_at TEXT NOT NULL DEFAULT '',
            finished_at TEXT NOT NULL DEFAULT '',
            continuation_mode TEXT NOT NULL DEFAULT 'auto',
            idempotency_key TEXT NOT NULL DEFAULT '',
            dispatch_state TEXT NOT NULL DEFAULT 'created',
            attention_kind TEXT NOT NULL DEFAULT '',
            attention_message TEXT NOT NULL DEFAULT '',
            delivery_attempt INTEGER NOT NULL DEFAULT 0
        );

        CREATE TABLE IF NOT EXISTS execution_events (
            seq INTEGER PRIMARY KEY AUTOINCREMENT,
            job TEXT NOT NULL,
            at TEXT NOT NULL,
            source TEXT NOT NULL,
            kind TEXT NOT NULL,
            name TEXT NOT NULL DEFAULT '',
            status TEXT NOT NULL DEFAULT '',
            text TEXT NOT NULL DEFAULT '',
            input TEXT NOT NULL DEFAULT '',
            output TEXT NOT NULL DEFAULT '',
            path TEXT NOT NULL DEFAULT ''
        );
        CREATE INDEX IF NOT EXISTS execution_events_job ON execution_events(job,seq);

        CREATE TABLE IF NOT EXISTS desktop_sessions (
            engine TEXT NOT NULL, sid TEXT NOT NULL, title TEXT NOT NULL, cwd TEXT NOT NULL,
            turns_json TEXT NOT NULL, origin TEXT NOT NULL, updated_at TEXT NOT NULL,
            PRIMARY KEY(engine,sid)
        );
        CREATE TABLE IF NOT EXISTS session_preferences (
            session_key TEXT PRIMARY KEY, alias TEXT NOT NULL DEFAULT '', pinned INTEGER NOT NULL DEFAULT 0
        );
        CREATE INDEX IF NOT EXISTS idx_jobs_task ON jobs(task_id);
        CREATE INDEX IF NOT EXISTS idx_tasks_source ON tasks(handoff_from_session);
        CREATE INDEX IF NOT EXISTS idx_tasks_parent ON tasks(parent_task_id,updated_at DESC);
        CREATE INDEX IF NOT EXISTS idx_tasks_session ON tasks(engine,session_id);
        CREATE INDEX IF NOT EXISTS idx_jobs_origin ON jobs(engine,session_id);
        CREATE INDEX IF NOT EXISTS idx_jobs_resolved ON jobs(engine,resolved_session_id);
        CREATE INDEX IF NOT EXISTS idx_tasks_project ON tasks(project_id, updated_at DESC);
        CREATE INDEX IF NOT EXISTS idx_jobs_status ON jobs(status, created_at DESC);
        """
    )

    # Established stores are opened on every refresh. A WAL reader should
    # not queue behind a running worker just to check an existing schema.
    legacy = conn.execute("SELECT 1 FROM tasks WHERE status='review' LIMIT 1").fetchone()
    if legacy or _pending_columns(conn):
        _upgrade_columns(conn)
    conn.execute("CREATE INDEX IF NOT EXISTS idx_return_job ON jobs(return_job_id) WHERE return_job_id!=''")
    # Create this only after legacy databases have received the new column.
    conn.execute("CREATE UNIQUE INDEX IF NOT EXISTS idx_jobs_idempotency ON jobs(idempotency_key) WHERE idempotency_key!=''")
    conn.execute("CREATE UNIQUE INDEX IF NOT EXISTS idx_tasks_idempotency ON tasks(idempotency_key) WHERE idempotency_key!=''")
    conn.execute("CREATE INDEX IF NOT EXISTS idx_tasks_source_job ON tasks(handoff_from_job)")
    conn.execute("CREATE UNIQUE INDEX IF NOT EXISTS idx_fork_source ON jobs(fork_from_job) WHERE fork_from_job!=''")
    migrate_taxonomy_v4(conn)
    if conn.execute("SELECT 1 FROM poly_rooms WHERE root NOT IN (SELECT root FROM poly_identity) LIMIT 1").fetchone():
        with conn:
            conn.execute("BEGIN IMMEDIATE")
            import dialogue
            for event in conn.execute("""SELECT root,seq,prompt,reply,status FROM poly_events
                    WHERE root NOT IN (SELECT root FROM poly_identity) ORDER BY seq DESC"""):
                dialogue.index(conn,event["root"],event["seq"],event["prompt"]+"\n"+
                               (event["reply"] if event["status"]=="done" else ""),"既有会话")
            conn.execute("INSERT OR IGNORE INTO poly_identity(root) SELECT root FROM poly_rooms")


def _upgrade_columns(conn):
    with conn:
        conn.execute("BEGIN IMMEDIATE")
        # A second host may have completed migration while we waited.
        for statement in _pending_columns(conn):
            conn.execute(statement)
        # Older clients parked successful executions in review. Preserve the
        # original timestamps, job history and any newer failure or cancellation.
        conn.execute("""UPDATE tasks SET status=COALESCE((
            SELECT CASE j.status WHEN 'queued' THEN 'running' WHEN 'cancelled' THEN 'todo'
                   WHEN 'done' THEN 'done' WHEN 'failed' THEN 'failed'
                   WHEN 'waiting' THEN 'waiting' WHEN 'running' THEN 'running' ELSE 'todo' END
            FROM jobs j WHERE j.id=tasks.job_id AND j.task_id=tasks.id
        ), CASE WHEN result_summary!='' THEN 'done' ELSE 'todo' END) WHERE status='review'""")


PROJECT_SELECT = """SELECT p.*, m.value AS harness_json FROM projects p
                    LEFT JOIN meta m ON m.key='harness-projects:'||p.id"""


def row_to_project(row: sqlite3.Row) -> dict:
    keys = row.keys()
    codex_json = row["codex_projects_json"] if "codex_projects_json" in keys else "[]"
    agy = json.loads(row["agy_projects_json"] or "[]")
    codex = json.loads(codex_json or "[]")
    extra = json.loads(row["harness_json"] or "{}") if "harness_json" in keys else {}
    bindings = {**{k:extra.get(k,[]) for k in ("all","kimi","deepseek")}, "codex":codex, "agy":agy}
    return {
        "id": row["id"],
        "name": row["name"],
        "parent_id": row["parent_id"] or "",
        "kind": row["kind"] or ("group" if not (row["parent_id"] or "") else "project"),
        "cwds": json.loads(row["cwds_json"] or "[]"),
        "agy_projects": agy,
        "codex_projects": codex,
        "harness_projects": bindings,
        "legacy_codex_aliases": extra.get("legacy_codex",agy),
        "keywords": json.loads(row["keywords_json"] or "[]"),
        "handoff_path": row["handoff_path"] or "",
        "color": row["color"] or "#3b82f6",
        "source": row["source"] or "manual",
        "hidden": bool(row["hidden"]),
        "sort_order": int(row["sort_order"] if row["sort_order"] is not None else 100),
        "match_sidecars": bool(row["match_sidecars"]),
        "match_feishu": bool(row["match_feishu"]),
        "description": row["description"] or "",
        "created_at": row["created_at"],
        "updated_at": row["updated_at"],
    }


def row_to_task(row: sqlite3.Row) -> dict:
    data = dict(row)
    if "workflow_json" in data:
        # Legacy handoffs sometimes contain nothing but a chain of wrappers in the title.
        if re.match(r"^接力\([^)]+\)[:：]",data.get("title","")):
            source=re.sub(r"^接力\([^)]+\)[:：]\s*", "", data["title"])
            if source.startswith("【跨端接力任务"):
                # One-line nested source prefixes were used by the earliest plugin.
                first=next((s for s in data["prompt"].splitlines() if s.startswith("- 源会话：")),"")
                source=first.rsplit("- 源会话：",1)[-1].split("（",1)[0].strip()
                if source.startswith("【跨端接力任务"):source=""
                marker="\n- 本次交接指令："
                action=data["prompt"].rsplit(marker,1)[-1].strip() if marker in data["prompt"] else ""
                if action and source:source+=" · "+action.splitlines()[0][:28]
                elif action:source=action.splitlines()[0]
            if source:data["title"]=source[:80]
        data["steps"] = json.loads(data.pop("workflow_json") or "[]")
    data["extra_dirs"] = json.loads(data.pop("extra_dirs_json", "[]"))
    return data


WRITER_CONFLICT = "其他 Codex 客户端正在使用这个会话，本次指令未执行。"


def writer_conflict(path, sid):
    """Only the CLI's own resume failure for this exact thread, before any model event."""
    if not path or not sid or not re.fullmatch(r"[a-zA-Z0-9-]{1,100}",sid):
        return False
    try:
        log=Path(path)
        if not log.is_file() or log.is_symlink() or log.stat().st_size>16384:
            return False
        lines=log.read_bytes()[:16384].decode("utf-8","replace").splitlines()
    except OSError:
        return False
    return (not any(line.lstrip().startswith("{") for line in lines)
            and any(line.startswith(f"Error: thread/resume: thread/resume failed: thread {sid} already has an active writer")
                    for line in lines))


def row_to_job(row: sqlite3.Row) -> dict:
    job = row_to_task(row)
    skill = job.pop("skill_json", "")
    if skill:job["skill"] = json.loads(skill)
    native = job.pop("native_json", "")
    if native and json.loads(native).get("phase") not in ("input","answered"):
        state = json.loads(native)
        if job.get("status")=="running" and state.get("phase")=="active":job["stop_state"]="external"
        job["native_delivery"] = {k:state[k] for k in ("phase","reason","token","waiting") if k in state}
    if job.get("engine")=="agy" and job.get("status")=="failed" and job.get("error","").startswith("Third-party quota reached."):
        job["error"]="Antigravity 第三方模型额度已用尽。可改选可用的 Gemini 模型，或等待额度恢复。"
    if (job.get("engine")=="codex" and job.get("status")=="failed" and job.get("session_id")
            and not job.get("output") and (job.get("error")==WRITER_CONFLICT or
                (job.get("error")=="进程退出码 1" and writer_conflict(job.get("log_path"),job["session_id"])))):
        job["error"]=WRITER_CONFLICT
        job["writer_conflict"]=True
    # Keep the public state vocabulary small while retaining the raw status for
    # existing clients. The UI can show one Needs You badge for both questions
    # and native approvals without parsing provider-specific errors.
    status = job.get("status") or ""
    attention = job.get("attention_kind") or ""
    if not attention and status == "waiting":
        attention = "approval_or_question"
    if not attention and job.get("writer_conflict"):
        attention = "native_session_busy"
    if not attention and status == "failed":
        attention = "error"
    job["attention_kind"] = attention
    job["needs_user"] = bool(status == "waiting" or attention in ("native_session_busy", "error"))
    job["status_group"] = (
        "working" if status in ("queued", "running") else
        "needs_you" if job["needs_user"] else
        "done" if status == "done" else
        "stopped" if status == "cancelled" else
        "failed" if status == "failed" else status
    )
    job["delivery_state"] = job.get("dispatch_state") or (
        "running" if status in ("queued", "running") else
        "waiting" if status == "waiting" else
        status or "unknown"
    )
    return job


def is_pid_alive(pid: int | None) -> bool:
    if not pid or pid <= 0:
        return False
    try:
        os.kill(pid, 0)
        return True
    except ProcessLookupError:
        return False
    except PermissionError:
        return True


def reconcile_stale_jobs(conn: sqlite3.Connection) -> None:
    """Mark jobs whose worker process exited unexpectedly as failed."""
    if conn.execute("SELECT 1 FROM jobs WHERE status='running' AND stop_state='stopping' AND stop_requested_at<? LIMIT 1",(time.time()-12,)).fetchone():
        own=not conn.in_transaction
        conn.execute("""UPDATE jobs SET stop_state='unconfirmed',attention_message='停止未确认，请核对原会话'
                        WHERE status='running' AND stop_state='stopping' AND stop_requested_at<?""",(time.time()-12,))
        if own:conn.commit()
    rows = conn.execute(
        "SELECT id, pid, worker_pid, task_id, created_at, native_json FROM jobs WHERE status IN ('queued', 'running')"
    ).fetchall()
    if not rows:
        return
    now = datetime.now(LOCAL_TZ)
    changed = False
    own_commit = not conn.in_transaction
    for row in rows:
        pid = row["pid"]
        if is_pid_alive(row["worker_pid"]) or is_pid_alive(pid):
            continue
        if not pid:
            try:
                created = datetime.fromisoformat(row["created_at"])
                if (now - created).total_seconds() < 15:
                    continue
            except Exception:
                pass
        ts = now.isoformat(timespec="seconds")
        reason = "执行中断，请先核对已有产物再重试" if pid else "后台进程已退出，未确认本步骤完成"
        if row["native_json"]:
            state = json.loads(row["native_json"])
            if state.get("phase") in ("confirm","approved"):
                reason = "确认已中断，本次未发送。"
            else:
                reason = "插件已断开，指令可能已由原会话接收，请先在 Codex 核对。"
        conn.execute(
            """
            UPDATE jobs
               SET status = 'failed',
                   stop_state=CASE WHEN stop_state!='' THEN 'unconfirmed' ELSE '' END,
                   dispatch_state = 'unknown',
                   attention_kind = 'unknown_delivery',
                   attention_message = ?,
                   error = CASE WHEN error = '' THEN ? ELSE error END,
                   finished_at = ?
             WHERE id = ? AND status IN ('queued', 'running') AND pid IS ? AND worker_pid IS ?
            """,
            (reason, reason, ts, row["id"], row["pid"], row["worker_pid"]),
        )
        if row["task_id"] and conn.execute("SELECT changes()").fetchone()[0]:
            conn.execute(
                """
                UPDATE tasks
                   SET status = 'failed', updated_at = ?, result_summary=?
                 WHERE id = ? AND status = 'running' AND job_id=?
                """,
                (ts, reason, row["task_id"], row["id"]),
            )
        changed = True
    if changed and own_commit:
        conn.commit()


LIBRARY="session-library:"


def assert_visible(db,key):
    if not key:return
    if db.execute("""SELECT 1 FROM meta WHERE key=? OR key IN
            (SELECT ?||root FROM poly_members WHERE native=?) LIMIT 1""",
            (LIBRARY+key,LIBRARY,key)).fetchone():
        raise ValueError("会话已归档或删除，请先从设置中恢复。")


def project_ref(db, project_id: str | None, *, allow_unassigned: bool = True,
                allow_hidden_existing: bool = False) -> str:
    """Validate a project reference before any durable write.

    ``unassigned`` is a deliberate virtual bucket used by legacy handoffs.
    Every other reference must resolve to a visible project row.  Keeping this
    check in the shared store prevents individual write paths from accepting
    different notions of a valid project.
    """
    pid = (project_id or "").strip()
    if allow_unassigned and pid == "unassigned":
        return pid
    if not pid:
        raise ValueError("项目不能为空")
    clause = "" if allow_hidden_existing else " AND hidden=0"
    row = db.execute(f"SELECT id FROM projects WHERE id=?{clause}", (pid,)).fetchone()
    if not row:
        raise ValueError(f"项目不存在或已隐藏：{pid}")
    return pid


class HubLockBusyError(RuntimeError):
    """Raised when an exclusive session lock is already held by another worker."""


@contextmanager
def acquire_hub_lock(data_dir: str | Path | None, engine: str, session_id: str | None):
    if not session_id:
        yield
        return
    locks_dir = get_paths(data_dir)["locks"]
    locks_dir.mkdir(parents=True, exist_ok=True, mode=0o700)
    safe = "".join(ch if ch.isalnum() or ch in ("-", "_") else "_" for ch in f"{engine}_{session_id}")
    lock_file = locks_dir / f"{safe}.lock"
    fd = os.open(lock_file, os.O_CREAT | os.O_RDWR, 0o600)
    try:
        try:
            fcntl.flock(fd, fcntl.LOCK_EX | fcntl.LOCK_NB)
        except BlockingIOError as exc:
            raise HubLockBusyError(f"{engine} 会话 {session_id[:8]} 正在被另一个 Poly Hub 任务占用") from exc
        os.ftruncate(fd, 0)
        os.write(fd, f"{os.getpid()} {now_iso()}\n".encode("utf-8"))
        yield
    finally:
        try:
            fcntl.flock(fd, fcntl.LOCK_UN)
        finally:
            os.close(fd)


def terminate_process_group(pid: int | None) -> bool:
    if not pid or pid <= 0:
        return False
    try:
        pgid = os.getpgid(pid)
        if pgid != pid or pgid == os.getpgrp():
            return False
        os.killpg(pgid, signal.SIGTERM)
        return True
    except OSError:
        return False
