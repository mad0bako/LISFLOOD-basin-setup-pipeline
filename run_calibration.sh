#!/usr/bin/env bash
set -euo pipefail

ROOT="$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)"
export LISFLOOD_CALIBRATION_CONFIG="${LISFLOOD_CALIBRATION_CONFIG:-$ROOT/calibration.json}"
PIPELINE_CONFIG="${LISFLOOD_CONFIG:-$ROOT/pipeline.json}"

if [[ ! -f "$LISFLOOD_CALIBRATION_CONFIG" ]]; then
    echo "Configuration not found: $LISFLOOD_CALIBRATION_CONFIG" >&2
    echo "Copy calibration.example.json to calibration.json and edit periods." >&2
    exit 2
fi

if [[ -f "$PIPELINE_CONFIG" ]]; then
    CONDA_INIT="$(python3 - "$PIPELINE_CONFIG" <<'PY'
import json, sys
from pathlib import Path
cfg=json.loads(Path(sys.argv[1]).read_text(encoding='utf-8'))
print(cfg.get('environment', {}).get('conda_init', ''))
PY
)"
    CONDA_ENV="$(python3 - "$PIPELINE_CONFIG" <<'PY'
import json, sys
from pathlib import Path
cfg=json.loads(Path(sys.argv[1]).read_text(encoding='utf-8'))
print(cfg.get('environment', {}).get('conda_env', 'lisflood'))
PY
)"
    CONDA_INIT="${CONDA_INIT/#\~/$HOME}"
    if [[ -n "$CONDA_INIT" && -f "$CONDA_INIT" ]]; then
        source "$CONDA_INIT"
        conda activate "$CONDA_ENV"
    fi
fi

exec python3 "$ROOT/calibration/calibrate.py" "$@"
