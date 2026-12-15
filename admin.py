#!/usr/bin/env python3
"""管理员界面（独立脚本）。

在 transit_shell.py 的菜单里输入 91781367 进入，主程序随之退出。

- 若 ``Policies/admin/`` 下还没有密码记录：要求创建一条（项名 + 密码）。
- 否则要求输入密码：任意一条密码记录匹配即可进入，每次登录（成功或失败）都写日志。
- 进入后可以：修改 Policies 下的所有键、查看登录日志、查看查询日志、新增密码。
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
    data = config_store.read_config(config_path)
    return data, policies.policies_of(data)


def _save(policies_dict, config_path):
    config_store.write_config({policies.ROOT: policies_dict}, config_path)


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
    data, pol = _load(config_path)
    policies.apply_defaults(pol)
    existing = policies.password_records(data).keys() | set(pol.get(policies.ADMIN, {}).keys())
    while True:
        name = input(t("admin_new_name")).strip()
        if policies.is_valid_entry_name(name, existing):
            break
        console.print(t("admin_name_invalid"))
    password = _ask_new_password(t)
    pol[policies.ADMIN][name] = policies.hash_password(password)
    _save(pol, config_path)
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
    """列出并修改 Policies 下的任意叶子键。"""
    _, pol = _load(config_path)
    rows = policies.leaves(pol)
    console.print(t("admin_policy_header"))
    for path, value in rows:
        label = "/".join(path)
        if isinstance(value, str):
            shown = t("admin_hash_hidden")
        else:
            shown = str(value)
        console.print(f"  {label} = {shown}")
    key = input(t("admin_edit_prompt")).strip()
    if not key:
        return
    path = tuple(part for part in key.split("/") if part)
    values = dict(rows)
    if path not in values:
        console.print(t("admin_key_unknown"))
        return

    current = values[path]
    if isinstance(current, str):
        choice = input(t("admin_password_prompt")).strip().casefold()
        if choice == "p":
            pol = _load(config_path)[1]
            pol[path[0]][path[1]] = policies.hash_password(_ask_new_password(t))
        elif choice == "d":
            pol = _load(config_path)[1]
            policies.delete_value(pol, path)
        else:
            return
    else:
        choice = input(t("admin_switch_prompt")).strip().casefold()
        pol = _load(config_path)[1]
        if choice == "d":
            policies.delete_value(pol, path)
        elif choice in ALLOWED_SWITCH_VALUES:
            policies.set_value(pol, path, ALLOWED_SWITCH_VALUES[choice])
        else:
            console.print(t("admin_value_invalid"))
            return
    _save(pol, config_path)
    console.print(t("admin_saved"))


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
        console.print()
        for key in ("admin_menu_policies", "admin_menu_login_log", "admin_menu_query_log",
                    "admin_menu_add_password", "admin_menu_exit"):
            console.print(t(key))
        choice = input(t("menu_prompt")).strip()
        if choice == "1":
            edit_policies(t, config_path)
        elif choice == "2":
            show_log(t, audit.LOGIN_LOG_NAME)
        elif choice == "3":
            note = None if audit.query_logging_enabled(config_path) else t("admin_query_log_off")
            show_log(t, audit.API_LOG_NAME, empty_note=note)
        elif choice == "4":
            create_password(t, config_path)
        elif choice == "0":
            console.print(t("admin_bye"))
            return
        else:
            console.print(t("invalid_choice"))
            continue
        ui.safe_pause(t("press_any_key"))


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
