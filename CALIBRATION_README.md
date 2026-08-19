# Универсальная калибровка LISFLOOD

Калибровка запускается в той же папке бассейна, где уже успешно выполнены `prerun`, `smoke` и `full`. Она не изменяет `settings_Run.xml`: лучший набор параметров сохраняется в отдельный `settings_Run_calibrated.xml`.

## 1. Что должно быть готово

Перед калибровкой должны существовать:

```text
settings_Run.xml
out/avgdis.nc
out/lzavin.nc
out/Q_model.csv
pipeline.json
```

Проверка исходной модели:

```bash
bash ./run_pipeline.sh full
```

## 2. Наблюдаемые расходы

Создайте каталог:

```bash
mkdir -p obs
```

Положите наблюдения в `obs/Q_obs.csv`:

```csv
DATE,Q_obs
2000-01-01,12.35
2000-01-02,11.82
2000-01-03,
```

Требования:

- одна строка на дату, без повторов;
- `DATE` в формате `YYYY-MM-DD`;
- `Q_obs` — среднесуточный расход в м³/с;
- отрицательные значения запрещены;
- пустое значение означает отсутствие наблюдения;
- зарегистрированный нулевой расход оставляется равным нулю.

Если в исходном файле другие названия колонок, укажите их в `calibration.json`.

## 3. Настройка калибровки

```bash
cp calibration.example.json calibration.json
nano calibration.json
```

Обязательно проверьте периоды:

```json
"periods": {
  "calibration_start": "2001-01-01",
  "calibration_end": "2017-12-31",
  "validation_start": "2018-01-01",
  "validation_end": null
}
```

Правила:

- между началом модельного Run и `calibration_start` должен оставаться прогрев;
- calibration и validation не пересекаются;
- validation не участвует в Optuna и используется только после выбора лучшего trial;
- `validation_end: null` означает конец периода `settings_Run.xml`.

Проверьте JSON:

```bash
python -m json.tool calibration.json >/dev/null && echo 'JSON OK'
```

## 4. Диапазоны параметров

По умолчанию оптимизируются:

| Параметр | Диапазон | Шкала |
|---|---:|---|
| SnowMeltCoef | 1–7 | linear |
| UpperZoneTimeConstant | 0.5–50 | log |
| LowerZoneTimeConstant | 100–3000 | log |
| GwPercValue | 0.05–2 | log |
| b_Xinanjiang | 0.1–1.5 | linear |
| CalChanMan | 0.2–5 | log |

Диапазоны являются стартовыми, а не универсально правильными. Слишком узкий диапазон прижимает optimum к границе; чрезмерно широкий увеличивает число необходимых trials.

Целевая функция учитывает KGE, logKGE, NSE, logNSE и штрафы за PBIAS и неправильную амплитуду. Веса находятся в разделе `optimization.score`.

## 5. Проверка готовности

```bash
chmod +x run_calibration.sh
sed -i 's/\r$//' run_calibration.sh
bash ./run_calibration.sh check
```

Проверка сообщает:

- период модели и наблюдений;
- число валидных дней calibration/validation;
- исходные значения и диапазоны параметров;
- отсутствующие файлы и ошибки дат.

## 6. Baseline

```bash
bash ./run_calibration.sh baseline
```

Во время расчёта терминал показывает heartbeat с прошедшим временем каждые 30 секунд. Полный вывод LISFLOOD записывается в `calibration/logs/baseline.log`; интервал настраивается через `progress_interval_seconds`.

Команда создаёт облегчённый `settings_Calibration.xml`, запускает текущие параметры и сохраняет:

```text
calibration/baseline_metrics.json
calibration/baseline_paired.csv
calibration/logs/baseline.log
```

Baseline нужен, чтобы доказать улучшение модели, а не только получить лучший номер trial.

## 7. Оптимизация

Например, целевые 30 успешно завершённых trials:

```bash
bash ./run_calibration.sh optimize --total-trials 30
```

Исследование хранится в SQLite:

```text
calibration/optuna.sqlite3
```

Запуск можно безопасно остановить `Ctrl+C` и повторить той же командой. Уже завершённые trials не запускаются повторно. Каждый trial выполняется последовательно, потому что LISFLOOD пишет общий TSS-файл.

Текущее состояние экспортируется после каждого trial:

```text
calibration/trials.csv
calibration/best_trial.json
settings_Run_calibrated.xml
calibration/logs/trial_XXXX.log
```

Если изменили список параметров или их распределения после начала исследования, задайте новое `study_name` и новый файл `database`.

## 8. Независимая validation

```bash
bash ./run_calibration.sh evaluate
```

Команда восстанавливает лучший trial из SQLite, выполняет полный Run и отдельно рассчитывает метрики calibration и validation.

Результаты:

```text
settings_Run_calibrated.xml
settings_Evaluate_calibrated.xml
calibration/evaluation_report.json
calibration/calibrated_paired_daily.csv
calibration/Q_calibrated.csv
calibration/calibration_validation.png
```

Хороший calibration score не гарантирует хорошую validation. Проверяйте как минимум KGE, NSE, PBIAS, `alpha`, график гидрографа и водный баланс независимого периода.

## 9. Полный цикл

```bash
bash ./run_calibration.sh all --total-trials 30
```

Последовательность: `check → prepare → baseline → optimize → evaluate`.

## 10. Повторная и уточняющая калибровка

Для продолжения текущего поиска увеличьте число trials:

```bash
bash ./run_calibration.sh optimize --total-trials 60
```

Для второго, более узкого поиска:

1. изучите `best_trial.json` и `trials.csv`;
2. сузьте диапазоны вокруг устойчивой области, не вокруг одного числа;
3. задайте новые `study_name` и `database`;
4. снова выполните `optimize` и `evaluate`.

Не выбирайте окончательные параметры по validation score среди десятков кандидатов: так validation незаметно превращается во вторую calibration.

## 11. Что сохранять

Для воспроизводимости архивируйте:

```text
calibration.json
calibration/optuna.sqlite3
calibration/trials.csv
calibration/best_trial.json
calibration/baseline_metrics.json
calibration/evaluation_report.json
settings_Run.xml
settings_Run_calibrated.xml
obs/Q_obs.csv
```

Исходный `settings_Run.xml` и наблюдения не изменяются.
