import csv
import httpx
import json
import sqlite3
from datetime import datetime
from math import cos, hypot, radians
from pathlib import Path
from urllib.parse import quote
import xml.etree.ElementTree as ET


DATA_DIR = Path(__file__).with_name("data")
DB_FILE = DATA_DIR / "index.sqlite"
WEBTRAK_BASE_URL = "https://webtrak-us02.emsbk.com/WebTrak/lgb3/data"
WEBTRAK_START_TIME = "2026-09-07 07:00:00"
MAX_DISTANCE_FEET = 5280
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
            "lon": lon,
            "lat": lat,
            "altitude": row[10],
            "speed": row[11] if len(row) > 11 else "",
            "tail_number": row[12] if len(row) > 12 else "",
        }


def init_db():
    DATA_DIR.mkdir(exist_ok=True)
    connection = sqlite3.connect(DB_FILE)
    connection.execute(
        """
        CREATE TABLE IF NOT EXISTS radar_rows (
            source_file TEXT NOT NULL,
            row_number INTEGER NOT NULL,
            date TEXT NOT NULL,
            timestamp TEXT NOT NULL,
            track_id TEXT NOT NULL,
            flight_status TEXT,
            airport TEXT,
            aircraft_type TEXT,
            callsign TEXT,
            lon REAL NOT NULL,
            lat REAL NOT NULL,
            altitude TEXT,
            speed TEXT,
            tail_number TEXT,
            PRIMARY KEY (source_file, row_number)
        )
        """
    )
    connection.execute(
        """
        CREATE TABLE IF NOT EXISTS indexed_files (
            source_file TEXT PRIMARY KEY
        )
        """
    )
    connection.execute(
        """
        CREATE INDEX IF NOT EXISTS idx_radar_rows_date_track_time
        ON radar_rows (date, track_id, timestamp)
        """
    )
    return connection


def open_readonly_db():
    if not DB_FILE.exists():
        raise FileNotFoundError(f"SQLite index not found: {DB_FILE}")

    return sqlite3.connect(f"file:{DB_FILE}?mode=ro", uri=True)


def index_mobile_file(connection, data_file, target_date):
    source_file = str(data_file.relative_to(DATA_DIR))
    already_indexed = connection.execute(
        "SELECT 1 FROM indexed_files WHERE source_file = ?",
        (source_file,),
    ).fetchone()
    if already_indexed:
        return

    data_text = data_file.read_text()
    data_date = xml_date(data_text, "startTime") or xml_date(data_text, "endTime")
    if data_date != target_date:
        return

    root = ET.fromstring(data_text)
    rows = [
        (
            source_file,
            row["row_number"],
            target_date.isoformat(),
            row["timestamp"],
            row["track_id"],
            row["flight_status"],
            row["airport"],
            row["aircraft_type"],
            row["callsign"],
            row["lon"],
            row["lat"],
            row["altitude"],
            row["speed"],
            row["tail_number"],
        )
        for row in radar_rows(root)
        if row["airport"] == "LGB" and row["flight_status"] == "A"
    ]

    connection.executemany(
        """
        INSERT OR IGNORE INTO radar_rows (
            source_file, row_number, date, timestamp, track_id, flight_status,
            airport, aircraft_type, callsign, lon, lat, altitude, speed,
            tail_number
        ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
        """,
        rows,
    )
    connection.execute(
        "INSERT OR IGNORE INTO indexed_files (source_file) VALUES (?)",
        (source_file,),
    )


def radar_rows_from_db(connection, target_date):
    cursor = connection.execute(
        """
        SELECT timestamp, track_id, flight_status, airport, aircraft_type,
               callsign, lon, lat, altitude, speed, tail_number
        FROM radar_rows
        WHERE date = ?
        ORDER BY track_id, timestamp
        """,
        (target_date.isoformat(),),
    )

    for row in cursor:
        yield {
            "timestamp": row[0],
            "track_id": row[1],
            "flight_status": row[2],
            "airport": row[3],
            "aircraft_type": row[4],
            "callsign": row[5],
            "lon": row[6],
            "lat": row[7],
            "altitude": row[8],
            "speed": row[9],
            "tail_number": row[10],
        }


def handle_window_from_xml(xml_text):
    root = ET.fromstring(xml_text)
    start_handle = root.attrib.get("startHandle")
    end_handle = root.attrib.get("endHandle")
    start_time = root.attrib.get("startTime")
    end_time = root.attrib.get("endTime")

    if start_handle and end_handle and end_time:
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


