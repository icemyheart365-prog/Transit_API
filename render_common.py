"""transit.py（命令行）和 transit_shell.py（交互式）共用的 rich 渲染小工具。

只放两边长得完全一样、而且和语言无关的部分：线路徽章的配色来自 API 本身，
不需要翻译。会随语言变化的文字（表头、状态提示……）不放在这里，由各自的入口
传入已经翻译好的文本。
"""

from rich.table import Table
from rich.text import Text


def badge(route):
    """渲染线路"徽章"（线路号），配色直接用 API 返回的样式。"""
    style = route.get("badge-style") or {}
    fg, bg = style.get("color"), style.get("background-color")
    colors = f"bold {fg} on {bg}" if fg and bg else "bold"
    return Text(f" {route.get('number', '?')} ", style=colors)


def stops_table(headers, stops, distance_text):
    """按 headers = {"number", "name", "distance"} 建表；distance_text(值) 负责翻译距离单位。"""
    with_distance = any(s.get("distances") for s in stops)
    table = Table()
    table.add_column(headers["number"], style="bold cyan")
    table.add_column(headers["name"])
    if with_distance:
        table.add_column(headers["distance"], justify="right")
    for s in stops:
        row = [str(s["number"]), s["name"]]
        if with_distance:
            d = (s.get("distances") or {}).get("direct")
            row.append(distance_text(d) if d is not None else "-")
        table.add_row(*row)
    return table
