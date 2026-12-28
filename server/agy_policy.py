"""Resolve the desktop preset for an individual Antigravity launch.

Never edit either set of native preferences. An explicit Turbo choice and
a workspace that follows desktop settings are distinct grants.
"""
from __future__ import annotations

import functools
import hashlib
import json
import os
from pathlib import Path
import stat
import time
from urllib.parse import unquote, urlparse

import live_input

# Antigravity's CLI flag and ACP permission behavior were re-verified on 1.6.4.
# Keep this explicit until a future release has gone through the same smoke
# test. A newer unverified binary must not silently receive full access.
TURBO_VERSIONS = {"1.6.1", "1.6.2", "1.6.4"}
TURBO = "AGENT_PERMISSION_PRESET_TURBO"
SWITCH = "--dangerously-skip-permissions"
FOLLOW = "跟随桌面极速"
CLI = "使用命令行权限"
CONFLICT = "命令行有独立的审批或沙箱规则"
PROJECT = "项目有独立的权限限制"
# A legacy workspace choice does not extend to additional directories.
EXTRA_DIRS = "附加目录需按命令行权限处理"
# A project entry with no registered workspace is incomplete metadata. It is
# not evidence that the Harness native permission was downgraded.
PROJECT_UNMAPPED = "Antigravity 项目映射不完整"
UNKNOWN = "无法核实 Antigravity 权限"
OFF = "桌面端未启用极速"


def _json(path):
    # Read only regular, owner-controlled settings, never workspace content.
    s = path.lstat()
    if (not stat.S_ISREG(s.st_mode) or s.st_size > 2**21 or
            s.st_uid != os.getuid() or s.st_mode & 0o022):
        raise ValueError("untrusted settings")
    def unique(pairs):
        result = dict(pairs)
        if len(pairs) != len(result):
            raise ValueError("ambiguous settings")
        return result
    result = json.loads(path.read_text(encoding="utf-8"), object_pairs_hook=unique)
    if not isinstance(result, dict):
        raise ValueError("unsupported settings")
    return result


def _restrictions(rules):
    if not isinstance(rules, dict) or set(rules) - {"allow", "ask", "deny"}:
        return True
    if any(not isinstance(items, list) or not all(isinstance(x, str) for x in items)
           for items in rules.values()):
        return True
    return bool(rules.get("ask") or rules.get("deny"))


def _desktop(settings):
    if settings.get("permissionPreset") != TURBO:
        return OFF
    if (settings.get("enableTerminalSandbox") is not False or
            settings.get("autoExecutionPolicy") not in (None, "CASCADE_COMMANDS_AUTO_EXECUTION_EAGER") or
            settings.get("nonWorkspaceFileAccessPolicy") not in (None, "AGENT_SETTING_POLICY_ALLOW") or
            _restrictions(settings.get("globalPermissionGrants", {}))):
        return "桌面端有额外的审批或沙箱规则"
    return ""


def _cli(settings):
    if (settings.get("toolPermission", "always-proceed") != "always-proceed" or
            settings.get("agentMode") not in (None, "auto") or
            settings.get("sandbox") not in (None, False) or
            _restrictions(settings.get("permissions", {}))):
        return CONFLICT
    # Treat unfamiliar permission settings as stricter, not as consent.
    for key in settings:
        if key not in {"toolPermission", "agentMode", "sandbox", "permissions"} and any(
                marker in key.lower() for marker in ("permission","sandbox","approv","ask","deny","policy","security")):
            return CONFLICT
    return ""


def _path(uri):
    link = urlparse(uri)
    if link.scheme != "file" or link.netloc not in ("", "localhost") or not link.path.startswith("/"):
        raise ValueError("unknown workspace")
    return Path(unquote(link.path, errors="strict")).resolve()


