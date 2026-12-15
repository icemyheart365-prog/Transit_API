#!/usr/bin/env python3
"""Winnipeg Transit 公交查询工具（Open Data Web Service API v4）。"""

import argparse
import json
import re
import sys
from datetime import datetime
from pathlib import Path
from urllib.parse import quote

import requests
from rich.console import Console
from rich.table import Table
from rich.text import Text

BASE_URL = "https://api.winnipegtransit.com/v4/"
CONFIG_PATH = Path(__file__).resolve().parent / "config.json"
COORDS = re.compile(r"(-?\d+(?:\.\d+)?)\s*[,\s]\s*(-?\d+(?:\.\d+)?)")
LOCATION_PATHS = {
    "address": "addresses",
    "intersection": "intersections",
    "monument": "monuments",
}

# 数据来自外部，关闭 markup，避免名称里的方括号被当成样式
console = Console(markup=False, highlight=False)


class TransitError(Exception):
    """可以直接展示给用户的错误，消息中不得包含 API key。"""


def load_api_key(path=CONFIG_PATH):
    try:
        key = json.loads(path.read_text(encoding="utf-8"))["api_key"]
    except FileNotFoundError:
        raise TransitError(f"找不到配置文件 {path}") from None
    except (ValueError, KeyError, TypeError):
        # 不附带原始异常：JSONDecodeError 会携带文件全文
        raise TransitError(f'{path} 格式错误，应为 {{"api_key": "..."}}') from None
    if not isinstance(key, str) or not key.strip():
        raise TransitError(f"{path} 中的 api_key 为空或不是字符串")
    return key.strip()


class TransitClient:
    def __init__(self, api_key):
        self._api_key = api_key
        self._session = requests.Session()

    def get(self, path, **params):
        params = {k: v for k, v in params.items() if v is not None}
        params["api-key"] = self._api_key
        # key 位于 URL 中，requests 的异常消息会带上完整 URL，因此一律用
        # from None 换成自己的消息；同时禁止重定向，避免 key 被带往别处
        try:
            resp = self._session.get(
                BASE_URL + path, params=params, timeout=20, allow_redirects=False
            )
        except requests.Timeout:
            raise TransitError("请求超时，请稍后重试") from None
        except requests.RequestException as e:
            raise TransitError(f"网络请求失败（{type(e).__name__}）") from None

        if resp.status_code == 404:
            raise TransitError("未找到：请检查站点号、线路号或地点")
        if resp.status_code in (401, 403):
            raise TransitError("API 拒绝访问：请检查 api_key 是否有效，或是否超出每分钟 100 次的限制")
        if resp.status_code != 200:
            detail = resp.text.replace(self._api_key, "***").strip()[:200]
            raise TransitError(f"API 返回 HTTP {resp.status_code}：{detail}")
        try:
            return resp.json()
        except ValueError:
            raise TransitError("API 返回了无法解析的内容") from None


# ---------- 辅助函数 ----------


def is_true(value):
    """API 的布尔值是字符串 "true"/"false"。"""
    return str(value).lower() == "true"


def parse_time(value):
    return datetime.fromisoformat(value) if value else None


def clock(value):
    dt = parse_time(value)
    return dt.strftime("%H:%M") if dt else "-"


def time_arg(value):
    """接受 HH:MM[:SS] 或 YYYY-MM-DDTHH:MM[:SS]，转成 API 需要的格式。"""
    for fmt, out in (
        ("%H:%M", "%H:%M:%S"),
        ("%H:%M:%S", "%H:%M:%S"),
        ("%Y-%m-%dT%H:%M", "%Y-%m-%dT%H:%M:%S"),
        ("%Y-%m-%dT%H:%M:%S", "%Y-%m-%dT%H:%M:%S"),
    ):
        try:
            return datetime.strptime(value, fmt).strftime(out)
        except ValueError:
            pass
    raise argparse.ArgumentTypeError(f"无效时间 {value!r}，应为 HH:MM 或 YYYY-MM-DDTHH:MM")


def clock_arg(value):
    try:
        return datetime.strptime(value, "%H:%M").strftime("%H:%M")
    except ValueError:
        raise argparse.ArgumentTypeError(f"无效时间 {value!r}，应为 HH:MM") from None


def date_arg(value):
    try:
        return datetime.strptime(value, "%Y-%m-%d").strftime("%Y-%m-%d")
    except ValueError:
        raise argparse.ArgumentTypeError(f"无效日期 {value!r}，应为 YYYY-MM-DD") from None


def positive_int(value):
    if not value.isdecimal() or int(value) == 0:
        raise argparse.ArgumentTypeError(f"{value!r} 不是正整数")
    return int(value)


def parse_coords(text):
    m = COORDS.fullmatch(text.strip())
    if not m:
        return None
    lat, lon = float(m[1]), float(m[2])
    return (lat, lon) if abs(lat) <= 90 and abs(lon) <= 180 else None


