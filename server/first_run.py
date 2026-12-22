"""First launch and additive import. Choices are shared by local hosts only."""
from __future__ import annotations

from concurrent.futures import ThreadPoolExecutor
import hashlib
import json
import os
from pathlib import Path
import subprocess

KEY = "setup.v1"
ENGINES = ("codex", "agy", "kimi", "deepseek")


def preferences(conn):
    row = conn.execute("SELECT value FROM meta WHERE key=?", (KEY,)).fetchone()
    if row is None:
        # Existing v4 databases, including custom taxonomies, retain their native view.
        return {"revision": -1}
    return json.loads(row[0])


def summary(conn):
    state = preferences(conn)
    return {"revision": state["revision"], "lead": state.get("lead", "")}


def login_state(spec):
    # Do not launch an assistant, read tokens, or return auth command output.
    if not spec.get("available"):
        return "missing"
    key = spec["id"]
    args = {"codex": ["login", "status"], "agy": ["login", "--status"]}.get(key)
    if not args:
        return "unknown"
    try:
        path = Path(spec["bin"])
        if not path.is_absolute() or "/../" in str(path):
            return "unknown"
        exe = path.resolve(strict=True)
        info = exe.stat()
        if info.st_uid not in (0, os.getuid()) or info.st_mode & 0o022:
            return "unknown"
        result = subprocess.run([str(path), *args], stdin=subprocess.DEVNULL, cwd=str(Path.home()),
                                stdout=subprocess.PIPE, stderr=subprocess.STDOUT, timeout=3)
        if result.returncode == 0:
            return "signed"
        msg = result.stdout[:4096].lower()
        if result.returncode == 1 and (b"not logged in" in msg or b"not signed in" in msg
                                      or b"unauthenticated" in msg or b"not authenticated" in msg or (key == "agy" and not msg.strip())):
            return "login"
    except (OSError, RuntimeError, subprocess.SubprocessError):
        pass
    return "unknown"


def discover(bridge):
    specs = bridge.probe_engines()
    with ThreadPoolExecutor(max_workers=2) as pool:
        states = list(pool.map(login_state, (specs[key] for key in ENGINES)))
    return dict(zip(ENGINES, states))


def directory(bridge, item):
    # Do not import a multi-root session via a single approved folder.
    roots = bridge.normalize_session_cwds(item)
    if len(roots) != 1 or not Path(roots[0]).is_absolute():
        return ""
    try:
        p = Path(roots[0]).resolve(strict=True)
        if p.parent == p or p == Path.home().resolve() or bridge.is_noise_dir(str(p)):
            return ""
        return str(p)
    except (ValueError, OSError, RuntimeError):
        return ""


def own_sessions(conn):
    keys = set()
    for engine, sid, resolved in conn.execute(
            "SELECT engine,session_id,resolved_session_id FROM jobs WHERE session_id!='' OR resolved_session_id!=''"):
        keys.update((engine, ref) for ref in (sid, resolved) if ref)
    return keys


def permitted(bridge, state, own, item):
    if state["revision"] < 0 or (item["engine"], item["id"]) in own:
        return True
    folder = directory(bridge, item)
    if item["engine"] not in state.get("imports", {}).get(folder, []):
        return False
    # Use the same canonical name for session classification as for import.
    item["cwd"] = folder
    return True


def project_options(bridge, engines):
    sessions, errors = bridge.fetch_all_sessions(bridge.SESSION_WINDOW, selected=engines)
    choices = {}
    for item in sessions:
        folder = directory(bridge, item)
        if folder:
            choices.setdefault(folder, set()).add((item["engine"], item["id"]))
    rows = []
    for folder, keys in choices.items():
        rows.append(dict(id=hashlib.sha256(folder.encode()).hexdigest(), cwd=folder,
                         name=Path(folder).name, count=len(keys), engines=sorted({e for e, _ in keys})))
    return sorted(rows, key=lambda x: (-x["count"], x["cwd"])), sorted(errors)


def handle(bridge, conn, data):
    action = data["action"]
    if action == "detect":
        return dict(ok=True, **summary(conn), states=discover(bridge))
    state = preferences(conn)
    selected = list(dict.fromkeys(data.get("engines", [])))
    if set(selected) - set(ENGINES) or state["revision"] != data.get("revision"):
        raise ValueError("其他窗口已更新设置，请重新读取")
    if action == "preview":
        if not selected:
            raise ValueError("请先选择助手")
        rows, failed = project_options(bridge, selected)
        return dict(ok=True, projects=rows, failed=failed)
    if action != "finish":
        raise ValueError("未知操作")
    wanted = set(data.get("projects", []))
    lead = data.get("lead", "")
    if lead and lead not in selected:
        raise ValueError("请选择已勾选的主助手")
    # A blank start performs no discovery. Revalidate submitted IDs against the
    # current local indexes. Never accept a filesystem path from the view.
    rows = project_options(bridge, selected)[0] if wanted else []
    chosen = [r for r in rows if r["id"] in wanted]
    if len(chosen) != len(wanted):
        raise ValueError("项目目录已变化，请返回后重新读取")
    with conn:
        conn.execute("BEGIN IMMEDIATE")
        if preferences(conn) != state:
            raise ValueError("其他窗口已更新设置，请重新读取")
        existing = bridge.load_projects(conn, include_hidden=True)
        known = {os.path.realpath(c) for p in existing for c in p["cwds"] if c}
        names = {p["name"] for p in existing}
        parent = next((p["id"] for p in existing if p["kind"] == "group" and not p["hidden"]), "")
        imports = state.setdefault("imports", {})
        added = []
        for row in chosen:
            cwd = row["cwd"]
            imports[cwd] = sorted(set(imports.get(cwd, [])) | set(row["engines"]))
            if cwd in known:
                continue
            name = row["name"]
            n = 1
            while name in names:
                n += 1
                name = row["name"] + " · " + str(n)
            names.add(name)
            response = bridge.cmd_upsert_project(conn, dict(name=name, cwds=[cwd], kind="project",
                                                             parent_id=parent), commit=False)
            if not response["ok"]:
                raise ValueError(response["error"])
            added.append(response["project"]["id"])
        # Legacy full access stays unchanged. Reopening the wizard is additive.
        if state["revision"] >= 0:
            state["revision"] += 1
        if lead:
            state["lead"] = lead
        conn.execute("INSERT OR REPLACE INTO meta(key,value) VALUES(?,?)", (KEY, json.dumps(state)))
    return dict(ok=True, added=added, **summary(conn))
