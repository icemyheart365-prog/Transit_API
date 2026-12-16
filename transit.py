#!/usr/bin/env python3
"""Winnipeg Transit query tool: command-line entry (``transit.py <command> ...``).

Fetching and parsing live in transitcore. This file only parses arguments,
calls transitcore and renders the result as rich tables. For the interactive
menu, use transit_shell.py.
"""

import argparse
import sys

from rich.console import Console
from rich.table import Table
from rich.text import Text

import audit
import transitcore as core
from render_common import badge, stops_table
from transitcore import TransitClient, TransitError, load_api_key

# Data comes from outside; turn markup off so brackets in names are not read as styles
console = Console(markup=False, highlight=False)


# ---------- argparse type checks (turn core's ValueError into ArgumentTypeError) ----------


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


# ---------- Rendering ----------


def status_text(row):
    kind = core.status_kind(row)
    name = kind[0]
    if name == "cancelled":
        return Text("Cancelled", style="bold red")
    if name == "scheduled":
        return Text("Scheduled", style="dim")
    if name == "late":
        return Text(f"{kind[1]} min late", style="yellow")
    if name == "early":
        return Text(f"{kind[1]} min early", style="cyan")
    return Text("On time", style="green")


def wait_text(when, now):
    kind = core.wait_kind(when, now)
    name = kind[0]
    if name == "overdue":
        return "Passed"
    if name == "arriving":
        return "Arriving"
    if name == "minutes":
        return f"{kind[1]} min"
    return f"{kind[1]} h {kind[2]} min"


def time_warning(times, day, depart, arrive):
    kind = core.plan_time_warning(times, day, depart, arrive)
    if kind is None:
        return None
    name, value = kind
    return f"must depart before {value}" if name == "early_departure" else f"arrives after {value}"


def print_location_note(query, note):
    if not note:
        return
    name, others = note
    console.print(f'"{query}" → {name}', style="dim")
    if others:
        console.print(f"  Other matches: {'; '.join(others)}", style="dim")


def print_stops(stops):
    if not stops:
        console.print("No stops found.")
        return
    headers = {"number": "Stop", "name": "Name", "distance": "Distance"}
    console.print(stops_table(headers, stops, lambda d: f"{float(d):.0f} m"))


def plan_lines(segments):
    for seg in core.plan_segments(segments):
        line = Text(f"  {seg['start']:%H:%M}–{seg['end']:%H:%M}  ")
        stop = seg["to_stop"]
        where = f"{stop['name']} ({stop['key']})" if stop else "destination"
        if seg["type"] == "ride":
            line.append("Ride ").append_text(badge(seg["route"]))
            line.append(f" toward {seg['variant_name'] or '?'}")
            alight = seg.get("alight_stop")
            if alight:
                line.append(f", get off at {alight['name']} ({alight['key']})")
        elif seg["type"] == "transfer":
            line.append("Transfer on the spot" if seg["same_stop"] else f"Transfer: walk to {where}")
        else:
            line.append(f"Walk to {where}")
        yield line


# ---------- Subcommands ----------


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
        f"{stop_info['name']} ({stop_info['number']})  Queried at {now:%Y-%m-%d %H:%M}",
        style="bold",
    )
    if not rows:
        console.print("No departures in this time window.")
        return
    table = Table()
    for name in ("Route", "Toward", "Scheduled", "Estimated", "Wait", "Status", "Features"):
        table.add_column(name)
    for r in rows[: args.limit]:
        bus = r["bus"]
        extras = [n for k, n in (("bike-rack", "bike rack"), ("wifi", "WiFi")) if core.is_true(bus.get(k))]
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
        console.print(f"{len(rows) - args.limit} more not shown; use -n to change the limit.", style="dim")


def cmd_routes(client, args):
    routes = core.routes_at(client, stop=args.stop)
    if not routes:
        console.print("No routes found.")
        return
    table = Table()
    table.add_column("Route")
    table.add_column("Name")
    for r in routes:
        table.add_row(badge(r), str(r.get("name", "")))
    console.print(table)


def cmd_route(client, args):
    route = core.route_detail(client, args.number)
    console.print(badge(route), str(route.get("name", "")))
    for variant, stops in core.route_variants(client, route, with_stops=args.stops):
        console.print(f"\nToward {variant['name']} ({variant['key']})", style="bold")
        if args.stops:
            print_stops(stops)