def badge(route):
    style = route.get("badge-style") or {}
    fg, bg = style.get("color"), style.get("background-color")
    colors = f"bold {fg} on {bg}" if fg and bg else "bold"
    return Text(f" {route.get('number', '?')} ", style=colors)


def location_name(loc):
    street = (loc.get("street") or {}).get("name", "")
    if loc.get("type") == "intersection":
        return f"{street} @ {(loc.get('cross-street') or {}).get('name', '')}"
    if loc.get("type") == "monument":
        return loc.get("name", "")
    return f"{loc.get('street-number', '')} {street}".strip()


def search_location(client, text):
    """按名称搜索地点，取第一个结果，并告诉用户选了哪个。"""
    results = client.get(f"locations:{quote(text, safe='')}.json").get("locations", [])
    results = [r for r in results if r.get("type") in LOCATION_PATHS]
    if not results:
        raise TransitError(f"找不到地点：{text}")
    console.print(f"“{text}” → {location_name(results[0])}", style="dim")
    others = list(dict.fromkeys(location_name(r) for r in results[1:]))[:4]
    if others:
        console.print(f"  其他匹配：{'；'.join(others)}", style="dim")
    return results[0]


def resolve_endpoint(client, text):
    """把站点号、"纬度,经度" 或地名转成行程规划接口的地点编码。"""
    text = text.strip()
    if re.fullmatch(r"\d{5}", text):
        return f"stops/{text}"
    if coords := parse_coords(text):
        return f"geo/{coords[0]},{coords[1]}"
    loc = search_location(client, text)
    return f"{LOCATION_PATHS[loc['type']]}/{loc['key']}"


def collect_departures(schedule):
    """把按线路分组的时刻表合并成一个按时间排序的列表。"""
    rows = []
    for rs in schedule.get("route-schedules", []):
        for ss in rs.get("scheduled-stops", []):
            times = ss.get("times") or {}
            # 终点站只有 arrival，始发站可能只有 departure
            t = times.get("departure") or times.get("arrival") or {}
            scheduled = parse_time(t.get("scheduled"))
            estimated = parse_time(t.get("estimated"))
            if not (scheduled or estimated):
                continue
            rows.append({
                "route": rs["route"],
                "to": (ss.get("variant") or {}).get("name", ""),
                "scheduled": scheduled,
                "estimated": estimated,
                "when": estimated or scheduled,
                "cancelled": is_true(ss.get("cancelled")),
                "bus": ss.get("bus") or {},
            })
    return sorted(rows, key=lambda r: r["when"])


def status_text(row):
    if row["cancelled"]:
        return Text("已取消", style="bold red")
    # 没有分配车辆的班次（如非当天），其“预计”时间只是照抄时刻表
    if not (row["scheduled"] and row["estimated"] and row["bus"]):
        return Text("按时刻表", style="dim")
    minutes = round((row["estimated"] - row["scheduled"]).total_seconds() / 60)
    if minutes > 0:
        return Text(f"晚 {minutes} 分", style="yellow")
    if minutes < 0:
        return Text(f"早 {-minutes} 分", style="cyan")
    return Text("准点", style="green")


