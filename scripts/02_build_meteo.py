import json
from pathlib import Path

import netCDF4 as nc
import numpy as np
import rasterio

from pipeline_config import V2

SOURCE = V2 / "work/era5_native_crop.nc"
OUTPUT = V2 / "meteo"
CONFIG = json.loads((V2 / "config.json").read_text())

CHUNK_DAYS = 31
OUTPUT.mkdir(parents=True, exist_ok=True)


def copy_attributes(source, target):
    for name in source.ncattrs():
        if name != "_FillValue":
            target.setncattr(name, source.getncattr(name))


def create_output(path, name, units, long_name, time_source,
                  lat, lon):
    ds = nc.Dataset(path, "w", format="NETCDF4")
    ds.createDimension("time", None)
    ds.createDimension("lat", len(lat))
    ds.createDimension("lon", len(lon))

    time = ds.createVariable(
        "time", time_source.dtype, ("time",)
    )
    copy_attributes(time_source, time)

    y = ds.createVariable("lat", "f8", ("lat",))
    x = ds.createVariable("lon", "f8", ("lon",))

    y[:] = lat
    x[:] = lon

    y.units = "degrees_north"
    y.standard_name = "latitude"
    y.axis = "Y"
    y.stored_direction = "decreasing"

    x.units = "degrees_east"
    x.standard_name = "longitude"
    x.axis = "X"

    var = ds.createVariable(
        name,
        "f4",
        ("time", "lat", "lon"),
        fill_value=-9999.0,
        zlib=True,
        complevel=4,
        shuffle=True,
        chunksizes=(
            CHUNK_DAYS,
            len(lat),
            len(lon),
        ),
    )
    var.units = units
    var.long_name = long_name
    var.missing_value = np.float32(-9999.0)

    ds.Conventions = "CF-1.8"
    ds.source = (
        "Daily ERA5-Land cropped to the basin and "
        "bilinearly interpolated to the 0.005 degree grid"
    )

    return ds


def fao56(temperature, dewpoint, solar, u10, v10, elevation):
    es = 0.6108 * np.exp(
        17.27 * temperature / (temperature + 237.3)
    )
    ea = 0.6108 * np.exp(
        17.27 * dewpoint / (dewpoint + 237.3)
    )

    delta = (
        4098.0 * es /
        (temperature + 237.3) ** 2
    )

    pressure = 101.3 * (
        (293.0 - 0.0065 * elevation) / 293.0
    ) ** 5.26
    gamma = 0.000665 * pressure

    wind2 = np.sqrt(u10**2 + v10**2) * 0.7477

    longwave = (
        4.903e-9
        * (temperature + 273.16) ** 4
        * (
            0.34
            - 0.14 * np.sqrt(np.maximum(ea, 0.001))
        )
        * (
            1.35 * np.clip(solar / 30.0, 0.0, 1.0)
            - 0.35
        )
    )

    aerodynamic = (
        6.43
        * (1.0 + 0.536 * wind2)
        * np.maximum(es - ea, 0.0)
    )

    net_grass = 0.77 * solar - longwave
    net_water = 0.94 * solar - longwave
    net_soil = 0.80 * solar - longwave

    et0 = (
        0.408 * delta * net_grass
        + gamma
        * 900.0 / (temperature + 273.0)
        * wind2
        * (es - ea)
    ) / (
        delta + gamma * (1.0 + 0.34 * wind2)
    )

    # 0.408 converts net radiation from MJ/m2/day
    # to equivalent evaporation in mm/day.
    e0 = 0.408 * (
        delta * net_water + gamma * aerodynamic
    ) / (delta + gamma)

    es0 = 0.408 * (
        delta * net_soil + gamma * aerodynamic
    ) / (delta + gamma)

    return (
        np.maximum(e0, 0.0),
        np.maximum(es0, 0.0),
        np.maximum(et0, 0.0),
    )


resolution = CONFIG["resolution"]
rows = CONFIG["rows"]
cols = CONFIG["cols"]

target_lat = (
    CONFIG["north"]
    - resolution * (np.arange(rows) + 0.5)
)
target_lon = (
    CONFIG["west"]
    + resolution * (np.arange(cols) + 0.5)
)

with rasterio.open(
    V2 / "grid/dem_005.tif"
) as ds:
    elevation = ds.read(1).astype(np.float64)
    valid = elevation != ds.nodata
    elevation[~valid] = np.median(elevation[valid])

