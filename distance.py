import csv
import httpx
import io
import json
import re
import sys
import time
from collections import Counter, defaultdict
from concurrent.futures import ThreadPoolExecutor, as_completed
from datetime import datetime, timedelta
from itertools import groupby
from math import cos, hypot, radians
from pathlib import Path
from statistics import median
from urllib.parse import quote
import xml.etree.ElementTree as ET
import zipfile

import basemap
from dashboard import render_dashboard


DATA_DIR = Path(__file__).with_name("data")
WEBTRAK_BASE_URL = "https://webtrak-us02.emsbk.com/WebTrak/lgb3/data"
WEBTRAK_START_TIME = "2026-12-15 07:00:00"
DOWNLOAD_WORKERS = 32
DOWNLOAD_RETRIES = 4
RETRY_STATUS_CODES = {429, 500, 502, 503, 504}
FAA_DIR = DATA_DIR / "faa"
BASEMAP_DIR = DATA_DIR / "basemap"
# US aircraft registry (owner of each N-number), rebuilt by the FAA every few days.
FAA_REGISTRY_URL = "https://registry.faa.gov/database/ReleasableAircraft.zip"
FAA_REGISTRY_FILE = FAA_DIR / "ReleasableAircraft.zip"
# Size and wake turbulence category of each ICAO aircraft type.
FAA_CHARACTERISTICS_URL = (
    "https://www.faa.gov/airports/engineering/aircraft_char_database/aircraft_data"
)
FAA_CHARACTERISTICS_FILE = FAA_DIR / "aircraft_characteristics.xlsx"
FAA_MAX_AGE_DAYS = 7
GOVERNMENT_REGISTRANT = "5"  # MASTER.txt TYPE REGISTRANT
# Individual (1) and co-owned (4) registrants are people; their names are not shown.
PERSONAL_REGISTRANTS = {"1", "4"}
# Leased aircraft are registered to an owner trust ("BANK OF UTAH TRUSTEE"), not the operator.
TRUSTEE_SUFFIX = "TRUSTEE"
LIGHT_WEIGHT_CLASS = "CLASS 1"  # ACFTREF.txt AC-WEIGHT: up to 12,499 lb
MAX_DISTANCE_FEET = 1300
MAX_ALTITUDE_FEET = 1200
PASS_GAP_SECONDS = 60  # points of one aircraft further apart in time are separate passes
METRIC_COLUMNS = ["Operator", "Operator Type", "Aircraft", "Size", "Flight Status"]
METERS_PER_FOOT = 0.3048
BOUNDARY = [
    (-118.0967193, 33.779374),
    (-118.0937857, 33.7851952),
    (-118.0924045, 33.7845959),
    (-118.0915856, 33.7776976),
    (-118.0930279, 33.7750967),
    (-118.0968048, 33.7746903),
    (-118.0967193, 33.779374),
]
EARTH_RADIUS_FEET = 20902231.0
BOUNDARY_CENTER_LON = sum(point[0] for point in BOUNDARY[:-1]) / (len(BOUNDARY) - 1)
BOUNDARY_CENTER_LAT = sum(point[1] for point in BOUNDARY[:-1]) / (len(BOUNDARY) - 1)


def date_from_start_time(start_time):
    return datetime.strptime(start_time[:10], "%Y-%m-%d").date()


def data_dir_for_date(target_date, data_dir=DATA_DIR):
    return data_dir / target_date.isoformat()


def project(lon, lat):
    x = EARTH_RADIUS_FEET * radians(lon - BOUNDARY_CENTER_LON) * cos(
        radians(BOUNDARY_CENTER_LAT)
    )
    y = EARTH_RADIUS_FEET * radians(lat - BOUNDARY_CENTER_LAT)
    return x, y


def point_in_polygon(lon, lat, polygon):
    inside = False
    previous_lon, previous_lat = polygon[-1]

    for current_lon, current_lat in polygon:
        crosses_lat = (current_lat > lat) != (previous_lat > lat)
        if crosses_lat:
            boundary_lon = (previous_lon - current_lon) * (lat - current_lat) / (
                previous_lat - current_lat
            ) + current_lon
            if lon < boundary_lon:
                inside = not inside

        previous_lon, previous_lat = current_lon, current_lat

    return inside


