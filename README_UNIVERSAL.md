# Универсальный pipeline LISFLOOD: подготовка нового бассейна и запуск

Это руководство исходит из следующей схемы:

- `era5land_daily.nc` уже подготовлен для всей страны и используется всеми бассейнами;
- `landcover_global.tif` хранится один раз и используется всеми бассейнами;
- для каждого нового бассейна отдельно создаются полигон водосбора, DEM и четыре файла SoilGrids;
- flow direction, accumulation, outlet, сетка LISFLOOD и остальные модельные карты создаются автоматически.

Не начинайте с `run_pipeline.sh`. Сначала выполните разделы 1–8 и сверьтесь с контрольным списком в разделе 9.

## 1. Однократная установка WSL и LISFLOOD

Этот раздел выполняется один раз на компьютере. В PowerShell от имени администратора:

```powershell
wsl --install
```

После перезагрузки откройте Ubuntu. Все дальнейшие команды выполняются в Ubuntu/WSL, а не в PowerShell.

```bash
sudo apt update
sudo apt install -y wget git build-essential file

wget https://repo.anaconda.com/miniconda/Miniconda3-latest-Linux-x86_64.sh -O ~/miniconda.sh
bash ~/miniconda.sh -b -p ~/miniconda3
source ~/miniconda3/etc/profile.d/conda.sh

conda create -n lisflood python=3.11 -y
conda activate lisflood
conda install -c conda-forge \
  gdal=3.12.2 pcraster netcdf4 "numpy<2" "xarray=2022.11.0" \
  dask pandas scipy rasterio geopandas shapely pyogrio affine \
  matplotlib openpyxl optuna scikit-image -y

pip install "GDAL==$(gdal-config --version)"
pip install lisflood-model
pip install elevation pysheds affine --no-deps
```

Проверка:

```bash
python -c "import lisflood; print('LISFLOOD OK')"
python -c "from osgeo import gdal; import pcraster, netCDF4, rasterio, geopandas, pysheds; print('dependencies OK')"
```

В каждом новом терминале активируйте окружение:

```bash
source ~/miniconda3/etc/profile.d/conda.sh
conda activate lisflood
```

## 2. Однократная загрузка справочных данных

Создайте общую структуру:

```bash
mkdir -p ~/lisflood-catchment/common
git clone https://github.com/ec-jrc/lisflood-usecases.git ~/lisflood-usecases
```

Положите два уже имеющихся больших файла сюда:

```text
/home/user/lisflood-catchment/common/era5land_daily.nc
/home/user/lisflood-catchment/common/landcover_global.tif
```

Имя пользователя `user` приведено как пример. В конфиге допустимы любые абсолютные пути.

Проверьте ERA5:

```bash
ncdump -h ~/lisflood-catchment/common/era5land_daily.nc | head -80
```

Обязательные суточные переменные: `d2m`, `ssrd`, `t2m`, `tp`, `u10`, `v10`. Ожидаемые координаты по умолчанию: `valid_time`, `latitude`, `longitude`. Другие имена можно указать в `pipeline.json`.

Проверьте land cover:

```bash
gdalinfo ~/lisflood-catchment/common/landcover_global.tif | head -40
```

Pipeline читает только окно текущего бассейна. Глобальный растр не загружается в память целиком.

## 3. Создание папки нового бассейна

Пример для бассейна `mybasin`:

```bash
mkdir -p ~/lisflood-catchment/mybasin/soilgrids
cd ~/lisflood-catchment/mybasin
```

Скопируйте bundle целиком. Если bundle находится на диске `D:` Windows:

```bash
cp -a /mnt/d/LisFLOOD/v2_pipeline_bundle/. \
  ~/lisflood-catchment/mybasin/

cd ~/lisflood-catchment/mybasin
chmod +x run_pipeline.sh
sed -i 's/\r$//' run_pipeline.sh
```

После копирования в папке должны быть как минимум:

```text
mybasin/
├── run_pipeline.sh
├── pipeline.example.json
├── reference_settings_PreRun.xml
├── scripts/
└── soilgrids/
```

## 4. Полигон бассейна

Полигон — единственный вход, который pipeline не может угадать. Экспортируйте водосбор из GIS или другого источника.

Для Shapefile положите рядом полный комплект:

```text
watershed.shp
watershed.shx
watershed.dbf
watershed.prj
```

Рекомендуемое место:

```text
/home/user/lisflood-catchment/mybasin/watershed.shp
```

Проверка геометрии, CRS и границ:

```bash
python - <<'PY'
import geopandas as gpd

gdf = gpd.read_file('watershed.shp')
print('Features:', len(gdf))
print('CRS:', gdf.crs)
print('Valid:', bool(gdf.geometry.is_valid.all()))
print('Bounds EPSG:4326:', gdf.to_crs('EPSG:4326').total_bounds)
PY
```

Требования:

