#!/usr/bin/env python3
"""管理员界面（独立脚本）。

在 transit_shell.py 的菜单里输入 91781367 进入，主程序随之退出。

- 若顶层 ``admin`` 下还没有密码记录：要求创建一条（项名 + 密码）。
- 否则要求输入密码：任意一条密码记录匹配即可进入，每次登录（成功或失败）都写日志。
- 进入后可以：修改 Policies 下的开关、修改 admin 下的密码、查看登录日志、查看查询日志、新增密码。
"""

import getpass
import sys

import audit
import config_store
import policies
import terminal
import transit_shell
import ui_common as ui
from rich.console import Console
from translator import Translator
from transitcore import CONFIG_PATH

console = Console(markup=False, highlight=False)
ALLOWED_SWITCH_VALUES = {"0": 0, "1": 1}


def _load(config_path):
    """返回 (原始数据, 树)；树 = {"Policies": {...}, "admin": {...}}。"""
    data = config_store.read_config(config_path)
    return data, policies.tree_of(data)


def _save(tree, config_path):
    config_store.write_config(tree, config_path)


def _ask_new_password(t):
    while True:
        first = getpass.getpass(t("admin_new_password"))
        if not first:
            console.print(t("input_empty"))
            continue
        second = getpass.getpass(t("admin_repeat_password"))
        if first != second:
            console.print(t("admin_mismatch"))
            continue
        return first


def create_password(t, config_path=CONFIG_PATH):
    """新建一条密码记录，返回项名。"""
    _, tree = _load(config_path)
    policies.apply_defaults(tree[policies.ROOT])
    existing = set(tree[policies.ADMIN].keys())
    while True:
        name = input(t("admin_new_name")).strip()
        if policies.is_valid_entry_name(name, existing):
            break
        console.print(t("admin_name_invalid"))
    password = _ask_new_password(t)
    tree[policies.ADMIN][name] = policies.hash_password(password)
    _save(tree, config_path)
    audit.log_login(name, "password_created")
    console.print(t("admin_created", name=name))
    return name


def login(t, config_path=CONFIG_PATH):
    """反复要求输入密码，直到任意一条记录匹配。返回匹配到的项名。"""
    data, _ = _load(config_path)
    records = policies.password_records(data)
    while True:
        password = getpass.getpass(t("admin_login_prompt"))
        matched = next(
            (name for name, record in records.items() if policies.verify_password(password, record)),
            None,
        )
        if matched is not None:
            audit.log_login(matched, "login_ok")
            console.print(t("admin_login_ok", name=matched))
            return matched
        audit.log_login(None, "login_failed")
        console.print(t("admin_login_failed"))


def edit_policies(t, config_path=CONFIG_PATH):
    """列出并修改 Policies 下的开关和 admin 下的所有键。"""
    _, tree = _load(config_path)
    rows = policies.leaves(tree)
    console.print(t("admin_policy_header"))
    for path, value in rows:
        label = "/".join(path)
        shown = t("admin_hash_hidden") if isinstance(value, str) else str(value)
        console.print(f"  {label} = {shown}")
    key = input(t("admin_edit_prompt")).strip()
    if not key:
        return False  # 直接回车返回，不需要再按任意键
    path = tuple(part for part in key.split("/") if part)
    values = dict(rows)
    if path not in values:
        console.print(t("admin_key_unknown"))
        return

    if isinstance(values[path], str):
        # admin 下的字符串值：密码记录（或占位空值）
        choice = input(t("admin_password_prompt")).strip().casefold()
        if choice == "p":
            policies.set_value(tree, path, policies.hash_password(_ask_new_password(t)))
        elif choice == "d":
            policies.delete_value(tree, path)
        else:
            return False
    else:
        choice = input(t("admin_switch_prompt")).strip().casefold()
        if choice == "d":
            policies.delete_value(tree, path)
        elif choice in ALLOWED_SWITCH_VALUES:
            policies.set_value(tree, path, ALLOWED_SWITCH_VALUES[choice])
        else:
            console.print(t("admin_value_invalid"))
            return
    _save(tree, config_path)
    console.print(t("admin_saved"))
    return True


def show_log(t, log_name, empty_note=None):
    lines = audit.read_tail(log_name)
    if empty_note:
        console.print(empty_note)
    if not lines:
        console.print(t("admin_log_empty"))
        return
    for line in lines:
        console.print(line)


def admin_menu(t, config_path=CONFIG_PATH):
    while True:
        try:
            if _admin_menu_step(t, config_path):
                return
        except KeyboardInterrupt:
            # 与主菜单一致：Ctrl+C 不退出，只是回到菜单
            console.print()


def _admin_menu_step(t, config_path):
    """显示一次菜单并执行一个选项。返回 True 表示退出管理员界面。"""
    console.print()
    for key in ("admin_menu_policies", "admin_menu_login_log", "admin_menu_query_log",
                "admin_menu_add_password", "admin_menu_exit"):
        console.print(t(key))
    choice = input(t("menu_prompt")).strip()
    if choice == "1":
        if edit_policies(t, config_path) is False:
            return False  # 用户已取消，直接回到菜单
    elif choice == "2":
        show_log(t, audit.LOGIN_LOG_NAME)
    elif choice == "3":
        note = None if audit.query_logging_enabled(config_path) else t("admin_query_log_off")
        show_log(t, audit.API_LOG_NAME, empty_note=note)
    elif choice == "4":
        create_password(t, config_path)
    elif choice == "0":
        console.print(t("admin_bye"))
        return True
    else:
        console.print(t("invalid_choice"))
        return False
    ui.safe_pause(t("press_any_key"))
    return False


def main(config_path=CONFIG_PATH):
    terminal.init_terminal()
    lang = transit_shell.select_language()
    t = Translator(lang)
    try:
        data = config_store.read_config(config_path)
    except config_store.ConfigError:
        console.print(t("oobe_config_broken"))
        return 1
    console.print(t("admin_title"), style="bold")
    try:
        if not policies.password_records(data):
            console.print(t("admin_no_password"))
            create_password(t, config_path)
        else:
            login(t, config_path)
        admin_menu(t, config_path)
    except (EOFError, KeyboardInterrupt):
        console.print()
        return 130
    return 0


if __name__ == "__main__":
    sys.exit(main())
