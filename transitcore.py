#!/usr/bin/env python3
"""Winnipeg Transit 数据层（Open Data Web Service API v4）。

这个模块只负责：读取配置、请求 API、解析/归类数据。它不知道自己最终会被一个
一次性跑完就退出的命令行工具（``transit.py``）调用，还是被一个常驻的交互式菜单
（``transit_shell.py``）调用，所以这里不做任何“打印”或“翻译”的决定——返回值要么
是 API 原始的 dict/list，要么是像 ``("late", 3)`` 这样语言无关的小元组，由两个入口
各自决定用什么语言、什么颜色去呈现。
"""

import json
import re
from datetime import datetime
from pathlib import Path
from urllib.parse import quote

import requests

BASE_URL = "https://api.winnipegtransit.com/v4/"
CONFIG_PATH = Path(__file__).resolve().parent / "config.json"
COORDS = re.compile(r"(-?\d+(?:\.\d+)?)\s*[,\s]\s*(-?\d+(?:\.\d+)?)")
LOCATION_PATHS = {
    "address": "addresses",
    "intersection": "intersections",
    "monument": "monuments",
}


class TransitError(Exception):
    """可以直接展示给用户的错误，消息中不得包含 API key。"""


def is_invalid_key_reply(status_code, text):
    """判断是不是 API 对“无效 key”的回复。

    实测：无效或缺失的 key 返回的是 HTTP 500 加正文 "Invalid API Key"，并不是 401/403。
    所以不能只看状态码。
    """
    return status_code in (401, 403) or "invalid api key" in (text or "").lower()


def load_api_key(path=CONFIG_PATH):
    try:
        key = json.loads(path.read_text(encoding="utf-8"))["api_key"]
    except FileNotFoundError:
        raise TransitError(f"Config file not found: {path}") from None
    except (ValueError, KeyError, TypeError):
        # 不附带原始异常：JSONDecodeError 会携带文件全文
        raise TransitError(f'{path} is malformed; expected {{"api_key": "..."}}') from None
    if not isinstance(key, str) or not key.strip():
        raise TransitError(f"api_key in {path} is empty or not a string")
    return key.strip()


class TransitClient:
    def __init__(self, api_key, on_response=None):
        """on_response(path, params, status, body, secret)：每次拿到响应后调用（用于日志）。

        params 不含 api-key；secret 是 key 本身，回调里需要自己替换掉。
        """
        self._api_key = api_key
        self._session = requests.Session()
        self._on_response = on_response

    def get(self, path, **params):
        params = {k: v for k, v in params.items() if v is not None}
        query = dict(params)
        params["api-key"] = self._api_key
        # key 位于 URL 中，requests 的异常消息会带上完整 URL，因此一律用
        # from None 换成自己的消息；同时禁止重定向，避免 key 被带往别处
        try:
            resp = self._session.get(
                BASE_URL + path, params=params, timeout=20, allow_redirects=False
            )
        except requests.Timeout:
            raise TransitError("Request timed out. Please try again.") from None
        except requests.RequestException as e:
            raise TransitError(f"Network request failed ({type(e).__name__})") from None
        if self._on_response is not None:
            self._on_response(path, query, resp.status_code, resp.text, self._api_key)

        if resp.status_code == 404:
            raise TransitError("Not found: check the stop number, route number or location.")
        if is_invalid_key_reply(resp.status_code, resp.text):
            raise TransitError("API access denied: check that the api_key is valid, and that you are under the limit of 100 requests per minute.")
        if resp.status_code != 200:
            detail = resp.text.replace(self._api_key, "***").strip()[:200]
            raise TransitError(f"API returned HTTP {resp.status_code}: {detail}")
        try:
            return resp.json()
        except ValueError:
            raise TransitError("API returned a response that could not be parsed.") from None


# ---------- 基础解析 ----------


def is_true(value):
    """API 的布尔值是字符串 "true"/"false"。"""
    return str(value).lower() == "true"


def parse_time(value):
    return datetime.fromisoformat(value) if value else None


def parse_coords(text):
    m = COORDS.fullmatch(text.strip())
    if not m:
        return None
    lat, lon = float(m[1]), float(m[2])
    return (lat, lon) if abs(lat) <= 90 and abs(lon) <= 180 else None


