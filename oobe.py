#!/usr/bin/env python3
"""Winnipeg Transit 安装向导（OOBE）—— ``python3 oobe.py``。

断点续传：``config.json`` 里的 ``OOBE_status`` 记录正在进行的阶段编号（1..5）。
每个阶段开始前先把它写入磁盘，所以断网、Ctrl+C、pip 失败之后再次运行，
会从那一步重新开始，而不是从头走。全部完成后写入整数 ``0``，
``transit_shell.py`` 的闸门才会放行。

阶段：
  1. 检查 Python 版本、目录是否可写，并测试与 API 地址的连接
  2. ``pip install -r requirements.txt``（需要用户确认）
  3. 校验 ``api_key``：真的请求一次 API，拒绝（401/403）就反复要求重新输入；
     输入时用 ``getpass`` 隐藏，屏幕上什么都不显示
  4. 在 ``config.json`` 里写入嵌套对象 ``Policies -> admin -> DisableExit / DisableMemorandum``，
     值模拟注册表 DWORD：``0``（0x00000000，不启用，默认）或 ``1``（0x00000001，启用）
  5. 把 ``OOBE_status`` 设为整数 ``0``，询问是否直接启动 ``transit_shell.py``
"""

import getpass
import importlib.util
import os
import subprocess
import sys

import requests

import config_store
import terminal
import transit_shell
import ui_common as ui
from translator import Translator
import audit
import policies
from transitcore import BASE_URL, CONFIG_PATH, is_invalid_key_reply

BASE_DIR = CONFIG_PATH.parent
APPLY_URL = "https://api.winnipegtransit.com/"
MIN_PYTHON = (3, 10)
# 策略是 config.json 里的嵌套对象（类似注册表的 键/子键），不是磁盘上的文件夹
STAGE_COUNT = 5
HTTP_TIMEOUT = 15
# 与 requirements.txt 对应的导入名（requests、rich）
REQUIRED_MODULES = ("requests", "rich")


class KeyCheckError(Exception):
    """无法判断 key 是否有效（网络问题、服务端异常等）。消息里不包含 key。"""


# ---------- 阶段 1：环境与连接 ----------


def stage_environment(t, base_dir=BASE_DIR):
    current = sys.version_info[:3]
    if current[:2] < MIN_PYTHON:
        print(t("env_python_old", required=".".join(map(str, MIN_PYTHON)),
                version=".".join(map(str, current))))
        return False
    if not os.access(base_dir, os.W_OK):
        print(t("env_not_writable", path=base_dir))
        return False
    # 这里请求的是不带 key 的地址，只关心服务端能不能回应。
    # 没带 key 时服务端的回复（HTTP 500 + "Invalid API Key"）本身就说明已经连通，
    # 所以这种回复算握手成功；其它 5xx 或网络错误才算失败。
    try:
        resp = requests.get(BASE_URL + "statuses.json", timeout=HTTP_TIMEOUT, allow_redirects=False)
    except requests.RequestException as exc:
        print(t("env_handshake_failed", error=type(exc).__name__))
        return False
    expected_reply = is_invalid_key_reply(resp.status_code, resp.text)
    if resp.status_code >= 500 and not expected_reply:
        print(t("env_handshake_failed", error=f"HTTP {resp.status_code}"))
        return False
    print(t("env_handshake_ok", code=resp.status_code))
    return True


# ---------- 阶段 2：依赖 ----------


def missing_modules():
    return [name for name in REQUIRED_MODULES if importlib.util.find_spec(name) is None]


def stage_dependencies(t, base_dir=BASE_DIR):
    # 已经能导入就不再 pip：系统 Python（如 Ubuntu 26.04）可能禁止直接 pip install，
    # 而依赖是用 apt 或别的方式装好的情况很常见。
    missing = missing_modules()
    if not missing:
        print(t("deps_present", modules=", ".join(REQUIRED_MODULES)))
        return True
    if not ui.confirm(t("pip_confirm"), default=False, invalid_message=t("invalid_input")):
        print(t("pip_declined"))
        return False
    requirements = base_dir / "requirements.txt"
    result = subprocess.run([sys.executable, "-m", "pip", "install", "-r", str(requirements)])
    if result.returncode != 0:
        print(t("pip_failed", code=result.returncode))
        print(t("pip_hint_venv"))
        return False
    return True


# ---------- 阶段 3：API key ----------


def looks_like_key(key):
    return bool(key) and not any(c.isspace() for c in key)


