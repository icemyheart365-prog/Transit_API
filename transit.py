#!/usr/bin/env python3
"""Winnipeg Transit 公交查询工具 —— 命令行入口（``transit.py <命令> ...``）。

数据获取和解析都在 transitcore 里，这个文件只负责：解析命令行参数、调用
transitcore、把结果渲染成中文的 rich 表格。想要菜单式交互，用 transit_shell.py。
"""

import argparse
import re
import sys
from urllib.parse import quote

from rich.console import Console
from rich.table import Table
from rich.text import Text

import audit
import transitcore as core
from render_common import badge, stops_table
from transitcore import TransitClient, TransitError, load_api_key

# 数据来自外部，关闭 markup，避免名称里的方括号被当成样式
console = Console(markup=False, highlight=False)


# ---------- argparse 的类型校验（把 core 的 ValueError 转成 ArgumentTypeError）----------


def time_arg(value):
    try:
        return core.parse_time_input(value)
    except ValueError as e:
        raise argparse.ArgumentTypeError(str(e)) from None


def clock_arg(value):
    try:
        return core.parse_clock_input(value)
    except ValueError as e:
        raise argparse.ArgumentTypeError(str(e)) from None


def date_arg(value):
    try:
        return core.parse_date_input(value)
    except ValueError as e:
        raise argparse.ArgumentTypeError(str(e)) from None


def positive_int(value):
    try:
        return core.parse_positive_int(value)
    except ValueError as e:
        raise argparse.ArgumentTypeError(str(e)) from None


# ---------- 渲染（中文，固定文案，和改造前的输出保持一致）----------


def status_text(row):
    kind = core.status_kind(row)
    name = kind[0]
    if name == "cancelled":
        return Text("已取消", style="bold red")
    if name == "scheduled":
        return Text("按时刻表", style="dim")
    if name == "late":
        return Text(f"晚 {kind[1]} 分", style="yellow")
    if name == "early":
        return Text(f"早 {kind[1]} 分", style="cyan")
    return Text("准点", style="green")


def wait_text(when, now):
    kind = core.wait_kind(when, now)
    name = kind[0]
    if name == "overdue":
        return "已过"
    if name == "arriving":
        return "即将到站"
    if name == "minutes":
        return f"{kind[1]} 分钟"
    return f"{kind[1]} 时 {kind[2]} 分"


def time_warning(times, day, depart, arrive):
    kind = core.plan_time_warning(times, day, depart, arrive)
    if kind is None:
        return None
    name, value = kind
    return f"需要在 {value} 之前出发" if name == "early_departure" else f"晚于 {value} 到达"


def print_location_note(query, note):
    if not note:
        return
    name, others = note
    console.print(f"“{query}” → {name}", style="dim")
    if others:
        console.print(f"  其他匹配：{'；'.join(others)}", style="dim")


def print_stops(stops):
    if not stops:
        console.print("没有找到站点。")
        return
    headers = {"number": "站点号", "name": "名称", "distance": "距离"}
    console.print(stops_table(headers, stops, lambda d: f"{float(d):.0f} 米"))


def plan_lines(segments):
    for seg in core.plan_segments(segments):
        line = Text(f"  {seg['start']:%H:%M}–{seg['end']:%H:%M}  ")
        stop = seg["to_stop"]
        where = f"{stop['name']}（{stop['key']}）" if stop else "目的地"
        if seg["type"] == "ride":
            line.append("乘坐 ").append_text(badge(seg["route"]))
            line.append(f" 开往 {seg['variant_name'] or '?'}")
            alight = seg.get("alight_stop")
            if alight:
                line.append(f"，在 {alight['name']}（{alight['key']}）下车")
        elif seg["type"] == "transfer":
            line.append("原地换乘" if seg["same_stop"] else f"换乘：步行至 {where}")
        else:
            line.append(f"步行至 {where}")
        yield line


# ---------- 子命令 ----------


def cmd_stops(client, args):
    print_stops(core.search_stops(client, " ".join(args.query)))


def cmd_near(client, args):
    text = " ".join(args.place)
    coords, note = core.resolve_point(client, text)
    print_location_note(text, note)
    print_stops(core.stops_near(client, coords[0], coords[1], args.distance))


def cmd_next(client, args):
    stop_info, now, rows = core.next_departures(
        client, args.stop, route=args.route, start=args.start, end=args.end
    )
    console.print(
        f"{stop_info['name']}（{stop_info['number']}）  查询时间 {now:%Y-%m-%d %H:%M}",
        style="bold",
    )
    if not rows:
        console.print("该时段没有班次。")
        return
    table = Table()
    for name in ("线路", "开往", "时刻表", "预计", "等待", "状态", "设施"):
        table.add_column(name)
    for r in rows[: args.limit]:
        bus = r["bus"]
        extras = [n for k, n in (("bike-rack", "自行车架"), ("wifi", "WiFi")) if core.is_true(bus.get(k))]
        table.add_row(
            badge(r["route"]),
            r["to"],
            f"{r['scheduled']:%H:%M}" if r["scheduled"] else "-",
            f"{r['estimated']:%H:%M}" if r["estimated"] else "-",
            "-" if r["cancelled"] else wait_text(r["when"], now),
            status_text(r),
            " ".join(extras),
        )
    console.print(table)
    if len(rows) > args.limit:
        console.print(f"还有 {len(rows) - args.limit} 班未显示，可用 -n 调整。", style="dim")


