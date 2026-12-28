"""Local metadata only. An explicit picker selection, never a parsed prompt, binds a skill."""
from __future__ import annotations
from hashlib import sha256
from pathlib import Path
import json
import os
import re
import stat

from hub_store import ar

PREFIX = {"codex": "$", "agy": "/", "kimi": "/skill:", "deepseek": "/"}
# Compatibility export for callers that patch the Codex skill root in tests or plugins.
CODEX_HOME = ar.CODEX_HOME
NAME = re.compile(r"[A-Za-z0-9\u3400-\u9fff][A-Za-z0-9_.\u3400-\u9fff-]{0,95}")
# Never advertise ambiguous host controls as invocable skills.
RESERVED = {"help", "clear", "exit", "quit", "new", "resume", "compact", "reset",
            "login", "logout", "model", "mcp", "plan", "permissions", "settings",
            "skills", "init", "undo", "delete", "reload", "config", "sandbox"}


def directories(engine, cwd):
    home = Path.home()
    shared = home / ".agents"
    kimi = Path(os.environ.get("KIMI_CODE_HOME") or ar.KIMI_HOME).expanduser()
    if engine == "deepseek":
        shared = Path(os.environ.get("DSH_AGENTS_HOME") or shared).expanduser()
    if cwd:
        here = Path(cwd).expanduser()
        if not here.is_absolute() or not here.is_dir():
            raise ValueError("工作目录不可用，请重新选择")
        here = here.resolve()
        roots = [here]
        for p in (here, *here.parents):
            if (p / ".git").exists() or (engine == "agy" and (p / ".jj").exists()):
                roots = [here, *here.parents][:len(here.parts)-len(p.parts)+1]
                break
        if engine in ("kimi", "deepseek"):
            yield roots[-1] / (".kimi-code" if engine == "kimi" else ".dsh") / "skills", "项目"
            roots = roots[-1:]
        for root in roots:
            yield root / ".agents/skills", "项目"
    if engine == "codex":
        yield shared / "skills", "个人"
        yield ar.CODEX_HOME / "skills", "个人"
        yield ar.CODEX_HOME / "skills/.system", "内置"
        yield Path("/etc/codex/skills"), "系统"
    elif engine == "agy":
        for key in ("config", "antigravity-cli", ""):
            yield home / ".gemini" / key / "skills", "个人"
        yield shared / "skills", "个人"
        yield from agy_plugins(home / ".gemini/config")
        yield home / ".gemini/antigravity-cli/builtin/skills", "内置"
    else:
        yield (kimi if engine == "kimi" else ar.DSH_HOME) / "skills", "个人"
        yield shared / "skills", "个人"


def read_header(path, config=False):
    # No symlink traversal at file open, no blocking on special files. Never
    # send a path, skill instructions, config or script to the web view.
    limit = 512*1024 if config else 16384
    with os.fdopen(os.open(path, os.O_RDONLY | os.O_NOFOLLOW | os.O_NONBLOCK), "rb") as f:
        if not stat.S_ISREG(os.fstat(f.fileno()).st_mode):
            return ""
        if config:
            return f.read(limit).decode("utf-8-sig")
        if f.readline(32).decode("utf-8-sig").strip() != "---":
            return ""
        lines = []
        while f.tell() < limit:
            line = f.readline(limit - f.tell())
            if not line:
                break
            if line.rstrip() in (b"---", b"..."):
                return b"".join(lines).decode("utf-8")
            lines.append(line)
    return ""


def agy_plugins(config):
    plugins = config / "plugins"
    if plugins.is_symlink() or not plugins.is_dir():
        return
    try:
        settings = config / "config.json"
        prefs = json.loads(read_header(settings, True)).get("plugins", {}) if settings.exists() else {}
        with os.scandir(plugins) as folders:
            for index, plugin in enumerate(folders):
                if index >= 128:
                    break
                if plugin.name.startswith(".") or not plugin.is_dir(follow_symlinks=False):
                    continue
                try:
                    folder = Path(plugin.path)
                    manifest = json.loads(read_header(folder / "plugin.json", True))
                    if prefs.get(plugin.name, {}).get("enabled", not manifest.get("disabled")) is True:
                        yield folder / "skills", "插件"
                except (OSError, ValueError, AttributeError):
                    continue
    except (OSError, ValueError, AttributeError):
        return


def disabled(engine):
    # Python 3.9 is still supported. Only read the documented array of tables.
    if engine not in ("codex", "kimi"):
        return set()
    home = ar.CODEX_HOME if engine == "codex" else Path(os.getenv("KIMI_CODE_HOME") or ar.KIMI_HOME)
    try:
        text = read_header(home.expanduser() / "config.toml", True)
    except (OSError, UnicodeError):
        return set()
    result = set()
    for block in re.findall(r"(?ms)^\s*\[\[skills\.config\]\]([^\[]*)", text):
        if re.search(r"(?m)^\s*enabled\s*=\s*false\b", block):
            for value in re.findall(r"""(?m)^\s*(?:path|name)\s*=\s*['"]([^'"\n]+)['"]""", block):
                result.add(os.path.expanduser(value))
    return result


