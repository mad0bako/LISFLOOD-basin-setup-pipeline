"""Shared configuration and path handling for the basin pipeline."""

from __future__ import annotations

import json
import os
from pathlib import Path


CONFIG_PATH = Path(
    os.environ.get(
        "LISFLOOD_CONFIG",
        Path(__file__).resolve().parents[1] / "pipeline.json",
    )
).expanduser().resolve()

if not CONFIG_PATH.exists():
    raise RuntimeError(
        f"Pipeline config not found: {CONFIG_PATH}. "
        "Copy pipeline.example.json to pipeline.json and edit it."
    )

SETTINGS = json.loads(CONFIG_PATH.read_text(encoding="utf-8"))
CONFIG_DIR = CONFIG_PATH.parent


def _resolve(value: str | Path, base: Path) -> Path:
    value = Path(os.path.expandvars(str(value))).expanduser()
    return value.resolve() if value.is_absolute() else (base / value).resolve()


ROOT = _resolve(SETTINGS.get("workspace", CONFIG_DIR), CONFIG_DIR)
V2 = _resolve(SETTINGS.get("model_dir", "v2"), ROOT)


def get(dotted: str, default=None):
    value = SETTINGS
    for key in dotted.split("."):
        if not isinstance(value, dict) or key not in value:
            return default
        value = value[key]
    return value


def input_path(name: str, default: str | None = None) -> Path:
    value = get(f"inputs.{name}", default)
    if value is None:
        raise KeyError(f"Missing required config value: inputs.{name}")
    return _resolve(value, ROOT)


def output_path(name: str, default: str) -> Path:
    return _resolve(get(f"outputs.{name}", default), ROOT)


WATERSHED = input_path("watershed", "watershed.shp")
DEM = input_path("dem", "dem.tif")
ERA5 = input_path("era5", "era5land_daily.nc")
LANDCOVER = input_path("landcover", "landcover.tif")
ACC = output_path("flow_accumulation", str(V2 / "work/acc_clip.tif"))
FDIR = output_path("flow_direction", str(V2 / "work/fdir_clip.tif"))
REFERENCE_XML = input_path("reference_xml", "reference_settings_PreRun.xml")
USECASES = input_path("lisflood_usecases", "lisflood-usecases")


def soil_path(name: str) -> Path:
    configured = get(f"inputs.soil.{name}", f"soilgrids/{name}.tif")
    return _resolve(configured, ROOT)


def estimated_area_crs(gdf):
    """Choose a local metric CRS instead of a basin-specific UTM zone."""
    crs = gdf.estimate_utm_crs()
    if crs is None:
        raise RuntimeError("Cannot determine a metric CRS for watershed area")
    return crs
