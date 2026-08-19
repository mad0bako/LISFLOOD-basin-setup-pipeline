import json
from collections import deque
from pathlib import Path

import numpy as np
import rasterio
from rasterio.transform import from_origin

from pipeline_config import ACC, FDIR, V2, get

config = json.loads((V2/"config.json").read_text())

rows = config["rows"]
cols = config["cols"]
res = config["resolution"]
west = config["west"]
north = config["north"]

outlet = (
    config["model_outlet_row"],
    config["model_outlet_col"],
)

with rasterio.open(V2/"grid/mask_005.tif") as ds:
    active = ds.read(1) == 1

with rasterio.open(ACC) as ds:
    acc = ds.read(1).astype(np.float64)
    src_transform = ds.transform
    src_nodata = ds.nodata
    src_crs = ds.crs

with rasterio.open(FDIR) as ds:
    fdir = ds.read(1)
    if ds.transform != src_transform:
        raise RuntimeError("acc/fdir transforms differ")

height, width = acc.shape

# Соответствие строк и столбцов 30-метровой сетки
# ячейкам целевой сетки.
src_y = (
    src_transform.f
    + (np.arange(height)+0.5)*src_transform.e
)
src_x = (
    src_transform.c
    + (np.arange(width)+0.5)*src_transform.a
)

src_to_row = np.floor(
    (north-src_y)/res
).astype(np.int32)

src_to_col = np.floor(
    (src_x-west)/res
).astype(np.int32)

source_rows = {
    row: np.flatnonzero(src_to_row == row)
    for row in range(rows)
}
source_cols = {
    col: np.flatnonzero(src_to_col == col)
    for col in range(cols)
}

# Pysheds: E, SE, S, SW, W, NW, N, NE.
source_steps = {
    1:   (0, 1),
    2:   (1, 1),
    4:   (1, 0),
    8:   (1, -1),
    16:  (0, -1),
    32:  (-1, -1),
    64:  (-1, 0),
    128: (-1, 1),
}

# PCRaster LDD-коды для целевой сетки.
pcr_codes = {
    (1, -1): 1,
    (1,  0): 2,
    (1,  1): 3,
    (0, -1): 4,
    (0,  0): 5,
    (0,  1): 6,
    (-1, -1): 7,
    (-1,  0): 8,
    (-1,  1): 9,
}

def flat(row, col):
    return row*cols+col

def unflat(index):
    return divmod(index, cols)

active_flat = {
    flat(row, col)
    for row, col in np.argwhere(active)
}
outlet_flat = flat(*outlet)

# Для каждой целевой ячейки берём 30-метровый пиксель
# с максимальным accumulation и следуем по его fdir.
initial_dest = {}
representative_acc = {}

for row, col in np.argwhere(active):
    index = flat(row, col)

    if index == outlet_flat:
        initial_dest[index] = None
        continue

    rr = source_rows[row]
    cc = source_cols[col]

    if not len(rr) or not len(cc):
        initial_dest[index] = None
        continue

    sub = acc[np.ix_(rr, cc)]

    if src_nodata is not None:
        usable = (
            np.isfinite(sub)
            & (sub != src_nodata)
            & (sub > 0)
        )
    else:
        usable = np.isfinite(sub) & (sub > 0)

    if not usable.any():
        initial_dest[index] = None
        continue

    values = np.where(usable, sub, -np.inf)
    local = np.unravel_index(
        np.argmax(values),
        values.shape,
    )

    sr = int(rr[local[0]])
    sc = int(cc[local[1]])
    representative_acc[index] = float(acc[sr, sc])

    destination = None

    for _ in range(2000):
        code = int(fdir[sr, sc])
        step = source_steps.get(code)

        if step is None:
            break

        nr = sr+step[0]
        nc = sc+step[1]

        if not (
            0 <= nr < height
            and 0 <= nc < width
        ):
            break

        tr = int(src_to_row[nr])
        tc = int(src_to_col[nc])

        if (
            0 <= tr < rows
            and 0 <= tc < cols
            and active[tr, tc]
            and (tr != row or tc != col)
        ):
            if abs(tr-row) <= 1 and abs(tc-col) <= 1:
                destination = flat(tr, tc)
            break

        sr, sc = nr, nc

    initial_dest[index] = destination

# Определяем ячейки, чья исходная цепочка действительно
# достигает outlet без цикла.
state = {}
good = set()

