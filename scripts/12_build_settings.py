import json
import re
import shutil
from pathlib import Path

import netCDF4 as nc

from pipeline_config import REFERENCE_XML, V2, get

source = REFERENCE_XML
prerun = V2/"settings_PreRun.xml"
run = V2/"settings_Run.xml"

config = json.loads((V2/"config.json").read_text())

shutil.copy2(source, prerun)

def replace_concrete(text, name, value):
    pattern = re.compile(
        rf'(<textvar\s+name="{re.escape(name)}"\s+'
        rf'value=")(?!\$\()[^"]*(">)'
    )

    updated, count = pattern.subn(
        rf'\g<1>{value}\g<2>',
        text,
        count=1,
    )

    if count != 1:
        raise RuntimeError(
            f"Не найдено конкретное значение {name}"
        )

    return updated

text = prerun.read_text(encoding="utf-8")
with nc.Dataset(V2 / "meteo/tp.nc") as meteo:
    time = meteo.variables["time"]
    dates = nc.num2date(
        time[:],
        units=time.units,
        calendar=getattr(time, "calendar", "standard"),
    )
if not len(dates):
    raise RuntimeError("Meteorological forcing has no dates")
start_date = dates[0]
run_end_date = dates[-1]
prerun_days = max(1, int(get("run.prerun_days", 580)))
smoke_days = max(1, int(get("run.smoke_days", 10)))
prerun_end_date = dates[min(prerun_days, len(dates)) - 1]
smoke_end_date = dates[min(smoke_days, len(dates)) - 1]
fmt = lambda value: value.strftime("%d/%m/%Y 00:00")

# Исправляем ошибочные префиксы старого XML.
text = replace_concrete(text, "PrefixE0", "e0")
text = replace_concrete(text, "PrefixES0", "es0")
text = replace_concrete(text, "PrefixET0", "et0")

text = replace_concrete(
    text,
    "CalendarDayStart",
    fmt(start_date),
)
text = replace_concrete(
    text,
    "StepStart",
    fmt(start_date),
)
text = replace_concrete(
    text,
    "StepEnd",
    fmt(prerun_end_date),
)

# Гидропост привязывается к центру outlet-ячейки.
gauge = (
    f'{config["model_outlet_lon"]} '
    f'{config["model_outlet_lat"]}'
)
text = replace_concrete(text, "Gauges", gauge)

# PreRun.
text, count = re.subn(
    r'(<setoption\s+choice=")[01]("\s+name="InitLisflood"\s*/>)',
    r'\g<1>1\g<2>',
    text,
    count=1,
)
if count != 1:
    raise RuntimeError("InitLisflood не найден")

prerun.write_text(text, encoding="utf-8")

# Основной Run создаётся из уже исправленного PreRun.
run_text = text
run_text = replace_concrete(
    run_text,
    "StepEnd",
    fmt(run_end_date),
)

run_text, count = re.subn(
    r'(<setoption\s+choice=")[01]("\s+name="InitLisflood"\s*/>)',
    r'\g<1>0\g<2>',
    run_text,
    count=1,
)
if count != 1:
    raise RuntimeError("InitLisflood для Run не найден")

run.write_text(run_text, encoding="utf-8")

(V2/"out").mkdir(exist_ok=True)

print("Создан:", prerun)
print("Создан:", run)
print("Gauge:", gauge)

smoke = V2/"settings_Smoke.xml"
smoke_text = run.read_text(encoding="utf-8")

smoke_text = replace_concrete(
    smoke_text,
    "StepEnd",
    fmt(smoke_end_date),
)

smoke.write_text(smoke_text, encoding="utf-8")
print("Создан:", smoke)