def point_on_segment(point, segment_start, segment_end):
    point_lon, point_lat = point
    start_lon, start_lat = segment_start
    end_lon, end_lat = segment_end
    cross_product = (point_lat - start_lat) * (end_lon - start_lon) - (
        point_lon - start_lon
    ) * (end_lat - start_lat)

    if abs(cross_product) > 1e-12:
        return False

    return (
        min(start_lon, end_lon) <= point_lon <= max(start_lon, end_lon)
        and min(start_lat, end_lat) <= point_lat <= max(start_lat, end_lat)
    )


def orientation(a, b, c):
    return (b[1] - a[1]) * (c[0] - b[0]) - (b[0] - a[0]) * (c[1] - b[1])


def segments_intersect(a, b, c, d):
    orientation_1 = orientation(a, b, c)
    orientation_2 = orientation(a, b, d)
    orientation_3 = orientation(c, d, a)
    orientation_4 = orientation(c, d, b)

    if abs(orientation_1) < 1e-12 and point_on_segment(c, a, b):
        return True
    if abs(orientation_2) < 1e-12 and point_on_segment(d, a, b):
        return True
    if abs(orientation_3) < 1e-12 and point_on_segment(a, c, d):
        return True
    if abs(orientation_4) < 1e-12 and point_on_segment(b, c, d):
        return True

    return (orientation_1 > 0) != (orientation_2 > 0) and (orientation_3 > 0) != (
        orientation_4 > 0
    )


def segment_intersects_polygon(segment_start, segment_end, polygon):
    if point_in_polygon(segment_start[0], segment_start[1], polygon):
        return True
    if point_in_polygon(segment_end[0], segment_end[1], polygon):
        return True

    for polygon_start, polygon_end in zip(polygon, polygon[1:]):
        if segments_intersect(segment_start, segment_end, polygon_start, polygon_end):
            return True

    return False


def point_to_segment_distance(point, segment_start, segment_end):
    point_x, point_y = project(*point)
    start_x, start_y = project(*segment_start)
    end_x, end_y = project(*segment_end)
    segment_x = end_x - start_x
    segment_y = end_y - start_y
    segment_length_squared = segment_x**2 + segment_y**2

    if segment_length_squared == 0:
        return hypot(point_x - start_x, point_y - start_y)

    t = ((point_x - start_x) * segment_x + (point_y - start_y) * segment_y) / segment_length_squared
    t = max(0, min(1, t))
    closest_x = start_x + t * segment_x
    closest_y = start_y + t * segment_y
    return hypot(point_x - closest_x, point_y - closest_y)


def segment_to_polygon_distance(segment_start, segment_end, polygon):
    if segment_intersects_polygon(segment_start, segment_end, polygon):
        return 0

    distances = []
    for polygon_start, polygon_end in zip(polygon, polygon[1:]):
        distances.append(point_to_segment_distance(segment_start, polygon_start, polygon_end))
        distances.append(point_to_segment_distance(segment_end, polygon_start, polygon_end))
        distances.append(point_to_segment_distance(polygon_start, segment_start, segment_end))
        distances.append(point_to_segment_distance(polygon_end, segment_start, segment_end))

    return min(distances)


def point_to_polygon_distance(point, polygon):
    if point_in_polygon(point[0], point[1], polygon):
        return 0

    return min(
        point_to_segment_distance(point, polygon_start, polygon_end)
        for polygon_start, polygon_end in zip(polygon, polygon[1:])
    )


AIRLINE_CALLSIGN_PATTERN = re.compile(r"([A-Z]{3})\d")
# WebTrak aircraft categories flown by airlines: large jet, regional jet and turboprop.
# Business jets (B), pistons (P) and helicopters (H) under an airline-style callsign are
# charter, fractional or other non-airline operators.
AIRLINE_CATEGORIES = {"J", "R", "T"}
BUSINESS_JET_CATEGORY = "B"
N_NUMBER_PATTERN = re.compile(r"N\d[0-9A-Z]*")


def airline_code(callsign):
    """Return the 3-letter ICAO airline code of a callsign such as SWA1234, else ""."""
    match = AIRLINE_CALLSIGN_PATTERN.match(callsign)
    return match.group(1) if match else ""


