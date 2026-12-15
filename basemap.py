"""Street map tiles for the dashboard, from USGS The National Map (public domain, no key).

Tiles are cached on disk and copied into the page, so viewing it makes no network requests.
"""

from base64 import b64encode
from dataclasses import dataclass
from math import asinh, ceil, cos, floor, pi, radians, tan

TILE_URL = (
    "https://basemap.nationalmap.gov/arcgis/rest/services/USGSTopo/MapServer/tile/{z}/{y}/{x}"
)
ATTRIBUTION = "Map: USGS The National Map"
ZOOM = 16  # the most detailed level USGS publishes for this map
TILE_SIZE = 256
WORLD_SIZE = TILE_SIZE * 2**ZOOM
PADDING = 24  # pixels around the distance limit
MAX_ASPECT = 2  # tiles cover map panels up to twice as wide as they are tall
IMAGE_TYPES = {b"\xff\xd8\xff": "image/jpeg", b"\x89PNG": "image/png"}


def world_pixel(lon, lat):
    """Web Mercator pixel position at ZOOM."""
    return (lon + 180) / 360 * WORLD_SIZE, (1 - asinh(tan(radians(lat))) / pi) / 2 * WORLD_SIZE


def image_type(content):
    return next((kind for magic, kind in IMAGE_TYPES.items() if content.startswith(magic)), None)


@dataclass(frozen=True)
class MapFrame:
    """The part of the world the map shows; positions are pixels from its top left."""

    left: float
    top: float
    width: float
    height: float
    limit: float  # the distance limit, in pixels

    @classmethod
    def around(cls, boundary, max_distance_feet, earth_radius_feet):
        center_lat = sum(lat for _, lat in boundary) / len(boundary)
        feet_per_pixel = radians(360 / WORLD_SIZE) * earth_radius_feet * cos(radians(center_lat))
        limit = max_distance_feet / feet_per_pixel
        xs, ys = zip(*(world_pixel(lon, lat) for lon, lat in boundary))
        margin = limit + PADDING
        return cls(min(xs) - margin, min(ys) - margin,
                   max(xs) - min(xs) + 2 * margin, max(ys) - min(ys) + 2 * margin, limit)

    def position(self, lon, lat):
        x, y = world_pixel(lon, lat)
        return x - self.left, y - self.top

    def tiles(self):
        """(x, y) of each tile needed to fill a map panel showing this frame."""
        center = self.left + self.width / 2
        half_width = max(self.width, self.height * MAX_ASPECT) / 2
        # Narrow phones show a little more above and below the frame.
        extra_height = self.height / 4
        return [
            (x, y)
            for y in range(floor((self.top - extra_height) / TILE_SIZE),
                           ceil((self.top + self.height + extra_height) / TILE_SIZE))
            for x in range(floor((center - half_width) / TILE_SIZE),
                           ceil((center + half_width) / TILE_SIZE))
        ]


def tile_path(cache_dir, x, y):
    return cache_dir / f"{ZOOM}-{x}-{y}.tile"


def fetch_tiles(frame, cache_dir, get_content):
    """Download the tiles that aren't cached yet; get_content returns the bytes at a URL."""
    cache_dir.mkdir(parents=True, exist_ok=True)
    for x, y in frame.tiles():
        path = tile_path(cache_dir, x, y)
        if path.is_file():
            continue
        content = get_content(TILE_URL.format(z=ZOOM, x=x, y=y))
        if image_type(content):
            temp_file = path.with_suffix(".part")
            temp_file.write_bytes(content)
            temp_file.replace(path)


def load_tiles(frame, cache_dir):
    """Cached tiles as dicts of position and data URI; missing tiles are left out."""
    tiles = []
    for x, y in frame.tiles():
        path = tile_path(cache_dir, x, y)
        if not path.is_file():
            continue
        content = path.read_bytes()
        if kind := image_type(content):
            tiles.append({
                "x": x * TILE_SIZE - frame.left,
                "y": y * TILE_SIZE - frame.top,
                "source": f"data:{kind};base64,{b64encode(content).decode()}",
            })
    return tiles
