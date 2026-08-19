"""Build high-resolution D8 flow direction and accumulation from the DEM."""

import geopandas as gpd
import numpy as np
import rasterio
from pysheds.grid import Grid
from rasterio.mask import mask

from pipeline_config import ACC, DEM, FDIR, V2, WATERSHED, get


def existing_hydrology_matches_basin():
    if not ACC.exists() or not FDIR.exists():
        return False
    basin = gpd.read_file(WATERSHED)
    with rasterio.open(ACC) as acc_ds, rasterio.open(FDIR) as fdir_ds:
        if (
            acc_ds.crs is None
            or fdir_ds.crs != acc_ds.crs
            or fdir_ds.transform != acc_ds.transform
            or fdir_ds.shape != acc_ds.shape
        ):
            return False
        west, south, east, north = basin.to_crs(acc_ds.crs).total_bounds
        bounds = acc_ds.bounds
        tolerance_x = abs(acc_ds.res[0]) * 2
        tolerance_y = abs(acc_ds.res[1]) * 2
        return (
            bounds.left <= west + tolerance_x
            and bounds.bottom <= south + tolerance_y
            and bounds.right >= east - tolerance_x
            and bounds.top >= north - tolerance_y
        )


if not bool(get("hydrology.rebuild", False)) and existing_hydrology_matches_basin():
    print("Using existing hydrology products:", ACC, FDIR)
    raise SystemExit(0)
elif ACC.exists() or FDIR.exists():
    print("Existing hydrology does not match this basin; rebuilding it from DEM")


buffer_degrees = float(get("hydrology.dem_buffer_degrees", 0.05))
work_dem = V2 / "work" / "hydrology_dem.tif"
work_fdir = V2 / "work" / "fdir_full.tif"
work_acc = V2 / "work" / "acc_full.tif"

basin_wgs84 = gpd.read_file(WATERSHED).to_crs("EPSG:4326")
buffered = basin_wgs84.copy()
buffered.geometry = buffered.geometry.buffer(buffer_degrees)

with rasterio.open(DEM) as src:
    geometry = buffered.to_crs(src.crs).geometry
    image, transform = mask(
        src,
        [item.__geo_interface__ for item in geometry],
        crop=True,
        filled=True,
    )
    profile = src.profile.copy()
    profile.update(
        height=image.shape[1],
        width=image.shape[2],
        transform=transform,
        count=1,
        compress="deflate",
    )
    work_dem.parent.mkdir(parents=True, exist_ok=True)
    with rasterio.open(work_dem, "w", **profile) as dst:
        dst.write(image[0], 1)

grid = Grid.from_raster(str(work_dem))
dem = grid.read_raster(str(work_dem))
pit_filled = grid.fill_pits(dem)
depression_filled = grid.fill_depressions(pit_filled)
conditioned = grid.resolve_flats(depression_filled)
dirmap = (64, 128, 1, 2, 4, 8, 16, 32)
fdir = grid.flowdir(conditioned, dirmap=dirmap)
acc = grid.accumulation(fdir, dirmap=dirmap)
grid.to_raster(fdir, str(work_fdir))
grid.to_raster(acc, str(work_acc))

basin = basin_wgs84
for source, target, dtype, nodata in (
    (work_fdir, FDIR, "uint8", 0),
    (work_acc, ACC, "float64", 0.0),
):
    with rasterio.open(source) as src:
        geometry = basin.to_crs(src.crs).geometry
        image, transform = mask(
            src,
            [item.__geo_interface__ for item in geometry],
            crop=True,
            filled=True,
            nodata=nodata,
        )
        profile = src.profile.copy()
        profile.update(
            height=image.shape[1],
            width=image.shape[2],
            transform=transform,
            dtype=dtype,
            nodata=nodata,
            compress="deflate",
        )
        target.parent.mkdir(parents=True, exist_ok=True)
        with rasterio.open(target, "w", **profile) as dst:
            dst.write(image.astype(dtype))
    print("Created:", target)

print("Maximum source-cell accumulation:", float(np.nanmax(acc)))
