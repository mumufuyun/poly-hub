#!/usr/bin/env python3
"""Detached background worker that executes a single Poly Hub job."""
from __future__ import annotations

import argparse
import workflow
import studio
import mentions
import json
import os
from pathlib import Path
import re
import sqlite3
import subprocess
import poly_context
import poly
import sys
import time
import uuid

SERVER_DIR = Path(__file__).resolve().parent
if str(SERVER_DIR) not in sys.path:
    sys.path.insert(0, str(SERVER_DIR))

import transcript
import hub_store as hs  # noqa: E402
from hub_store import ar  # noqa: E402


MAX_OUTPUT_CHARS = 65536


def append_log(log_file: Path, text: str) -> None:
    log_file.parent.mkdir(parents=True, exist_ok=True)
    with log_file.open("a", encoding="utf-8", errors="ignore") as f:
        f.write(text)
        if not text.endswith("\n"):
            f.write("\n")
        f.flush()


def codex_thread(line):
    try:
        event = json.loads(line)
        if event.get("type") == "thread.started":
            return str(event.get("thread_id") or "")
    except (ValueError, AttributeError):
        pass
    return ""


def prepare_agy_execution(
    conn: sqlite3.Connection,
    session_id: str,
    prompt: str,
    cwd: Path,
    model: str,
) -> tuple[str, str, str, dict | None]:
    """Resolve agy-cli conversation ID or build context bridge for agy-app sessions."""
    if not session_id:
        return "", prompt, model, None

    matches = []
    try:
        matches = ar.find_session_by_ref(session_id, "agy")
    except Exception:
        matches = []
    target = next((m for m in matches if m["id"] == session_id), None)

    if not target or target.get("store") == "agy-cli":
        return session_id, prompt, model, None

    bridge = conn.execute(
        "SELECT * FROM session_bridges WHERE source_key = ?",
        (f"agy:{target['id']}",),
    ).fetchone()
    if bridge and bridge["source_updated"] == target.get("updated"):
        return bridge["target_session_id"], prompt, model, None

    existing_bridge_sid = ""
    if bridge and bridge["target_session_id"]:
        try:
            b_matches = ar.find_session_by_ref(bridge["target_session_id"], "agy")
            b_target = next((m for m in b_matches if m["id"] == bridge["target_session_id"]), None)
            if b_target and b_target.get("store") == "agy-cli":
                existing_bridge_sid = bridge["target_session_id"]
        except Exception:
            existing_bridge_sid = ""

    turns = transcript.read(target, 10)[0][-10:]
    history_lines = [
        f"- [{'用户' if t['role'] == 'user' else 'Antigravity'}] {t['text'][:1200]}"
        for t in turns
    ]
    history_block = "\n".join(history_lines) if history_lines else "（无可用对话摘录，请结合工作目录推进）"
    lead = (
        "原 Antigravity 桌面会话有新进展，请在同一后台会话中继续推进。"
        if existing_bridge_sid
        else "请接力继续推进以下 Antigravity 会话的工作。"
    )
    bridged_prompt = (
        f"{lead}\n"
        f"- 原会话标题：{target['title']}（ID: {target['id']}）\n"
        f"- 工作目录：{cwd}\n"
        f"- 最近对话摘录：\n{history_block}\n\n"
        f"本次新指令：\n{prompt}"
    )
    eff_model = model or ar.read_agy_last_model(target["id"])
    return existing_bridge_sid, bridged_prompt, eff_model, target