def parse_time_input(value):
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
    raise ValueError(f"Invalid time {value!r}; expected HH:MM or YYYY-MM-DDTHH:MM")


def parse_clock_input(value):
    try:
        return datetime.strptime(value, "%H:%M").strftime("%H:%M")
    except ValueError:
        raise ValueError(f"Invalid time {value!r}; expected HH:MM") from None


def parse_date_input(value):
    try:
        return datetime.strptime(value, "%Y-%m-%d").strftime("%Y-%m-%d")
    except ValueError:
        raise ValueError(f"Invalid date {value!r}; expected YYYY-MM-DD") from None


def parse_positive_int(value):
    text = str(value)
    if not text.isdecimal() or int(text) == 0:
        raise ValueError(f"{value!r} is not a positive integer")
    return int(text)


def location_name(loc):
    street = (loc.get("street") or {}).get("name", "")
    if loc.get("type") == "intersection":
        return f"{street} @ {(loc.get('cross-street') or {}).get('name', '')}"
    if loc.get("type") == "monument":
        return loc.get("name", "")
    return f"{loc.get('street-number', '')} {street}".strip()


# ---------- 站点 / 地点 ----------


def search_stops(client, text):
    """按名称或 5 位站点号搜索站点。不存在则：站点号抛 TransitError，名称返回空列表。"""
    text = text.strip()
    if re.fullmatch(r"\d{5}", text):
        return [client.get(f"stops/{text}.json")["stop"]]
    return client.get(f"stops:{quote(text, safe='')}.json").get("stops", [])


def search_location(client, text):
    """按名称搜索地址/路口/地标，返回 (最佳匹配, 其余匹配的名称列表)。"""
    results = client.get(f"locations:{quote(text, safe='')}.json").get("locations", [])
    results = [r for r in results if r.get("type") in LOCATION_PATHS]
    if not results:
        raise TransitError(f"Location not found: {text}")
    others = list(dict.fromkeys(location_name(r) for r in results[1:]))[:4]
    return results[0], others


def resolve_point(client, text):
    """把坐标或地名转成 (lat, lon)。返回 (坐标, 地点匹配说明或 None)。"""
    coords = parse_coords(text)
    if coords:
        return coords, None
    chosen, others = search_location(client, text)
    geo = chosen["centre"]["geographic"]
    coords = float(geo["latitude"]), float(geo["longitude"])
    return coords, (location_name(chosen), others)


def resolve_endpoint(client, text):
    """把站点号、"纬度,经度" 或地名转成行程规划接口的地点编码。

    返回 (endpoint, 地点匹配说明或 None)；说明只在按名称搜索时才有。
    """
    text = text.strip()
    if re.fullmatch(r"\d{5}", text):
        return f"stops/{text}", None
    if coords := parse_coords(text):
        return f"geo/{coords[0]},{coords[1]}", None
    chosen, others = search_location(client, text)
    endpoint = f"{LOCATION_PATHS[chosen['type']]}/{chosen['key']}"
    return endpoint, (location_name(chosen), others)


def stops_near(client, lat, lon, distance):
    stops = client.get("stops.json", lat=lat, lon=lon, distance=distance).get("stops", [])
    stops.sort(key=lambda s: float((s.get("distances") or {}).get("direct", 0)))
    return stops


# ---------- 到站时刻表 ----------


def next_departures(client, stop, route=None, start=None, end=None):
    """返回 (站点信息, 服务器当前时间, 按时间排序的到站列表)。"""
    data = client.get(
        f"stops/{stop}/schedule.json",
        route=route.upper() if route else None,
        start=start,
        end=end,
    )
    schedule = data["stop-schedule"]
    now = parse_time(data["query-time"])  # 用服务器时间，不受本机时区影响
    return schedule["stop"], now, collect_departures(schedule)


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