def operator_type(callsign, tail_number, category, registration=None):
    """Classify a flight as "Military", "Government", "Airline", "Private" or "Other".

    Military aircraft carry a numeric serial (e.g. 165857) instead of a registration.
    Government aircraft are registered to a government owner in the FAA registry.
    Airlines fly a 3-letter ICAO callsign in an airliner category (jet, regional jet or
    turboprop). Private aircraft have any other FAA registration, fly under their own
    registration, or are business jets (charter and fractional operators). Anything the
    data doesn't identify is "Other".
    """
    if tail_number.isdigit():
        return "Military"
    if registration and registration["registrant"] == GOVERNMENT_REGISTRANT:
        return "Government"
    if airline_code(callsign) and category in AIRLINE_CATEGORIES:
        return "Airline"
    flies_under_registration = callsign == tail_number or N_NUMBER_PATTERN.fullmatch(callsign)
    if registration or (callsign and flies_under_registration) \
            or category == BUSINESS_JET_CATEGORY:
        return "Private"
    return "Other"


def aircraft_size(aircraft_type, wake_categories, registration=None):
    """ICAO wake turbulence category (Light, Medium, Heavy, Super) of an aircraft type.

    Types missing from the FAA characteristics database (mostly helicopters and
    light aircraft) fall back to the registry weight class: under 12,500 lb is Light.
    """
    if aircraft_type in wake_categories:
        return wake_categories[aircraft_type]
    if registration and registration["weight_class"] == LIGHT_WEIGHT_CLASS:
        return "Light"
    return ""


def operator_owner_name(registration):
    """Registered owner's name, unless it is a person or a lessor's owner trust."""
    if (
        not registration
        or registration["registrant"] in PERSONAL_REGISTRANTS
        or registration["name"].endswith(TRUSTEE_SUFFIX)
    ):
        return ""
    return registration["name"]


def fleet_operator_names(fleet_tails, registrations):
    """Name the operator behind each 3-letter callsign code (e.g. SWA, EJA).

    Single aircraft are often leased and registered to a bank or leasing trust, so use
    the owner name shared by most of the tail numbers flown under the code: e.g.
    SOUTHWEST AIRLINES CO for SWA. Codes with no US-registered aircraft get no name.
    """
    names = {}
    for code, tails in fleet_tails.items():
        owners = Counter(filter(None, (operator_owner_name(registrations.get(tail)) for tail in tails)))
        if owners:
            names[code] = owners.most_common(1)[0][0]
    return names


def operator_name(callsign, registration, fleet_names):
    """Airline or operator name: the callsign's fleet operator, else the registered owner."""
    return fleet_names.get(airline_code(callsign)) or operator_owner_name(registration)


def collect_fleet_tails(rows, fleet_tails):
    """Pass rows through, recording which N-numbers fly under each 3-letter callsign code."""
    for row in rows:
        code = airline_code(row["callsign"])
        if code and N_NUMBER_PATTERN.fullmatch(row["tail_number"]):
            fleet_tails[code].add(row["tail_number"])
        yield row


def download_faa_file(client, url, path, max_age_days=FAA_MAX_AGE_DAYS):
    """Refresh a cached FAA file when it is missing or stale; keep the cache on failure."""
    if path.is_file() and time.time() - path.stat().st_mtime < max_age_days * 86400:
        return
    path.parent.mkdir(parents=True, exist_ok=True)
    temp_file = path.with_suffix(".part")
    try:
        for attempt in range(DOWNLOAD_RETRIES + 1):
            try:
                with client.stream("GET", url, follow_redirects=True) as response:
                    response.raise_for_status()
                    with temp_file.open("wb") as output:
                        for chunk in response.iter_bytes():
                            output.write(chunk)
                break
            except httpx.HTTPError:
                if attempt == DOWNLOAD_RETRIES:
                    raise
                time.sleep(0.5 * 2**attempt)
        temp_file.replace(path)
    except httpx.HTTPError as exc:
        temp_file.unlink(missing_ok=True)
        cached = "using cached copy" if path.is_file() else "continuing without it"
        print(f"Could not download {url} ({exc}); {cached}.", file=sys.stderr)


def fetch_faa_data():
    # The FAA site rejects some non-browser clients, so send a generic browser User-Agent.
    headers = {"User-Agent": "Mozilla/5.0 (compatible; aircraft-passes)"}
    with httpx.Client(timeout=120.0, headers=headers) as client:
        download_faa_file(client, FAA_REGISTRY_URL, FAA_REGISTRY_FILE)
        download_faa_file(client, FAA_CHARACTERISTICS_URL, FAA_CHARACTERISTICS_FILE)


