"""Capabilities of the installed CLI entrypoints."""
from __future__ import annotations

import json
from pathlib import Path
import re
import subprocess
import time
import uuid

from hub_store import ar

LEVELS = ("none", "minimal", "low", "medium", "high", "xhigh", "max", "ultra", "persistent")


def codex_catalog():
    visible = {}
    for name in ("models_cache.json", "models_cache.codex_work_desktop.json"):
        try:
            rows = json.loads((ar.CODEX_STATE_DB.parent / name).read_text())["models"]
            models = []
            for row in rows:
                if row.get("visibility") != "list" or row.get("supported_in_api") is False:
                    continue
                levels = [l["effort"] for l in row.get("supported_reasoning_levels", []) if l.get("effort") in LEVELS]
                default = row.get("default_reasoning_level")
                if row["slug"] == ar.CODEX_DEFAULT_MODEL and ar.CODEX_DEFAULT_REASONING_EFFORT in levels:
                    default = ar.CODEX_DEFAULT_REASONING_EFFORT
                models.append(dict(id=row["slug"], name=row.get("display_name") or row["slug"],
                                   levels=levels, default=default if default in levels else next(iter(levels), "")))
            for model in models:visible.setdefault(model["id"],model)
        except (OSError, ValueError, KeyError, TypeError, AttributeError):
            continue
    if visible:return dict(models=list(visible.values()))
    return dict(models=[], note="未读到 Codex 模型列表，将使用默认配置")


def kimi_catalog():
    # The macOS system Python is 3.9. Read only the alias, label and default fields.
    try:
        text = (ar.KIMI_HOME / "config.toml").read_text()
    except OSError:
        return dict(models=[], note="未读到 Kimi 模型配置")
    models, current, default = [], None, ""
    for line in text.splitlines():
        line = line.strip()
        if line.startswith("["):
            section = re.fullmatch(r"""\[models\.(?:"([^"]+)"|'([^']+)'|([\w-]+))\]\s*(?:#.*)?""", line)
            current = None
            if section:
                alias = next(x for x in section.groups() if x)
                current = dict(id=alias, name=alias, levels=[])
                models.append(current)
        field = re.match(r"""^(display_name|default_model)\s*=\s*["']([^"']+)["']""", line)
        if field:
            if field[1] == "default_model":
                default = field[2]
            elif current is not None:
                current["name"] = field[2]
    return dict(models=models, default=default)


def parse_agy(text):
    # "agy models" exposes concrete variant IDs. Don't assign an effort to a
    # standalone model (e.g. Orchestrator), or invent a missing combination.
    groups = {}
    for line in text.splitlines():
        match = re.fullmatch(r"([a-zA-Z0-9][\w./:-]*)\s+(.+)", line.strip())
        if not match:
            continue
        model, name = match.groups()
        base, _, level = model.rpartition("-")
        if level in LEVELS and re.search(rf"\({level}\)$", name, re.I):
            item = groups.setdefault(base, dict(id=base, name=name.rsplit(" (", 1)[0], levels=[],
                                                variants={}, default=level))
            item["variants"][level] = model
            item["levels"] = [l for l in LEVELS if l in item["variants"]]
        else:
            groups[model] = dict(id=model, name=name, levels=[])
    return list(groups.values())


def agy_catalog(directory, refresh=False):
    cache = Path(directory) / "agy-models.json"
    try:
        saved = json.loads(cache.read_text())
        if not saved.get("models") or not isinstance(saved["models"], list):
            saved = None
    except (OSError, ValueError, TypeError, AttributeError):
        saved = None
    if refresh and (not saved or time.time() - saved["time"] > 600):
        executable = ar.find_bin("agy", ar.AGY_BIN_CANDIDATES)
        if executable:
            try:
                result = subprocess.run([executable, "models"], capture_output=True,
                                        text=True, timeout=10, check=True, stdin=subprocess.DEVNULL)
                models = parse_agy(result.stdout)
                if models:
                    live = dict(models=models, time=time.time())
                    tmp = cache.with_suffix("." + uuid.uuid4().hex)
                    tmp.write_text(json.dumps(live, ensure_ascii=False))
                    tmp.replace(cache)
                    return live
            except (OSError, ValueError, subprocess.SubprocessError):
                pass
    if saved:
        if time.time() - saved["time"] > 600:
            saved["note"] = "模型列表来自上次同步"
        return saved
    return dict(models=[], note="未读取到 Antigravity 模型，将使用客户端默认配置")


def catalog(engine, directory, refresh=False):
    if engine == "codex":
        return codex_catalog()
    if engine == "kimi":
        return kimi_catalog()
    if engine == "agy":
        return agy_catalog(directory, refresh)
    return dict(models=[])


def validate(engine, directory, model, effort):
    if not model and not effort:
        return
    if engine=="deepseek" or engine=="kimi" and effort:
        raise ValueError("当前助手不支持在此处覆盖模型或推理强度，请使用 Poly Hub 默认设置")
    if not re.fullmatch(r"[\w./:@+~-]{1,200}",model or "") or model.startswith("-"):
        raise ValueError("模型标识无效")
    if effort and effort not in LEVELS:raise ValueError("推理强度标识无效")
    def matches(items):
        for item in items:
            variants=item.get("variants",{})
            if model in variants.values():
                return not effort or variants.get(effort)==model
            if not variants and item["id"]==model:
                return not effort or effort in item["levels"] or engine=="agy" and effort in ("none","low","medium","high","xhigh","max")
        return False
    if matches(catalog(engine,directory)["models"]):return
    if engine=="agy" and matches(catalog(engine,directory,True)["models"]):return
    # CLI remains authoritative for configured models not in a cached picker.
    if engine=="codex" and not effort:return
    raise ValueError("当前助手未确认到这组模型和推理强度，请刷新后使用 Poly Hub 默认设置。")


def folders(values, *, check=True):
    result = []
    for value in values:
        if not value or not value.strip():
            continue
        path = Path(value.strip()).expanduser()
        if not path.is_absolute() or "\0" in str(path):
            raise ValueError("请选择文件夹或输入绝对路径")
        if check and not path.is_dir():
            raise ValueError(f"工作目录不存在或无法访问：{path}")
        if str(path) not in result:
            result.append(str(path))
    return result
