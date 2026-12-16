#!/usr/bin/env python3
"""Winnipeg Transit 公交查询工具 —— 交互式菜单入口。

骨架参考了 PyDeepseek 的 ``translator.py`` / ``ui/common.py``（JSON 翻译表 +
不掺语言的输入协议），"按任意键继续" / 清屏 / 兜底报错的写法参考了草稿
``School_Printer_Calculator-i18n.py``。数据获取和业务逻辑一律调用
``transitcore``，这个文件只管“问什么、怎么显示”。

和那份草稿不同的地方，供以后维护时留意：
- 没有照抄里面的人机验证彩蛋——对一个查公交的工具没有意义。
- 退出除了 Ctrl+D 触发 EOFError，菜单里也有明确的 "0. 退出" 选项，两条路都会
  弹出确认，不必非得靠 EOF 这个不直观的手段。
- ``TransitError`` 的消息目前仍是中文写死在 transitcore 里（早于这次改造）；
  英文界面下这类报错也会原样显示中文，这是已知的限制，这次没有一并解决。
"""

import argparse
import sys
from pathlib import Path

from rich.console import Console
from rich.table import Table
from rich.text import Text

import audit
import config_store
import policies
import terminal
import transitcore as core
import ui_common as ui
from transitcore import CONFIG_PATH
from render_common import badge, stops_table
import translator
from translator import DEFAULT_LANG, SUPPORTED_LANGS, Translator

console = Console(markup=False, highlight=False)

# 在主菜单输入这串数字进入管理员界面（不显示在菜单里）
ADMIN_CODE = "91781367"
ADMIN_SCRIPT = Path(__file__).resolve().parent / "admin.py"


# ---------- 输入小工具（协议和 ui_common 一样，只是知道怎么翻译提示语）----------


def ask_text(t, key, allow_empty=False):
    while True:
        value = input(t(key)).strip()
        if value or allow_empty:
            return value
        console.print(t("input_empty"))


def ask_int(t, key, default=None):
    """必填整数；default 给了就允许直接回车。"""
    while True:
        raw = input(t(key)).strip()
        if not raw:
            if default is not None:
                return default
            console.print(t("input_empty"))
            continue
        try:
            return int(raw)
        except ValueError:
            console.print(t("invalid_input"))


def ask_validated(t, key, parser):
    """必填，用 parser 校验（校验失败抛 ValueError 就重新问）。"""
    while True:
        raw = input(t(key)).strip()
        if not raw:
            console.print(t("input_empty"))
            continue
        try:
            return parser(raw)
        except ValueError:
            console.print(t("invalid_input"))


def ask_optional_validated(t, key, parser):
    """选填，直接回车返回 None。"""
    while True:
        raw = input(t(key)).strip()
        if not raw:
            return None
        try:
            return parser(raw)
        except ValueError:
            console.print(t("invalid_input"))


# ---------- 渲染 ----------


def render_stops(t, stops):
    if not stops:
        console.print(t("no_stops_found"))
        return
    headers = {"number": t("col_stop_number"), "name": t("col_stop_name"), "distance": t("col_distance")}
    console.print(stops_table(headers, stops, lambda d: t("distance_metres", value=f"{float(d):.0f}")))


def status_display(t, kind):
    name = kind[0]
    if name == "late":
        return t("status_late", minutes=kind[1]), "yellow"
    if name == "early":
        return t("status_early", minutes=kind[1]), "cyan"
    if name == "ontime":
        return t("status_ontime"), "green"
    if name == "scheduled":
        return t("status_scheduled"), "dim"
    return t("status_cancelled"), "bold red"


def wait_display(t, kind):
    name = kind[0]
    if name == "overdue":
        return t("wait_overdue")
    if name == "arriving":
        return t("wait_arriving")
    if name == "minutes":
        return t("wait_minutes", minutes=kind[1])
    return t("wait_hours", hours=kind[1], minutes=kind[2])


def print_location_note(t, query, note):
    if not note:
        return
    name, others = note
    console.print(t("location_matched", query=query, name=name), style="dim")
    if others:
        console.print(t("location_others", names=", ".join(others)), style="dim")


