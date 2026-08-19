import json
import math
from pathlib import Path

import geopandas as gpd
import numpy as np
import rasterio
from rasterio.features import rasterize
from rasterio.transform import from_origin
from rasterio.warp import reproject, Resampling

from pipeline_config import DEM, ROOT, V2, WATERSHED, get

GRID = V2/"grid"
GRID.mkdir(parents=True, exist_ok=True)

resolution = float(get("grid.resolution_degrees", 0.005))
buffer = float(get("grid.buffer_degrees", 0.01))

gdf = gpd.read_file(
    WATERSHED
).to_crs("EPSG:4326")

west0, south0, east0, north0 = gdf.total_bounds

west = math.floor(
    (west0-buffer)/resolution
)*resolution
south = math.floor(
    (south0-buffer)/resolution
)*resolution
east = math.ceil(
    (east0+buffer)/resolution
)*resolution
north = math.ceil(
    (north0+buffer)/resolution
)*resolution

cols = int(round((east-west)/resolution))
rows = int(round((north-south)/resolution))
transform = from_origin(
    west, north, resolution, resolution
)

mask = rasterize(
    [(geometry, 1) for geometry in gdf.geometry],
    out_shape=(rows, cols),
    transform=transform,
    fill=0,
    all_touched=bool(get("grid.all_touched", False)),
    dtype=np.uint8,
)

with rasterio.open(DEM) as src:
    dem = np.full(
        (rows, cols),
        -9999.0,
        np.float32,
    )

    reproject(
        source=src.read(1),
        destination=dem,
        src_transform=src.transform,
        src_crs=src.crs,
        src_nodata=src.nodata,
        dst_transform=transform,
        dst_crs="EPSG:4326",
        dst_nodata=-9999.0,
        resampling=Resampling.average,
    )

dem[(mask == 0) | ~np.isfinite(dem)] = -9999.0

profile = {
    "driver": "GTiff",
    "height": rows,
    "width": cols,
    "count": 1,
    "crs": "EPSG:4326",
    "transform": transform,
    "compress": "deflate",
    "tiled": True,
}

with rasterio.open(
    GRID/"dem_005.tif",
    "w",
    dtype="float32",
    nodata=-9999.0,
    **profile,
) as ds:
    ds.write(dem, 1)

with rasterio.open(
    GRID/"mask_005.tif",
    "w",
    dtype="uint8",
    nodata=255,
    **profile,
) as ds:
    ds.write(mask, 1)

config = {
    "resolution": resolution,
    "west": west,
    "south": south,
    "east": east,
    "north": north,
    "rows": rows,
    "cols": cols,
}

(V2/"config.json").write_text(
    json.dumps(config, indent=2),
    encoding="utf-8",
)

print("Сетка:", rows, cols)
print("Активных ячеек:", int(mask.sum()))
print("Границы:", west, south, east, north)