def cmd_routes(client, args):
    routes = core.routes_at(client, stop=args.stop)
    if not routes:
        console.print("没有找到线路。")
        return
    table = Table()
    table.add_column("线路")
    table.add_column("名称")
    for r in routes:
        table.add_row(badge(r), str(r.get("name", "")))
    console.print(table)


def cmd_route(client, args):
    route = core.route_detail(client, args.number)
    console.print(badge(route), str(route.get("name", "")))
    for variant, stops in core.route_variants(client, route, with_stops=args.stops):
        console.print(f"\n开往 {variant['name']}（{variant['key']}）", style="bold")
        if args.stops:
            print_stops(stops)


def cmd_plan(client, args):
    plans, day, origin_note, destination_note = core.plan_trip(
        client, args.origin, args.destination, date=args.date, depart=args.depart, arrive=args.arrive
    )
    print_location_note(args.origin, origin_note)
    print_location_note(args.destination, destination_note)
    if not plans:
        console.print("没有找到可行的方案。")
        return
    for i, plan in enumerate(plans[: args.limit], 1):
        times, dur = plan["times"], plan["times"].get("durations", {})
        console.print(
            f"\n方案 {i}  {core.parse_time(times['start']):%H:%M} → {core.parse_time(times['end']):%H:%M}"
            f"  共 {dur.get('total', '?')} 分钟"
            f"（乘车 {dur.get('riding', 0)}，步行 {dur.get('walking', 0)}，等待 {dur.get('waiting', 0)}）",
            style="bold",
        )
        if warning := time_warning(times, day, args.depart, args.arrive):
            console.print(f"  注意：{warning}", style="yellow")
        for line in plan_lines(plan["segments"]):
            console.print(line, soft_wrap=True)


def cmd_alerts(client, args):
    alerts = core.list_alerts(client, limit=args.limit)
    if not alerts:
        console.print("当前没有服务公告。")
    for a in alerts:
        console.print(f"\n[{a['priority']}] {a['title']}", style="bold yellow")
        console.print(f"更新于 {a['updated-at'].replace('T', ' ')}", style="dim")
        if args.full:
            console.print(a.get("body", "").strip())


def cmd_status(client, args):
    for s in core.list_statuses(client):
        console.print(f"{s['name']}: {s['value']}  {s.get('message') or s.get('description', '')}")


def build_parser():
    p = argparse.ArgumentParser(description="Winnipeg Transit 公交查询工具")
    sub = p.add_subparsers(dest="command", required=True, metavar="命令")

    c = sub.add_parser("next", help="查询某站的实时到站信息")
    c.add_argument("stop", type=positive_int, help="站点号，如 10064")
    c.add_argument("-r", "--route", help="只看指定线路，多条用逗号分隔，如 F6,BLUE")
    c.add_argument("-n", "--limit", type=positive_int, default=15, help="最多显示几班（默认 15）")
    c.add_argument("--start", type=time_arg, help="开始时间 HH:MM 或 YYYY-MM-DDTHH:MM（默认现在）")
    c.add_argument("--end", type=time_arg, help="结束时间（默认开始后两小时）")
    c.set_defaults(func=cmd_next)

    c = sub.add_parser("stops", help="按名称或站点号搜索站点")
    c.add_argument("query", nargs="+")
    c.set_defaults(func=cmd_stops)

    c = sub.add_parser("near", help="查找某地附近的站点")
    c.add_argument("place", nargs="+", help="地名、地址或“纬度 经度”")
    c.add_argument("-d", "--distance", type=positive_int, default=300, help="半径，米（默认 300）")
    c.set_defaults(func=cmd_near)

    c = sub.add_parser("routes", help="列出线路")
    c.add_argument("-s", "--stop", type=positive_int, help="只列出经过该站的线路")
    c.set_defaults(func=cmd_routes)

    c = sub.add_parser("route", help="查看某条线路的方向和站点")
    c.add_argument("number", help="线路号，如 BLUE、F6、224")
    c.add_argument("--stops", action="store_true", help="同时列出各方向的站点")
    c.set_defaults(func=cmd_route)

    c = sub.add_parser("plan", help="规划行程")
    c.add_argument("origin", help="起点：站点号、“纬度,经度”、地址或地名")
    c.add_argument("destination", help="终点，格式同上")
    c.add_argument("--date", type=date_arg, help="日期 YYYY-MM-DD（默认今天）")
    when = c.add_mutually_exclusive_group()
    when.add_argument("--depart", type=clock_arg, help="在此时间之后出发 HH:MM")
    when.add_argument("--arrive", type=clock_arg, help="在此时间之前到达 HH:MM")
    c.add_argument("-n", "--limit", type=positive_int, default=3, help="最多显示几个方案（默认 3）")
    c.set_defaults(func=cmd_plan)

    c = sub.add_parser("alerts", help="查看服务公告（改道等）")
    c.add_argument("-n", "--limit", type=positive_int, default=10)
    c.add_argument("--full", action="store_true", help="显示公告全文")
    c.set_defaults(func=cmd_alerts)

    c = sub.add_parser("status", help="查看系统运行状态")
    c.set_defaults(func=cmd_status)
    return p


def main(argv=None):
    args = build_parser().parse_args(argv)
    try:
        args.func(TransitClient(load_api_key(), on_response=audit.log_api_call), args)
    except TransitError as e:
        print(f"错误：{e}", file=sys.stderr)
        return 1
    except KeyboardInterrupt:
        return 130
    return 0


if __name__ == "__main__":
    sys.exit(main())