class Native:
    """One immutable read per dashboard or dispatch. No config is sent to the UI."""
    def __init__(self):
        self.reason = UNKNOWN
        self.limits = set()
        self.projects = {}
        self.cli_auto = None
        base = Path.home()/".gemini"
        try:
            try:
                cli = _json(base/"antigravity-cli"/"settings.json")
            except FileNotFoundError:
                cli = {}
            self.cli_auto = cli.get("toolPermission") == "always-proceed"
            config = base/"config"
            settings = _json(config/"config.json")["userSettings"]
            reason = _desktop(settings) or _cli(cli)
            if reason:
                self.reason = reason
                return
            folder = config/"projects"
            if folder.is_symlink():
                return
            for path in folder.iterdir() if folder.exists() else ():
                if path.suffix != ".json":
                    continue
                p = _json(path)
                ident = p["id"]
                if not ident or ident in self.projects:
                    return
                locations = [_path(x["folderUri"]) for x in p.get("projectResources", {}).get("resources", [])
                             if "folderUri" in x]
                grants = p.get("permissionGrants", {})
                prefs = p.get("settings", {})
                blocked = (bool(set(grants) - {"permissionGrants","v2Migrated"}) or
                           _restrictions(grants.get("permissionGrants", {})) or
                           any(_ in p for _ in ("permissionPreset","permissions","permissionSettings")) or
                           any(token in key.lower() for key in prefs
                               for token in ("permission","sandbox","approv","policy","review","security")))
                if blocked:
                    self.limits.update(locations)
                self.projects[ident] = (locations, blocked)
            self.reason = ""
        except (AttributeError, KeyError, ValueError, TypeError, OSError, RuntimeError):
            self.reason = UNKNOWN

    def check(self, cwd, project="", extra_dirs=()):
        if self.reason:
            return self.reason
        if not cwd or not Path(cwd).is_absolute():
            return UNKNOWN
        path = Path(cwd).resolve()
        if any(p == path or p in path.parents or path in p.parents for p in self.limits):
            return PROJECT
        if project:
            locations, blocked = self.projects.get(project, ([], True))
            if blocked:
                return PROJECT
            if not locations:
                return PROJECT_UNMAPPED
            if path not in locations or not set(locations) <= {path, *extra_dirs}:
                return PROJECT
        return ""


def key(cwd):
    root = Path(cwd).resolve(strict=True)
    info = root.stat()
    # Replacing a workspace or swapping a symlink does not carry consent over.
    identity = json.dumps([str(root), info.st_dev, info.st_ino])
    return "agy-policy:v1:" + hashlib.sha256(identity.encode()).hexdigest()


def preference(db, cwd):
    row = db.execute("SELECT value FROM meta WHERE key=?", (key(cwd),)).fetchone()
    return row[0] if row and row[0] in ("follow", "cli") else ""


def remember(db, cwd, choice):
    if choice not in ("follow", "cli"):
        raise ValueError("无效的工作区授权")
    with db:
        db.execute("INSERT OR REPLACE INTO meta(key,value) VALUES(?,?)", (key(cwd), choice))


@functools.lru_cache(maxsize=4)
def _display_version(binary, identity):
    # Cache only a UI hint, invalidated on executable changes. Dispatch never
    # consults this cache to authorize a launch.
    return supported(binary)


def describe(db, projects, sessions):
    """Hints only. Workers resolve policy again after the queue drains."""
    native = Native()
    paths = {s.get("cwd") for s in sessions if s.get("engine") == "agy" or s.get("poly")}
    paths.update(d for p in projects for d in p.get("cwds", ()))
    workspaces = {}
    if not native.reason or db.execute("SELECT 1 FROM meta WHERE key GLOB 'agy-policy:v1:*' LIMIT 1").fetchone():
        for path in paths:
            if not path:
                continue
            try:
                reason = native.check(path)
                choice = preference(db, path)
                if reason or choice:
                    workspaces[path] = dict(reason=reason, choice=choice)
            except (OSError, ValueError, RuntimeError):
                workspaces[path] = dict(reason=UNKNOWN)
    reason = native.reason
    if not reason:
        from hub_store import ar
        try:
            exe = ar.find_bin("agy", ar.AGY_BIN_CANDIDATES)
            if exe:
                st = Path(exe).stat()
                if not _display_version(exe, (st.st_dev, st.st_ino, st.st_ctime_ns, st.st_size)):
                    reason = "当前 Antigravity 版本未验证极速权限"
        except (OSError, ValueError):
            reason = UNKNOWN
    return dict(reason=reason, workspaces=workspaces)


