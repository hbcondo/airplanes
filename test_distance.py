import io
import json
import unittest
from contextlib import redirect_stdout
from datetime import datetime
from pathlib import Path
from tempfile import TemporaryDirectory
from unittest.mock import patch

import distance


class DistanceTests(unittest.TestCase):
    def test_passes_for_2026_09_07(self):
        fixture_dir = distance.DATA_DIR / "2026-09-07"
        output = io.StringIO()
        with TemporaryDirectory() as temp_dir:
            with (
                patch.object(distance, "WEBTRAK_START_TIME", "2026-09-07 07:00:00"),
                patch.object(distance, "data_dir_for_date", return_value=fixture_dir),
                patch.object(distance, "DATA_DIR", Path(temp_dir)),
                redirect_stdout(output),
            ):
                distance.main(fetch_data=False)

            geojson = json.loads((Path(temp_dir) / "matches-2026-09-07.geojson").read_text())

        header, _, *rows = [
            [cell.strip() for cell in line.strip("|").split("|")]
            for line in output.getvalue().splitlines() if line.startswith("|")
        ]
        self.assertEqual(header, ["#", "Time", "Altitude (ft)", "Boundary dist. (ft)",
                                  "Departure Airport", "Destination Airport", "Flight status",
                                  "Callsign", "Aircraft", "Tail number"])
        self.assertEqual(len(rows), 99)
        points = [f["properties"] for f in geojson["features"] if f["geometry"]["type"] == "Point"]
        self.assertEqual(len({point["track_id"] for point in points}), 93)
        for row, point in zip(rows, points, strict=True):
            timestamp = datetime.strptime(point["timestamp"], "%Y%m%d%H%M%S")
            self.assertEqual(row[1], timestamp.strftime("%I:%M:%S %p").lstrip("0"))
            self.assertEqual(row[2], f"{point['altitude']:,.0f}")
            self.assertEqual(row[3], f"{point['distance_to_boundary_feet']:,.1f}")
            self.assertEqual(row[7:], [point["callsign"], point["aircraft_type"], point["tail_number"]])