def fetch_mobile_file(client, handle, output_dir):
    output_file = output_dir / f"{handle}.mobile"

    if output_file.exists():
        return output_file, output_file.read_text(), False

    mobile_url = f"{WEBTRAK_BASE_URL}/{handle}.mobile"
    mobile_response = client.get(mobile_url)
    mobile_response.raise_for_status()
    output_file.write_bytes(mobile_response.content)
    return output_file, mobile_response.text, True


def fetch_webtrak_mobile_data(start_time=WEBTRAK_START_TIME, data_dir=DATA_DIR):
    target_date = date_from_start_time(start_time)
    output_dir = data_dir_for_date(target_date, data_dir)
    saved_files = []
    seen_times = set()
    seen_handles = set()

    with httpx.Client(timeout=30.0) as client:
        current_time = start_time
        output_dir.mkdir(parents=True, exist_ok=True)

        while current_time and current_time not in seen_times:
            seen_times.add(current_time)
            start_handle, end_handle, window_start_time, window_end_time = (
                handle_window_for_time(client, current_time)
            )

            window_date = datetime.strptime(window_start_time[:10], "%Y-%m-%d").date()
            if window_date != target_date:
                break

            for handle in range(int(start_handle), int(end_handle) + 1):
                handle = str(handle)
                if handle in seen_handles:
                    continue

                seen_handles.add(handle)
                output_file, mobile_text, downloaded = fetch_mobile_file(
                    client, handle, output_dir
                )

                mobile_date = xml_date(mobile_text, "startTime") or xml_date(
                    mobile_text, "endTime"
                )
                if mobile_date != target_date:
                    if downloaded:
                        output_file.unlink()
                    continue

                saved_files.append(output_file)

            current_time = window_end_time

    return saved_files


def main(fetch_data=False, index_data=False):
    target_date = date_from_start_time(WEBTRAK_START_TIME)
    if fetch_data:
        fetch_webtrak_mobile_data()

    connection = init_db() if index_data else open_readonly_db()

    matches_by_callsign = {}

    if index_data:
        data_files = sorted(data_dir_for_date(target_date).glob("*.mobile"))
        if not data_files:
            raise FileNotFoundError(f"No data files found in {data_dir_for_date(target_date)}")

        for data_file in data_files:
            index_mobile_file(connection, data_file, target_date)
        connection.commit()

    for row in radar_rows_from_db(connection, target_date):
        point = (row["lon"], row["lat"])
        distance_feet = point_to_polygon_distance(point, BOUNDARY)

        if distance_feet > MAX_DISTANCE_FEET:
            continue

        match = (
            distance_feet,
            row["track_id"],
            row["callsign"],
            row["aircraft_type"],
            row["tail_number"],
            row["timestamp"],
            row["lon"],
            row["lat"],
            row["altitude"],
        )
        callsign = row["callsign"] or row["track_id"]
        if (
            callsign not in matches_by_callsign
            or distance_feet < matches_by_callsign[callsign][0]
        ):
            matches_by_callsign[callsign] = match

    print(
        "count,distance_to_boundary_feet,track_id,callsign,aircraft_type,tail_number,"
        "timestamp,lon,lat,altitude"
    )
    features = []
    for count, match in enumerate(
        sorted(matches_by_callsign.values(), key=lambda match: match[5]),
        start=1,
    ):
        (
            distance_feet,
            track_id,
            callsign,
            aircraft_type,
            tail_number,
            timestamp,
            lon,
            lat,
            altitude,
        ) = match
        print(
            f"{count},{distance_feet:.1f},{track_id},{callsign},{aircraft_type},{tail_number},"
            f"{timestamp},{lon:.6f},{lat:.6f},{altitude}"
        )
        features.append(
            {
                "type": "Feature",
                "properties": {
                    "count": count,
                    "distance_to_boundary_feet": round(distance_feet, 1),
                    "track_id": track_id,
                    "callsign": callsign,
                    "aircraft_type": aircraft_type,
                    "tail_number": tail_number,
                    "timestamp": timestamp,
                    "altitude": altitude,
                },
                "geometry": {
                    "type": "Point",
                    "coordinates": [lon, lat],
                },
            }
        )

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
    main()