def fetch_basemap():
    frame = basemap.MapFrame.around(BOUNDARY, MAX_DISTANCE_FEET, EARTH_RADIUS_FEET)
    try:
        with httpx.Client(timeout=30.0) as client:
            basemap.fetch_tiles(
                frame, BASEMAP_DIR, lambda url: get_with_retries(client, url).content
            )
    except httpx.HTTPError as exc:
        print(f"Could not download the street map ({exc}); continuing without all of it.",
              file=sys.stderr)


def load_wake_categories(path=FAA_CHARACTERISTICS_FILE):
    """Map ICAO type code (e.g. B738) to ICAO wake category from the FAA .xlsx file."""
    if not path.is_file():
        return {}
    ns = {"m": "http://schemas.openxmlformats.org/spreadsheetml/2006/main"}
    with zipfile.ZipFile(path) as workbook:
        strings = [
            "".join(item.itertext())
            for item in ET.fromstring(workbook.read("xl/sharedStrings.xml")).findall("m:si", ns)
        ]
        sheet = ET.fromstring(workbook.read("xl/worksheets/sheet1.xml"))

    def cell_value(cell):
        value = cell.find("m:v", ns)
        if value is None:
            return ""
        return strings[int(value.text)] if cell.get("t") == "s" else value.text

    rows = [
        {re.sub(r"\d", "", cell.get("r")): cell_value(cell) for cell in row}
        for row in sheet.find("m:sheetData", ns)
    ]
    columns = {name: column for column, name in rows[0].items()}
    code_column, wake_column = columns["ICAO_Code"], columns["ICAO_WTC"]
    return {
        row[code_column].strip(): row[wake_column].strip()
        for row in rows[1:]
        if row.get(code_column, "").strip() and row.get(wake_column, "").strip()
    }


def load_registrations(tail_numbers, path=FAA_REGISTRY_FILE):
    """Look up US tail numbers (e.g. N124DU) in the FAA registry.

    Returns {tail_number: {"registrant", "name", "fractional", "weight_class"}} for
    those found.
    """
    wanted = {tail[1:] for tail in tail_numbers if N_NUMBER_PATTERN.fullmatch(tail)}
    if not wanted or not path.is_file():
        return {}

    def records(archive, name):
        with archive.open(name) as raw:
            reader = csv.reader(io.TextIOWrapper(raw, encoding="utf-8-sig"))
            header = [column.strip() for column in next(reader)]
            for row in reader:
                yield dict(zip(header, (value.strip() for value in row)))

    registrations = {}
    with zipfile.ZipFile(path) as archive:
        for record in records(archive, "MASTER.txt"):
            if record["N-NUMBER"] in wanted:
                registrations[f"N{record['N-NUMBER']}"] = {
                    "registrant": record["TYPE REGISTRANT"],
                    "name": record["NAME"],
                    "fractional": record["FRACT OWNER"] == "Y",
                    "model_code": record["MFR MDL CODE"],
                    "weight_class": "",
                }
        model_codes = {registration["model_code"] for registration in registrations.values()}
        weight_classes = {
            record["CODE"]: record["AC-WEIGHT"]
            for record in records(archive, "ACFTREF.txt")
            if record["CODE"] in model_codes
        }
    for registration in registrations.values():
        registration["weight_class"] = weight_classes.get(registration.pop("model_code"), "")
    return registrations


def radar_rows(root):
    for row_number, row in enumerate(csv.reader(root.text.splitlines()), start=1):
        if len(row) < 11 or row[0] != "radar":
            continue

        try:
            lon = float(row[8])
            lat = float(row[9])
            altitude = float(row[10]) / METERS_PER_FOOT
        except ValueError:
            continue

        yield {
            "row_number": row_number,
            "timestamp": row[1],
            "track_id": row[2],
            "flight_status": row[3],
            "airport": row[4],
            "aircraft_type": row[5],
            "callsign": row[6],
            "category": row[7],
            "lon": lon,
            "lat": lat,
            "altitude": altitude,
            "speed": row[11] if len(row) > 11 else "",
            "tail_number": row[12] if len(row) > 12 else "",
            "departure": row[14] if len(row) > 14 else "",
            "destination": row[15] if len(row) > 15 else "",
        }