def build_command(
    engine: str,
    prompt: str,
    session_id: str,
    cwd: Path,
    model: str,
    reasoning_effort: str,
    agy_project_id: str,
    last_msg_file: Path,
    extra_dirs: list[str] | None = None,
    fork_source: str = "",
    agy_mode: str = "execute",
) -> tuple[list[str], str | None]:
    if fork_source and (engine!="codex" or session_id):
        return [], "分支必须使用独立的 Codex 会话"
    additions = [part for d in (extra_dirs or []) for part in ("--add-dir", d)]
    if engine in ("kimi", "deepseek") and reasoning_effort:
        return [], "当前引擎不支持指定推理强度"
    if engine == "deepseek" and model:
        return [], "当前 DeepSeek 命令行不支持指定模型"
    if engine == "agy":
        agy_bin = ar.find_bin("agy", ar.AGY_BIN_CANDIDATES)
        if not agy_bin:
            return [], "未找到 agy CLI（~/.local/bin/agy）。"
        cmd = [agy_bin, "-p", prompt, "--output-format", "json", "--disable-slash-commands"]
        if agy_mode in ("isolated", "isolated_plan"):
            cmd.extend(["--sandbox","--mode","plan" if agy_mode=="isolated_plan" else "accept-edits"])
        elif agy_mode == "plan":
            cmd.extend(["--mode", "plan"])
        else:
            cmd.extend(["--sandbox", "--mode", "accept-edits"])
        if model:
            cmd.extend(["--model", model])
        # agy --model receives the concrete model and reasoning variant.
        if reasoning_effort and not model.endswith("-" + reasoning_effort):
            return [], "Antigravity 模型与推理强度不匹配"
        cmd.extend(additions)
        if session_id:
            cmd.extend(["--conversation", session_id])
        elif agy_project_id:
            resolved = ar.resolve_agy_project(agy_project_id)
            cmd.extend(["--project", resolved["id"] if resolved else agy_project_id])
        return cmd, None

    if engine == "codex":
        codex_bin = ar.find_bin("codex", ar.CODEX_BIN_CANDIDATES)
        if not codex_bin:
            return [], "未找到 codex CLI。"
        eff_model = model or ar.CODEX_DEFAULT_MODEL
        eff_effort = reasoning_effort or (ar.CODEX_DEFAULT_REASONING_EFFORT if eff_model == ar.CODEX_DEFAULT_MODEL else "")
        cmd = [codex_bin, "exec", "--json", *additions]
        if fork_source or session_id:
            cmd.append("fork" if fork_source else "resume")
        else:
            cmd.extend(["-C", str(cwd)])
        cmd.extend(["--skip-git-repo-check", "-o", str(last_msg_file)])
        if eff_model:
            cmd.extend(["-m", eff_model])
        if eff_effort:
            cmd.extend(["-c", f'model_reasoning_effort="{eff_effort}"'])
        if fork_source or session_id:
            cmd.append(fork_source or session_id)
        cmd.extend(["--", prompt])
        return cmd, None

    if engine == "kimi":
        kimi_bin = ar.find_bin("kimi", ar.KIMI_BIN_CANDIDATES)
        if not kimi_bin:
            return [], "未找到 kimi CLI（~/.kimi-code/bin/kimi）。"
        cmd = [kimi_bin, *additions]
        if model:
            cmd.extend(["-m", model])
        if session_id:
            cmd.extend(["-S", session_id])
        cmd.extend(["-p", prompt])
        return cmd, None

    if engine == "deepseek":
        dsh_bin = ar.find_bin("dsh", ar.DSH_BIN_CANDIDATES)
        if not dsh_bin:
            return [], "未找到 DeepSeek Harness CLI（dsh）。"
        cmd = [dsh_bin, "--profile", "headless", *additions]
        if session_id:
            cmd.extend(["--session-id", session_id])
        cmd.extend(["--", prompt])
        return cmd, None

    return [], f"不支持的引擎：{engine}"