def check_api_key(key):
    """用这个 key 真的请求一次 API。返回 True（有效）或 False（被拒绝）。

    注意：key 放在 URL 参数里，所以异常一律换成不含 URL 的 KeyCheckError，
    不能让 requests 的原始异常消息（里面有完整 URL）漏到屏幕上。
    """
    try:
        resp = requests.get(
            BASE_URL + "statuses.json",
            params={"api-key": key},
            timeout=HTTP_TIMEOUT,
            allow_redirects=False,
        )
    except requests.RequestException as exc:
        raise KeyCheckError(f"network:{type(exc).__name__}") from None
    audit.log_api_call("statuses.json", {}, resp.status_code, resp.text, key)
    if resp.status_code == 200:
        return True
    if is_invalid_key_reply(resp.status_code, resp.text):
        return False
    raise KeyCheckError(f"HTTP {resp.status_code}")


def stage_api_key(t, config_path=CONFIG_PATH, read_secret=getpass.getpass):
    stored = config_store.read_api_key(config_path)
    if stored and looks_like_key(stored):
        # 已保存的 key 有效：直接确认，不弹输入框，也不重复写文件
        try:
            if check_api_key(stored):
                print(t("key_verified"))
                return True
        except KeyCheckError as exc:
            print(t("key_check_failed", reason=str(exc)))
            return False
        print(t("key_stored_invalid"))

    print(t("key_intro"))
    print(t("key_apply", url=APPLY_URL))
    print(t("key_hidden_notice"))
    while True:
        key = (read_secret(t("key_prompt")) or "").strip()
        if not looks_like_key(key):
            print(t("key_format"))
            continue
        try:
            accepted = check_api_key(key)
        except KeyCheckError as exc:
            print(t("key_check_failed", reason=str(exc)))
            return False
        if accepted:
            config_store.write_config({"api_key": key}, config_path)
            print(t("key_saved"))
            return True
        print(t("key_rejected"))


# ---------- 阶段 4：策略开关 ----------


def stage_policies(t, config_path=CONFIG_PATH):
    data = config_store.read_config(config_path)
    pol = policies.policies_of(data)
    # 补齐默认值（EnableLog、DisableExit、DisableMemorandum 都是 0），不覆盖已有的值
    policies.apply_defaults(pol)
    config_store.write_config({policies.ROOT: pol}, config_path)
    print(t("policies_done"))
    return True


# ---------- 主流程 ----------


def build_stages(t, base_dir, config_path):
    return {
        1: lambda: stage_environment(t, base_dir),
        2: lambda: stage_dependencies(t, base_dir),
        3: lambda: stage_api_key(t, config_path),
        4: lambda: stage_policies(t, config_path),
        5: lambda: True,  # 阶段 5 只剩写入 0，由 run() 完成
    }


def run(t, config_path=CONFIG_PATH, base_dir=BASE_DIR):
    status = config_store.read_oobe_status(config_path)
    if status == config_store.OOBE_DONE:
        print(t("already_done"))
    else:
        # 没有记录或记录不合法时从第 1 步开始
        start = status if status is not None and 1 <= status <= STAGE_COUNT else 1
        if start > 1:
            print(t("resume", step=start))
        stages = build_stages(t, base_dir, config_path)
        for n in range(start, STAGE_COUNT + 1):
            # 先落盘再执行：中途断掉，下次就从这一步重来
            config_store.write_config({config_store.STATUS_KEY: n}, config_path)
            print()
            print(t("step_header", n=n, total=STAGE_COUNT, title=t(f"step_title_{n}")))
            if not stages[n]():
                print(t("failed", step=n))
                return 1
        config_store.write_config({config_store.STATUS_KEY: config_store.OOBE_DONE}, config_path)
        print()
        print(t("done"))

    if ui.confirm(t("launch_confirm"), default=False, invalid_message=t("invalid_input")):
        subprocess.run([sys.executable, str(base_dir / "transit_shell.py")])
    return 0


def main():
    terminal.init_terminal()  # 每个交互式脚本开头只判断一次操作系统
    lang = transit_shell.select_language()
    t = Translator(lang)
    print(t("oobe_title"))
    try:
        return run(t)
    except config_store.ConfigError:
        print(t("oobe_config_broken"))
        return 1
    except (EOFError, KeyboardInterrupt):
        print()
        print(t("interrupted"))
        return 130


if __name__ == "__main__":
    sys.exit(main())