def handle_window_from_xml(xml_text):
    root = ET.fromstring(xml_text)
    if root.tag == "error" and root.get("faultCode") == "3" and root.get("faultDescription") == "Invalid request":
        return None
    start_handle = root.attrib.get("startHandle")
    end_handle = root.attrib.get("endHandle")
    start_time = root.attrib.get("startTime")
    end_time = root.attrib.get("endTime")

    if start_handle and end_handle and start_time and end_time:
        return start_handle, end_handle, start_time, end_time

    preview = xml_text[:200].replace("\n", " ")
    raise ValueError(f"Invalid handle response: {preview}")


ROOT_TIME_PATTERN = re.compile(rb'\b(startTime|endTime)="(\d{4}-\d{2}-\d{2})')


def mobile_date(content):
    # Only the root element's attributes matter, so avoid parsing the whole file.
    header = content[: content.find(b">") + 1]
    dates = dict(ROOT_TIME_PATTERN.findall(header))
    value = dates.get(b"startTime") or dates.get(b"endTime")
    return datetime.strptime(value.decode(), "%Y-%m-%d").date() if value else None


def get_with_retries(client, url):
    for attempt in range(DOWNLOAD_RETRIES + 1):
        try:
            response = client.get(url)
            if response.status_code not in RETRY_STATUS_CODES:
                response.raise_for_status()
                return response
            error = httpx.HTTPStatusError(
                f"HTTP {response.status_code} for {url}", request=response.request, response=response
            )
        except httpx.TransportError as exc:
            error = exc
        if attempt == DOWNLOAD_RETRIES:
            raise error
        time.sleep(0.5 * 2**attempt)


def handle_window_for_time(client, value):
    handle_url = f"{WEBTRAK_BASE_URL}/handle/{quote(str(value), safe=':')}"
    return handle_window_from_xml(get_with_retries(client, handle_url).text)


def skip_marker(output_file):
    return output_file.with_suffix(".skip")


def fetch_mobile_for_date(client, output_file, target_date):
    content = get_with_retries(client, f"{WEBTRAK_BASE_URL}/{output_file.name}").content
    if mobile_date(content) == target_date:
        # Write then rename so an interrupted run never leaves a truncated file in the cache.
        temp_file = output_file.with_suffix(".part")
        temp_file.write_bytes(content)
        temp_file.replace(output_file)
        return True

    # Remember handles that belong to another day so later runs don't download them again.
    skip_marker(output_file).touch()
    return False


def fetch_webtrak_mobile_data(start_time=WEBTRAK_START_TIME, data_dir=DATA_DIR):
    target_date = date_from_start_time(start_time)
    output_dir = data_dir_for_date(target_date, data_dir)
    downloads = {}
    seen_times = set()
    files = {}
    limits = httpx.Limits(
        max_connections=DOWNLOAD_WORKERS + 1, max_keepalive_connections=DOWNLOAD_WORKERS + 1
    )

    with httpx.Client(timeout=30.0, limits=limits) as client, ThreadPoolExecutor(
        max_workers=DOWNLOAD_WORKERS
    ) as pool:
        current_time = start_time
        output_dir.mkdir(parents=True, exist_ok=True)

        # Handle windows are walked one after another, while the file downloads for each
        # window are already running in the pool.
        while current_time and current_time not in seen_times:
            seen_times.add(current_time)
            window = handle_window_for_time(client, current_time)
            if window is None:
                message = f"WebTrak rejected the handle request for {current_time} (fault 3)."
                if not files and not any(output_dir.glob("*.mobile")):
                    raise ValueError(f"{message} No cached .mobile files in {output_dir}.")
                print(f"{message} Processing available files; coverage may be incomplete.",
                      file=sys.stderr)
                break
            start_handle, end_handle, window_start_time, window_end_time = window

            window_date = datetime.strptime(window_start_time[:10], "%Y-%m-%d").date()
            if window_date != target_date:
                break

            for handle in range(int(start_handle), int(end_handle) + 1):
                if handle in files:
                    continue

                path = output_dir / f"{handle}.mobile"
                files[handle] = path
                if not path.is_file() and not skip_marker(path).is_file():
                    future = pool.submit(fetch_mobile_for_date, client, path, target_date)
                    downloads[future] = handle

            current_time = window_end_time

        failures = []
        for done, future in enumerate(as_completed(downloads), start=1):
            try:
                future.result()
            except httpx.HTTPError as exc:
                failures.append((downloads[future], exc))
            if done % 100 == 0 or done == len(downloads):
                print(f"Downloaded {done}/{len(downloads)} files", file=sys.stderr)

    if failures:
        print(f"{len(failures)} downloads failed and will be retried on the next run; "
              f"first error: handle {failures[0][0]}: {failures[0][1]}", file=sys.stderr)
    return [path for path in files.values() if path.is_file()]