def parse_engine_output(
    engine: str,
    raw_out: str,
    session_id: str,
    returncode: int,
    last_msg_file: Path,
    cwd: Path,
    started_epoch: float,
) -> tuple[bool, str, str, str]:
    ok = returncode == 0
    resolved_sid = session_id
    output_text = raw_out.strip()
    err_text = ""

    if engine == "agy":
        if output_text:
            try:
                obj = json.loads(output_text)
                if isinstance(obj, dict) and obj.get("event")=="result" and isinstance(obj.get("result"),dict):
                    obj=obj["result"]
                if isinstance(obj, dict):
                    resolved_sid = (
                        obj.get("conversation_id")
                        or obj.get("conversationId")
                        or obj.get("session_id")
                        or resolved_sid
                    )
                    if obj.get("denied_actions"):
                        ok = False
                        err_text = "Antigravity 拒绝了工具调用，请在原会话确认权限后重试"
                    elif obj.get("status") in ("ERROR","FAILED","CANCELLED","CANCELED","TIMEOUT") or obj.get("error"):
                        ok = False
                        err_text = str(obj.get("error") or "Antigravity 未正常完成")
                    parsed = obj.get("response") or obj.get("result") or obj.get("text") or obj.get("output") or ""
                    if not isinstance(parsed, str):
                        parsed = json.dumps(parsed, ensure_ascii=False)
                    output_text = parsed.strip()
            except json.JSONDecodeError:
                # Native startup diagnostics can precede the JSON response.
                for line in reversed(output_text.splitlines()):
                    if line.strip().startswith("{"):
                        try:
                            parsed = json.loads(line)
                        except ValueError:
                            continue
                        if isinstance(parsed, dict) and any(k in parsed for k in ("response", "status", "result")):
                            return parse_engine_output(engine, line, session_id, returncode, last_msg_file, cwd, started_epoch)
                output_text = "请打开原始日志查看引擎输出。"
        if output_text in workflow.NO_RESULT or not output_text:
            ok, err_text = False, err_text or "Antigravity 未返回可解析的回复"
        return ok, resolved_sid, output_text, err_text

    if engine == "codex":
        output_text = ""
        if last_msg_file.exists():
            try:
                txt = last_msg_file.read_text(encoding="utf-8", errors="ignore").strip()
                if txt:
                    output_text = txt
                last_msg_file.unlink(missing_ok=True)
            except OSError:
                pass
        if not output_text:
            # Never publish the whole CLI trace as a reply if -o failed.
            if ok:
                ok, err_text = False, "Codex 未返回最终回复，请检查原始日志"
        actual = next((sid for line in raw_out.splitlines() if (sid := codex_thread(line))), "")
        if actual and session_id and session_id != actual:
            return False,actual,output_text,"Codex 返回的会话与目标不一致，已停止"
        resolved_sid = actual or resolved_sid
        return ok, resolved_sid, output_text, err_text

    if engine == "kimi":
        m = re.search(r"To resume this session:\s*kimi\s+-r\s+(\S+)", raw_out)
        if m:
            resolved_sid = m.group(1)
        clean_lines = [
            line
            for line in output_text.splitlines()
            if not line.startswith("kimi version ") and not line.startswith("To resume this session:")
        ]
        return ok, resolved_sid, "\n".join(clean_lines).strip() or output_text, err_text

    return ok, resolved_sid, output_text, err_text


def finalize_job(
    conn: sqlite3.Connection,
    job_id: str,
    task_id: str,
    status: str,
    resolved_sid: str,
    output_text: str,
    error_text: str,
    directory=None,
    *,
    bridge_source=None,
):
    with conn:
        conn.execute("BEGIN IMMEDIATE")
        row = conn.execute("SELECT * FROM jobs WHERE id=?", (job_id,)).fetchone()
        if not row or row["task_id"] != task_id or row["status"] not in ("running", "queued"):
            return
        ts = hs.now_iso()
        if task_id and not conn.execute("""SELECT 1 FROM tasks
                WHERE id=? AND status='running' AND job_id=?""",(task_id,job_id)).fetchone():
            conn.execute("UPDATE jobs SET status='cancelled',error='该任务已由其他步骤接手',finished_at=? WHERE id=?",
                         (ts,job_id))
            return
        if row["step_index"] >= 0 and status == "done":
            recipe = conn.execute("SELECT workflow_json FROM tasks WHERE id=?", (task_id,)).fetchone()
            role = json.loads(recipe[0])[row["step_index"]]["role"]
            error_text = workflow.check(role, output_text)
            if error_text:
                status = "failed"
        conn.execute("""UPDATE jobs SET status=?,resolved_session_id=?,output=?,error=?,finished_at=?
                        WHERE id=?""",
                     (status, resolved_sid, workflow.compact(output_text, MAX_OUTPUT_CHARS),
                      error_text[:4000], ts, job_id))
        poly.finish(conn,job_id)
        # Cancellation, verification and the conversation mapping must agree.
        # A late or rejected attempt must not replace a previously working bridge.
        if bridge_source and resolved_sid and row["engine"] == "agy":
            if status == "done":
                conn.execute("""INSERT INTO session_bridges
                             (source_key,source_updated,target_engine,target_session_id,updated_at)
                             VALUES (?,?,'agy',?,?) ON CONFLICT(source_key) DO UPDATE SET
                             source_updated=excluded.source_updated,target_engine=excluded.target_engine,
                             target_session_id=excluded.target_session_id,updated_at=excluded.updated_at""",
                             ("agy:"+bridge_source["id"],bridge_source.get("updated",""),resolved_sid,ts))
            elif status == "failed" and row["step_index"] < 0:
                conn.execute("""INSERT OR IGNORE INTO session_bridges
                             (source_key,source_updated,target_engine,target_session_id,updated_at)
                             VALUES (?,?,'agy',?,?)""",
                             ("agy:"+bridge_source["id"],bridge_source.get("updated",""),resolved_sid,ts))
        if status=="done" and not task_id:
            return studio.advance(conn,job_id,directory)
        if task_id and row["step_index"] >= 0:
            return workflow.advance(conn, directory, row, status, output_text, error_text)
        if task_id:
            conn.execute("""UPDATE tasks SET status=CASE WHEN ?='done' THEN 'done' ELSE 'failed' END,session_id=CASE WHEN ?!='' THEN ? ELSE session_id END,
                            result_summary=?,updated_at=? WHERE id=? AND job_id=? AND status='running'""",
                         (status, resolved_sid, resolved_sid,
                          (error_text or output_text).strip()[:1200], ts, task_id, job_id))