def wait_text(when, now):
    minutes = int((when - now).total_seconds() // 60)
    if minutes < 0:
        return "已过"
    if minutes == 0:
        return "即将到站"
    return f"{minutes} 分钟" if minutes < 60 else f"{minutes // 60} 时 {minutes % 60} 分"


def print_stops(stops):
    if not stops:
        console.print("没有找到站点。")
        return
    with_distance = any(s.get("distances") for s in stops)
    table = Table()
    table.add_column("站点号", style="bold cyan")
    table.add_column("名称")
    if with_distance:
        table.add_column("距离", justify="right")
    for s in stops:
        row = [str(s["number"]), s["name"]]
        if with_distance:
            d = (s.get("distances") or {}).get("direct")
            row.append(f"{float(d):.0f} 米" if d is not None else "-")
        table.add_row(*row)
    console.print(table)


# ---------- 子命令 ----------


def cmd_stops(client, args):
    text = " ".join(args.query)
    if re.fullmatch(r"\d{5}", text):
        print_stops([client.get(f"stops/{text}.json")["stop"]])
    else:
        print_stops(client.get(f"stops:{quote(text, safe='')}.json").get("stops", []))


def cmd_near(client, args):
    text = " ".join(args.place)
    coords = parse_coords(text)
    if not coords:
        geo = search_location(client, text)["centre"]["geographic"]
        coords = float(geo["latitude"]), float(geo["longitude"])
    stops = client.get(
        "stops.json", lat=coords[0], lon=coords[1], distance=args.distance
    ).get("stops", [])
    stops.sort(key=lambda s: float((s.get("distances") or {}).get("direct", 0)))
    print_stops(stops)


def cmd_next(client, args):
    data = client.get(
        f"stops/{args.stop}/schedule.json",
        route=args.route.upper() if args.route else None,
        start=args.start,
        end=args.end,
    )
    schedule = data["stop-schedule"]
    now = parse_time(data["query-time"])  # 用服务器时间，不受本机时区影响
    console.print(
        f"{schedule['stop']['name']}（{schedule['stop']['number']}）  查询时间 {now:%Y-%m-%d %H:%M}",
        style="bold",
    )
    rows = collect_departures(schedule)
    if not rows:
        console.print("该时段没有班次。")
        return
    table = Table()
    for name in ("线路", "开往", "时刻表", "预计", "等待", "状态", "设施"):
        table.add_column(name)
    for r in rows[: args.limit]:
        bus = r["bus"]
        extras = [n for k, n in (("bike-rack", "自行车架"), ("wifi", "WiFi")) if is_true(bus.get(k))]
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
    routes = client.get("routes.json", stop=args.stop).get("routes", [])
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
    number = quote(args.number.upper(), safe="")
    route = client.get(f"routes/{number}.json")["route"]
    console.print(badge(route), str(route.get("name", "")))
    for v in route.get("variants", []):
        key = quote(str(v["key"]), safe="")
        variant = client.get(f"variants/{key}.json")["variant"]
        console.print(f"\n开往 {variant['name']}（{variant['key']}）", style="bold")
        if args.stops:
            print_stops(client.get("stops.json", variant=v["key"]).get("stops", []))


def cmd_plan(client, args):
    origin = resolve_endpoint(client, args.origin)
    destination = resolve_endpoint(client, args.destination)
    data = client.get(
        "trip-planner.json",
        origin=origin,
        destination=destination,
        date=args.date,
        time=args.depart or args.arrive,
        mode="arrive-before" if args.arrive else "depart-after",
    )
    plans = data.get("plans", [])
    if not plans:
        console.print("没有找到可行的方案。")
        return
    # API 的时间限制并不严格，可能返回稍早出发或稍晚到达的方案：排到后面并标明
    day = args.date or data["query-time"][:10]
    plans.sort(key=lambda p: bool(time_warning(p["times"], day, args.depart, args.arrive)))
    for i, plan in enumerate(plans[: args.limit], 1):
        times, dur = plan["times"], plan["times"].get("durations", {})
        console.print(
            f"\n方案 {i}  {clock(times['start'])} → {clock(times['end'])}"
            f"  共 {dur.get('total', '?')} 分钟"
            f"（乘车 {dur.get('riding', 0)}，步行 {dur.get('walking', 0)}，等待 {dur.get('waiting', 0)}）",
            style="bold",
        )
        if warning := time_warning(times, day, args.depart, args.arrive):
            console.print(f"  注意：{warning}", style="yellow")
        for line in plan_lines(plan["segments"]):
            console.print(line, soft_wrap=True)


def time_warning(times, day, depart, arrive):
    """方案不满足用户指定的时间时返回说明，否则返回 None。"""
    if depart and parse_time(times["start"]) < parse_time(f"{day}T{depart}:00"):
        return f"需要在 {depart} 之前出发"
    if arrive and parse_time(times["end"]) > parse_time(f"{day}T{arrive}:00"):
        return f"晚于 {arrive} 到达"
    return None


def plan_lines(segments):
    for i, seg in enumerate(segments):
        times = seg["times"]
        line = Text(f"  {clock(times['start'])}–{clock(times['end'])}  ")
        stop = (seg.get("to") or {}).get("stop")
        where = f"{stop['name']}（{stop['key']}）" if stop else "目的地"
        if seg["type"] == "ride":
            line.append("乘坐 ").append_text(badge(seg["route"]))
            line.append(f" 开往 {(seg.get('variant') or {}).get('name', '?')}")
            # 乘车段不含站点，下车站就是下一段的起点
            following = segments[i + 1] if i + 1 < len(segments) else {}
            alight = (following.get("from") or {}).get("stop")
            if alight:
                line.append(f"，在 {alight['name']}（{alight['key']}）下车")
        elif seg["type"] == "transfer":
            start = (seg.get("from") or {}).get("stop")
            same = start and stop and start["key"] == stop["key"]
            line.append("原地换乘" if same else f"换乘：步行至 {where}")
        else:
            line.append(f"步行至 {where}")
        yield line


def cmd_alerts(client, args):
    alerts = client.get("service-advisories.json", limit=args.limit).get("service-advisories", [])
    if not alerts:
        console.print("当前没有服务公告。")
    for a in alerts:
        console.print(f"\n[{a['priority']}] {a['title']}", style="bold yellow")
        console.print(f"更新于 {a['updated-at'].replace('T', ' ')}", style="dim")
        if args.full:
            console.print(a.get("body", "").strip())


def cmd_status(client, args):
    for s in client.get("statuses.json").get("statuses", []):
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
        args.func(TransitClient(load_api_key()), args)
    except TransitError as e:
        print(f"错误：{e}", file=sys.stderr)
        return 1
    except KeyboardInterrupt:
        return 130
    return 0


if __name__ == "__main__":
    sys.exit(main())