def matching_rows(rows):
    # WebTrak rounds to whole meters, so 366 m qualifies at 1,200 feet.
    ceiling = round(MAX_ALTITUDE_FEET * METERS_PER_FOOT) / METERS_PER_FOOT
    for row in rows:
        if row["altitude"] <= ceiling:
            distance = point_to_polygon_distance((row["lon"], row["lat"]), BOUNDARY)
            if distance <= MAX_DISTANCE_FEET:
                yield row, distance


def print_table(headers, rows):
    widths = [max(3, max(map(len, column))) for column in zip(headers, *rows)]

    def print_row(cells):
        print("| " + " | ".join(cell.ljust(width) for cell, width in zip(cells, widths)) + " |")

    print_row(headers)
    print_row(["-" * width for width in widths])
    for row in rows:
        print_row(row)


def count_by(values, track_ids):
    """Rows of [value, passes, share, flights], by passes descending.

    A flight can pass more than once. Unknown values ("—") are listed last so they
    don't outrank known ones, but still count toward the share.
    """
    counts = Counter(values)
    flights = defaultdict(set)
    for value, track_id in zip(values, track_ids):
        flights[value].add(track_id)
    ranked = sorted(counts, key=lambda value: (value == "—", -counts[value], value))
    return [[value, str(counts[value]), f"{counts[value] / len(values):.1%}",
             str(len(flights[value]))]
            for value in ranked]


def count_by_hour(timestamps, span_timestamps=None):
    """Rows of [hour, passes] in clock order, including quiet hours between passes.

    The hours run from the first to the last of span_timestamps, if given, so that a
    subset of the passes can share the whole day's axis.
    """
    counts = Counter(int(timestamp[8:10]) for timestamp in timestamps)
    span = [int(timestamp[8:10]) for timestamp in span_timestamps or ()] or counts.keys()
    return [[hour_label(hour), str(counts[hour])] for hour in range(min(span), max(span) + 1)]


def hour_label(hour):
    return f"{hour % 12 or 12} {'AM' if hour < 12 else 'PM'}"


def find_clusters(passes):
    """Find clusters of any size and any number of minutes, from the times alone.

    A group is a cluster when it took less time than the quiet before it and than the
    quiet after it. That compares it only with its neighbors, so how busy the day is does
    not matter. Of clusters inside one another the biggest spanning less than an hour is
    kept; without that bound the whole day would be one.

    Each bar of the chart is a clock hour, so a cluster that crosses into the next hour is
    split there. A part with a single aircraft is not a cluster.

    The same tail number on another track within PASS_GAP_SECONDS is one aircraft, so it
    cannot form a cluster.
    """
    times = []
    tracks = []
    last_seen = {}
    for row, _ in sorted(passes, key=lambda match: match[0]["timestamp"]):
        when = datetime.strptime(row["timestamp"], "%Y%m%d%H%M%S")
        tail = row["tail_number"]
        if tail in last_seen:
            track, earlier = last_seen[tail]
            if track != row["track_id"] and (when - earlier).total_seconds() <= PASS_GAP_SECONDS:
                continue
        if tail:
            last_seen[tail] = (row["track_id"], when)
        times.append(when)
        tracks.append(row["track_id"])

    clusters = []
    first = 0
    while first < len(times):
        quiet_before = times[first] - times[first - 1] if first else timedelta.max
        for last in range(len(times) - 1, first, -1):
            span = times[last] - times[first]
            quiet_after = times[last + 1] - times[last] if last + 1 < len(times) else timedelta.max
            if span < timedelta(hours=1) and span < quiet_before and span < quiet_after:
                found = zip(times[first:last + 1], tracks[first:last + 1])
                for _, part in groupby(found, key=lambda member: member[0].hour):
                    members = list(part)
                    if len(members) > 1:
                        clusters.append({"start": members[0][0], "end": members[-1][0],
                                         "size": len(members), "members": set(members)})
                first = last  # clusters cannot overlap, so continue after this one
                break
        first += 1
    return clusters