def metadata(path, engine, scope, hidden):
    header = read_header(path)
    fields = {k.lower(): v.strip().strip("\"'") for k, v in
              re.findall(r"(?m)^([a-zA-Z-]+):[ \t]*([^\r\n]*)", header)}
    name = fields.get("name", "")
    if (not NAME.fullmatch(name) or name in hidden or str(path) in hidden or str(path.parent) in hidden
            or (engine in ("agy", "deepseek") and name.lower() in RESERVED)):
        return
    if (re.match(r"^(?:false|no|off|0)\b", fields.get("user-invocable", ""), re.I)
            or (engine == "agy" and re.match(r"^(?:true|yes|on|1)\b", fields.get("disable-slash-command", ""), re.I))):
        return
    desc = fields.get("description", "")
    if desc.startswith((">", "|")):
        block = re.search(r"(?m)^description:.*\n((?:[ \t][^\n]*\n)+)", header)
        desc = block[1] if block else ""
    desc = " ".join(desc.split())[:180]
    if not desc:
        return
    identity = sha256((engine+"\0"+str(path)+"\0"+header).encode()).hexdigest()
    return dict(name=name, description=desc, scope=scope, id=identity)


def catalog(engine, cwd=""):
    if engine not in PREFIX:
        raise ValueError("未知助手")
    hidden = disabled(engine)
    entries = {}
    seen = set()
    incomplete = False
    for root, scope in directories(engine, cwd):
        if root in seen:
            continue
        seen.add(root)
        # Project data is untrusted. Don't follow a linked .agents directory
        # or a linked skill into an unrelated project.
        if root.is_symlink() or root.parent.is_symlink():
            continue
        try:
            with os.scandir(root) as children:
                for i, child in enumerate(children):
                    if i >= 1024 or len(entries) >= 512:
                        incomplete = True
                        break
                    if child.name.startswith(".") or child.is_symlink():
                        continue
                    path = Path(child.path)
                    try:
                        if child.is_dir(follow_symlinks=False):
                            path /= "SKILL.md"
                        elif engine != "deepseek" or path.suffix != ".md":
                            continue
                        item = metadata(path, engine, scope, hidden)
                        if item:
                            entries.setdefault(item["name"], item)
                    except FileNotFoundError:
                        continue
                    except (OSError, UnicodeError):
                        incomplete = True
        except FileNotFoundError:
            continue
        except OSError:
            incomplete = True
    return dict(ok=True, items=sorted(entries.values(), key=lambda x: x["name"].casefold()), incomplete=incomplete)


def label(item):
    return "【技能 "+item["name"]+"】"


def validate(picks, engine, prompt, invited=None, marks=None, route=None):
    """The visible labels and explicit seat numbers must still agree after queue edits."""
    if picks is None or picks == []:
        return {}
    if not isinstance(picks, list) or len(picks) > 8:
        raise ValueError("技能选择无效")
    positions = [m.end() for m in marks.finditer(prompt) if m[1]] if invited else []
    result = {}
    for item in picks:
        if not isinstance(item, dict) or set(item) != {"seat","engine","name","id"}:
            raise ValueError("技能选择无效")
        seat = item["seat"]
        if (type(seat) is not int or seat in result or
                not isinstance(item["name"], str) or not NAME.fullmatch(item["name"]) or
                not isinstance(item["id"], str) or not re.fullmatch("[a-f0-9]{64}", item["id"])):
            raise ValueError("技能选择无效")
        if invited:
            if not 1 <= seat <= len(positions) or len(invited) != len(positions):
                raise ValueError("请为对应的 @ 助手重新选择技能")
            target, offset = invited[seat-1], positions[seat-1]
            tag = route.match(prompt, offset)
            if tag:
                offset = tag.end()
        else:
            if seat != 0:
                raise ValueError("技能所属助手已变化")
            target, offset = engine, 0
        if target != item["engine"] or not prompt.startswith(label(item), offset):
            raise ValueError("技能或助手已变化，请撤回并重新选择")
        result[seat] = item
    return result


def verify(picks, cwd):
    catalogs = {}
    for item in picks:
        engine = item["engine"]
        if engine not in catalogs:
            catalogs[engine] = {s["name"]:s["id"] for s in catalog(engine, cwd)["items"]}
        if catalogs[engine].get(item["name"]) != item["id"]:
            raise ValueError("技能 "+item["name"]+" 已变化或当前目录不可用，请重新选择")


def invoke(engine, item, text, cwd):
    if item["engine"] != engine:
        raise ValueError("技能所属助手已变化")
    verify([item], cwd)
    return (PREFIX[engine] + item["name"] + (" " + text if text else ""))
