#!/usr/bin/env bash
set -euo pipefail

BUNDLE_DIR="$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)"
export LISFLOOD_CONFIG="${LISFLOOD_CONFIG:-$BUNDLE_DIR/pipeline.json}"
SCRIPTS="$BUNDLE_DIR/scripts"

if [[ ! -f "$LISFLOOD_CONFIG" ]]; then
    echo "Configuration not found: $LISFLOOD_CONFIG" >&2
    echo "Copy $BUNDLE_DIR/pipeline.example.json to pipeline.json and edit it." >&2
    exit 2
fi

read_config() {
    python3 - "$LISFLOOD_CONFIG" "$1" "$2" <<'PY'
import json, sys
from pathlib import Path
cfg = json.loads(Path(sys.argv[1]).read_text(encoding="utf-8"))
value = cfg
for key in sys.argv[2].split("."):
    value = value.get(key) if isinstance(value, dict) else None
    if value is None:
        break
print(sys.argv[3] if value is None else value)
PY
}

CONDA_INIT="$(read_config environment.conda_init '')"
CONDA_INIT="${CONDA_INIT/#\~/$HOME}"
CONDA_ENV="$(read_config environment.conda_env lisflood)"
if [[ -n "$CONDA_INIT" && -f "$CONDA_INIT" ]]; then
    source "$CONDA_INIT"
    conda activate "$CONDA_ENV"
fi

MODEL_ROOT="$(PYTHONPATH="$SCRIPTS" python3 -c 'from pipeline_config import V2; print(V2)')"
OUT="$MODEL_ROOT/out"

prepare() {
    python3 "$SCRIPTS/00_validate_config.py"
    python3 "$SCRIPTS/00_build_grid.py"
    python3 "$SCRIPTS/01_crop_era5.py"
    python3 "$SCRIPTS/02_build_meteo.py"
    python3 "$SCRIPTS/03_check_meteo.py"
    python3 "$SCRIPTS/04_build_hydrology.py"
    python3 "$SCRIPTS/04_inspect_hydrology.py"
    python3 "$SCRIPTS/05_prepare_hydro_grid.py"
    python3 "$SCRIPTS/00_rebuild_mask.py"
    python3 "$SCRIPTS/06_build_ldd.py"
    python3 "$SCRIPTS/07_build_base_maps.py"
    python3 "$SCRIPTS/08_build_landcover.py"
    python3 "$SCRIPTS/09_build_soil.py"
    python3 "$SCRIPTS/10_build_lai_ancillary.py"
    python3 "$SCRIPTS/11_validate_inputs.py"
    python3 "$SCRIPTS/12_build_settings.py"
}

prerun() {
    mkdir -p "$OUT"
    rm -f "$OUT"/*.nc "$OUT"/*.tss
    lisflood "$MODEL_ROOT/settings_PreRun.xml"
    python3 "$SCRIPTS/13_finalize_prerun.py"
}

clear_dynamic() {
    rm -f "$OUT/dis.nc" "$OUT/dis_run.tss" "$OUT/dis_prerun.tss" "$OUT"/thf*.nc
}

smoke() {
    clear_dynamic
    lisflood "$MODEL_ROOT/settings_Smoke.xml"
    python3 "$SCRIPTS/14_validate_run.py"
}

full() {
    if [[ ! -f "$OUT/avgdis.nc" || ! -f "$OUT/lzavin.nc" ]]; then
        echo "Run 'prerun' first." >&2
        exit 1
    fi
    clear_dynamic
    lisflood "$MODEL_ROOT/settings_Run.xml"
    python3 "$SCRIPTS/14_validate_run.py"
}

case "${1:-}" in
    check)   python3 "$SCRIPTS/00_validate_config.py" ;;
    prepare) prepare ;;
    prerun)  prerun ;;
    smoke)   smoke ;;
    full)    full ;;
    all)     prepare; prerun; smoke; full ;;
    *)
        echo "Usage: $0 {check|prepare|prerun|smoke|full|all}"
        echo "Config: LISFLOOD_CONFIG=/path/to/pipeline.json"
        exit 2
        ;;
esac
