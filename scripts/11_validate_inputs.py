import json
from pathlib import Path

import netCDF4 as nc
import numpy as np
import rasterio

from pipeline_config import V2

ROOT = V2
MAPS = ROOT/"maps"

config = json.loads((ROOT/"config.json").read_text())
rows, cols = config["rows"], config["cols"]

lat_ref = (
    config["north"]
    - config["resolution"]
    * (np.arange(rows)+0.5)
)
lon_ref = (
    config["west"]
    + config["resolution"]
    * (np.arange(cols)+0.5)
)

with rasterio.open(ROOT/"grid/mask_005.tif") as ds:
    active = ds.read(1) == 1

problems = []

required = [
    MAPS/"mask.map",
    MAPS/"outlets_World.map",
    MAPS/"cropcoef_o.map",
    MAPS/"ldd.nc",
    MAPS/"chan.nc",
    MAPS/"chanbw.nc",
    MAPS/"chanbnkf.nc",
    MAPS/"changrad.nc",
    MAPS/"chanleng.nc",
    MAPS/"chanman.nc",
    MAPS/"chans.nc",
    MAPS/"chanflpn.nc",
    MAPS/"gradient.nc",
    MAPS/"elvstd.nc",
    MAPS/"pixarea.nc",
    MAPS/"pixleng.nc",
    MAPS/"mannings_o.nc",
    MAPS/"mannings_f.nc",
]

for path in required:
    if not path.exists():
        problems.append(f"missing: {path}")

positive_prefixes = (
    "gradient", "changrad", "chanbw",
    "chanbnkf", "chanleng", "chanman",
    "chans", "chanflpn", "pixarea",
    "pixleng", "soildepth", "thetas",
    "thetar", "lambda", "genua", "ksat",
    "cropcoef", "cropgrpn", "mannings",
)

checked_maps = 0

for directory in (
    MAPS,
    MAPS/"soilhyd",
    MAPS/"landuse",
):
    for path in sorted(directory.glob("*.nc")):
        with nc.Dataset(path) as ds:
            variables = [
                name for name, var in ds.variables.items()
                if var.ndim == 2
            ]

            if not variables:
                continue

            var = ds.variables[variables[0]]
            data = np.ma.asarray(var[:]).filled(np.nan)

            if data.shape != (rows, cols):
                problems.append(
                    f"{path}: shape={data.shape}"
                )
                continue

            if "lat" not in ds.variables or "lon" not in ds.variables:
                problems.append(f"{path}: missing lat/lon")
                continue

            if not np.allclose(
                ds.variables["lat"][:],
                lat_ref,
                atol=1e-9,
            ):
                problems.append(f"{path}: latitude mismatch")

            if not np.allclose(
                ds.variables["lon"][:],
                lon_ref,
                atol=1e-9,
            ):
                problems.append(f"{path}: longitude mismatch")

            invalid = active & (
                ~np.isfinite(data)
                | (np.abs(data) >= 1e20)
            )

            if invalid.any():
                problems.append(
                    f"{path}: invalid={int(invalid.sum())}"
                )

            stem = path.stem.lower()
            if stem.startswith(positive_prefixes):
                nonpositive = active & (data <= 0)
                if nonpositive.any():
                    problems.append(
                        f"{path}: nonpositive="
                        f"{int(nonpositive.sum())}"
                    )

            checked_maps += 1

# Сумма land-cover фракций.
fraction_names = (
    "fracforest", "fracother",
    "fracirrigated", "fracwater",
    "fracsealed", "fracrice",
)

fraction_sum = np.zeros((rows, cols), np.float64)

for name in fraction_names:
    path = MAPS/"landuse"/f"{name}.nc"
    with nc.Dataset(path) as ds:
        fraction_sum += np.ma.asarray(
            ds.variables[name][:]
        ).filled(0)

error = np.abs(fraction_sum[active]-1.0)
if error.max() > 1e-5:
    problems.append(
        f"fraction sum error={error.max()}"
    )

# thetas обязана быть больше thetar.
for sat_name, res_name in (
    ("thetas1_o", "thetar1"),
    ("thetas1_f", "thetar1"),
    ("thetas2_o", "thetar2"),
    ("thetas2_f", "thetar2"),
    ("thetas3", "thetar3"),
):
    with nc.Dataset(MAPS/f"{sat_name}.nc") as ds:
        sat = np.ma.asarray(
            ds.variables[sat_name][:]
        ).filled(np.nan)

    with nc.Dataset(MAPS/f"{res_name}.nc") as ds:
        residual = np.ma.asarray(
            ds.variables[res_name][:]
        ).filled(np.nan)

    if np.any(sat[active] <= residual[active]):
        problems.append(
            f"{sat_name} <= {res_name}"
        )

# LDD: единственный pit совпадает с outlet.
with nc.Dataset(MAPS/"ldd.nc") as ds:
    ldd = np.ma.asarray(
        ds.variables["ldd"][:]
    ).filled(0)

pits = np.argwhere((ldd == 5) & active)
expected_pit = [[
    config["model_outlet_row"],
    config["model_outlet_col"],
]]

if pits.tolist() != expected_pit:
    problems.append(
        f"LDD pits={pits.tolist()}"
    )

# Метеоданные — полная проверка блоками.
ntime = None

for name in ("tp", "ta", "e0", "es0", "et0"):
    path = ROOT/"meteo"/f"{name}.nc"

    with nc.Dataset(path) as ds:
        var = ds.variables[name]

        if var.shape[1:] != (rows, cols):
            problems.append(
                f"{path}: shape={var.shape}"
            )
            continue

        if ntime is None:
            ntime = var.shape[0]
        elif var.shape[0] != ntime:
            problems.append(
                f"{path}: time mismatch"
            )

        for begin in range(0, var.shape[0], 31):
            data = np.ma.asarray(
                var[begin:begin+31]
            ).filled(np.nan)

            if not np.isfinite(data[:, active]).all():
                problems.append(
                    f"{path}: invalid block {begin}"
                )
                break

# LAI.
for filename in ("laio.nc", "laif.nc", "laii.nc"):
    path = ROOT/"lai"/filename

    with nc.Dataset(path) as ds:
        var = ds.variables["lai"]

        if var.shape != (36, rows, cols):
            problems.append(
                f"{path}: shape={var.shape}"
            )
            continue

        data = np.ma.asarray(var[:]).filled(np.nan)
        if not np.isfinite(data[:, active]).all():
            problems.append(f"{path}: invalid LAI")

print("Активных ячеек:", int(active.sum()))
print("Проверено статических NetCDF:", checked_maps)
print("Метеодней:", ntime)
print("LDD pits:", pits.tolist())
print(
    "Максимальная ошибка суммы фракций:",
    float(error.max()),
)

if problems:
    print("\nПРОБЛЕМЫ:")
    print("\n".join(problems))
    raise SystemExit(1)

print("\nВСЕ ВХОДНЫЕ ДАННЫЕ ПРОШЛИ ПРОВЕРКУ")
