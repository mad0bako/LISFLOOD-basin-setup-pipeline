import json
from pathlib import Path

import netCDF4 as nc
import numpy as np
import rasterio
from rasterio.transform import from_origin
from rasterio.warp import reproject, Resampling
from scipy.ndimage import distance_transform_edt

from pipeline_config import V2, soil_path

MAPS = V2/"maps"
SOIL = MAPS/"soilhyd"
SOIL.mkdir(parents=True, exist_ok=True)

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

def read_and_regrid(name):
    path = soil_path(name)

    with rasterio.open(path) as src:
        source = src.read(1).astype(np.float64)

        missing = ~np.isfinite(source)
        if src.nodata is not None:
            missing |= source == src.nodata
        missing |= source <= 0

        if missing.all():
            raise RuntimeError(f"{name}: нет валидных данных")

        indices = distance_transform_edt(
            missing,
            return_distances=False,
            return_indices=True,
        )
        source = source[tuple(indices)]

        destination = np.full(
            (rows, cols),
            np.nan,
            dtype=np.float64,
        )

        reproject(
            source=source,
            destination=destination,
            src_transform=src.transform,
            src_crs=src.crs,
            dst_transform=transform,
            dst_crs="EPSG:4326",
            dst_nodata=np.nan,
            resampling=Resampling.bilinear,
        )

    if not np.isfinite(destination[active]).all():
        raise RuntimeError(
            f"{name}: пропуски после перегридовки"
        )

    return destination

# SoilGrids:
# clay/sand/silt — g/kg;
# bdod — cg/cm3.
clay = read_and_regrid("clay")/1000.0
sand = read_and_regrid("sand")/1000.0
silt = read_and_regrid("silt")/1000.0
bulk_density = read_and_regrid("bdod")/100.0

texture_sum = clay+sand+silt

if np.any(texture_sum[active] <= 0):
    raise RuntimeError("Нулевая сумма почвенной текстуры")

clay /= texture_sum
sand /= texture_sum
silt /= texture_sum

if not (
    np.all((bulk_density[active] >= 0.5)
           & (bulk_density[active] <= 2.2))
):
    raise RuntimeError(
        "Неправдоподобная объёмная плотность"
    )

# Пористость из объёмной плотности:
# porosity = 1 - bulk density / particle density.
thetas = np.clip(
    1.0-bulk_density/2.65,
    0.30,
    0.65,
)

# Устойчивая оценка остаточной влажности
# по глинистой фракции.
thetar = np.clip(
    0.02+0.30*clay,
    0.03,
    0.20,
)

if np.any(thetas[active] <= thetar[active]+0.05):
    raise RuntimeError(
        "thetas недостаточно больше thetar"
    )

layer = {
    1: {
        "ksat": 25.0,
        "lambda": 0.22,
        "genua": 0.036,
    },
    2: {
        "ksat": 12.0,
        "lambda": 0.18,
        "genua": 0.020,
    },
    3: {
        "ksat": 6.0,
        "lambda": 0.15,
        "genua": 0.015,
    },
}

def save_nc(directory, name, data, units="1"):
    path = directory/f"{name}.nc"

    if np.ndim(data) == 0:
        data = np.full(
            (rows, cols),
            float(data),
            dtype=np.float32,
        )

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

# Сохраняем исходные свойства для контроля.
save_nc(SOIL, "clay_fraction", clay)
save_nc(SOIL, "sand_fraction", sand)
save_nc(SOIL, "silt_fraction", silt)
save_nc(
    SOIL,
    "bulk_density",
    bulk_density,
    "g cm-3",
)

# Гидравлические карты располагаются там,
# откуда их читает текущий референсный XML.
for suffix in ("1_f", "1_o", "2_f", "2_o", "3"):
    number = int(suffix[0])

    save_nc(MAPS, f"thetas{suffix}", thetas)
    save_nc(
        MAPS,
        f"ksat{suffix}",
        layer[number]["ksat"],
        "mm day-1",
    )
    save_nc(
        MAPS,
        f"lambda{suffix}",
        layer[number]["lambda"],
    )
    save_nc(
        MAPS,
        f"genua{suffix}",
        layer[number]["genua"],
        "cm-1",
    )

for number in (1, 2, 3):
    save_nc(MAPS, f"thetar{number}", thetar)

# Глубины соответствуют текущему XML.
for suffix in ("o", "f"):
    for number, depth in (
        (1, 100.0),
        (2, 300.0),
        (3, 500.0),
    ):
        save_nc(
            SOIL,
            f"soildepth{number}_{suffix}",
            depth,
            "mm",
        )

print("\nКонтроль по активной области:")
for name, data in {
    "clay": clay,
    "sand": sand,
    "silt": silt,
    "bulk_density": bulk_density,
    "thetas": thetas,
    "thetar": thetar,
}.items():
    print(
        name,
        "min=", round(float(data[active].min()), 4),
        "mean=", round(float(data[active].mean()), 4),
        "max=", round(float(data[active].max()), 4),
    )

print(
    "minimum thetas-thetar:",
    round(float(
        (thetas[active]-thetar[active]).min()
    ), 4),
)