def build_metrics(headers, rows, passes, day_passes=None):
    """Totals and breakdowns for the printed tables and the dashboard; None without passes.

    rows are the table rows of passes, in the same order. When passes are a subset of
    the day, day_passes are all of them and set the range of hours.
    """
    if not passes:
        return None
    track_ids = [row["track_id"] for row, _ in passes]
    altitudes = [row["altitude"] for row, _ in passes]
    distances = [distance for _, distance in passes]

    summary = [
        ["Passes", f"{len(passes):,}"],
        ["Flights", f"{len(set(track_ids)):,}"],
        ["Lowest altitude (ft)", f"{min(altitudes):,.0f}"],
        ["Median altitude (ft)", f"{median(altitudes):,.0f}"],
        ["Closest boundary dist. (ft)", f"{min(distances):,.1f}"],
        ["Median boundary dist. (ft)", f"{median(distances):,.1f}"],
    ]
    groups = {}
    for name in METRIC_COLUMNS:
        column = headers.index(name)
        groups[name] = count_by([cells[column] or "—" for cells in rows], track_ids)

    return {
        "pass_count": len(passes),
        "summary": summary,
        "groups": groups,
        "clusters": find_clusters(passes),
        "times": sorted(
            (
                {"when": datetime.strptime(row["timestamp"], "%Y%m%d%H%M%S"),
                 "track_id": row["track_id"], "fields": dict(zip(headers, cells))}
                for cells, (row, _) in zip(rows, passes)
            ),
            key=lambda flyover: flyover["when"],
        ),
        "hours": count_by_hour(
            [row["timestamp"] for row, _ in passes],
            [row["timestamp"] for row, _ in day_passes or passes],
        ),
    }


def build_airline_metrics(headers, rows, passes):
    """The same metrics for Operator Type "Airline" only; None if there are no such passes."""
    column = headers.index("Operator Type")
    selected = [index for index, cells in enumerate(rows) if cells[column] == "Airline"]
    return build_metrics(
        headers,
        [rows[index] for index in selected],
        [passes[index] for index in selected],
        day_passes=passes,
    )


def print_metrics(metrics):
    if not metrics:
        return
    print("\nSummary\n")
    print_table(["Metric", "Value"], metrics["summary"])

    for name, rows in metrics["groups"].items():
        print(f"\nPasses by {name}\n")
        print_table([name, "Passes", "Share", "Flights"], rows)

    print("\nPasses by Hour\n")
    print_table(["Hour", "Passes"], metrics["hours"])


def build_map(headers, rows, passes):
    """What the dashboard's map draws: the boundary, street tiles and one point per pass."""
    frame = basemap.MapFrame.around(BOUNDARY, MAX_DISTANCE_FEET, EARTH_RADIUS_FEET)
    return {
        "frame": frame,
        "boundary": BOUNDARY,
        "tiles": basemap.load_tiles(frame, BASEMAP_DIR),
        "points": [
            {"lon": row["lon"], "lat": row["lat"], "fields": dict(zip(headers, cells))}
            for cells, (row, _) in zip(rows, passes)
        ],
    }


