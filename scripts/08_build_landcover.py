import json
from pathlib import Path

import netCDF4 as nc
import numpy as np
import geopandas as gpd
import rasterio
from rasterio.mask import mask as raster_mask
from rasterio.transform import from_origin
from rasterio.warp import reproject, Resampling

from pipeline_config import LANDCOVER, V2, WATERSHED, get

MAPS = V2/"maps"
LANDUSE = MAPS/"landuse"
LANDUSE.mkdir(parents=True, exist_ok=True)

config = json.loads((V2/"config.json").read_text())

rows = config["rows"]
cols = config["cols"]
res = config["resolution"]
transform = from_origin(
    config["west"],
    config["north"],
    res,
    res,
)

lat = config["north"]-res*(np.arange(rows)+0.5)
lon = config["west"]+res*(np.arange(cols)+0.5)

with rasterio.open(V2/"grid/mask_005.tif") as ds:
    active = ds.read(1) == 1

with rasterio.open(LANDCOVER) as src:
    basin = gpd.read_file(WATERSHED).to_crs(src.crs)
    clipped, src_transform = raster_mask(
        src,
        [geometry.__geo_interface__ for geometry in basin.geometry],
        crop=True,
        filled=True,
    )
    lc = clipped[0]
    src_crs = src.crs
    nodata = src.nodata

valid = np.ones(lc.shape, dtype=bool)
if nodata is not None:
    valid &= lc != nodata

classes = get("landcover.classes", {})
forest_classes = classes.get("forest", [111, 116, 126])
sealed_classes = classes.get("sealed", [50])
water_classes = classes.get("water", [80, 90])
irrigated_classes = classes.get("irrigated", [40])
irrigated_fraction = float(get("landcover.irrigated_fraction", 0.30))

forest_source = np.where(
    valid,
    np.isin(lc, forest_classes).astype(np.float32),
    -9999.0,
)
sealed_source = np.where(
    valid,
    np.isin(lc, sealed_classes).astype(np.float32),
    -9999.0,
)
water_source = np.where(
    valid,
    np.isin(lc, water_classes).astype(np.float32),
    -9999.0,
)

# Класс 40 — сельхозугодья, но не всё сельское
# хозяйство является орошаемым.
irrigated_source = np.where(
    valid,
    np.where(np.isin(lc, irrigated_classes), irrigated_fraction, 0.0),
    -9999.0,
)

rice_source = np.where(
    valid,
    0.0,
    -9999.0,
)

other_source = np.where(
    valid,
    1.0
    - np.where(
        np.isin(lc, forest_classes),
        1.0, 0.0,
    )
    - np.where(np.isin(lc, sealed_classes), 1.0, 0.0)
    - np.where(
        np.isin(lc, water_classes),
        1.0, 0.0,
    )
    - np.where(np.isin(lc, irrigated_classes), irrigated_fraction, 0.0),
    -9999.0,
)

sources = {
    "fracforest": forest_source,
    "fracsealed": sealed_source,
    "fracwater": water_source,
    "fracirrigated": irrigated_source,
    "fracrice": rice_source,
    "fracother": other_source,
}

fractions = {}

for name, source_data in sources.items():
    destination = np.full(
        (rows, cols),
        -9999.0,
        dtype=np.float32,
    )

    reproject(
        source=source_data,
        destination=destination,
        src_transform=src_transform,
        src_crs=src_crs,
        src_nodata=-9999.0,
        dst_transform=transform,
        dst_crs="EPSG:4326",
        dst_nodata=-9999.0,
        resampling=Resampling.average,
    )

    destination[active] = np.clip(
        destination[active],
        0.0,
        1.0,
    )
    fractions[name] = destination

# Нормируем сумму фракций ровно к единице.
stack = np.stack([
    fractions["fracforest"],
    fractions["fracother"],
    fractions["fracirrigated"],
    fractions["fracwater"],
    fractions["fracsealed"],
    fractions["fracrice"],
])

bad = active & (
    ~np.isfinite(stack).all(axis=0)
    | (stack < 0).any(axis=0)
    | (stack > 1).any(axis=0)
)

if bad.any():
    raise RuntimeError(
        f"Некорректные land-cover ячейки: {bad.sum()}"
    )

total = stack.sum(axis=0)

if np.any(total[active] <= 0):
    raise RuntimeError("Нулевая сумма land-cover фракций")

stack[:, active] /= total[active]
stack[:, ~active] = -9999.0

names = [
    "fracforest",
    "fracother",
    "fracirrigated",
    "fracwater",
    "fracsealed",
    "fracrice",
]

fractions = {
    name: stack[index]
    for index, name in enumerate(names)
}

# 1=forest, 2=other, 3=irrigated,
# 4=water, 5=sealed, 6=rice.
landuse = np.full(
    (rows, cols),
    -9999.0,
    dtype=np.float32,
)
landuse[active] = (
    np.argmax(stack[:, active], axis=0)+1
)

def save_nc(directory, name, data, units="1"):
    path = directory/f"{name}.nc"
    output = np.asarray(data, np.float32).copy()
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

for name, data in fractions.items():
    save_nc(LANDUSE, name, data)

save_nc(MAPS, "landuse", landuse)

constants = {
    "cropcoef_f": 0.9,
    "cropcoef_i": 1.0,
    "cropcoef_o": 0.7,
    "cropgrpn_f": 1.0,
    "cropgrpn_i": 1.0,
    "cropgrpn_o": 1.0,
}

for name, value in constants.items():
    data = np.full(
        (rows, cols),
        value,
        dtype=np.float32,
    )
    save_nc(MAPS, name, data)

print("\nСредние фракции по бассейну:")
for name in names:
    print(
        name,
        round(float(fractions[name][active].mean()), 5),
    )

sum_check = sum(
    fractions[name] for name in names
)
print(
    "Сумма min/max:",
    float(sum_check[active].min()),
    float(sum_check[active].max()),
)