def place_text(t, stop):
    """站点有 key 就带上编号；没有站点（比如行程的起点/终点）就只说"目的地"。"""
    if stop:
        return t("place_with_key", name=stop["name"], key=stop["key"])
    return t("seg_destination")


def render_plan_segments(t, segments):
    for seg in core.plan_segments(segments):
        start, end = f"{seg['start']:%H:%M}", f"{seg['end']:%H:%M}"
        if seg["type"] == "ride":
            line = t("seg_ride", start=start, end=end, route=seg["route"].get("number", "?"), to=seg["variant_name"] or "?")
            alight = seg.get("alight_stop")
            if alight:
                line += t("seg_ride_alight", place=place_text(t, alight))
        elif seg["type"] == "transfer":
            if seg["same_stop"]:
                line = t("seg_transfer_same", start=start, end=end)
            else:
                line = t("seg_transfer", start=start, end=end, place=place_text(t, seg["to_stop"]))
        else:
            line = t("seg_walk", start=start, end=end, place=place_text(t, seg["to_stop"]))
        yield line


# ---------- 各项功能 ----------


def feature_next(client, t):
    stop = ask_int(t, "prompt_stop_number")
    route = ask_text(t, "prompt_route_filter", allow_empty=True) or None
    start = ask_optional_validated(t, "prompt_start_time", core.parse_time_input)
    end = ask_optional_validated(t, "prompt_end_time", core.parse_time_input)
    stop_info, now, rows = core.next_departures(client, stop, route=route, start=start, end=end)
    console.print(
        t("next_header", name=stop_info["name"], number=stop_info["number"], time=f"{now:%Y-%m-%d %H:%M}"),
        style="bold",
    )
    if not rows:
        console.print(t("no_departures"))
        return
    table = Table()
    for key in ("col_route", "col_to", "col_scheduled", "col_estimated", "col_wait", "col_status", "col_facilities"):
        table.add_column(t(key))
    for r in rows[:15]:
        bus = r["bus"]
        facilities = " ".join(
            t(label) for api_key, label in (("bike-rack", "facility_bike_rack"), ("wifi", "facility_wifi"))
            if core.is_true(bus.get(api_key))
        )
        status_str, style = status_display(t, core.status_kind(r))
        wait_str = t("dash") if r["cancelled"] else wait_display(t, core.wait_kind(r["when"], now))
        table.add_row(
            badge(r["route"]),
            r["to"],
            f"{r['scheduled']:%H:%M}" if r["scheduled"] else "-",
            f"{r['estimated']:%H:%M}" if r["estimated"] else "-",
            wait_str,
            Text(status_str, style=style),
            facilities,
        )
    console.print(table)


def feature_stops(client, t):
    query = ask_text(t, "prompt_stop_query")
    render_stops(t, core.search_stops(client, query))


def feature_near(client, t):
    place = ask_text(t, "prompt_place")
    distance = ask_int(t, "prompt_distance", default=300)
    coords, note = core.resolve_point(client, place)
    print_location_note(t, place, note)
    render_stops(t, core.stops_near(client, coords[0], coords[1], distance))


def feature_routes(client, t):
    stop_text = ask_text(t, "prompt_filter_stop", allow_empty=True)
    stop = None
    if stop_text:
        try:
            stop = int(stop_text)
        except ValueError:
            console.print(t("invalid_input"))
            return
    routes = core.routes_at(client, stop=stop)
    if not routes:
        console.print(t("no_routes_found"))
        return
    table = Table()
    table.add_column(t("col_route_number"))
    table.add_column(t("col_route_name"))
    for r in routes:
        table.add_row(badge(r), str(r.get("name", "")))
    console.print(table)


def feature_route_detail(client, t):
    number = ask_text(t, "prompt_route_number")
    route = core.route_detail(client, number)
    console.print(badge(route), str(route.get("name", "")))
    with_stops = ui.confirm(t("ask_show_stops"), invalid_message=t("invalid_input"))
    for variant, stops in core.route_variants(client, route, with_stops=with_stops):
        console.print()
        console.print(t("variant_header", name=variant["name"], key=variant["key"]), style="bold")
        if with_stops:
            render_stops(t, stops)


