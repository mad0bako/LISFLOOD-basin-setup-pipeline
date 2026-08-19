import csv
import json
from pathlib import Path

import netCDF4 as nc
import numpy as np

from pipeline_config import V2, get

ROOT = V2
config = json.loads((ROOT/"config.json").read_text())

row = config["model_outlet_row"]
col = config["model_outlet_col"]

path = ROOT/"out/dis.nc"

with nc.Dataset(path) as ds:
    var = ds.variables["dis"]
    dis_shape = var.shape
    q = np.ma.asarray(
        var[:, row, col]
    ).filled(np.nan)

    time = ds.variables["time"]
    dates = nc.num2date(
        time[:],
        units=time.units,
        calendar=getattr(time, "calendar", "standard"),
    )

    finite_counts = []
    for index in (0, len(q)//2, len(q)-1):
        layer = np.ma.asarray(
            var[index]
        ).filled(np.nan)
        finite_counts.append(
            int(np.isfinite(layer).sum())
        )

print("Форма dis:", dis_shape)
print("Период:", dates[0], "-", dates[-1])
print("Outlet:", row, col)
print("NaN:", int(np.isnan(q).sum()), "/", q.size)
print("Отрицательных:", int(np.sum(q < 0)))
print("Min:", float(np.nanmin(q)))
print("Mean:", float(np.nanmean(q)))
print("Median:", float(np.nanmedian(q)))
print("P95:", float(np.nanpercentile(q, 95)))
print("P99:", float(np.nanpercentile(q, 99)))
print("Max:", float(np.nanmax(q)))
print("Конечных ячеек:", finite_counts)

if not np.isfinite(q).all():
    raise RuntimeError("Гидрограф содержит NaN/Inf")

if np.any(q < 0):
    raise RuntimeError("Гидрограф содержит отрицательные расходы")

if len(set(finite_counts)) != 1:
    raise RuntimeError(
        "Количество русловых ячеек меняется со временем"
    )

output = ROOT / "out" / get("run.hydrograph_filename", "Q_model.csv")

with output.open(
    "w",
    newline="",
    encoding="utf-8",
) as file:
    writer = csv.writer(file)
    writer.writerow(["DATE", "Q_model"])

    for date, value in zip(dates, q):
        writer.writerow([
            date.strftime("%Y-%m-%d"),
            f"{float(value):.8f}",
        ])

years = np.array([date.year for date in dates])

print("\nГодовые расходы:")
for year in np.unique(years):
    values = q[years == year]
    print(
        year,
        "days=", len(values),
        "mean=", round(float(np.mean(values)), 3),
        "max=", round(float(np.max(values)), 3),
    )

print("\nCSV:", output)
print("FULL RUN ПРОШЁЛ ПРОВЕРКУ")