with nc.Dataset(SOURCE) as src:
    source_lat = np.asarray(
        src.variables["latitude"][:],
        dtype=np.float64,
    )
    source_lon = np.asarray(
        src.variables["longitude"][:],
        dtype=np.float64,
    )

    # Находим максимальный общий непрерывный период,
    # полностью заполненный для всех исходных переменных.
    source_names = [
        "tp", "t2m", "d2m",
        "ssrd", "u10", "v10",
    ]
    source_nt = len(src.dimensions["valid_time"])
    common = np.ones(source_nt, dtype=bool)

    for source_name in source_names:
        source_data = np.ma.asarray(
            src.variables[source_name][:]
        ).filled(np.nan)
        common &= np.isfinite(source_data).all(
            axis=(1, 2)
        )

    padded = np.r_[False, common, False]
    changes = np.diff(padded.astype(np.int8))
    starts = np.flatnonzero(changes == 1)
    ends = np.flatnonzero(changes == -1)

    if not len(starts):
        raise RuntimeError(
            "No common valid meteorological period"
        )

    longest = int(np.argmax(ends-starts))
    source_start = int(starts[longest])
    source_end = int(ends[longest])
    ntime = source_end-source_start

    time_var = src.variables["valid_time"]
    source_time = time_var[:]
    period_dates = nc.num2date(
        source_time[[source_start, source_end-1]],
        units=time_var.units,
        calendar=getattr(
            time_var, "calendar", "standard"
        ),
    )
    selected_dates = nc.num2date(
        source_time[source_start:source_end],
        units=time_var.units,
        calendar=getattr(time_var, "calendar", "standard"),
    )
    if any((right - left).days != 1 for left, right in zip(selected_dates[:-1], selected_dates[1:])):
        raise RuntimeError("Meteorological time axis is not continuous daily data")

    print(
        "Selected common period:",
        period_dates[0], "-",
        period_dates[1],
        f"({ntime} days)",
    )

    lat_order = np.argsort(source_lat)
    lon_order = np.argsort(source_lon)

    source_lat = source_lat[lat_order]
    source_lon = source_lon[lon_order]

    # Предварительно вычисленные индексы и веса
    # билинейной интерполяции.
    y0 = np.searchsorted(source_lat, target_lat) - 1
    x0 = np.searchsorted(source_lon, target_lon) - 1

    y0 = np.clip(y0, 0, len(source_lat)-2)
    x0 = np.clip(x0, 0, len(source_lon)-2)

    y1 = y0 + 1
    x1 = x0 + 1

    wy = (
        (target_lat-source_lat[y0])
        / (source_lat[y1]-source_lat[y0])
    )
    wx = (
        (target_lon-source_lon[x0])
        / (source_lon[x1]-source_lon[x0])
    )

    wy = wy[:, None]
    wx = wx[None, :]

    def read(name, begin, end):
        data = np.ma.asarray(
            src.variables[name][begin:end]
        ).filled(np.nan)

        return np.asarray(
            data[:, lat_order, :][:, :, lon_order],
            dtype=np.float64,
        )

    def interpolate(data):
        v00 = data[:, y0[:, None], x0[None, :]]
        v01 = data[:, y0[:, None], x1[None, :]]
        v10 = data[:, y1[:, None], x0[None, :]]
        v11 = data[:, y1[:, None], x1[None, :]]

        return (
            v00 * (1-wy) * (1-wx)
            + v01 * (1-wy) * wx
            + v10 * wy * (1-wx)
            + v11 * wy * wx
        )

    definitions = {
        "tp": (
            "mm/day",
            "Total precipitation",
        ),
        "ta": (
            "degree_Celsius",
            "Daily mean air temperature",
        ),
        "e0": (
            "mm/day",
            "Reference evaporation from open water",
        ),
        "es0": (
            "mm/day",
            "Reference evaporation from bare soil",
        ),
        "et0": (
            "mm/day",
            "Reference evapotranspiration",
        ),
    }

    outputs = {
        name: create_output(
            OUTPUT / f"{name}.nc",
            name,
            units,
            long_name,
            src.variables["valid_time"],
            target_lat,
            target_lon,
        )
        for name, (units, long_name)
        in definitions.items()
    }

    try:
        for output_begin in range(
            0, ntime, CHUNK_DAYS
        ):
            output_end = min(
                output_begin + CHUNK_DAYS,
                ntime,
            )
            begin = source_start + output_begin
            end = source_start + output_end

            tp = np.maximum(
                interpolate(read("tp", begin, end))
                * 1000.0,
                0.0,
            )

            temperature = (
                interpolate(read("t2m", begin, end))
                - 273.15
            )
            dewpoint = (
                interpolate(read("d2m", begin, end))
                - 273.15
            )
            solar = (
                interpolate(read("ssrd", begin, end))
                / 1e6
            )
            u10 = interpolate(read("u10", begin, end))
            v10 = interpolate(read("v10", begin, end))

            e0, es0, et0 = fao56(
                temperature,
                dewpoint,
                solar,
                u10,
                v10,
                elevation,
            )

            values = {
                "tp": tp,
                "ta": temperature,
                "e0": e0,
                "es0": es0,
                "et0": et0,
            }

            for name, data in values.items():
                if not np.isfinite(data).all():
                    raise RuntimeError(
                        f"{name}: NaN/Inf in {begin}:{end}"
                    )

                outputs[name].variables[name][
                    output_begin:output_end
                ] = data.astype(np.float32)

                outputs[name].variables["time"][
                    output_begin:output_end
                ] = source_time[begin:end]

            print(
                f"Обработано {output_end}/{ntime}"
            )

    finally:
        for ds in outputs.values():
            ds.close()

print("Готово:", OUTPUT)
