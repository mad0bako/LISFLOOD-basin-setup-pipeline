import json
from pathlib import Path

import netCDF4 as nc
import numpy as np

from pipeline_config import ERA5, V2, get

source = ERA5
target = V2 / "work/era5_native_crop.nc"
config = json.loads((V2 / "config.json").read_text())

variable_map = {
    name: get(f"meteo.variables.{name}", name)
    for name in ("d2m", "ssrd", "t2m", "tp", "u10", "v10")
}
variables = list(variable_map.values())
time_name = get("meteo.dimensions.time", "valid_time")
lat_name = get("meteo.dimensions.latitude", "latitude")
lon_name = get("meteo.dimensions.longitude", "longitude")

with nc.Dataset(source) as src:
    latitude = np.asarray(src.variables[lat_name][:])
    longitude = np.asarray(src.variables[lon_name][:])

    dy = float(np.median(np.abs(np.diff(latitude))))
    dx = float(np.median(np.abs(np.diff(longitude))))

    # Один исходный пиксель вокруг целевой области нужен
    # для корректной билинейной интерполяции.
    lat_mask = (
        (latitude >= config["south"] - dy) &
        (latitude <= config["north"] + dy)
    )
    lon_mask = (
        (longitude >= config["west"] - dx) &
        (longitude <= config["east"] + dx)
    )

    yi = np.flatnonzero(lat_mask)
    xi = np.flatnonzero(lon_mask)

    if not yi.size or not xi.size:
        raise RuntimeError("Целевая область не пересекается с ERA5")

    ys = slice(int(yi.min()), int(yi.max()) + 1)
    xs = slice(int(xi.min()), int(xi.max()) + 1)

    selected_lat = latitude[ys]
    selected_lon = longitude[xs]
    nt = len(src.dimensions[time_name])

    target.parent.mkdir(parents=True, exist_ok=True)

    with nc.Dataset(target, "w", format="NETCDF4") as dst:
        dst.setncatts(src.__dict__)
        dst.setncattr(
            "history",
            "ERA5-Land cropped before interpolation to LISFLOOD grid"
        )

        dst.createDimension("valid_time", nt)
        dst.createDimension("latitude", len(selected_lat))
        dst.createDimension("longitude", len(selected_lon))

        for name, source_name in (("valid_time", time_name), ("latitude", lat_name), ("longitude", lon_name)):
            source_var = src.variables[source_name]
            fill = getattr(source_var, "_FillValue", None)

            kwargs = {}
            if fill is not None:
                kwargs["fill_value"] = fill

            output_var = dst.createVariable(
                name,
                source_var.dtype,
                (name,),
                **kwargs,
            )

            attrs = {
                key: value
                for key, value in source_var.__dict__.items()
                if key != "_FillValue"
            }
            output_var.setncatts(attrs)

        dst.variables["valid_time"][:] = src.variables[time_name][:]
        dst.variables["latitude"][:] = selected_lat
        dst.variables["longitude"][:] = selected_lon

        for canonical_name, name in variable_map.items():
            source_var = src.variables[name]
            fill = getattr(source_var, "_FillValue", None)

            kwargs = {
                "zlib": True,
                "complevel": 4,
                "shuffle": True,
                "chunksizes": (
                    min(31, nt),
                    len(selected_lat),
                    len(selected_lon),
                ),
            }
            if fill is not None:
                kwargs["fill_value"] = fill

            output_var = dst.createVariable(
                canonical_name,
                source_var.dtype,
                ("valid_time", "latitude", "longitude"),
                **kwargs,
            )

            attrs = {
                key: value
                for key, value in source_var.__dict__.items()
                if key != "_FillValue"
            }
            output_var.setncatts(attrs)

            for start in range(0, nt, 366):
                stop = min(start + 366, nt)
                output_var[start:stop] = source_var[
                    start:stop, ys, xs
                ]

            print(canonical_name, output_var.shape)

        time = src.variables[time_name]
        dates = nc.num2date(
            time[[0, nt-1]],
            units=time.units,
            calendar=getattr(time, "calendar", "standard"),
        )

    print("Создан:", target)
    print("Размер:", nt, len(selected_lat), len(selected_lon))
    print(
        "Границы:",
        float(selected_lon.min()), float(selected_lat.min()),
        float(selected_lon.max()), float(selected_lat.max()),
    )
    print("Период:", dates[0], "-", dates[1])