- слой не пустой;
- CRS задан;
- геометрия валидна;
- границы находятся в ожидаемом регионе;
- полигон соответствует нужному outlet, а не административной границе.

Если геометрия невалидна, исправьте её в GIS до продолжения.

## 5. DEM для конкретного бассейна

DEM должен быть в `EPSG:4326` и покрывать бассейн с запасом. Pipeline самостоятельно рассчитает из него D8 flow direction и accumulation.

Сначала получите рекомендуемые границы с запасом `0.1°`:

```bash
python - <<'PY'
import geopandas as gpd

gdf = gpd.read_file('watershed.shp').to_crs('EPSG:4326')
west, south, east, north = gdf.total_bounds
buffer = 0.1
print(west-buffer, south-buffer, east+buffer, north+buffer)
PY
```

Подставьте четыре напечатанных числа в команду:

```bash
eio clip \
  -o dem.tif \
  --bounds WEST SOUTH EAST NORTH
```

Проверка:

```bash
gdalinfo dem.tif | head -40
```

Убедитесь, что вывод содержит `EPSG:4326`, разумное разрешение и значение NoData. Не обрезайте DEM строго по полигону: запас нужен для корректной гидрологии у границ бассейна.

## 6. SoilGrids для конкретного бассейна

Нужны четыре свойства верхнего слоя `0–5 cm`:

```text
soilgrids/clay.tif
soilgrids/sand.tif
soilgrids/silt.tif
soilgrids/bdod.tif
```

Следующий скрипт сам получает границы полигона, добавляет запас и скачивает данные ISRIC WCS:

```bash
python - <<'PY'
from pathlib import Path
import urllib.request
import geopandas as gpd

gdf = gpd.read_file('watershed.shp').to_crs('EPSG:4326')
west, south, east, north = gdf.total_bounds
buffer = 0.1
west, south, east, north = west-buffer, south-buffer, east+buffer, north+buffer

out = Path('soilgrids')
out.mkdir(exist_ok=True)
depth = '0-5cm'
template = (
    'https://maps.isric.org/mapserv?map=/map/{var}.map'
    '&SERVICE=WCS&VERSION=2.0.1&REQUEST=GetCoverage'
    '&COVERAGEID={var}_{depth}_mean'
    '&FORMAT=image/tiff'
    '&SUBSET=long({west},{east})'
    '&SUBSET=lat({south},{north})'
    '&SUBSETTINGCRS=http://www.opengis.net/def/crs/EPSG/0/4326'
    '&OUTPUTCRS=http://www.opengis.net/def/crs/EPSG/0/4326'
)

for var in ('clay', 'sand', 'silt', 'bdod'):
    url = template.format(
        var=var, depth=depth,
        west=west, east=east, south=south, north=north,
    )
    target = out / f'{var}.tif'
    print('Downloading', var, '->', target)
    urllib.request.urlretrieve(url, target)
    print('bytes:', target.stat().st_size)
PY
```

Проверка обязательна:

```bash
file soilgrids/*.tif
gdalinfo soilgrids/clay.tif | head -20
```

Каждый файл должен определяться как TIFF, а не HTML/XML-страница с сообщением об ошибке сервера.

## 7. Глобальный land cover

Отдельная ручная обрезка больше не обязательна. В `pipeline.json` можно указать общий файл:

```text
../common/landcover_global.tif
```

Скрипт `08_build_landcover.py` читает только окно полигона. Это принципиально важно: полный глобальный raster может требовать около 48 GiB памяти.

Если нужна ручная обрезанная копия, используйте GDAL:

```bash
gdalwarp \
  -cutline watershed.shp \
  -crop_to_cutline \
  -dstnodata 255 \
  -co COMPRESS=DEFLATE \
  ../common/landcover_global.tif \
  landcover_clip.tif
```

Тогда в конфиге укажите `landcover_clip.tif` вместо глобального файла.

Классы по умолчанию:

- `111`, `116`, `126` → forest;
- `50` → sealed;
- `80`, `90` → water;
- `40` → 30% irrigated и 70% other;
- остальные валидные классы → other.

Соответствие можно изменить в разделе `landcover` конфигурации.

## 8. Создание pipeline.json

В папке бассейна:

```bash
cp pipeline.example.json pipeline.json
nano pipeline.json
```

Для рекомендуемой структуры начало файла должно выглядеть так:

```json
{
  "workspace": ".",
  "model_dir": ".",
  "inputs": {
    "watershed": "watershed.shp",
    "dem": "dem.tif",
    "era5": "../common/era5land_daily.nc",
    "landcover": "../common/landcover_global.tif",
    "reference_xml": "reference_settings_PreRun.xml",
    "lisflood_usecases": "~/lisflood-usecases",
    "soil": {
      "clay": "soilgrids/clay.tif",
      "sand": "soilgrids/sand.tif",
      "silt": "soilgrids/silt.tif",
      "bdod": "soilgrids/bdod.tif"
    }
  }
}
```

Не сокращайте реальный файл до этого фрагмента: сохраните остальные разделы из шаблона.

