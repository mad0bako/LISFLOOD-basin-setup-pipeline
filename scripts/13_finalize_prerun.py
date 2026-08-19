from pathlib import Path

import netCDF4 as nc
import numpy as np
from osgeo import gdal

from pipeline_config import V2

root = V2
mask_path = root/"maps/mask.map"
avg_path = root/"out/avgdis.nc"

ds = gdal.Open(str(mask_path))
mask = ds.GetRasterBand(1).ReadAsArray()
nodata = ds.GetRasterBand(1).GetNoDataValue()
ds = None

# В PCRaster mask вне бассейна равна нулю.
active = mask > 0
if nodata is not None:
    active &= mask != nodata

if not avg_path.exists():
    raise RuntimeError(f"Не найден {avg_path}")

with nc.Dataset(avg_path, "r+") as ds:
    var = ds.variables["avgdis"]
    array = np.ma.asarray(var[:])
    data = np.asarray(
        array.filled(np.nan),
        dtype=np.float64,
    )

    data[np.abs(data) > 1e20] = np.nan

    positive = data[
        active & np.isfinite(data) & (data > 0)
    ]

    fill = (
        float(np.min(positive))
        if positive.size
        else 0.001
    )

    missing = active & (
        ~np.isfinite(data) | (data < 0)
    )

    data[missing] = fill
    var[:] = data.astype(np.float32)

    remaining = active & (
        ~np.isfinite(data) | (data < 0)
    )

    if remaining.any():
        raise RuntimeError(
            f"avgdis: осталось {remaining.sum()} плохих ячеек"
        )

print("Активных ячеек:", int(active.sum()))
print("avgdis заполнено:", int(missing.sum()))
print("fill:", fill)
print(
    "avgdis active min/max:",
    float(data[active].min()),
    float(data[active].max()),
)

print("\nВыходные состояния:")

for path in sorted((root/"out").glob("*.nc")):
    with nc.Dataset(path) as ds:
        variables = [
            (name, var)
            for name, var in ds.variables.items()
            if var.ndim >= 2
        ]

        for name, var in variables:
            if var.ndim == 2:
                values = np.ma.asarray(
                    var[:]
                ).filled(np.nan)
                valid = np.isfinite(values[active])
                print(
                    path.name,
                    name,
                    var.shape,
                    f"valid={valid.sum()}/{active.sum()}",
                )
            else:
                print(
                    path.name,
                    name,
                    var.shape,
                )