def ordinary(*, access, role, step, protected, workspace, agy_mode):
    # Internal planning and review must not acquire elevated permissions
    # from the workspace of their parent conversation.
    return (workspace == "shared" and agy_mode == "execute" and not protected
            and role not in ("planner", "lead", "summary") and
            access not in ("read", "context") and step in ("", "execute"))


def conflict(cmd, cwd, sid, extra_dirs, native, ar, *, explicit=False):
    if native.reason:
        return native.reason
    # Only inspect options after the positional prompt. Check the exact
    # directories used by both transports, including any resumed workspace.
    args = cmd[3:]
    if any(str(k).split("=",1)[0] in ("--sandbox","--mode","--json-schema") for k in args):
        return "隔离或规划任务保留原权限"
    try:
        if any(k.startswith(("--project=", "--conversation=", "--add-dir=")) for k in args):
            return UNKNOWN
        if args.count("--project") > 1 or args.count("--conversation") > 1:
            return UNKNOWN
        project = args[args.index("--project")+1] if "--project" in args else ""
        conversation = args[args.index("--conversation")+1] if "--conversation" in args else ""
        if ("--project" in args and not project) or conversation != sid:
            return UNKNOWN
        additions = [args[i+1] for i,k in enumerate(args) if k == "--add-dir"]
        if additions != list(extra_dirs):
            return EXTRA_DIRS
        for directory in (cwd, *extra_dirs):
            reason = native.check(directory)
            if reason or not Path(directory).is_dir():
                return reason or UNKNOWN
        primary = Path(cwd).resolve()
        extra = {Path(d).resolve() for d in extra_dirs}
        if sid:
            target, = (x for x in ar.find_session_by_ref(sid,"agy") if x["id"] == sid)
            roots = {Path(p).resolve() for p in target.get("workspace","").split(", ") if p}
            if (target.get("store") != "agy-cli" or target.get("busy") or
                    primary not in roots or not roots <= {primary, *extra}):
                return "续接会话的工作目录或状态与本次授权不一致"
            declared = target.get("project_id","")
            if declared and declared != "default-cli-project":
                if project and project != declared:
                    return PROJECT
                project = declared
        reason = native.check(cwd, project, extra)
        # Missing metadata on a known, unrestricted project is the only
        # exception. A different, missing or restricted project still fails.
        if reason and not (explicit and reason == PROJECT_UNMAPPED):
            return reason
        if extra_dirs and not explicit:
            return EXTRA_DIRS
        return ""
    except (AttributeError, IndexError, KeyError, OSError, TypeError, RuntimeError, ValueError):
        return UNKNOWN


def _workspace_choice(db, jid, cwd, identity):
    detail = (f"{cwd}\n仅对从这个工作目录发起的 Antigravity 普通任务生效。"
              "极速允许直接执行命令、联网和修改工作区内外的文件。"
              "桌面端退出极速或出现冲突规则时恢复命令行权限。可从权限菜单更改。")
    answer = live_input.ask(db, jid, "此工作区要跟随 Antigravity 的极速设置吗？",
                            detail, kind="ask", options=[CLI, FOLLOW], fixed=True)
    if answer not in (CLI, FOLLOW):
        raise ValueError("未确认工作区权限，本次未执行")
    if key(cwd) != identity:
        raise ValueError("目录已变化，请重新核对权限")
    choice = "follow" if answer == FOLLOW else "cli"
    live_input.check_stop(db, jid)
    remember(db, cwd, choice)
    return choice