for start in active_flat:
    if start in state:
        continue

    path = []
    positions = {}
    current = start
    success = False

    while True:
        if current == outlet_flat:
            success = True
            break

        if current in good:
            success = True
            break

        if current in state:
            success = state[current]
            break

        if current in positions:
            success = False
            break

        positions[current] = len(path)
        path.append(current)

        destination = initial_dest.get(current)
        if destination is None:
            success = False
            break

        current = destination

    for index in path:
        state[index] = success
        if success:
            good.add(index)

good.add(outlet_flat)
state[outlet_flat] = True

# Разорванные ячейки подключаем кратчайшим путём
# к уже корректной речной сети.
final_dest = dict(initial_dest)
visited = set(good)
queue = deque(good)

neighbors = [
    (-1, -1), (-1, 0), (-1, 1),
    (0, -1),           (0, 1),
    (1, -1),  (1, 0),  (1, 1),
]

while queue:
    current = queue.popleft()
    row, col = unflat(current)

    for dr, dc in neighbors:
        nr, nc = row+dr, col+dc

        if not (
            0 <= nr < rows
            and 0 <= nc < cols
            and active[nr, nc]
        ):
            continue

        neighbor = flat(nr, nc)

        if neighbor in visited:
            continue

        # Новая ячейка течёт в уже подключённую.
        final_dest[neighbor] = current
        visited.add(neighbor)
        queue.append(neighbor)

if visited != active_flat:
    raise RuntimeError(
        f"Не подключено ячеек: "
        f"{len(active_flat-visited)}"
    )

final_dest[outlet_flat] = None

# Формируем PCRaster LDD.
ldd = np.zeros((rows, cols), dtype=np.uint8)

for index in active_flat:
    row, col = unflat(index)
    destination = final_dest[index]

    if destination is None:
        ldd[row, col] = 5
        continue

    dr, dc = (
        unflat(destination)[0]-row,
        unflat(destination)[1]-col,
    )

    code = pcr_codes.get((dr, dc))
    if code is None:
        raise RuntimeError(
            f"Не соседние ячейки: {(row,col)} -> "
            f"{unflat(destination)}"
        )

    ldd[row, col] = code

pits = np.argwhere((ldd == 5) & active)

if pits.tolist() != [[outlet[0], outlet[1]]]:
    raise RuntimeError(
        f"Неверные pits: {pits.tolist()}"
    )

# Накопленная площадь по итоговому LDD.
lat = north-res*(np.arange(rows)+0.5)
pixel_area = (
    res*111320.0
    * res*111320.0
    * np.cos(np.radians(lat))
    / 1e6
)

uparea = np.zeros(rows*cols, dtype=np.float64)
indegree = np.zeros(rows*cols, dtype=np.int32)

for index in active_flat:
    row, _ = unflat(index)
    uparea[index] = pixel_area[row]

    destination = final_dest[index]
    if destination is not None:
        indegree[destination] += 1

sources = deque(
    index for index in active_flat
    if indegree[index] == 0
)

processed = 0

while sources:
    index = sources.popleft()
    processed += 1

    destination = final_dest[index]
    if destination is None:
        continue

    uparea[destination] += uparea[index]
    indegree[destination] -= 1

    if indegree[destination] == 0:
        sources.append(destination)

if processed != len(active_flat):
    raise RuntimeError(
        "В итоговом LDD остался цикл"
    )

uparea = uparea.reshape(rows, cols)
channel_threshold = float(get("hydrology.channel_threshold_km2", 10.0))
channel = ((uparea >= channel_threshold) & active).astype(np.uint8)

transform = from_origin(
    west, north, res, res
)

profile = {
    "driver": "GTiff",
    "height": rows,
    "width": cols,
    "count": 1,
    "crs": "EPSG:4326",
    "transform": transform,
    "compress": "deflate",
    "tiled": True,
}

def save(name, data, dtype, nodata):
    with rasterio.open(
        V2/"grid"/name,
        "w",
        dtype=dtype,
        nodata=nodata,
        **profile,
    ) as ds:
        ds.write(data.astype(dtype), 1)

save("ldd_005.tif", ldd, "uint8", 0)
save(
    "uparea_ldd_005.tif",
    uparea,
    "float32",
    0,
)
save(
    "channel_ldd_005.tif",
    channel,
    "uint8",
    255,
)

print("Активных ячеек:", len(active_flat))
print("Исходно достигали outlet:", len(good))
print("Подключено восстановлением:", len(active_flat-good))
print("Pits:", pits.tolist())
print(
    "Площадь в outlet:",
    round(float(uparea[outlet]), 2),
    "км²",
)
print(
    "Канальных ячеек >=10 км²:",
    int(channel.sum()),
)
