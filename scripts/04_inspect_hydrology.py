from pathlib import Path

import geopandas as gpd
import numpy as np
import rasterio
from rasterio.transform import rowcol, xy
from rasterio.windows import Window

from pipeline_config import ACC, FDIR, WATERSHED, estimated_area_crs, get

acc_path = ACC
fdir_path = FDIR
gauge_lon = get("hydrology.outlet.longitude")
gauge_lat = get("hydrology.outlet.latitude")

catchment = gpd.read_file(
    WATERSHED
)
catchment = catchment.to_crs(estimated_area_crs(catchment))

catchment_area = float(
    catchment.geometry.area.sum()/1e6
)

with rasterio.open(acc_path) as ds:
    print("ACC:")
    print("  CRS:", ds.crs)
    print("  shape:", ds.shape)
    print("  resolution:", ds.res)
    print("  bounds:", ds.bounds)
    print("  nodata:", ds.nodata)

    acc = ds.read(1).astype(np.float64)
    transform = ds.transform

    valid = np.isfinite(acc)
    if ds.nodata is not None:
        valid &= acc != ds.nodata
    valid &= acc >= 0

    bounds_wgs84 = catchment.to_crs("EPSG:4326").total_bounds
    reference_lat = (
        gauge_lat if gauge_lat is not None
        else float((bounds_wgs84[1] + bounds_wgs84[3]) / 2.0)
    )
    pixel_dx = abs(ds.res[0])*111320*np.cos(
        np.radians(reference_lat)
    )
    pixel_dy = abs(ds.res[1])*111320
    pixel_area_km2 = pixel_dx*pixel_dy/1e6

    global_data = np.where(valid, acc, -np.inf)
    global_index = np.unravel_index(
        np.argmax(global_data),
        acc.shape,
    )
    global_lon, global_lat = xy(
        transform,
        global_index[0],
        global_index[1],
    )

    gauge_row = gauge_col = None
    if gauge_lon is not None and gauge_lat is not None:
        gauge_row, gauge_col = rowcol(transform, gauge_lon, gauge_lat)

    print("  площадь пикселя, км²:", pixel_area_km2)
    print("  площадь watershed, км²:", catchment_area)
    print(
        "  global maximum:",
        global_index,
        float(acc[global_index]),
        "cells ≈",
        float(acc[global_index]*pixel_area_km2),
        "км²;",
        float(global_lon),
        float(global_lat),
    )
    print(
        "  gauge row/col:",
        gauge_row,
        gauge_col,
    )

    if (gauge_row is not None and
        0 <= gauge_row < ds.height
        and 0 <= gauge_col < ds.width
    ):
        print(
            "  accumulation в точке поста:",
            float(acc[gauge_row, gauge_col]),
            "cells ≈",
            float(
                acc[gauge_row, gauge_col]
                * pixel_area_km2
            ),
            "км²",
        )

    for radius in (() if gauge_row is None else (0.005, 0.01, 0.02, 0.05)):
        radius_rows = int(
            np.ceil(radius/abs(ds.res[1]))
        )
        radius_cols = int(
            np.ceil(radius/abs(ds.res[0]))
        )

        r0 = max(0, gauge_row-radius_rows)
        r1 = min(ds.height, gauge_row+radius_rows+1)
        c0 = max(0, gauge_col-radius_cols)
        c1 = min(ds.width, gauge_col+radius_cols+1)

        local = np.where(
            valid[r0:r1, c0:c1],
            acc[r0:r1, c0:c1],
            -np.inf,
        )

        index = np.unravel_index(
            np.argmax(local),
            local.shape,
        )
        row = r0+index[0]
        col = c0+index[1]
        lon, lat = xy(transform, row, col)

        print(
            f"  max в радиусе {radius}°:",
            f"row={row} col={col}",
            f"lon={float(lon):.6f}",
            f"lat={float(lat):.6f}",
            f"acc={float(acc[row,col]):.0f}",
            f"area≈{float(acc[row,col]*pixel_area_km2):.1f} км²",
        )

with rasterio.open(fdir_path) as ds:
    fdir = ds.read(1)
    valid = np.ones(fdir.shape, dtype=bool)

    if ds.nodata is not None:
        valid &= fdir != ds.nodata

    values, counts = np.unique(
        fdir[valid],
        return_counts=True,
    )

    print("\nFDIR:")
    print("  CRS:", ds.crs)
    print("  shape:", ds.shape)
    print("  resolution:", ds.res)
    print("  nodata:", ds.nodata)
    print(
        "  codes:",
        dict(zip(
            values.tolist(),
            counts.tolist(),
        )),
    )