def feature_plan(client, t):
    origin = ask_text(t, "prompt_origin")
    destination = ask_text(t, "prompt_destination")
    date = ask_optional_validated(t, "prompt_date", core.parse_date_input)

    def _invalid():
        console.print(t("invalid_input"))

    mode = ui.ask_choice(t("prompt_time_mode"), {"a": "A", "b": "B", "": None}, on_invalid=_invalid)
    depart = ask_validated(t, "prompt_depart_time", core.parse_clock_input) if mode == "A" else None
    arrive = ask_validated(t, "prompt_arrive_time", core.parse_clock_input) if mode == "B" else None

    plans, day, origin_note, destination_note = core.plan_trip(
        client, origin, destination, date=date, depart=depart, arrive=arrive
    )
    print_location_note(t, origin, origin_note)
    print_location_note(t, destination, destination_note)
    if not plans:
        console.print(t("no_plans_found"))
        return
    for i, plan in enumerate(plans[:3], 1):
        times, dur = plan["times"], plan["times"].get("durations", {})
        console.print()
        console.print(
            t(
                "plan_header",
                index=i,
                start=f"{core.parse_time(times['start']):%H:%M}",
                end=f"{core.parse_time(times['end']):%H:%M}",
                total=dur.get("total", "?"),
                riding=dur.get("riding", 0),
                walking=dur.get("walking", 0),
                waiting=dur.get("waiting", 0),
            ),
            style="bold",
        )
        warning = core.plan_time_warning(times, day, depart, arrive)
        if warning:
            name, value = warning
            key = "plan_warning_early_departure" if name == "early_departure" else "plan_warning_late_arrival"
            console.print(t(key, time=value), style="yellow")
        for line in render_plan_segments(t, plan["segments"]):
            console.print(line, soft_wrap=True)


def feature_alerts(client, t):
    limit = ask_int(t, "prompt_alert_limit", default=10)
    alerts = core.list_alerts(client, limit=limit)
    if not alerts:
        console.print(t("no_alerts"))
        return
    show_full = ui.confirm(t("ask_show_full"), invalid_message=t("invalid_input"))
    for a in alerts:
        console.print()
        console.print(t("alert_header", priority=a["priority"], title=a["title"]), style="bold yellow")
        console.print(t("alert_updated", time=a["updated-at"].replace("T", " ")), style="dim")
        if show_full:
            console.print(a.get("body", "").strip())


def feature_status(client, t):
    for s in core.list_statuses(client):
        console.print(t("status_line", name=s["name"], value=s["value"], message=s.get("message") or s.get("description", "")))


FEATURES = {
    "1": feature_next,
    "2": feature_stops,
    "3": feature_near,
    "4": feature_routes,
    "5": feature_route_detail,
    "6": feature_plan,
    "7": feature_alerts,
    "8": feature_status,
}


# ---------- 语言 / 菜单 / 兜底 ----------


def select_language(current_lang=None, config_path=CONFIG_PATH):
    """语言选择页：标题和提示符硬编码英文；语言列表来自 config.json 的 i18n 登记表。

    进入时先把 i18n/ 里还没登记的语言以启用（1）登记进 config.json，已有的值不动。
    """
    registry = config_store.register_languages(SUPPORTED_LANGS, config_path)
    langs = translator.enabled_languages(registry)
    console.print("Please select a language:")
    for i, lang in enumerate(langs, 1):
        console.print(f"{i}. {translator.language_name(lang)}")
    while True:
        try:
            raw = input("> ").strip()
        except (EOFError, KeyboardInterrupt):
            print()
            return current_lang or DEFAULT_LANG
        if raw.isdecimal() and 1 <= int(raw) <= len(langs):
            return langs[int(raw) - 1]
        console.print("Invalid choice, please try again.")


def print_menu(t):
    console.print(t("app_title"), style="bold")
    console.print()
    console.print(t("menu_header"))
    for key in (
        "menu_next", "menu_stops", "menu_near", "menu_routes", "menu_route_detail",
        "menu_plan", "menu_alerts", "menu_status", "menu_language", "menu_exit",
    ):
        console.print(t(key))


