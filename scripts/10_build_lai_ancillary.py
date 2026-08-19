import json
import shutil
from pathlib import Path

import netCDF4 as nc
import numpy as np
import pcraster as pcr
import rasterio
from scipy.ndimage import generic_filter

from pipeline_config import USECASES, V2, get

MAPS = V2/"maps"
LANDUSE = MAPS/"landuse"
LAI = V2/"lai"
TABLES = V2/"tables"

for directory in (MAPS, LANDUSE, LAI, TABLES):
    directory.mkdir(parents=True, exist_ok=True)

config = json.loads((V2/"config.json").read_text())

rows = config["rows"]
cols = config["cols"]
res = config["resolution"]
west = config["west"]
north = config["north"]

lat = north-res*(np.arange(rows)+0.5)
lon = west+res*(np.arange(cols)+0.5)

outlet = (
    config["model_outlet_row"],
    config["model_outlet_col"],
)

with rasterio.open(V2/"grid/mask_005.tif") as ds:
    active = ds.read(1) == 1

with rasterio.open(V2/"grid/dem_full_005.tif") as ds:
    dem = ds.read(1).astype(np.float64)

def save_nc(directory, name, data, units="1"):
    if np.ndim(data) == 0:
        data = np.full(
            (rows, cols),
            float(data),
            dtype=np.float32,
        )

    output = np.asarray(data, np.float32).copy()
    output[~active] = -9999.0
    path = directory/f"{name}.nc"

    with nc.Dataset(path, "w", format="NETCDF4") as ds:
        ds.createDimension("lat", rows)
        ds.createDimension("lon", cols)

        y = ds.createVariable("lat", "f8", ("lat",))
        x = ds.createVariable("lon", "f8", ("lon",))
        y[:] = lat
        x[:] = lon
        y.units = "degrees_north"
        y.standard_name = "latitude"
        x.units = "degrees_east"
        x.standard_name = "longitude"

        var = ds.createVariable(
            name,
            "f4",
            ("lat", "lon"),
            fill_value=-9999.0,
            zlib=True,
            complevel=4,
        )
        var[:] = output
        var.units = units
        var.missing_value = np.float32(-9999.0)

    print(path)

# Стандартное отклонение высоты в окне 3×3.
elvstd = generic_filter(
    dem,
    np.std,
    size=3,
    mode="nearest",
)

constants = {
    "mannings": (0.08, "s m-1/3"),
    "mannings_f": (0.08, "s m-1/3"),
    "mannings_o": (0.05, "s m-1/3"),
    "transevap": (1.0, "1"),
    "lzavin": (0.5, "1"),
    "lzthreshold": (0.5, "mm"),
    "fracmaxwater": (0.0, "1"),
    "gwbodies": (0.0, "1"),
    "gwbool5m": (0.0, "1"),
    "gwtbool5m": (0.0, "1"),
    "pop": (0.0, "persons"),
    "lair": (1.5, "1"),
}

save_nc(MAPS, "elvstd", elvstd, "m")

for name, (value, units) in constants.items():
    save_nc(MAPS, name, value, units)

save_nc(LANDUSE, "fracgwused", 0.0)
save_nc(LANDUSE, "fracncused", 0.0)

# Временную ось берём из официального lat/lon use case.
reference_path = USECASES / "LF_lat_lon_UseCase/lai/laio.nc"

with nc.Dataset(reference_path) as reference:
    reference_time = reference.variables["time"]
    time_values = np.asarray(reference_time[:])
    time_attributes = {
        name: reference_time.getncattr(name)
        for name in reference_time.ncattrs()
        if name != "_FillValue"
    }

if len(time_values) != 36:
    raise RuntimeError(
        f"Ожидалось 36 LAI-слоёв, получено {len(time_values)}"
    )

monthly_defaults = {
    "laio": np.array([
        0.3, 0.3, 0.8, 0.8,
        2.5, 2.5, 3.0, 3.0,
        1.5, 1.5, 0.3, 0.3,
    ]),
    "laif": np.array([
        0.5, 0.5, 1.0, 1.0,
        3.5, 3.5, 4.0, 4.0,
        2.5, 2.5, 0.5, 0.5,
    ]),
    "laii": np.array([
        0.1, 0.1, 0.2, 0.5,
        1.5, 3.0, 4.0, 3.5,
        1.5, 0.4, 0.1, 0.1,
    ]),
}
monthly_config = get("vegetation.lai_monthly", {})
monthly = {
    name: np.asarray(monthly_config.get(name, values), dtype=float)
    for name, values in monthly_defaults.items()
}
for name, values in monthly.items():
    if values.shape != (12,):
        raise RuntimeError(f"vegetation.lai_monthly.{name} must contain 12 values")

for name, monthly_values in monthly.items():
    profile = np.repeat(monthly_values, 3)
    path = LAI/f"{name}.nc"

    with nc.Dataset(path, "w", format="NETCDF4") as ds:
        ds.createDimension("time", 36)
        ds.createDimension("lat", rows)
        ds.createDimension("lon", cols)

        time = ds.createVariable(
            "time",
            time_values.dtype,
            ("time",),
        )
        time[:] = time_values
        for attr, value in time_attributes.items():
            time.setncattr(attr, value)

        y = ds.createVariable("lat", "f8", ("lat",))
        x = ds.createVariable("lon", "f8", ("lon",))
        y[:] = lat
        x[:] = lon
        y.units = "degrees_north"
        y.standard_name = "latitude"
        y.axis = "Y"
        x.units = "degrees_east"
        x.standard_name = "longitude"
        x.axis = "X"

        var = ds.createVariable(
            "lai",
            "f4",
            ("time", "lat", "lon"),
            fill_value=-9999.0,
            zlib=True,
            complevel=4,
            chunksizes=(1, rows, cols),
        )

        for index, value in enumerate(profile):
            layer = np.full(
                (rows, cols),
                value,
                dtype=np.float32,
            )
            layer[~active] = -9999.0
            var[index] = layer

        var.units = "m2/m2"
        var.standard_name = "leaf_area_index"
        var.long_name = f"Leaf area index: {name}"
        var.missing_value = np.float32(-9999.0)

    print(path, "min/max=", profile.min(), profile.max())

# Официальные lookup-таблицы.
reference_tables = USECASES / "LF_ETRS89_UseCase/tables"

for filename in (
    "laiofday.txt",
    "firstdayofmonth.txt",
):
    shutil.copy2(
        reference_tables/filename,
        TABLES/filename,
    )
    print(TABLES/filename)

# Совместимость с путями референсного XML.
pcr.setclone(rows, cols, res, west, north)

cropcoef = np.full(
    (rows, cols),
    -9999.0,
    dtype=np.float32,
)
cropcoef[active] = 0.7

pcr.report(
    pcr.numpy2pcr(
        pcr.Scalar,
        cropcoef,
        -9999.0,
    ),
    str(MAPS/"cropcoef_o.map"),
)

outlet_map = np.zeros(
    (rows, cols),
    dtype=np.int32,
)
outlet_map[outlet] = 1

pcr.report(
    pcr.numpy2pcr(
        pcr.Nominal,
        outlet_map,
        -9999,
    ),
    str(MAPS/"outlets_World.map"),
)

print("\nLAI time:", time_values.tolist())
print("ElvStd min/max:",
      float(elvstd[active].min()),
      float(elvstd[active].max()))
