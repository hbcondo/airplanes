import io
import json
import unittest
from contextlib import redirect_stdout
from datetime import datetime
from pathlib import Path
from unittest.mock import patch

import distance


def run_main_for_date(date):
    """Run main() against data/<date> without writing any files.

    Returns (table rows including header, geojson); the geojson main() would have
    written is captured in memory instead.
    """
    output = io.StringIO()
    written = {}

    def capture_write(path, text, *args, **kwargs):
        written[path.name] = text

    with (
        patch.object(distance, "WEBTRAK_START_TIME", f"{date} 07:00:00"),
        patch.object(Path, "write_text", autospec=True, side_effect=capture_write),
        redirect_stdout(output),
    ):
        distance.main(fetch_data=False)

    table = [
        [cell.strip() for cell in line.strip("|").split("|")]
        for line in output.getvalue().splitlines() if line.startswith("|")
    ]
    return table, json.loads(written[f"matches-{date}.geojson"])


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
        (_, _, *rows), _ = run_main_for_date("2026-12-13")

        self.assertEqual(rows[1], ["2", "11:50:32 AM", "1,063", "618.5", "SLC", "LGB",
                                   "Arriving", "DAL1116", "DELTA AIR LINES INC", "Airline", "BCS1", "Medium",
                                   "N124DU"])

    def test_passes_for_2026_09_07(self):
        (_, _, *rows), geojson = run_main_for_date("2026-09-07")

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
