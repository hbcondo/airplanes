import io
import json
import re
import unittest
from base64 import b64encode
from contextlib import redirect_stderr, redirect_stdout
from datetime import date, datetime
from hashlib import sha256
from pathlib import Path
from tempfile import TemporaryDirectory
from unittest.mock import patch

import basemap
import dashboard
import distance


def summary_for(count):
    return [["Passes", count], ["Flights", "1"], ["Lowest altitude (ft)", "900"],
            ["Median altitude (ft)", "1,050"], ["Closest boundary dist. (ft)", "12.5"],
            ["Median boundary dist. (ft)", "640.5"]]


def passes_at(*seconds, tail=""):
    start = datetime(2026, 12, 15, 20).timestamp()
    return [({"timestamp": datetime.fromtimestamp(start + value).strftime("%Y%m%d%H%M%S"),
              "track_id": str(number), "tail_number": tail}, 500.0)
            for number, value in enumerate(seconds)]


def run_main_for_date(date):
    """Run main() against data/<date> without writing any files.

    Returns (passes table rows including header, geojson, dashboard html); the files main()
    would have written are captured in memory instead.
    """
    output = io.StringIO()
    written = {}

    def capture_write(path, text, *args, **kwargs):
        written[path.name] = text

    with (
        patch.object(distance, "WEBTRAK_START_TIME", f"{date} 07:00:00"),
        patch.object(Path, "write_text", autospec=True, side_effect=capture_write),
        redirect_stdout(output),
        redirect_stderr(io.StringIO()),
    ):
        distance.main(fetch_data=False)

    # Blank lines separate the title, the passes table and the metrics that follow it.
    passes_table = output.getvalue().split("\n\n")[1]
    table = [
        [cell.strip() for cell in line.strip("|").split("|")]
        for line in passes_table.splitlines()
    ]
    geojson = json.loads(written[f"matches-{date}.geojson"])
    return table, geojson, written[f"dashboard-{date}.html"]