def status_kind(row):
    """语言无关的到站状态：("cancelled"|"scheduled"|"ontime"|"late"|"early", 分钟数)。"""
    if row["cancelled"]:
        return ("cancelled",)
    # 没有分配车辆的班次（如非当天），其“预计”时间只是照抄时刻表
    if not (row["scheduled"] and row["estimated"] and row["bus"]):
        return ("scheduled",)
    minutes = round((row["estimated"] - row["scheduled"]).total_seconds() / 60)
    if minutes > 0:
        return ("late", minutes)
    if minutes < 0:
        return ("early", -minutes)
    return ("ontime",)


def wait_kind(when, now):
    """语言无关的等待时长：("overdue"|"arriving"|"minutes"|"hours", ...)。"""
    minutes = int((when - now).total_seconds() // 60)
    if minutes < 0:
        return ("overdue",)
    if minutes == 0:
        return ("arriving",)
    if minutes < 60:
        return ("minutes", minutes)
    return ("hours", minutes // 60, minutes % 60)


# ---------- 线路 / 变体 ----------


def routes_at(client, stop=None):
    return client.get("routes.json", stop=stop).get("routes", [])


def route_detail(client, number):
    return client.get(f"routes/{quote(number.upper(), safe='')}.json")["route"]


def route_variants(client, route, with_stops=False):
    """返回 [(variant, stops_or_None), ...]，stops 只在 with_stops=True 时才取。"""
    result = []
    for v in route.get("variants", []):
        key = quote(str(v["key"]), safe="")
        variant = client.get(f"variants/{key}.json")["variant"]
        stops = client.get("stops.json", variant=v["key"]).get("stops", []) if with_stops else None
        result.append((variant, stops))
    return result


# ---------- 行程规划 ----------


def plan_trip(client, origin_text, destination_text, date=None, depart=None, arrive=None):
    """返回 (方案列表, 出行日期, 起点匹配说明, 终点匹配说明)。

    方案列表按“是否违反用户指定的时间”排序：满足要求的排前面。
    """
    origin, origin_note = resolve_endpoint(client, origin_text)
    destination, destination_note = resolve_endpoint(client, destination_text)
    data = client.get(
        "trip-planner.json",
        origin=origin,
        destination=destination,
        date=date,
        time=depart or arrive,
        mode="arrive-before" if arrive else "depart-after",
    )
    plans = data.get("plans", [])
    day = date or data["query-time"][:10]
    plans.sort(key=lambda p: bool(plan_time_warning(p["times"], day, depart, arrive)))
    return plans, day, origin_note, destination_note


def plan_time_warning(times, day, depart, arrive):
    """方案不满足用户指定时间时返回 ("early_departure"|"late_arrival", "HH:MM")，否则 None。

    API 对 depart-after / arrive-before 的限制并不严格，偶尔会返回稍早出发或稍晚
    到达的方案，调用方应当把这种方案标出来，而不是假装没发生。
    """
    if depart and parse_time(times["start"]) < parse_time(f"{day}T{depart}:00"):
        return ("early_departure", depart)
    if arrive and parse_time(times["end"]) > parse_time(f"{day}T{arrive}:00"):
        return ("late_arrival", arrive)
    return None


def plan_segments(segments):
    """把一个方案的 segments 拆成语言无关的描述，供两个入口各自渲染成文字。"""
    out = []
    for i, seg in enumerate(segments):
        times = seg["times"]
        to_stop = (seg.get("to") or {}).get("stop")
        item = {
            "type": seg["type"],
            "start": parse_time(times["start"]),
            "end": parse_time(times["end"]),
            "to_stop": to_stop,
        }
        if seg["type"] == "ride":
            item["route"] = seg.get("route")
            item["variant_name"] = (seg.get("variant") or {}).get("name", "")
            # 乘车段本身不含站点，下车站就是下一段的起点
            following = segments[i + 1] if i + 1 < len(segments) else {}
            item["alight_stop"] = (following.get("from") or {}).get("stop")
        elif seg["type"] == "transfer":
            start_stop = (seg.get("from") or {}).get("stop")
            item["same_stop"] = bool(start_stop and to_stop and start_stop["key"] == to_stop["key"])
        out.append(item)
    return out


# ---------- 公告 / 状态 ----------


def list_alerts(client, limit=None):
    return client.get("service-advisories.json", limit=limit).get("service-advisories", [])


def list_statuses(client):
    return client.get("statuses.json").get("statuses", [])