def main(fetch_data=False):
    target_date = date_from_start_time(WEBTRAK_START_TIME)
    if fetch_data:
        fetch_webtrak_mobile_data()
        fetch_faa_data()
        fetch_basemap()

    day_dir = data_dir_for_date(target_date)
    files = sorted(day_dir.glob("*.mobile"))
    if not files:
        raise FileNotFoundError(f"No data files found in {day_dir}")

    matches = []
    windows = []
    fleet_tails = defaultdict(set)
    for path in files:
        root = ET.parse(path).getroot()
        file_time = root.get("startTime") or root.get("endTime", "")
        if file_time[:10] == target_date.isoformat():
            if root.get("startTime") and root.get("endTime"):
                windows.append((root.get("startTime"), root.get("endTime")))
            matches.extend(matching_rows(collect_fleet_tails(radar_rows(root), fleet_tails)))

    passes = []
    previous_track = previous_time = None
    matches.sort(key=lambda item: (item[0]["track_id"], item[0]["timestamp"]))
    for row, distance_feet in matches:
        match = (row, distance_feet)
        timestamp = datetime.strptime(row["timestamp"], "%Y%m%d%H%M%S")
        if (
            row["track_id"] != previous_track
            or (timestamp - previous_time).total_seconds() > PASS_GAP_SECONDS
        ):
            passes.append(match)
        else:
            best_row, best_distance = passes[-1]
            if (distance_feet, row["altitude"]) < (best_distance, best_row["altitude"]):
                passes[-1] = match
        previous_track = row["track_id"]
        previous_time = timestamp

    fleet_tails = {
        code: tails for code, tails in fleet_tails.items()
        if code in {airline_code(row["callsign"]) for row, _ in passes}
    }
    registrations = load_registrations(
        {row["tail_number"] for row, _ in passes}.union(*fleet_tails.values())
    )
    fleet_names = fleet_operator_names(fleet_tails, registrations)
    wake_categories = load_wake_categories()
    for row, _ in passes:
        registration = registrations.get(row["tail_number"])
        row["operator_type"] = operator_type(
            row["callsign"], row["tail_number"], row["category"], registration
        )
        row["operator_name"] = operator_name(row["callsign"], registration, fleet_names)
        row["size"] = aircraft_size(row["aircraft_type"], wake_categories, registration)

    print(f"Aircraft passes for {target_date}\n")
    headers = ["#", "Time", "Altitude (ft)", "Boundary dist. (ft)", "Departure",
               "Destination", "Flight Status", "Callsign", "Operator", "Operator Type", "Aircraft",
               "Size", "Tail Number"]
    rows = []
    features = []
    status_labels = {"A": "Arriving", "D": "Departing", "O": "Overflight"}
    passes.sort(key=lambda match: match[0]["timestamp"])
    for count, (row, distance_feet) in enumerate(passes, start=1):
        timestamp = row["timestamp"]
        altitude = row["altitude"]
        status = row["flight_status"]
        time = datetime.strptime(timestamp, "%Y%m%d%H%M%S").strftime("%I:%M:%S %p").lstrip("0")
        rows.append([str(count), time, f"{altitude:,.0f}", f"{distance_feet:,.1f}",
                     row["departure"] or "—", row["destination"] or "—",
                     status_labels.get(status, status or "Unknown"),
                     row["callsign"], row["operator_name"] or "—",
                     row["operator_type"],
                     row["aircraft_type"], row["size"] or "—", row["tail_number"]])
        features.append(
            {
                "type": "Feature",
                "properties": {
                    "count": count,
                    "distance_to_boundary_feet": round(distance_feet, 1),
                    "track_id": row["track_id"],
                    "callsign": row["callsign"],
                    "aircraft_type": row["aircraft_type"],
                    "tail_number": row["tail_number"],
                    "timestamp": timestamp,
                    "altitude": altitude,
                },
                "geometry": {
                    "type": "Point",
                    "coordinates": [row["lon"], row["lat"]],
                },
            }
        )

    print_table(headers, rows)
    metrics = build_metrics(headers, rows, passes)
    print_metrics(metrics)

    dashboard_file = DATA_DIR / f"dashboard-{target_date.isoformat()}.html"
    page = render_dashboard(
        target_date,
        metrics,
        build_airline_metrics(headers, rows, passes),
        windows,
        MAX_DISTANCE_FEET,
        MAX_ALTITUDE_FEET,
        day_map=build_map(headers, rows, passes),
    )
    dashboard_file.write_text(page, encoding="utf-8")
    print(f"Dashboard written to {dashboard_file}", file=sys.stderr)

    features.insert(
        0,
        {
            "type": "Feature",
            "properties": {"name": "boundary"},
            "geometry": {
                "type": "Polygon",
                "coordinates": [BOUNDARY],
            },
        },
    )

    geojson_file = DATA_DIR / f"matches-{target_date.isoformat()}.geojson"
    geojson_file.write_text(
        json.dumps(
            {
                "type": "FeatureCollection",
                "features": features,
            },
            indent=2,
        )
    )

if __name__ == "__main__":
    main(True)