class DistanceTests(unittest.TestCase):
    def test_airline_code(self):
        self.assertEqual(distance.airline_code("SWA1234"), "SWA")
        self.assertEqual(distance.airline_code("UPS2905"), "UPS")
        self.assertEqual(distance.airline_code("SKW5821A"), "SKW")
        self.assertEqual(distance.airline_code("N124DU"), "")
        self.assertEqual(distance.airline_code("TFC"), "")
        self.assertEqual(distance.airline_code("CG2004"), "")
        self.assertEqual(distance.airline_code(""), "")

    def test_operator_type_without_registration(self):
        self.assertEqual(distance.operator_type("DAL1116", "N124DU", "J"), "Airline")
        self.assertEqual(distance.operator_type("SKW5821", "N618SK", "R"), "Airline")
        self.assertEqual(distance.operator_type("AMF1854", "N241DH", "T"), "Airline")
        self.assertEqual(distance.operator_type("N5292D", "N5292D", "P"), "Private")
        self.assertEqual(distance.operator_type("LN116AA", "N116AA", "B"), "Private")
        self.assertEqual(distance.operator_type("EJA512", "N512QS", "B"), "Private")
        self.assertEqual(distance.operator_type("CGVGC", "CGVGC", "P"), "Private")
        self.assertEqual(distance.operator_type("CG2004", "2004", "T"), "Military")
        self.assertEqual(distance.operator_type("KNG41", "165857", "T"), "Military")
        self.assertEqual(distance.operator_type("", "168160", "H"), "Military")
        self.assertEqual(distance.operator_type("POL10", "N223LA", "H"), "Other")
        self.assertEqual(distance.operator_type("", "", "H"), "Other")

    def test_operator_type_with_registration(self):
        government = {"registrant": "5", "fractional": False, "weight_class": "CLASS 1"}
        corporation = {"registrant": "3", "fractional": False, "weight_class": "CLASS 3"}
        llc = {"registrant": "7", "fractional": False, "weight_class": "CLASS 1"}
        self.assertEqual(distance.operator_type("POL10", "N223LA", "H", government), "Government")
        self.assertEqual(distance.operator_type("CHP51", "N139HP", "T", government), "Government")
        self.assertEqual(distance.operator_type("DAL1116", "N124DU", "J", corporation), "Airline")
        self.assertEqual(distance.operator_type("REH22", "N318RX", "H", llc), "Private")
        self.assertEqual(distance.operator_type("BT080", "N17080", "P", llc), "Private")
        self.assertEqual(distance.operator_type("", "168160", "H", government), "Military")

    def test_aircraft_size(self):
        wake = {"B738": "Medium", "B77W": "Heavy", "A388": "Super", "C172": "Light"}
        light = {"registrant": "5", "fractional": False, "weight_class": "CLASS 1"}
        heavy = {"registrant": "3", "fractional": False, "weight_class": "CLASS 3"}
        self.assertEqual(distance.aircraft_size("B738", wake), "Medium")
        self.assertEqual(distance.aircraft_size("A388", wake), "Super")
        self.assertEqual(distance.aircraft_size("AS50", wake, light), "Light")
        self.assertEqual(distance.aircraft_size("XXXX", wake, heavy), "")
        self.assertEqual(distance.aircraft_size("AS50", wake), "")

    def test_operator_name(self):
        def registration(name, registrant="3"):
            return {"registrant": registrant, "name": name, "fractional": False, "weight_class": ""}

        registrations = {
            "N224WN": registration("SOUTHWEST AIRLINES CO"),
            "N8880G": registration("SOUTHWEST AIRLINES CO"),
            "N8777Q": registration("UMB BANK NA TRUSTEE"),
            "N8711Q": registration("UMB BANK NA TRUSTEE"),
            "N8712Q": registration("UMB BANK NA TRUSTEE"),
            "N837SY": registration("BANK OF UTAH TRUSTEE"),
            "N5292D": registration("AFTCLOUD INC"),
            "N9690K": registration("SMITH JOHN", registrant="1"),
        }
        fleet_names = distance.fleet_operator_names(
            {"SWA": {"N224WN", "N8880G", "N8777Q", "N8711Q", "N8712Q"}, "SCX": {"N837SY"}},
            registrations,
        )
        self.assertEqual(fleet_names, {"SWA": "SOUTHWEST AIRLINES CO"})
        self.assertEqual(distance.operator_name("SWA2850", registrations["N8777Q"], fleet_names),
                         "SOUTHWEST AIRLINES CO")
        self.assertEqual(distance.operator_name("SCX8267", registrations["N837SY"], fleet_names), "")
        self.assertEqual(distance.operator_name("N5292D", registrations["N5292D"], fleet_names),
                         "AFTCLOUD INC")
        self.assertEqual(distance.operator_name("N9690K", registrations["N9690K"], fleet_names), "")
        self.assertEqual(distance.operator_name("ACA550", None, fleet_names), "")

    def test_count_by(self):
        values = ["—", "—", "—", "C", "B", "A", "A", "B", "A", "—"]
        track_ids = ["1", "2", "3", "4", "5", "6", "6", "7", "8", "9"]
        self.assertEqual(distance.count_by(values, track_ids), [
            ["A", "3", "30.0%", "2"],
            ["B", "2", "20.0%", "2"],
            ["C", "1", "10.0%", "1"],
            ["—", "4", "40.0%", "4"],
        ])

    def test_count_by_hour(self):
        timestamps = ["20261214130500", "20261214105900", "20261214130000", "20261214120000"]
        self.assertEqual(distance.count_by_hour(timestamps),
                         [["10 AM", "1"], ["11 AM", "0"], ["12 PM", "1"], ["1 PM", "2"]])

    def test_find_clusters(self):
        def sizes(*seconds, tail=""):
            found = distance.find_clusters(passes_at(*seconds, tail=tail))
            return [cluster["size"] for cluster in found]

        self.assertEqual(sizes(0, 100), [2])  # any size, however quiet the day
        self.assertEqual(sizes(0, 100, 250), [3])
        self.assertEqual(sizes(*range(0, 700, 100)), [7])
        self.assertEqual(sizes(0, 3000), [2])  # any number of minutes within the hour
        self.assertEqual(sizes(0, 3600), [])
        self.assertEqual(sizes(0, 5000, 5100, 5250, 10000), [3])
        self.assertEqual(sizes(0, 100, 4000, 4100, 4200, 4300), [2, 4])
        self.assertEqual(sizes(*range(0, 9000, 1000)), [])  # evenly spread, none stands out
        self.assertEqual(sizes(0, 1, 2, tail="N1"), [])  # one aircraft on several tracks
        self.assertEqual(sizes(3550, 3650), [])  # one on each side of 9 PM
        crossing = distance.find_clusters(passes_at(3500, 3550, 3650))
        self.assertEqual([(item["end"].hour, item["size"]) for item in crossing], [(20, 2)])

    def test_each_cluster_size_has_its_own_color(self):
        css = dashboard.read_template("dashboard.css")
        colors = dict(re.findall(r"\.cluster-(\d+) \{ background: (#\w+);", css))
        sizes = [str(size) for size in range(2, dashboard.LARGEST_COLORED_CLUSTER + 1)]
        self.assertEqual(list(colors), sizes)
        self.assertEqual(len(set(colors.values())), len(sizes))

    def test_hour_bars_for_2026_12_15(self):
        _, _, page = run_main_for_date("2026-12-15")
        self.assertIn("; cluster 8:33:08 PM, 8:34:48 PM, 8:34:49 PM (same plane), 8:37:14 PM;", page)
        self.assertIn(": 1 flyover;", page)
        self.assertNotRegex(page, r"\b1 flyovers\b")
        columns = re.findall(r"aria-label=\"[^\"]+: (\d+) flyovers?([^\"]*)\"", page)
        self.assertTrue(columns)
        for count, times in columns:
            self.assertEqual(len(re.findall(r"\d+:\d\d:\d\d", times)), int(count))

    def test_print_metrics_without_passes(self):
        output = io.StringIO()
        with redirect_stdout(output):
            distance.print_metrics(distance.build_metrics([], [], []))
        self.assertEqual(output.getvalue(), "")

    def test_dashboard_escapes_names_and_collapses_long_lists(self):
        operators = [["<script>x</script> & CO", "5", "29.4%", "5"]]
        operators += [[f"OP {number}", "1", "5.9%", "1"] for number in range(11)]
        operators += [["—", "1", "5.9%", "1"]]
        metrics = {"pass_count": 17, "clusters": [], "times": [], "summary": summary_for("17"),
                   "groups": {"Operator": operators}, "hours": [["7 AM", "17"]]}
        page = dashboard.render_dashboard(date(2026, 12, 14), metrics, None, [], 1300, 1200)
        self.assertNotIn("<script>x", page)
        self.assertIn("&lt;script&gt;x&lt;/script&gt; &amp; CO", page)
        self.assertEqual(page.count('<tr class="is-collapsed">'), 2)
        self.assertRegex(page, r'<tr class="is-unknown">\s*<th scope="row">\s*Not identified')

    def test_dashboard_counts_only_flyovers(self):
        metrics = {"pass_count": 4,
                   "clusters": [], "times": [], "summary": summary_for("4"),
                   "groups": {"Operator": [["OP", "4", "100.0%", "1"]]}, "hours": [["7 AM", "4"]]}
        page = dashboard.render_dashboard(date(2026, 12, 14), metrics, None, [], 1300, 1200)
        self.assertIn('<p class="muted">Flyovers</p>', page)
        for value in ("Top operator", "Altitude (ft)", "900", "1,050", "12.5", "640.5"):
            self.assertIn(value, page)
        self.assertNotIn("Flights", page)
        self.assertNotIn("<td>1</td>", page)
        self.assertNotRegex(page.split("<body>")[1], r"\b[Pp]asses\b")

    def test_dashboard_without_passes(self):
        page = dashboard.render_dashboard(date(2026, 12, 14), None, None, [], 1300, 1200)
        self.assertIn("No flyovers found.", page)
        self.assertNotIn('id="show-other-operators"', page)

    def test_dashboard_defaults_to_airlines(self):
        def metrics(operator):
            return {"pass_count": 1, "clusters": [], "times": [], "summary": summary_for("1"), "hours": [["7 AM", "1"]],
                    "groups": {"Operator": [[operator, "1", "100.0%", "1"]]}}

        page = dashboard.render_dashboard(
            date(2026, 12, 14), metrics("EVERYONE"), metrics("AIRLINE"), [], 1300, 1200
        )
        toggle = re.search(r'<input[^>]*id="show-other-operators"[^>]*>', page).group()
        self.assertNotIn("checked", toggle)
        self.assertIn('autocomplete="off"', toggle)
        # Each view has two parts, with the map between them.
        parts = re.split(r'<div class="view (airline|all)-view">', page)[1:]
        self.assertEqual(parts[::2], ["airline", "all", "airline", "all"])
        for view, content in zip(parts[::2], parts[1::2]):
            shown, hidden = ("AIRLINE", "EVERYONE") if view == "airline" else ("EVERYONE", "AIRLINE")
            self.assertIn(shown, content)
            self.assertNotIn(hidden, content)

    def test_dashboard_without_airline_passes(self):
        metrics = {"pass_count": 2, "clusters": [], "times": [], "summary": summary_for("2"), "hours": [["7 AM", "2"]],
                   "groups": {}}
        page = dashboard.render_dashboard(date(2026, 12, 14), metrics, None, [], 1300, 1200)
        self.assertIn("No airline flyovers found.", page)
        self.assertIn("Show other operators (2)", page)

    def test_build_airline_metrics(self):
        headers = ["Operator", "Operator Type", "Aircraft", "Size", "Flight Status"]
        rows, passes = [], []
        for hour, kind in (("08", "Private"), ("10", "Airline"), ("12", "Government")):
            rows.append([kind.upper(), kind, "B738", "Medium", "Arriving"])
            passes.append(({"track_id": hour, "altitude": 1000.0, "tail_number": "",
                            "timestamp": f"20261214{hour}0000"}, 500.0))
        metrics = distance.build_airline_metrics(headers, rows, passes)
        self.assertEqual(metrics["pass_count"], 1)
        self.assertEqual(metrics["groups"]["Operator"], [["AIRLINE", "1", "100.0%", "1"]])
        self.assertEqual(metrics["hours"], [["8 AM", "0"], ["9 AM", "0"], ["10 AM", "1"],
                                            ["11 AM", "0"], ["12 PM", "0"]])
        self.assertIsNone(distance.build_airline_metrics(headers, rows[:1], passes[:1]))

    def test_dashboard_coverage(self):
        morning = ("2026-12-14 07:00:00", "2026-12-14 07:00:29")
        following = ("2026-12-14 07:00:30", "2026-12-14 23:59:59")
        after_gap = ("2026-12-14 07:01:30", "2026-12-14 23:59:59")
        self.assertNotIn("notice", dashboard.render_coverage([following, morning]))
        self.assertIn("Partial day: data ends at 7:00 AM", dashboard.render_coverage([morning]))
        self.assertIn("No data from 7:00:30 AM to 7:01:30 AM",
                      dashboard.render_coverage([morning, after_gap]))

    def test_map_limit_matches_boundary_distance(self):
        frame = basemap.MapFrame.around(
            distance.BOUNDARY, distance.MAX_DISTANCE_FEET, distance.EARTH_RADIUS_FEET
        )
        corner_lon, corner_lat = min(distance.BOUNDARY, key=lambda point: point[1])
        south = (corner_lon, corner_lat - 0.003)
        feet = distance.point_to_segment_distance(south, distance.BOUNDARY[4], distance.BOUNDARY[5])
        start, end = (frame.position(*distance.BOUNDARY[index]) for index in (4, 5))
        x, y = frame.position(*south)
        dx, dy = end[0] - start[0], end[1] - start[1]
        t = max(0, min(1, ((x - start[0]) * dx + (y - start[1]) * dy) / (dx**2 + dy**2)))
        pixels = ((x - start[0] - t * dx) ** 2 + (y - start[1] - t * dy) ** 2) ** 0.5
        self.assertAlmostEqual(pixels / frame.limit * distance.MAX_DISTANCE_FEET, feet, delta=2)

    def test_dashboard_map(self):
        frame = basemap.MapFrame.around(
            distance.BOUNDARY, distance.MAX_DISTANCE_FEET, distance.EARTH_RADIUS_FEET
        )
        fields = {"#": "1", "Time": "", "Tail Number": "", "Operator Type": "Private",
                  "Callsign": "<img src=x>"}
        day_map = {"frame": frame, "boundary": distance.BOUNDARY, "tiles": [],
                   "points": [{"lon": -118.095, "lat": 33.78, "fields": fields}]}
        page = dashboard.render_dashboard(date(2026, 12, 14), None, None, [], 1300, 1200, day_map)
        self.assertIn('class="map-point is-other"', page)
        self.assertIn('class="map-boundary"', page)
        self.assertNotIn("<img src=x>", page)
        self.assertIn("street map is missing", page)
        script = re.search(r"<script>(.*)</script>", page, re.S).group(1)
        digest = b64encode(sha256(script.encode()).digest()).decode()
        self.assertIn(f"script-src 'sha256-{digest}'", page)

    def test_fetch_tiles_caches_only_images(self):
        frame = basemap.MapFrame.around(
            distance.BOUNDARY, distance.MAX_DISTANCE_FEET, distance.EARTH_RADIUS_FEET
        )
        with TemporaryDirectory() as folder:
            basemap.fetch_tiles(frame, Path(folder), lambda url: b"<html>error</html>")
            self.assertEqual(basemap.load_tiles(frame, Path(folder)), [])
            basemap.fetch_tiles(frame, Path(folder), lambda url: b"\xff\xd8\xffimage")
            self.assertEqual(len(basemap.load_tiles(frame, Path(folder))), len(frame.tiles()))

    def test_load_faa_data(self):
        if not distance.FAA_REGISTRY_FILE.is_file() or not distance.FAA_CHARACTERISTICS_FILE.is_file():
            self.skipTest("FAA data not downloaded")
        wake = distance.load_wake_categories()
        self.assertEqual((wake["BCS1"], wake["B77W"], wake["A388"]), ("Medium", "Heavy", "Super"))
        registrations = distance.load_registrations({"N223LA", "N512QS", "N124DU", "CGVGC", ""})
        self.assertEqual(set(registrations), {"N223LA", "N512QS", "N124DU"})
        self.assertEqual(registrations["N223LA"]["registrant"], "5")
        self.assertEqual(registrations["N223LA"]["name"], "LAPD AIR SUPPORT DIVISION")
        self.assertTrue(registrations["N512QS"]["fractional"])
        self.assertEqual(registrations["N124DU"]["weight_class"], "CLASS 3")

    def test_dal1116_pass_on_2026_12_13(self):
        (_, _, *rows), _, _ = run_main_for_date("2026-12-13")

        self.assertEqual(rows[1], ["2", "11:50:32 AM", "1,063", "618.5", "SLC", "LGB",
                                   "Arriving", "DAL1116", "DELTA AIR LINES INC", "Airline", "BCS1", "Medium",
                                   "N124DU"])

    def test_passes_for_2026_09_07(self):
        (_, _, *rows), geojson, page = run_main_for_date("2026-09-07")
        airline_count = sum(row[9] == "Airline" for row in rows)
        self.assertIn(f"Showing airlines only: {airline_count} of {len(rows)} flyovers", page)

        self.assertEqual(len(rows), 100)
        points = [f["properties"] for f in geojson["features"] if f["geometry"]["type"] == "Point"]
        self.assertEqual(len({point["track_id"] for point in points}), 94)
        for row, point in zip(rows, points, strict=True):
            timestamp = datetime.strptime(point["timestamp"], "%Y%m%d%H%M%S")
            self.assertEqual(row[1], timestamp.strftime("%I:%M:%S %p").lstrip("0"))
            self.assertEqual(row[2], f"{point['altitude']:,.0f}")
            self.assertEqual(row[3], f"{point['distance_to_boundary_feet']:,.1f}")
            self.assertEqual(row[7], point["callsign"])
            self.assertIn(row[9], {"Airline", "Private", "Government", "Military", "Other"})
            self.assertEqual(row[10], point["aircraft_type"])
            self.assertIn(row[11], {"Light", "Light/Medium", "Medium", "Heavy", "Super", "—"})
            self.assertEqual(row[12], point["tail_number"])
