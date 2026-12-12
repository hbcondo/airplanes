import csv
import httpx
import json
import sys
from concurrent.futures import ThreadPoolExecutor
from datetime import datetime
from math import cos, hypot, radians
from pathlib import Path
from urllib.parse import quote
import xml.etree.ElementTree as ET


DATA_DIR = Path(__file__).with_name("data")
WEBTRAK_BASE_URL = "https://webtrak-us02.emsbk.com/WebTrak/lgb3/data"
WEBTRAK_START_TIME = "2026-12-11 07:00:00"
DOWNLOAD_WORKERS = 8
MAX_DISTANCE_FEET = 1300
MAX_ALTITUDE_FEET = 1200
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


def xml_date(xml_text, attribute_name):
    root = ET.fromstring(xml_text)
    value = root.attrib.get(attribute_name)
    if not value:
        return None

    return datetime.strptime(value[:10], "%Y-%m-%d").date()


def handle_window_for_time(client, value):
    handle_url = f"{WEBTRAK_BASE_URL}/handle/{quote(str(value), safe=':')}"
    handle_response = client.get(handle_url)
    handle_response.raise_for_status()
    return handle_window_from_xml(handle_response.text)


def fetch_mobile_for_date(client, output_file, target_date):
    mobile_url = f"{WEBTRAK_BASE_URL}/{output_file.name}"
    mobile_response = client.get(mobile_url)
    mobile_response.raise_for_status()
    mobile_text = mobile_response.text
    mobile_date = xml_date(mobile_text, "startTime") or xml_date(mobile_text, "endTime")
    if mobile_date == target_date:
        output_file.write_bytes(mobile_response.content)


def fetch_webtrak_mobile_data(start_time=WEBTRAK_START_TIME, data_dir=DATA_DIR):
    target_date = date_from_start_time(start_time)
    output_dir = data_dir_for_date(target_date, data_dir)
    downloads = []
    seen_times = set()
    files = {}

    with httpx.Client(timeout=30.0) as client, ThreadPoolExecutor(
        max_workers=DOWNLOAD_WORKERS
    ) as pool:
        current_time = start_time
        output_dir.mkdir(parents=True, exist_ok=True)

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
                if not path.is_file():
                    downloads.append(pool.submit(fetch_mobile_for_date, client, path, target_date))

            current_time = window_end_time

        for download in downloads:
            download.result()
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


def main(fetch_data=False):
    target_date = date_from_start_time(WEBTRAK_START_TIME)
    if fetch_data:
        fetch_webtrak_mobile_data()

    day_dir = data_dir_for_date(target_date)
    files = sorted(day_dir.glob("*.mobile"))
    if not files:
        raise FileNotFoundError(f"No data files found in {day_dir}")

    matches = []
    for path in files:
        root = ET.parse(path).getroot()
        file_time = root.get("startTime") or root.get("endTime", "")
        if file_time[:10] == target_date.isoformat():
            matches.extend(matching_rows(radar_rows(root)))

    passes = []
    previous_track = previous_time = None
    matches.sort(key=lambda item: (item[0]["track_id"], item[0]["timestamp"]))
    for row, distance_feet in matches:
        match = (row, distance_feet)
        timestamp = datetime.strptime(row["timestamp"], "%Y%m%d%H%M%S")
        if (
            row["track_id"] != previous_track
            or (timestamp - previous_time).total_seconds() > 60
        ):
            passes.append(match)
        else:
            best_row, best_distance = passes[-1]
            if (distance_feet, row["altitude"]) < (best_distance, best_row["altitude"]):
                passes[-1] = match
        previous_track = row["track_id"]
        previous_time = timestamp

    print(f"Aircraft passes for {target_date}\n")
    headers = ["#", "Time", "Altitude (ft)", "Boundary dist. (ft)", "Departure Airport",
               "Destination Airport", "Flight status", "Callsign", "Aircraft", "Tail number"]
    rows = []
    features = []
    status_labels = {"A": "Arriving", "D": "Departing", "O": "Overflight"}
    for count, (row, distance_feet) in enumerate(
        sorted(passes, key=lambda match: match[0]["timestamp"]),
        start=1,
    ):
        timestamp = row["timestamp"]
        altitude = row["altitude"]
        status = row["flight_status"]
        time = datetime.strptime(timestamp, "%Y%m%d%H%M%S").strftime("%I:%M:%S %p").lstrip("0")
        rows.append([str(count), time, f"{altitude:,.0f}", f"{distance_feet:,.1f}",
                     row["departure"] or "—", row["destination"] or "—",
                     status_labels.get(status, status or "Unknown"),
                     row["callsign"], row["aircraft_type"], row["tail_number"]])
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
