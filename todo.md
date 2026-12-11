All of these are in [distance.py](distance.py):

1. **Remove the database:** delete `init_db`, `open_readonly_db`, `index_mobile_file`, `radar_rows_from_db`, and the `index_data` option. `main` reads the day's `.mobile` files directly.
2. **Filter by location and altitude:** replace the LGB-arrivals filter (line 268) with any aircraft within 1,200 ft of `BOUNDARY` and at or below 1,200 ft altitude. Make both limits settings at the top of the file. The one-mile pre-filter is no longer needed.
3. **Convert altitude:** change meters to feet when reading each row. Allow up to 366 m (1,201 ft), since WebTrak rounds to whole meters.
4. **Read the category code:** add `row[7]` (`J`, `P`, `H` and so on) in `radar_rows`.
5. **List each pass:** group by `track_id` instead of callsign, and start a new pass after a gap of more than 60 seconds between matching points. Keep the closest point of each pass, using the lowest altitude to break ties.
6. **Update the output:** add category, airport and flight type to the CSV and GeoJSON, and leave the callsign blank when it matches the tail number.

**To check it:** run it for 2026-09-07, which should give **99 passes from 93 flights** in under 10 seconds or so. Then you can delete `data/index.sqlite`, but keep the `.mobile` files.

**Optional:** start at `00:00:00` to include overnight flights, download in parallel to speed up fetching, and check the path between radar points to catch brief passes.