Проверка синтаксиса JSON:

```bash
python -m json.tool pipeline.json >/dev/null && echo 'JSON OK'
```

В JSON нельзя использовать комментарии, одинарные кавычки и запятую после последнего элемента.

### Выбор outlet

Автоматический outlet по максимальному accumulation внутри водосбора:

```json
"outlet": {
  "mode": "max_accumulation",
  "longitude": null,
  "latitude": null,
  "snap_radius_degrees": 0.05
}
```

Если известны координаты гидропоста, предпочтительнее привязка к локальному максимуму accumulation:

```json
"outlet": {
  "mode": "near_point",
  "longitude": 71.4300,
  "latitude": 51.1600,
  "snap_radius_degrees": 0.05
}
```

Координаты задаются как longitude/latitude в `EPSG:4326`.

## 9. Что должно лежать в папке перед запуском

```text
~/lisflood-catchment/
├── common/
│   ├── era5land_daily.nc
│   └── landcover_global.tif
└── mybasin/
    ├── watershed.shp
    ├── watershed.shx
    ├── watershed.dbf
    ├── watershed.prj
    ├── dem.tif
    ├── soilgrids/
    │   ├── clay.tif
    │   ├── sand.tif
    │   ├── silt.tif
    │   └── bdod.tif
    ├── pipeline.json
    ├── pipeline.example.json
    ├── reference_settings_PreRun.xml
    ├── run_pipeline.sh
    └── scripts/
```

Дополнительно должен существовать:

```text
~/lisflood-usecases/
```

Не нужно заранее создавать `fdir`, `acc`, outlet, LDD, forcing или карты LISFLOOD — это работа автоматического pipeline.

## 10. Проверка перед тяжёлым запуском

```bash
cd ~/lisflood-catchment/mybasin
source ~/miniconda3/etc/profile.d/conda.sh
conda activate lisflood

bash ./run_pipeline.sh check
```

Если хотите запускать файл напрямую:

```bash
chmod +x run_pipeline.sh
./run_pipeline.sh check
```

`run_pipeline.sh: command not found` при вводе без `./` не является ошибкой pipeline: текущий каталог обычно не входит в `PATH`.

## 11. Автоматическая подготовка

```bash
bash ./run_pipeline.sh prepare
```

Этап выполняет:

1. аудит обязательных файлов и CRS;
2. построение целевой сетки и маски;
3. оконную обрезку ERA5 страны и интерполяцию forcing;
4. расчёт `tp`, `ta`, `e0`, `es0`, `et0`;
5. расчёт D8 flow direction и accumulation из DEM;
6. выбор outlet и построение LDD с одним pit;
7. создание русловых и базовых карт;
8. оконное чтение глобального land cover и расчёт фракций;
9. обработку SoilGrids;
10. создание LAI и вспомогательных карт;
11. аудит всех входных NetCDF;
12. создание `settings_PreRun.xml`, `settings_Smoke.xml` и `settings_Run.xml` по фактическим датам ERA5; исходный `reference_settings_PreRun.xml` остаётся неизменным.

При повторном запуске готовая гидрология переиспользуется. Чтобы пересчитать её после изменения DEM или полигона, задайте:

```json
"hydrology": {
  "rebuild": true
}
```

После успешного пересчёта верните `false`, чтобы не тратить время при следующих запусках.

## 12. PreRun, smoke и полный Run

Поэтапно:

```bash
bash ./run_pipeline.sh prerun
bash ./run_pipeline.sh smoke
bash ./run_pipeline.sh full
```

Или весь цикл одной командой:

```bash
bash ./run_pipeline.sh all
```

Итоговый гидрограф:

```text
out/Q_model.csv
```

## 13. Типичные ошибки

### Permission denied

```bash
chmod +x run_pipeline.sh
```

Или запускайте через `bash ./run_pipeline.sh ...`.

### JSONDecodeError в первой строке

`pipeline.json` пуст или повреждён:

```bash
cp pipeline.example.json pipeline.json
python -m json.tool pipeline.json
```

### Попытка выделить около 47.7 GiB для land cover

Используется старая версия `08_build_landcover.py`, которая читает глобальный raster полностью. Скопируйте обновлённый скрипт из bundle либо временно укажите обрезанный `landcover_clip.tif`.

### SoilGrids определяется как HTML/XML

Сервер вернул страницу ошибки вместо GeoTIFF. Удалите повреждённый файл и повторите загрузку.

### Outlet находится не у нужного гидропоста

Используйте `near_point` и проверьте порядок координат: сначала longitude, затем latitude.

## 14. Границы автоматизации

Pipeline создаёт технически согласованный набор входов и проверяет запуск LISFLOOD, но не выполняет гидрологическую калибровку. Эмпирические параметры русла, почвы, LAI и пороги каналов должны быть проверены для конкретного бассейна. Некалиброванный гидрограф нельзя считать окончательной оценкой стока.
