import csv

import netCDF4 as nc
import numpy as np
import rasterio

from pipeline_config import V2, get


names = ("tp", "ta", "e0", "es0", "et0")
with rasterio.open(V2 / "grid/mask_005.tif") as ds:
    active = ds.read(1) == 1
datasets = {name: nc.Dataset(V2 / f"meteo/{name}.nc") for name in names}

try:
    time = datasets["tp"].variables["time"]
    dates = nc.num2date(
        time[:], units=time.units,
        calendar=getattr(time, "calendar", "standard"),
    )
    years = np.array([date.year for date in dates])
    rows = []
    for year in np.unique(years):
        indices = np.flatnonzero(years == year)
        begin, end = int(indices[0]), int(indices[-1]) + 1
        row = {"year": int(year), "days": end - begin}
        for name in names:
            data = np.ma.asarray(
                datasets[name].variables[name][begin:end]
            ).filled(np.nan)[:, active]
            row[name] = float(
                np.nanmean(data) if name == "ta"
                else np.nanmean(np.nansum(data, axis=0))
            )
        rows.append(row)
        partial = " PARTIAL" if row["days"] not in (365, 366) else ""
        print(
            f"{year}: days={row['days']:3d} tp={row['tp']:7.1f} "
            f"ta={row['ta']:6.2f} e0={row['e0']:7.1f} "
            f"es0={row['es0']:7.1f} et0={row['et0']:7.1f}{partial}"
        )

    output = V2 / "meteo/annual_qc.csv"
    with output.open("w", newline="", encoding="utf-8") as file:
        writer = csv.DictWriter(file, fieldnames=("year", "days", *names))
        writer.writeheader()
        writer.writerows(rows)

    split_year = get("meteo.qc_split_year")
    complete = [row for row in rows if row["days"] in (365, 366)]
    before = [row["tp"] for row in complete if split_year is not None and row["year"] < int(split_year)]
    after = [row["tp"] for row in complete if split_year is not None and row["year"] >= int(split_year)]
    if before and after:
        ratio = float(np.mean(before) / np.mean(after))
        print(f"Precipitation scale ratio around {split_year}: {ratio:.3f}")
        if not 0.5 <= ratio <= 2.0:
            raise RuntimeError("Probable precipitation scale discontinuity")
    else:
        print("Precipitation split-year QC: skipped")
    print("CSV:", output)
finally:
    for dataset in datasets.values():
        dataset.close()
