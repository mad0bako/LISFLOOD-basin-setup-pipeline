import json
from pathlib import Path

import geopandas as gpd
import numpy as np
import rasterio
from rasterio.transform import from_origin, xy
from rasterio.warp import reproject, Resampling

from pipeline_config import ACC, DEM, V2, WATERSHED, estimated_area_crs, get

v2 = V2
config_path = v2/"config.json"
config = json.loads(config_path.read_text())

rows = config["rows"]
cols = config["cols"]
resolution = config["resolution"]

transform = from_origin(
    config["west"],
    config["north"],
    resolution,
    resolution,
)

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

# Полный DEM прямоугольника нужен для построения направления стока.
with rasterio.open(DEM) as src:
    dem = np.full(
        (rows, cols),
        -9999.0,
        dtype=np.float32,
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

with rasterio.open(
    v2/"grid/dem_full_005.tif",
    "w",
    dtype="float32",
    nodata=-9999.0,
    **profile,
) as dst:
    dst.write(dem, 1)

# Максимальный high-resolution accumulation внутри каждой новой ячейки.
with rasterio.open(ACC) as src:
    acc = np.zeros(
        (rows, cols),
        dtype=np.float64,
    )

    reproject(
        source=src.read(1),
        destination=acc,
        src_transform=src.transform,
        src_crs=src.crs,
        src_nodata=src.nodata,
        dst_transform=transform,
        dst_crs="EPSG:4326",
        dst_nodata=0.0,
        resampling=Resampling.max,
    )

    source_dx = abs(src.res[0])
    source_dy = abs(src.res[1])

# Площадь исходного пикселя с поправкой на широту.
target_lat = (
    config["north"]
    - resolution*(np.arange(rows)+0.5)
)

source_area = (
    source_dx*111320.0
    * source_dy*111320.0
    * np.cos(np.radians(target_lat))
)

uparea = (
    acc
    * source_area[:, None]
    / 1e6
).astype(np.float32)

mask = rasterio.open(
    v2/"grid/mask_005.tif"
).read(1) == 1

uparea[~mask] = 0.0
acc[~mask] = 0.0

maximum_uparea = float(np.nanmax(uparea))
if not np.isfinite(maximum_uparea) or maximum_uparea <= 0:
    raise RuntimeError(
        "Flow accumulation does not overlap the active model grid. "
        "Delete stale work/acc_clip.tif and work/fdir_clip.tif or set "
        "hydrology.rebuild=true, then rerun prepare."
    )

outlet_cfg = get("hydrology.outlet", {})
if outlet_cfg.get("mode", "max_accumulation") == "near_point":
    lon0 = float(outlet_cfg["longitude"])
    lat0 = float(outlet_cfg["latitude"])
    radius = float(outlet_cfg.get("snap_radius_degrees", 0.05))
    lon_grid = config["west"] + resolution * (np.arange(cols) + 0.5)
    lat_grid = config["north"] - resolution * (np.arange(rows) + 0.5)
    nearby = mask & ((lon_grid[None, :] - lon0) ** 2 + (lat_grid[:, None] - lat0) ** 2 <= radius ** 2)
    if not nearby.any():
        raise RuntimeError("No active model cell within outlet snap radius")
    candidate = np.where(nearby, uparea, -np.inf)
    outlet_row, outlet_col = np.unravel_index(np.argmax(candidate), candidate.shape)
else:
    outlet_row, outlet_col = np.unravel_index(np.argmax(uparea), uparea.shape)

outlet_lon, outlet_lat = xy(
    transform,
    outlet_row,
    outlet_col,
)

channel10 = (
    (uparea >= float(get("hydrology.channel_threshold_km2", 10.0))) & mask
).astype(np.uint8)

def save(path, data, dtype, nodata):
    with rasterio.open(
        path,
        "w",
        dtype=dtype,
        nodata=nodata,
        **profile,
    ) as dst:
        dst.write(data.astype(dtype), 1)

save(
    v2/"grid/accmax_005.tif",
    acc,
    "float64",
    0.0,
)
save(
    v2/"grid/uparea_source_005.tif",
    uparea,
    "float32",
    0.0,
)
save(
    v2/"grid/channel10_005.tif",
    channel10,
    "uint8",
    255,
)

watershed = gpd.read_file(
    WATERSHED
)
watershed = watershed.to_crs(estimated_area_crs(watershed))

config.update({
    "model_outlet_row": int(outlet_row),
    "model_outlet_col": int(outlet_col),
    "model_outlet_lon": float(outlet_lon),
    "model_outlet_lat": float(outlet_lat),
    "watershed_area_km2": float(
        watershed.geometry.area.sum()/1e6
    ),
})

config_path.write_text(
    json.dumps(config, indent=2),
    encoding="utf-8",
)

print("Сетка:", rows, cols)
print("Активных ячеек:", int(mask.sum()))
print("Канальных ячеек >=10 км²:", int(channel10.sum()))
print(
    "Outlet row/col:",
    outlet_row,
    outlet_col,
)
print(
    "Outlet center:",
    float(outlet_lon),
    float(outlet_lat),
)
print(
    "Maximum upstream area:",
    float(uparea[outlet_row, outlet_col]),
    "км²",
)
print(
    "Polygon area:",
    config["watershed_area_km2"],
    "км²",
)