def report_error(t, error):
    """脚本出问题时不弹 traceback，而是提示联系管理员，并说明具体是哪种错误。"""
    console.print()
    console.print("The script may have run into a problem. Please contact your system administrator.")
    console.print(f"Error: {type(error).__name__}: {error}")
    ui.safe_pause(t("press_any_key"))


def exit_disabled(config_path=None):
    """Policies/DisableExit 为 1 时，菜单的 0 和 Ctrl+D 退出被禁用。配置读不出来时按未禁用处理。"""
    try:
        data = config_store.read_config(config_path or CONFIG_PATH)
    except config_store.ConfigError:
        return False
    return policies.is_on(data, policies.DISABLE_EXIT_PATH)


def handle_eof(t):
    """Ctrl+D（EOF）：和菜单的 0 一样受 DisableExit 控制。"""
    if exit_disabled():
        console.print()
        console.print(t("exit_disabled"))
        if not sys.stdin.isatty():
            # 非交互输入（管道、已关闭的 stdin）没有办法继续按键，否则会无限循环
            sys.exit(0)
        ui.safe_pause(t("press_any_key_spaced"))
        return
    confirm_exit(t)


def confirm_exit(t):
    terminal.clear_screen()
    try:
        confirmed = ui.confirm("Are you sure you want to exit? [y/N] ", invalid_message=t("exit_invalid"))
    except EOFError:
        # 已经在问"确定要退出吗"的时候再触发一次 EOF：当作确认退出。
        console.print("Thank you for using this tool. Goodbye.")
        sys.exit(0)
    if confirmed:
        console.print("Thank you for using this tool. Goodbye.")
        sys.exit(0)


def parse_args(argv=None):
    p = argparse.ArgumentParser(description="Winnipeg Transit interactive menu")
    p.add_argument(
        "-F", "--force", action="store_true",
        help="skip the setup-wizard (OOBE) check and start directly",
    )
    return p.parse_args(argv)


def main(argv=None):
    args = parse_args(argv)
    terminal.init_terminal()  # 每个交互式脚本开头只判断一次操作系统
    lang = select_language()
    t = Translator(lang)
    try:
        config_store.check_oobe_gate(force=args.force)
    except config_store.OobeGateError as e:
        status = "missing" if e.status is None else e.status
        console.print(t("gate_blocked", status=status), style="bold red")
        return 1
    except config_store.ConfigError:
        console.print(t("oobe_config_broken"), style="bold red")
        return 1

    try:
        client = core.TransitClient(core.load_api_key(), on_response=audit.log_api_call)
    except core.TransitError as e:
        console.print(str(e), style="bold red")
        return 1

    while True:
        try:
            try:
                terminal.clear_screen()
                print_menu(t)
                choice = input(t("menu_prompt")).strip().casefold()
                if choice == ADMIN_CODE:
                    # 进入独立的管理员脚本，本脚本随之退出
                    return terminal.run_child([sys.executable, str(ADMIN_SCRIPT)])
                if choice == "l":
                    t = Translator(select_language(t.lang))
                    continue
                if choice == "0":
                    if exit_disabled():
                        console.print(t("exit_disabled"))
                        ui.safe_pause(t("press_any_key_spaced"))
                        continue
                    confirm_exit(t)
                    continue
                feature = FEATURES.get(choice)
                if feature is None:
                    console.print(t("invalid_choice"))
                    ui.safe_pause(t("press_any_key"))
                    continue
                feature(client, t)
                ui.safe_pause(t("press_any_key"))
            except EOFError:
                handle_eof(t)
            except KeyboardInterrupt:
                console.print()
            except core.TransitError as e:
                console.print()
                console.print(str(e), style="bold red")
                ui.safe_pause(t("press_any_key"))
        except Exception as e:  # noqa: BLE001 - 兜底：不让一次意外异常直接杀掉整个会话
            report_error(t, e)


if __name__ == "__main__":
    sys.exit(main() or 0)
