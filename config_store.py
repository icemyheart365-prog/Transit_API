"""config.json 的读写，以及 OOBE（安装向导）状态闸门。

``OOBE_status`` 是一个整数：
- 正整数 N：安装向导正在进行第 N 步（断线后从这一步重新开始）；
- ``0``：安装已完成。

``transit_shell.py`` 启动时检查它：不是 0 就拦住，除非带了 ``-F`` / ``--force``。

写入时只更新指定的键，其他键（比如 ``api_key``）原样保留。文件含密钥，
写入用临时文件再替换，避免写到一半断电或崩溃把原文件弄坏。
"""

import json
import os
import tempfile

from transitcore import CONFIG_PATH

STATUS_KEY = "OOBE_status"
OOBE_DONE = 0


class ConfigError(Exception):
    """config.json 存在但无法解析。消息里不包含文件内容，以免泄露 key。"""


class OobeGateError(Exception):
    def __init__(self, status):
        super().__init__(f"OOBE_status = {status}")
        self.status = status  # None 表示键不存在（或值不合法）


def read_config(path=CONFIG_PATH):
    """读取整个 config.json 为 dict；文件不存在时返回空 dict。"""
    try:
        text = path.read_text(encoding="utf-8")
    except FileNotFoundError:
        return {}
    except OSError:
        raise ConfigError(f"Could not read {path.name}") from None
    try:
        data = json.loads(text)
    except ValueError:
        raise ConfigError(f"{path.name} is not valid JSON") from None
    if not isinstance(data, dict):
        raise ConfigError(f"The top level of {path.name} must be a JSON object")
    return data


def oobe_status(data):
    """从已读取的配置中取出 OOBE_status；不是非负整数（含布尔值）时返回 None。"""
    value = data.get(STATUS_KEY)
    if isinstance(value, bool) or not isinstance(value, int) or value < 0:
        return None
    return value


def read_oobe_status(path=CONFIG_PATH):
    try:
        return oobe_status(read_config(path))
    except ConfigError:
        return None


def read_api_key(path=CONFIG_PATH):
    """返回已保存的 api_key（去掉首尾空白）；不存在或为空时返回 None。"""
    try:
        value = read_config(path).get("api_key")
    except ConfigError:
        return None
    if isinstance(value, str) and value.strip():
        return value.strip()
    return None


def check_oobe_gate(force=False, path=CONFIG_PATH):
    """安装未完成且没有 force 时抛出 OobeGateError。"""
    if force:
        return
    status = read_oobe_status(path)
    if status != OOBE_DONE:
        raise OobeGateError(status)


def write_config(updates, path=CONFIG_PATH):
    """合并写入 updates 到 config.json，保留其他已有的键。"""
    data = read_config(path)
    data.update(updates)
    text = json.dumps(data, ensure_ascii=False, indent=2) + "\n"
    # mkstemp 创建的文件权限是 0600（仅本人可读写），替换后 config.json 也是这个权限
    fd, tmp_name = tempfile.mkstemp(dir=path.parent, prefix=".config-", suffix=".tmp")
    try:
        with os.fdopen(fd, "w", encoding="utf-8") as f:
            f.write(text)
        os.replace(tmp_name, path)
    except BaseException:
        try:
            os.unlink(tmp_name)
        except OSError:
            pass
        raise


# ---------- 语言登记表：config.json 里的 "i18n": {"en_ca": 1, "zh_cn": 1} ----------

I18N_KEY = "i18n"


def register_languages(languages, path=CONFIG_PATH):
    """把还没登记的语言以启用（1）加进 config.json 的 i18n，已有的值一律不改。

    返回完整登记表（按登记的先后顺序）。config.json 读不出来时不写入，只返回默认登记。
    """
    try:
        data = read_config(path)
    except ConfigError:
        return {lang: 1 for lang in languages}
    registry = data.get(I18N_KEY)
    registry = dict(registry) if isinstance(registry, dict) else {}
    added = False
    for lang in languages:
        if lang not in registry:
            registry[lang] = 1
            added = True
    if added:
        write_config({I18N_KEY: registry}, path)
    return registry