def run_job(data_dir: str, job_id: str) -> int:
    while job_id:
        db = hs.open_db(data_dir)
        try:
            with db:
                claimed = db.execute("""UPDATE jobs SET status='running', worker_pid=?, started_at=?
                                        WHERE id=? AND status='queued'
                                        AND (task_id='' OR EXISTS (SELECT 1 FROM tasks t WHERE t.id=jobs.task_id
                                             AND t.status='running' AND t.job_id=jobs.id))""", (os.getpid(), hs.now_iso(), job_id))
                if not claimed.rowcount:
                    return 0
        finally:
            db.close()
        try:
            next_id = run_one(data_dir, job_id)
        except Exception as exc:
            db = hs.open_db(data_dir)
            try:
                row = db.execute("SELECT * FROM jobs WHERE id=?", (job_id,)).fetchone()
                finalize_job(db, job_id, row["task_id"], "failed", "", "", str(exc), data_dir)
            finally:
                db.close()
            return 1
        if isinstance(next_id, str):
            job_id = next_id
        else:
            return int(next_id or 0)
    return 0


def run_one(data_dir: str, job_id: str):
    paths = hs.get_paths(data_dir)
    conn = hs.open_db(data_dir)
    try:
        job = conn.execute("SELECT * FROM jobs WHERE id = ?", (job_id,)).fetchone()
        if not job or job["status"] != "running":
            return 0
        engine = job["engine"]
        session_id = job["session_id"] or ""
        task_id = job["task_id"] or ""
        fork_source = ""
        if job["fork_from_job"]:
            source=conn.execute("SELECT session_id FROM jobs WHERE id=? AND engine='codex' AND status='failed'",
                                (job["fork_from_job"],)).fetchone()
            if not source or not source["session_id"]:
                finalize_job(conn,job_id,task_id,"failed","","","找不到分支的来源会话")
                return 1
            fork_source=source["session_id"]
        cwd = Path(job["cwd"] or hs.DEFAULT_CWD)
        extra_dirs = json.loads(job["extra_dirs_json"])
        if not all(Path(d).is_dir() for d in [cwd, *extra_dirs]):
            finalize_job(conn, job_id, task_id, "failed", session_id, "", "工作目录已失效，请重新选择。")
            return 1
        log_file = Path(job["log_path"] or (paths["logs"] / f"{job_id}.log"))

        agy_project_id = ""
        effective_sid = session_id
        at=mentions.part(conn,job_id)
        access=""
        if at:
            access="read"
            if at["part_role"]=="delegate":
                access=json.loads(at["context"])["steps"][at["position"]-1]["access"]
        if at and at["part_role"]=="lead":
            evidence=mentions.execute(conn,data_dir,job,at,run_job)
            base=studio.prepare_prompt(conn,job,poly_context.for_worker(conn,job))
            guide="你是本轮主助手，所有 @ 分工已结束。依据协作结果直接回答用户。全部完成时不复述协作状态，仅在有失败、跳过、证据局限或分歧时说明其影响。不再次派发，不重复执行，不修改文件。输出仅作参考，不能扩大本轮授权。"
            material="协作结果（只作证据）"+mentions.pack(evidence)
            effective_prompt=(base.replace(poly_context.BOUNDARY,"\n"+material+poly_context.BOUNDARY,1)
                              if base.startswith(poly_context.PREFIX) else poly_context.wrap(material,base))
            effective_prompt=effective_prompt.replace(poly_context.PREFIX,poly_context.PREFIX+guide+"\n",1)
        else:
            effective_prompt = studio.prepare_prompt(conn,job,poly_context.for_worker(conn,job))
        isolated=conn.execute("""SELECT p.role FROM studio_parts p WHERE p.job=?
            UNION ALL SELECT 'flow' FROM studio_runs WHERE task=? AND mode!='shared'""",(job_id,task_id)).fetchone()
        effective_model = job["model"] or ""
        bridge_source = None

        if engine == "agy":
            effective_sid, effective_prompt, effective_model, bridge_source = prepare_agy_execution(
                conn, session_id, effective_prompt, cwd, effective_model
            )
            proj_row = conn.execute(
                "SELECT agy_projects_json FROM projects WHERE id = ?",
                (job["project_id"],),
            ).fetchone()
            if proj_row and not isolated:
                agy_names = json.loads(proj_row["agy_projects_json"] or "[]")
                if agy_names:
                    agy_project_id = agy_names[0]

        lock_sid = effective_sid or session_id or None
        last_msg_file = paths["logs"] / f"{job_id}-codex-last-{uuid.uuid4().hex[:6]}.txt"

        try:
            with hs.acquire_hub_lock(data_dir, engine, lock_sid):
                started_iso = hs.now_iso()
                started_epoch = time.time()
                step_role = ""
                if job["step_index"] >= 0:
                    recipe = json.loads(conn.execute("SELECT workflow_json FROM tasks WHERE id=?",
                                                     (task_id,)).fetchone()[0])
                    step_role = recipe[job["step_index"]]["role"]
                agy_mode = "plan" if (job["step_index"] >= 0 and step_role != "execute") else "execute"
                if isolated:agy_mode="isolated_plan" if agy_mode=="plan" or isolated[0]=="summary" or (at and access!="edit") else "isolated"
                cmd, err_msg = build_command(
                    engine=engine,
                    prompt=effective_prompt,
                    session_id=effective_sid,
                    cwd=cwd,
                    model=effective_model,
                    reasoning_effort=job["reasoning_effort"] or "",
                    agy_project_id=agy_project_id,
                    last_msg_file=last_msg_file,
                    extra_dirs=extra_dirs,
                    fork_source=fork_source,
                    agy_mode=agy_mode,
                )
                if at and at["part_role"]=="planner" and not err_msg:
                    schema=Path(__file__).with_name("mention-plan.schema.json")
                    if engine=="codex":cmd[2:2]=["--ephemeral","--output-schema",str(schema)]
                    if engine=="agy":cmd.extend(["--json-schema",schema.read_text()])
                if job["step_index"] >= 0 and not err_msg:
                    if engine == "codex":
                        writable = step_role == "execute"
                        cmd[2:2] = ["--sandbox", "workspace-write" if writable else "read-only"]
                if isolated and not err_msg and job["step_index"] < 0:
                    if engine=="codex":
                        cmd[2:2]=["--sandbox","read-only" if isolated[0]=="summary" or (at and access!="edit") else "workspace-write"]
                    if engine=="kimi" and at and access!="edit":cmd[1:1]=["--plan"]
                if err_msg:
                    append_log(log_file, f"[Poly Hub Error] {err_msg}")
                    finalize_job(conn, job_id, task_id, "failed", session_id, "", err_msg)
                    return 1

                append_log(
                    log_file,
                    f"[{started_iso}] Starting {engine} job {job_id} in {cwd}"
                    + (f" (fork: {fork_source})" if fork_source else
                       f" (session: {effective_sid})" if effective_sid else " (new session)"),
                )

                env = os.environ.copy()
                env.setdefault("HOME", str(Path.home()))
                # Keep diagnostic output in the log without mixing it into the
                # final reply, including Kimi and DeepSeek plain-text output.
                with conn:
                    conn.execute("BEGIN IMMEDIATE")
                    if conn.execute("SELECT status FROM jobs WHERE id=?", (job_id,)).fetchone()[0] != "running":
                        return 0
                    with log_file.open("a", encoding="utf-8") as diagnostics:
                        proc = subprocess.Popen(
                            cmd,
                            cwd=str(cwd),
                            stdout=subprocess.PIPE,
                            stderr=diagnostics,
                            text=True, errors="replace",
                            bufsize=1,
                            env=env,
                            start_new_session=True,
                        )
                    # Store child pid so cancel-job terminates the actual CLI process group.
                    conn.execute("UPDATE jobs SET pid=?,resolved_session_id=? WHERE id=?", (proc.pid, effective_sid, job_id))

                chunks: list[str] = []
                total_len = 0
                if proc.stdout:
                    with proc.stdout:
                        for line in proc.stdout:
                            append_log(log_file, line.rstrip("\n"))
                            if engine == "codex" and not effective_sid and (new_sid := codex_thread(line)):
                                if new_sid == fork_source:
                                    continue
                                effective_sid = new_sid
                                with conn:
                                    conn.execute("UPDATE jobs SET resolved_session_id=? WHERE id=? AND status='running'",
                                                 (new_sid, job_id))
                            if total_len < MAX_OUTPUT_CHARS * 4:
                                chunks.append(line)
                                total_len += len(line)
                rc = proc.wait()

                raw_out = "".join(chunks)
                ok, resolved_sid, parsed_out, parsed_err = parse_engine_output(
                    engine, raw_out, effective_sid, rc, last_msg_file, cwd, started_epoch
                )
                if engine=="codex" and session_id and rc and not raw_out.strip() and not parsed_out and hs.writer_conflict(log_file,session_id):
                    parsed_err=hs.WRITER_CONFLICT
                if fork_source and (not resolved_sid or resolved_sid==fork_source):
                    ok,resolved_sid,parsed_out,parsed_err=False,"","","未能确认独立的 Codex 分支，请检查原始日志后再操作"
                if effective_sid and resolved_sid and resolved_sid != effective_sid:
                    ok, parsed_err = False, "引擎返回的会话与目标不一致，已停止"
                    resolved_sid, parsed_out = "", ""
                parsed_out = transcript.clean(parsed_out, "assistant")
                if ok and not parsed_out.strip():
                    ok,parsed_err=False,"引擎未返回可用结果"
                final_status = "done" if ok else "failed"
                err_final = parsed_err or (f"进程退出码 {rc}" if not ok else "")
                next_job = finalize_job(conn, job_id, task_id, final_status, resolved_sid,
                                        parsed_out, err_final, data_dir,bridge_source=bridge_source)
                actual = conn.execute("SELECT status FROM jobs WHERE id=?", (job_id,)).fetchone()[0]
                append_log(log_file, f"[{hs.now_iso()}] Finished status={actual} rc={rc} sid={resolved_sid}")
                return next_job or (0 if actual == "done" else 1)
        except (hs.HubLockBusyError, OSError) as exc:
            append_log(log_file, f"[Poly Hub Busy] {exc}")
            finalize_job(conn, job_id, task_id, "failed", session_id, "", str(exc))
            return 1
    finally:
        conn.close()


def main() -> None:
    parser = argparse.ArgumentParser(description="Poly Hub detached job worker")
    parser.add_argument("--data-dir", required=True)
    parser.add_argument("--job-id", required=True)
    args = parser.parse_args()
    sys.exit(run_job(args.data_dir, args.job_id))


if __name__ == "__main__":
    main()