def cmd_plan(client, args):
    plans, day, origin_note, destination_note = core.plan_trip(
        client, args.origin, args.destination, date=args.date, depart=args.depart, arrive=args.arrive
    )
    print_location_note(args.origin, origin_note)
    print_location_note(args.destination, destination_note)
    if not plans:
        console.print("No suitable trip found.")
        return
    for i, plan in enumerate(plans[: args.limit], 1):
        times, dur = plan["times"], plan["times"].get("durations", {})
        console.print(
            f"\nOption {i}  {core.parse_time(times['start']):%H:%M} → {core.parse_time(times['end']):%H:%M}"
            f"  {dur.get('total', '?')} min total"
            f" (riding {dur.get('riding', 0)}, walking {dur.get('walking', 0)}, waiting {dur.get('waiting', 0)})",
            style="bold",
        )
        if warning := time_warning(times, day, args.depart, args.arrive):
            console.print(f"  Note: {warning}", style="yellow")
        for line in plan_lines(plan["segments"]):
            console.print(line, soft_wrap=True)


def cmd_alerts(client, args):
    alerts = core.list_alerts(client, limit=args.limit)
    if not alerts:
        console.print("No service alerts right now.")
    for a in alerts:
        console.print(f"\n[{a['priority']}] {a['title']}", style="bold yellow")
        console.print(f"Updated {a['updated-at'].replace('T', ' ')}", style="dim")
        if args.full:
            console.print(a.get("body", "").strip())


def cmd_status(client, args):
    for s in core.list_statuses(client):
        console.print(f"{s['name']}: {s['value']}  {s.get('message') or s.get('description', '')}")


def build_parser():
    p = argparse.ArgumentParser(description="Winnipeg Transit query tool")
    sub = p.add_subparsers(dest="command", required=True, metavar="command")

    c = sub.add_parser("next", help="live departures at a stop")
    c.add_argument("stop", type=positive_int, help="stop number, e.g. 10064")
    c.add_argument("-r", "--route", help="only these routes, comma-separated, e.g. F6,BLUE")
    c.add_argument("-n", "--limit", type=positive_int, default=15, help="how many to show (default 15)")
    c.add_argument("--start", type=time_arg, help="start time HH:MM or YYYY-MM-DDTHH:MM (default now)")
    c.add_argument("--end", type=time_arg, help="end time (default two hours after start)")
    c.set_defaults(func=cmd_next)

    c = sub.add_parser("stops", help="search stops by name or number")
    c.add_argument("query", nargs="+")
    c.set_defaults(func=cmd_stops)

    c = sub.add_parser("near", help="stops near a place")
    c.add_argument("place", nargs="+", help='place name, address, or "lat lon"')
    c.add_argument("-d", "--distance", type=positive_int, default=300, help="radius in metres (default 300)")
    c.set_defaults(func=cmd_near)

    c = sub.add_parser("routes", help="list routes")
    c.add_argument("-s", "--stop", type=positive_int, help="only routes serving this stop")
    c.set_defaults(func=cmd_routes)

    c = sub.add_parser("route", help="directions and stops of a route")
    c.add_argument("number", help="route number, e.g. BLUE, F6, 224")
    c.add_argument("--stops", action="store_true", help="also list stops for each direction")
    c.set_defaults(func=cmd_route)

    c = sub.add_parser("plan", help="plan a trip")
    c.add_argument("origin", help='origin: stop number, "lat,lon", address or place name')
    c.add_argument("destination", help="destination, same formats as origin")
    c.add_argument("--date", type=date_arg, help="date YYYY-MM-DD (default today)")
    when = c.add_mutually_exclusive_group()
    when.add_argument("--depart", type=clock_arg, help="depart after HH:MM")
    when.add_argument("--arrive", type=clock_arg, help="arrive before HH:MM")
    c.add_argument("-n", "--limit", type=positive_int, default=3, help="how many options to show (default 3)")
    c.set_defaults(func=cmd_plan)

    c = sub.add_parser("alerts", help="service alerts (detours etc.)")
    c.add_argument("-n", "--limit", type=positive_int, default=10)
    c.add_argument("--full", action="store_true", help="show the full text of each alert")
    c.set_defaults(func=cmd_alerts)

    c = sub.add_parser("status", help="system status")
    c.set_defaults(func=cmd_status)
    return p


def main(argv=None):
    args = build_parser().parse_args(argv)
    try:
        args.func(TransitClient(load_api_key(), on_response=audit.log_api_call), args)
    except TransitError as e:
        print(f"Error: {e}", file=sys.stderr)
        return 1
    except KeyboardInterrupt:
        return 130
    return 0


if __name__ == "__main__":
    sys.exit(main())
