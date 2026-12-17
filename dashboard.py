"""Build a day's dashboard: a single HTML file with no external assets.

Markup, styles and scripts live in templates/. This module only decides which
values go into which template.
"""

from base64 import b64encode
from collections import Counter
from datetime import datetime, timedelta
from functools import cache
from hashlib import sha256
from html import escape
from pathlib import Path
from string import Template

import basemap

TEMPLATE_DIR = Path(__file__).with_name("templates")
PRIMARY_BREAKDOWNS = ("Operator", "Size")  # shown above the others
NESTED_BREAKDOWNS = {"Size": "Aircraft"}  # listed small under each value, without a card of its own
VISIBLE_ROWS = 10
TICK_STEPS = (1, 2, 5, 10, 20, 50, 100)
MAX_TICKS = 5
UNKNOWN = "—"
LARGEST_COLORED_CLUSTER = 15  # each size up to this has its own color in dashboard.css
TABLE_FIELDS = ("Callsign", "Tail Number", "Operator", "Operator Type", "Aircraft", "Size",
                "Flight Status", "Departure", "Destination", "Altitude (ft)",
                "Boundary dist. (ft)")
TABLE_HEADINGS = {"Operator Type": "Type", "Flight Status": "Status"}  # shorter, to fit on one line


class Html(str):
    """Markup that is already safe to insert. Every other value gets escaped."""


@cache
def read_template(name):
    return (TEMPLATE_DIR / name).read_text(encoding="utf-8").rstrip()


def render(template_name, /, **values):
    """Fill in a template, escaping values. A missing value raises KeyError."""
    safe_values = {
        key: value if isinstance(value, Html) else escape(str(value))
        for key, value in values.items()
    }
    return Html(Template(read_template(template_name)).substitute(safe_values))


def join_html(parts):
    return Html("\n".join(parts))


def format_time(value, time_format="%I:%M %p"):
    return value.strftime(time_format).lstrip("0")


def format_flyovers(count):
    return f"{count} flyover" if int(count) == 1 else f"{count} flyovers"


def find_coverage_problems(times):
    """Messages for a partial day and for gaps between sorted (start, end) times.

    Each data file ends one second before the next one starts.
    """
    problems = []
    last = times[-1][1]
    if (last.hour, last.minute) != (23, 59):
        problems.append(f"Partial day: data ends at {format_time(last)}.")

    one_second = timedelta(seconds=1)
    for (_, end), (start, _) in zip(times, times[1:]):
        if start - end > one_second:
            gap_start = format_time(end + one_second, "%I:%M:%S %p")
            gap_end = format_time(start, "%I:%M:%S %p")
            problems.append(f"No data from {gap_start} to {gap_end}; flyovers then are not counted.")
    return problems


def render_coverage(windows):
    """windows are (startTime, endTime) strings from the data files."""
    if not windows:
        return render("coverage/warning.html", message="Data coverage is unknown.")

    times = sorted(tuple(map(datetime.fromisoformat, window)) for window in windows)
    parts = [render("coverage/range.html",
                    first=format_time(times[0][0]), last=format_time(times[-1][1]))]
    if problems := find_coverage_problems(times):
        parts.append(render("coverage/warning.html", message=" ".join(problems)))
    return join_html(parts)


def render_stat_target(title, flyovers):
    """The attributes that give a stat a tooltip of the flyovers behind its number."""
    return render(
        "summary/target.html",
        numbers=" ".join(flyover["fields"].get("#", "") for flyover in flyovers),
        summary=f"{title}: {format_flyovers(len(flyovers))}",
    )


def with_values(flyovers, field, values):
    return [flyover for flyover in flyovers
            if (flyover["fields"].get(field) or UNKNOWN) in values]


def render_top_operator(operators, flyovers):
    known = [row for row in operators if row[0] != UNKNOWN]
    if known:
        name, passes, share, _ = known[0]
        value = name
        tied = sum(other_passes == passes for _, other_passes, _, _ in known) - 1
        tie_note = f" (tied with {tied} more)" if tied else ""
        detail = f"{format_flyovers(passes)}, {share}{tie_note}"
    else:
        name, value, detail = "Not identified", UNKNOWN, ""

    target = render_stat_target(f"Top operator = {name}",
                                with_values(flyovers, "Operator", {value}))
    return render("summary/top-operator.html", name=name, detail=detail, target=target)