def _choose_once(db, jid, cwd, identity, change):
    """Serialize initial consent, never the jobs themselves."""
    import hub_store as hs
    data_dir = Path(db.execute("PRAGMA database_list").fetchone()[2]).parent
    while True:
        live_input.check_stop(db, jid)
        try:
            with hs.acquire_hub_lock(data_dir, "agy-permission", identity):
                if key(cwd) != identity:
                    raise ValueError("工作目录已变化，请重新核对权限")
                choice = preference(db, cwd)
                if choice and not change:
                    return choice
                return _workspace_choice(db, jid, cwd, identity)
        except hs.HubLockBusyError:
            time.sleep(.18)


def resolve(db, job, cmd, cwd, sid, extra_dirs, ar, eligible, log):
    """Authorize one dispatch, never accepting a flag embedded in prompt text."""
    mode = job["permission_mode"]
    if not eligible or mode == "sandbox":
        if mode in ("turbo", "workspace"):
            raise ValueError("当前任务保留隔离或审核权限，不能启用极速")
        return False
    native = Native()
    if mode == "interactive":
        if native.cli_auto is not False:
            raise ValueError("命令行权限不明或已启用自动批准，无法保证按需审批，未发送")
        return False
    identity = key(cwd)
    current = preference(db, cwd)
    if current == "cli" and not mode:
        return False
    explicit = mode == "turbo"
    paths = tuple(extra_dirs)
    identities = tuple(key(d) for d in paths)
    reason = conflict(cmd, cwd, sid, paths, native, ar, explicit=explicit)
    if not reason and not supported(cmd[0]):
        reason = "当前 Antigravity 版本未验证极速权限"
    if reason:
        if mode == "workspace" and current == "follow":
            consent = live_input.ask(db, job["id"], "停止此工作区跟随桌面极速？",
                f"{cwd}\n{reason}。此后由 Antigravity 命令行处理权限。", scope="policy")
            if not consent or key(cwd) != identity:
                raise ValueError("未更改授权，未发送")
            remember(db, cwd, "cli")
            return False
        if mode:
            raise ValueError(reason + "，无法启用极速，未发送")
        if current == "follow" and native.cli_auto is not False:
            raise ValueError(reason + "，命令行可能自动批准操作，未发送。请核对命令行设置。")
        log(reason + "，使用命令行权限")
        return False
    if not explicit:
        if mode == "workspace" or not current:
            current = _choose_once(db, job["id"], cwd, identity, mode == "workspace")
        if current != "follow":
            return False
    live_input.check_stop(db, job["id"])
    log("本轮极速" if mode == "turbo" else "跟随桌面极速")

    def recheck(actual_cmd, actual_sid):
        live_input.check_stop(db, job["id"])
        if (key(cwd) != identity or tuple(extra_dirs) != paths or
                tuple(key(d) for d in paths) != identities or
                (not explicit and preference(db, cwd) != "follow")):
            raise ValueError("工作区或授权已变化，未发送")
        reason = conflict(actual_cmd, cwd, actual_sid, paths, Native(), ar, explicit=explicit)
        if not reason and not supported(actual_cmd[0]):
            reason = "当前 Antigravity 版本未验证极速权限"
        if reason:
            raise ValueError(reason + "，极速授权已失效，未发送")
    return recheck


def supported(binary):
    import subprocess
    try:
        exe = Path(binary)
        if not exe.is_absolute() or exe.name != "agy" or exe.stat().st_mode & 0o022:
            return False
        v = subprocess.run([str(exe), "--version"], cwd=Path.home(), stdin=subprocess.DEVNULL,
                           capture_output=True, text=True, check=True, timeout=3)
        return v.stdout.strip() in TURBO_VERSIONS
    except (OSError, subprocess.SubprocessError):
        return False
