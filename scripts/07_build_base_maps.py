import json
from pathlib import Path

import netCDF4 as nc
import numpy as np
import pcraster as pcr
import rasterio

from pipeline_config import V2

ROOT = V2
MAPS = ROOT/"maps"
MAPS.mkdir(parents=True, exist_ok=True)

config = json.loads((ROOT/"config.json").read_text())

rows = config["rows"]
cols = config["cols"]
res = config["resolution"]
west = config["west"]
north = config["north"]
outlet = (
    config["model_outlet_row"],
    config["model_outlet_col"],
)

lat = north-res*(np.arange(rows)+0.5)
lon = west+res*(np.arange(cols)+0.5)

with rasterio.open(ROOT/"grid/mask_005.tif") as ds:
    active = ds.read(1) == 1

with rasterio.open(ROOT/"grid/dem_full_005.tif") as ds:
    dem = ds.read(1).astype(np.float64)

with rasterio.open(ROOT/"grid/ldd_005.tif") as ds:
    ldd = ds.read(1).astype(np.uint8)

with rasterio.open(ROOT/"grid/uparea_ldd_005.tif") as ds:
    uparea_km2 = ds.read(1).astype(np.float64)

with rasterio.open(ROOT/"grid/channel_ldd_005.tif") as ds:
    channel = ds.read(1) == 1

# Геометрия ячеек.
dy = res*111320.0
dx = (
    res*111320.0
    * np.cos(np.radians(lat))
)
pixarea = dy*dx[:, None]*np.ones((rows, cols))
pixleng = np.sqrt(pixarea)

# Поверхностный уклон.
dzdx = np.gradient(dem, axis=1)/dx[:, None]
dzdy = np.gradient(dem, axis=0)/dy
gradient = np.sqrt(dzdx**2 + dzdy**2)
gradient = np.clip(gradient, 0.00001, 1.0)

# Длина русла зависит от направления LDD.
chanleng = pixleng.copy()

horizontal = np.isin(ldd, [4, 6])
vertical = np.isin(ldd, [2, 8])
diagonal = np.isin(ldd, [1, 3, 7, 9])

chanleng[horizontal] = np.broadcast_to(
    dx[:, None], (rows, cols)
)[horizontal]
chanleng[vertical] = dy
chanleng[diagonal] = np.sqrt(
    np.broadcast_to(
        dx[:, None]**2 + dy**2,
        (rows, cols),
    )[diagonal]
)

area = np.maximum(uparea_km2, 0.001)

# Параметры русла. В неканальных активных ячейках
# тоже сохраняются безопасные положительные значения.
chanbw = np.where(
    channel,
    np.clip(1.5*np.sqrt(area), 2.0, 500.0),
    2.0,
)
chanbnkf = np.where(
    channel,
    np.clip(0.27*area**0.26, 0.5, 15.0),
    0.5,
)
changrad = np.where(
    channel,
    np.clip(gradient, 0.00005, 0.05),
    0.001,
)
chanman = np.full((rows, cols), 0.04)
chanflpn = np.full((rows, cols), 0.10)
chans = np.full((rows, cols), 1.5)

mask_array = active.astype(np.float32)
outlet_array = np.zeros((rows, cols), np.float32)
outlet_array[outlet] = 1.0

latitude = np.broadcast_to(
    lat[:, None], (rows, cols)
).copy()

def save_nc(name, data, units="", long_name=""):
    path = MAPS/f"{name}.nc"
    output = np.asarray(data, dtype=np.float32).copy()
    output[~active] = -9999.0

    with nc.Dataset(path, "w", format="NETCDF4") as ds:
        ds.createDimension("lat", rows)
        ds.createDimension("lon", cols)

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
            name,
            "f4",
            ("lat", "lon"),
            fill_value=-9999.0,
            zlib=True,
            complevel=4,
        )
        var[:] = output
        var.missing_value = np.float32(-9999.0)

        if units:
            var.units = units
        if long_name:
            var.long_name = long_name

        ds.Conventions = "CF-1.8"

    print(path)

save_nc("mask", mask_array, "1", "Catchment mask")
save_nc("dem", dem, "m", "Mean elevation")
save_nc("ldd", ldd, "1", "PCRaster local drain direction")
save_nc(
    "upArea",
    uparea_km2*1e6,
    "m2",
    "Upstream area",
)
save_nc("chan", channel, "1", "Channel mask")
save_nc("gradient", gradient, "m m-1", "Surface gradient")
save_nc("latitude", latitude, "degrees_north", "Latitude")
save_nc("pixarea", pixarea, "m2", "Pixel area")
save_nc("pixleng", pixleng, "m", "Representative pixel length")
save_nc("cellsize", pixleng, "m", "Representative cell size")
save_nc("chanleng", chanleng, "m", "Channel length")
save_nc("chanbw", chanbw, "m", "Channel bottom width")
save_nc("chanbnkf", chanbnkf, "m", "Bankfull channel depth")
save_nc("changrad", changrad, "m m-1", "Channel gradient")
save_nc("chanman", chanman, "s m-1/3", "Channel Manning coefficient")
save_nc("chanflpn", chanflpn, "s m-1/3", "Floodplain Manning coefficient")
save_nc("chans", chans, "1", "Channel side slope")

# PCRaster-карты используют ту же clone-сетку.
pcr.setclone(rows, cols, res, west, north)

pcr.report(
    pcr.numpy2pcr(
        pcr.Boolean,
        active.astype(np.uint8),
        255,
    ),
    str(MAPS/"mask.map"),
)

pcr.report(
    pcr.numpy2pcr(
        pcr.Nominal,
        outlet_array.astype(np.int32),
        -9999,
    ),
    str(MAPS/"outlet.map"),
)

pcr.report(
    pcr.numpy2pcr(
        pcr.Ldd,
        ldd,
        0,
    ),
    str(MAPS/"ldd.map"),
)

print("\nАктивных ячеек:", int(active.sum()))
print("Канальных ячеек:", int(channel.sum()))
print("Outlet:", outlet)
print("LDD pits:", np.argwhere((ldd == 5) & active).tolist())
print(
    "Upstream area outlet:",
    round(float(uparea_km2[outlet]), 2),
    "км²",
)
print(
    "Gradient active min/max:",
    float(gradient[active].min()),
    float(gradient[active].max()),
)