def render_measure(label, name, field, low, low_note, middle, flyovers):
    """The card of a measure's low and median, such as the lowest and median altitude.

    The median of an even count is between two flyovers, so its tooltip has both. Like the
    low, it also has any others with the same value.
    """
    ordered = sorted((flyover["fields"].get(field, "") for flyover in flyovers),
                     key=lambda text: float(text.replace(",", "") or 0))
    middle_two = [ordered[(len(ordered) - 1) // 2], ordered[len(ordered) // 2]] if ordered else []
    title = f"Median {name} = {middle} ft"
    if len(set(middle_two)) > 1:
        title += f", between {middle_two[0]} and {middle_two[1]}"

    return render(
        "summary/measure.html",
        label=label,
        low=low,
        low_note=low_note,
        low_target=render_stat_target(f"{low_note.capitalize()} {name} = {low} ft",
                                      with_values(flyovers, field, {low})),
        median=middle,
        median_target=render_stat_target(title, with_values(flyovers, field, set(middle_two))),
    )


def render_summary(summary, operators, flyovers):
    # The page calls a pass a flyover. The flight count is only printed, as both would confuse.
    values = dict(summary)
    return render(
        "summary/section.html",
        flyovers=values["Passes"],
        flyovers_target=render_stat_target("Total", flyovers),
        top_operator=render_top_operator(operators, flyovers),
        altitude=render_measure(
            "Altitude (ft)", "altitude", "Altitude (ft)",
            values["Lowest altitude (ft)"], "lowest", values["Median altitude (ft)"], flyovers,
        ),
        boundary_distance=render_measure(
            "Boundary distance (ft)", "boundary distance", "Boundary dist. (ft)",
            values["Closest boundary dist. (ft)"], "closest", values["Median boundary dist. (ft)"],
            flyovers,
        ),
    )


def render_nested_values(name, value, label, flyovers):
    """The small list under one value, such as the aircraft types of a size."""
    if name not in NESTED_BREAKDOWNS:
        return Html()
    field = NESTED_BREAKDOWNS[name]
    counts = Counter(
        flyover["fields"].get(field) or UNKNOWN
        for flyover in flyovers
        if (flyover["fields"].get(name) or UNKNOWN) == value
    )
    if set(counts) <= {UNKNOWN}:
        return Html()  # nothing to add to the value itself

    items = []
    for nested, count in sorted(counts.items(),
                                key=lambda item: (item[0] == UNKNOWN, -item[1], item[0])):
        nested_label = "Unknown" if nested == UNKNOWN else nested
        items.append(render(
            "breakdown/nested-value.html",
            field=field, value=nested, label=nested_label, count=count,
            summary=f"{name} = {label}, {field} = {nested_label}: {format_flyovers(count)}",
        ))
    return render("breakdown/nested.html", items=join_html(items))


def render_breakdown_row(name, position, row, largest, flyovers):
    value, passes, share, _ = row
    if value == UNKNOWN:
        label, state = "Not identified", "is-unknown"
    elif position >= VISIBLE_ROWS:
        label, state = value, "is-collapsed"
    else:
        label, state = value, ""

    return render("breakdown/row.html", label=label, state=state, passes=passes, share=share,
                  value=value, summary=f"{name} = {label}: {format_flyovers(passes)}",
                  nested=render_nested_values(name, value, label, flyovers),
                  size=f"{int(passes) / largest:.2%}")


def render_breakdown(name, rows, view, flyovers):
    largest = max(int(passes) for _, passes, _, _ in rows)
    known_count = sum(value != UNKNOWN for value, *_ in rows)

    toggle = Html()
    if known_count > VISIBLE_ROWS:
        # Both views are in the page, so the view is part of the id to keep it unique.
        toggle_id = f"{view}-{name.lower().replace(' ', '-')}-rows"
        toggle = render("breakdown/toggle.html", id=toggle_id,
                        total=known_count, limit=VISIBLE_ROWS)

    return render(
        "breakdown/card.html",
        name=name,
        toggle=toggle,
        rows=join_html(
            render_breakdown_row(name, position, row, largest, flyovers)
            for position, row in enumerate(rows)
        ),
    )


def axis_scale(peak):
    """Return (step, top) for round-numbered ticks that reach at least the peak."""
    step = next((step for step in TICK_STEPS if peak <= step * MAX_TICKS), peak)
    return step, -(-peak // step) * step


def cluster_kind(size):
    return f"cluster-{size}" if size <= LARGEST_COLORED_CLUSTER else "cluster-more"


def group_flyovers(flyovers, clusters):
    """An hour of flyovers as (cluster, [(flyover, note)]) in time order."""
    groups = []
    for flyover in flyovers:
        when = flyover["when"]
        cluster = next((item for item in clusters if item["start"] <= when <= item["end"]), None)
        note = ""
        if cluster and (when, flyover["track_id"]) not in cluster["members"]:
            note = " (same plane)"  # the second track of a plane that is already in the cluster
        if cluster and groups and groups[-1][0] is cluster:
            groups[-1][1].append((flyover, note))
        else:
            groups.append((cluster, [(flyover, note)]))
    return groups


def group_kind(cluster):
    return cluster_kind(cluster["size"]) if cluster else "no-cluster"


def describe_times(groups):
    """An hour's times and clusters in words, for screen readers."""
    words = []
    for cluster, group in groups:
        spoken = [format_time(flyover["when"], "%I:%M:%S %p") + note for flyover, note in group]
        words.append(("cluster " if cluster else "") + ", ".join(spoken))
    return "".join(f"; {part}" for part in words)


def stack_segments(groups):
    """A bar's (count, kind) segments from top to bottom, in time order like the table.

    Neighboring flyovers outside clusters share a segment. A cluster's "same plane" flyovers
    are not part of its size, so they are counted as outside it, just after it.
    """
    segments = []
    alone = 0
    for cluster, group in groups:
        if cluster:
            if alone:
                segments.append((alone, "cluster-none"))
            segments.append((cluster["size"], cluster_kind(cluster["size"])))
            alone = len(group) - cluster["size"]
        else:
            alone += len(group)
    if alone:
        segments.append((alone, "cluster-none"))
    return segments


def render_flyover_group(hour, cluster, group):
    """Table rows of one group, with a line spanning them if it is a cluster."""
    rows = []
    for position, (flyover, note) in enumerate(group):
        rule = Html()
        if position == 0:
            rule = render("hours/flyover-rule.html", kind=group_kind(cluster), count=len(group))
        rows.append(render(
            "hours/flyover.html",
            rule=rule,
            number=flyover["fields"].get("#", ""),
            time=format_time(flyover["when"], "%I:%M:%S %p"),
            note=note,
            fields=join_html(
                render("hours/flyover-field.html", label=label,
                       value=flyover["fields"].get(label) or UNKNOWN)
                for label in TABLE_FIELDS
            ),
        ))
    return render("hours/flyover-group.html", hour=hour, rows=join_html(rows))


def render_hour(hour, passes, flyovers, clusters, top):
    """The column and the table rows of one hour. The column's segments are colored by cluster size."""
    groups = group_flyovers(flyovers, clusters)
    state = "is-empty" if passes == 0 else ""
    column = render(
        "hours/column.html", hour=hour, passes=passes, state=state,
        flyovers=format_flyovers(passes),
        short_hour=hour.replace(" AM", "a").replace(" PM", "p"),
        size=f"{passes / top:.2%}",
        description=describe_times(groups),
        segments=join_html(
            render("hours/segment.html", kind=kind, value=count, size=f"{count / passes:.2%}")
            for count, kind in stack_segments(groups)
        ),
    )
    heading = render("hours/hour-heading.html", hour=hour, flyovers=format_flyovers(passes),
                     span=len(TABLE_FIELDS) + 2)  # and the cluster line and the time
    return column, join_html(
        [heading, *(render_flyover_group(hour, cluster, group) for cluster, group in groups)]
    )


def render_hours(hours, flyovers, clusters):
    peak = max(int(passes) for _, passes in hours)
    step, top = axis_scale(peak)
    columns, rows = zip(*(
        render_hour(hour, int(passes),
                    [item for item in flyovers if format_time(item["when"], "%I %p") == hour],
                    clusters, top)
        for hour, passes in hours
    ))
    return render(
        "hours/card.html",
        ticks=join_html(
            render("hours/tick.html", value=tick, size=f"{tick / top:.2%}")
            for tick in range(step, top + 1, step)
        ),
        columns=join_html(columns),
        headings=join_html(
            render("hours/flyover-heading.html", label=label,
                   heading=TABLE_HEADINGS.get(label, label))
            for label in TABLE_FIELDS
        ),
        rows=join_html(rows),
    )


def render_report(metrics, view):
    """Everything below the map: the hourly chart and the breakdowns."""
    groups, flyovers = metrics["groups"], metrics["times"]
    primary = [name for name in PRIMARY_BREAKDOWNS if name in groups]
    secondary = [name for name in groups
                 if name not in PRIMARY_BREAKDOWNS and name not in NESTED_BREAKDOWNS.values()]
    return render(
        "report.html",
        hours=render_hours(metrics["hours"], flyovers, metrics["clusters"]),
        primary_breakdowns=join_html(
            render_breakdown(name, groups[name], view, flyovers) for name in primary
        ),
        secondary_breakdowns=join_html(
            render_breakdown(name, groups[name], view, flyovers) for name in secondary
        ),
    )


def render_map_point(point, frame):
    """The dot of one pass."""
    fields = point["fields"]
    kind = "is-airline" if fields["Operator Type"] == "Airline" else "is-other"
    name = fields["Callsign"] or fields["Tail Number"] or "No callsign"
    x, y = frame.position(point["lon"], point["lat"])
    return render("map/point.html", number=fields["#"], kind=kind,
                  title=f"{fields['Time']}, {name}", x=f"{x:.1f}", y=f"{y:.1f}")


def render_map(day_map, max_distance, max_altitude):
    if not day_map:
        return Html()

    frame, boundary, tiles = day_map["frame"], day_map["boundary"], day_map["tiles"]
    corners = boundary[:-1] if boundary[0] == boundary[-1] else boundary

    return render(
        "map/card.html",
        width=f"{frame.width:.1f}",
        height=f"{frame.height:.1f}",
        boundary=" ".join("{:.1f},{:.1f}".format(*frame.position(*corner)) for corner in corners),
        # A stroke is centered on the outline, so twice the limit reaches the limit outside it.
        limit_width=f"{2 * frame.limit:.1f}",
        limit_outer=f"{2 * frame.limit + 2:.1f}",
        limit_inner=f"{2 * frame.limit - 2:.1f}",
        tiles=join_html(
            # Half a pixel of overlap hides the seams between scaled tiles.
            render("map/tile.html", x=f"{tile['x']:.1f}", y=f"{tile['y']:.1f}",
                   size=basemap.TILE_SIZE + 0.5, source=tile["source"])
            for tile in tiles
        ),
        missing_tiles=(Html() if len(tiles) == len(frame.tiles())
                       else render("map/missing-tiles.html")),
        attribution=basemap.ATTRIBUTION,
        max_distance=f"{max_distance:,}",
        max_altitude=f"{max_altitude:,}",
        points=join_html(render_map_point(point, frame) for point in day_map["points"]),
        coordinates=join_html(
            render("map/coordinate.html", latitude=f"{lat:.7f}", longitude=f"{lon:.7f}")
            for lon, lat in corners
        ),
    )


def render_views(metrics, airline_metrics, map_card):
    """Both views, with a switch between them. The airline-only one shows on page load.

    The single map sits between each view's summary and the rest of its report.
    """
    total = metrics["pass_count"]
    if airline_metrics:
        airline_count = airline_metrics["pass_count"]
        airline_summary = render_summary(
            airline_metrics["summary"], airline_metrics["groups"].get("Operator", []),
            airline_metrics["times"],
        )
        airline_report = render_report(airline_metrics, "airline")
    else:
        airline_count = 0
        airline_summary = render("views/no-airline-passes.html")
        airline_report = Html()
    return render(
        "views/switcher.html",
        total=format_flyovers(total),
        airline_count=airline_count,
        other_count=total - airline_count,
        map=map_card,
        airline_summary=airline_summary,
        airline_report=airline_report,
        all_summary=render_summary(metrics["summary"], metrics["groups"].get("Operator", []),
                                   metrics["times"]),
        all_report=render_report(metrics, "all"),
    )


def render_dashboard(target_date, metrics, airline_metrics, windows, max_distance, max_altitude,
                     day_map=None):
    """Return the dashboard page.

    metrics is None when the day had no passes, airline_metrics when it had no airline passes.
    """
    map_card = render_map(day_map, max_distance, max_altitude)
    script_names = [name for name, needed in (("hours/hours.js", metrics), ("map/map.js", map_card))
                    if needed]
    script = "\n".join(read_template(name) for name in script_names)
    # The page's security policy allows this exact script and no other.
    script_hash = b64encode(sha256(script.encode()).digest()).decode()
    if metrics:
        content = render_views(metrics, airline_metrics, map_card)
    else:
        content = join_html([render("no-passes.html"), map_card])

    return render(
        "page.html",
        title=f"Aircraft flyovers, {target_date:%a %b} {target_date.day}, {target_date.year}",
        styles=join_html(read_template(name) for name in ("dashboard.css", "map/map.css")),
        script=Html(script),
        script_hash=script_hash,
        max_distance=f"{max_distance:,}",
        max_altitude=f"{max_altitude:,}",
        coverage=render_coverage(windows),
        content=content,
    )
