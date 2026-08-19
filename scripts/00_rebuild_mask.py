import json
from pathlib import Path

import geopandas as gpd
import numpy as np
import rasterio
from rasterio.features import rasterize
from rasterio.transform import from_origin

from pipeline_config import V2, WATERSHED, estimated_area_crs, get

v2 = V2
config = json.loads((v2/"config.json").read_text())

transform = from_origin(
    config["west"],
    config["north"],
    config["resolution"],
    config["resolution"],
)

gdf = gpd.read_file(
    WATERSHED
).to_crs("EPSG:4326")

mask = rasterize(
    [(geometry, 1) for geometry in gdf.geometry],
    out_shape=(config["rows"], config["cols"]),
    transform=transform,
    fill=0,
    all_touched=bool(get("grid.all_touched", False)),
    dtype=np.uint8,
)

# Outlet обязательно остаётся активным.
outlet = (
    config["model_outlet_row"],
    config["model_outlet_col"],
)
mask[outlet] = 1

profile = {
    "driver": "GTiff",
    "height": config["rows"],
    "width": config["cols"],
    "count": 1,
    "crs": "EPSG:4326",
    "transform": transform,
    "dtype": "uint8",
    "nodata": 255,
    "compress": "deflate",
    "tiled": True,
}

with rasterio.open(
    v2/"grid/mask_005.tif",
    "w",
    **profile,
) as ds:
    ds.write(mask, 1)

lat = (
    config["north"]
    - config["resolution"]
    * (np.arange(config["rows"])+0.5)
)

pixel_area = (
    config["resolution"]*111320
    * config["resolution"]*111320
    * np.cos(np.radians(lat))
    / 1e6
)

raster_area = float(
    (mask*pixel_area[:, None]).sum()
)

polygon_area = float(gdf.to_crs(estimated_area_crs(gdf)).area.sum()/1e6)

print("Активных ячеек:", int(mask.sum()))
print("Площадь маски:", round(raster_area, 2), "км²")
print("Площадь полигона:", round(polygon_area, 2), "км²")
print(
    "Отклонение:",
    round(
        100*(raster_area/polygon_area-1),
        2,
    ),
    "%",
)
