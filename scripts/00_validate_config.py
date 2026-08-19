from pathlib import Path

import geopandas as gpd
import netCDF4 as nc
import rasterio

from pipeline_config import (
    ACC, DEM, ERA5, FDIR, LANDCOVER, REFERENCE_XML, ROOT, V2,
    USECASES, WATERSHED, get, soil_path,
)

required = {
    "watershed": WATERSHED,
    "DEM": DEM,
    "ERA5": ERA5,
    "land cover": LANDCOVER,
    "reference XML": REFERENCE_XML,
    "LISFLOOD use cases": USECASES,
    **{f"soil {name}": soil_path(name) for name in ("clay", "sand", "silt", "bdod")},
}
missing = [f"{label}: {path}" for label, path in required.items() if not path.exists()]
if missing:
    raise RuntimeError("Missing inputs:\n  " + "\n  ".join(missing))

gdf = gpd.read_file(WATERSHED)
if gdf.empty or gdf.crs is None:
    raise RuntimeError("Watershed must be non-empty and have a CRS")
if not bool(gdf.geometry.is_valid.all()):
    raise RuntimeError("Watershed contains invalid geometry")

with rasterio.open(DEM) as ds:
    if ds.crs is None:
        raise RuntimeError("DEM has no CRS")
    if ds.crs.to_epsg() != 4326:
        raise RuntimeError(
            "DEM must be EPSG:4326 because D8 aggregation currently uses a geographic grid"
        )
with rasterio.open(LANDCOVER) as ds:
    if ds.crs is None:
        raise RuntimeError("Land-cover raster has no CRS")

names = get("meteo.variables", {})
required_meteo = [names.get(k, k) for k in ("d2m", "ssrd", "t2m", "tp", "u10", "v10")]
with nc.Dataset(ERA5) as ds:
    absent = [name for name in required_meteo if name not in ds.variables]
    dimensions = get("meteo.dimensions", {})
    absent += [
        name for name in (
            dimensions.get("time", "valid_time"),
            dimensions.get("latitude", "latitude"),
            dimensions.get("longitude", "longitude"),
        ) if name not in ds.variables
    ]
    if absent:
        raise RuntimeError(f"ERA5 variables missing: {absent}")

for path in (V2 / "grid", V2 / "work", V2 / "meteo", V2 / "maps", V2 / "out", V2 / "lai", V2 / "tables"):
    path.mkdir(parents=True, exist_ok=True)

print("Configuration OK")
print("Workspace:", ROOT)
print("Model directory:", V2)
print("Watershed bounds:", gdf.to_crs("EPSG:4326").total_bounds.tolist())
print("Hydrology products:", ACC, FDIR)
