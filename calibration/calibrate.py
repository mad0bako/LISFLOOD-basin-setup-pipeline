"""Config-driven, resumable LISFLOOD calibration for one basin."""

from __future__ import annotations

import argparse
import json
import os
import re
import subprocess
import time
from pathlib import Path

import netCDF4 as nc
import numpy as np
import optuna
import pandas as pd


CONFIG_PATH = Path(
    os.environ.get(
        "LISFLOOD_CALIBRATION_CONFIG",
        Path(__file__).resolve().parents[1] / "calibration.json",
    )
).expanduser().resolve()
if not CONFIG_PATH.exists():
    raise SystemExit(f"Calibration config not found: {CONFIG_PATH}")

CFG = json.loads(CONFIG_PATH.read_text(encoding="utf-8"))
CONFIG_DIR = CONFIG_PATH.parent


def resolve(value, base=None):
    path = Path(os.path.expandvars(str(value))).expanduser()
    if path.is_absolute():
        return path.resolve()
    return ((base or CONFIG_DIR) / path).resolve()


ROOT = resolve(CFG.get("model_dir", "."))
CAL = ROOT / "calibration"
OUT = ROOT / "out"
LOGS = CAL / "logs"
CAL.mkdir(parents=True, exist_ok=True)
OUT.mkdir(parents=True, exist_ok=True)
LOGS.mkdir(parents=True, exist_ok=True)

OBS_CFG = CFG["observations"]
PERIODS = CFG["periods"]
OPT = CFG["optimization"]
FILES = CFG.get("files", {})
RUN_XML = resolve(FILES.get("run_settings", "settings_Run.xml"), ROOT)
CAL_XML = resolve(FILES.get("calibration_settings", "settings_Calibration.xml"), ROOT)
CALIBRATED_XML = resolve(FILES.get("calibrated_settings", "settings_Run_calibrated.xml"), ROOT)
TRIAL_XML = ROOT / "settings_Calibration_trial.xml"
EVALUATION_XML = ROOT / "settings_Evaluate_calibrated.xml"
CAL_TSS = OUT / "calibration_dis.tss"
FULL_TSS = OUT / "calibrated_full_dis.tss"
OBS_PATH = resolve(OBS_CFG["path"], ROOT)
DB = resolve(OPT.get("database", "calibration/optuna.sqlite3"), ROOT)


def parse_date(value):
    return pd.Timestamp(value).normalize()


CAL_START = parse_date(PERIODS["calibration_start"])
CAL_END = parse_date(PERIODS["calibration_end"])
VAL_START = parse_date(PERIODS["validation_start"])
VAL_END = parse_date(PERIODS["validation_end"]) if PERIODS.get("validation_end") else None


def replace_textvar(text, name, value, concrete_only=False):
    guard = r"(?!\$\()" if concrete_only else ""
    pattern = re.compile(
        rf'(<textvar\s+name="{re.escape(name)}"\s+value="){guard}[^\"]*(">)'
    )
    updated, count = pattern.subn(rf"\g<1>{value}\g<2>", text, count=1)
    if count != 1:
        raise RuntimeError(f"XML value not found: {name}")
    return updated


def replace_option(text, name, choice, required=True):
    pattern = re.compile(
        rf'(<setoption\s+choice=")[01]("\s+name="{re.escape(name)}"\s*/>)'
    )
    updated, count = pattern.subn(rf"\g<1>{int(choice)}\g<2>", text, count=1)
    if required and count != 1:
        raise RuntimeError(f"XML option not found: {name}")
    return updated


def replace_parameter(text, name, value):
    pattern = re.compile(
        rf'(<textvar\s+name="{re.escape(name)}"\s+value=")(?!\$\()[^\"]*(">)'
    )
    updated, count = pattern.subn(
        rf"\g<1>{float(value):.12g}\g<2>", text, count=1
    )
    if count != 1:
        raise RuntimeError(f"Calibration parameter not found in XML: {name}")
    return updated


def read_parameter(text, name):
    pattern = re.compile(
        rf'<textvar\s+name="{re.escape(name)}"\s+value="(?!\$\()([^\"]+)"'
    )
    match = pattern.search(text)
    if not match:
        raise RuntimeError(f"Calibration parameter not found in XML: {name}")
    return float(match.group(1))


def apply_parameters(text, parameters):
    for name, value in parameters.items():
        text = replace_parameter(text, name, value)
    return text


def xml_date(text, name):
    pattern = re.compile(
        rf'<textvar\s+name="{re.escape(name)}"\s+value="(?!\$\()([^\"]+)"'
    )
    match = pattern.search(text)
    if not match:
        raise RuntimeError(f"Date not found in XML: {name}")
    return pd.to_datetime(match.group(1), dayfirst=True).normalize()


def output_only_xml(text, tss_name):
    text = replace_option(text, "repDischargeTs", 1)
    for name in (
        "repDischargeMaps", "repThetaForestMaps", "reportedmaps",
        "writeNetcdfStack", "writeNetcdf",
    ):
        text = replace_option(text, name, 0, required=False)
    return replace_textvar(text, "DisTS", f"$(PathOut)/{tss_name}")


def prepare_calibration():
    text = RUN_XML.read_text(encoding="utf-8")
    text = replace_textvar(
        text, "StepEnd", CAL_END.strftime("%d/%m/%Y 00:00"), concrete_only=True
    )
    text = output_only_xml(text, CAL_TSS.name)
    CAL_XML.write_text(text, encoding="utf-8")
    print("Created:", CAL_XML)
    print("Simulation:", xml_date(text, "StepStart").date(), "-", CAL_END.date())
    print("Calibration:", CAL_START.date(), "-", CAL_END.date())


def read_observations():
    date_column = OBS_CFG.get("date_column", "DATE")
    value_column = OBS_CFG.get("value_column", "Q_obs")
    frame = pd.read_csv(OBS_PATH)
    missing = [name for name in (date_column, value_column) if name not in frame.columns]
    if missing:
        raise RuntimeError(f"Observation columns missing: {missing}")
    frame = frame[[date_column, value_column]].rename(
        columns={date_column: "DATE", value_column: "Q_obs"}
    )
    frame["DATE"] = pd.to_datetime(frame["DATE"], errors="coerce").dt.normalize()
    frame["Q_obs"] = pd.to_numeric(frame["Q_obs"], errors="coerce")
    if frame["DATE"].isna().any():
        raise RuntimeError("Observation file contains invalid dates")
    if frame["DATE"].duplicated().any():
        duplicates = frame.loc[frame["DATE"].duplicated(), "DATE"].head().tolist()
        raise RuntimeError(f"Observation file contains duplicate dates: {duplicates}")
    frame = frame.sort_values("DATE")
    if (frame["Q_obs"].dropna() < 0).any():
        raise RuntimeError("Observation file contains negative discharge")
    if not bool(OBS_CFG.get("zero_is_valid", True)):
        frame.loc[frame["Q_obs"] == 0, "Q_obs"] = np.nan
    return frame


def check_configuration():
    required = [RUN_XML, OBS_PATH, OUT / "avgdis.nc", OUT / "lzavin.nc"]
    missing = [str(path) for path in required if not path.exists()]
    if missing:
        raise RuntimeError("Required files missing:\n  " + "\n  ".join(missing))

    text = RUN_XML.read_text(encoding="utf-8")
    run_start, run_end = xml_date(text, "StepStart"), xml_date(text, "StepEnd")
    if not (run_start <= CAL_START <= CAL_END < VAL_START <= run_end):
        raise RuntimeError(
            f"Invalid periods: run={run_start.date()}..{run_end.date()}, "
            f"calibration={CAL_START.date()}..{CAL_END.date()}, "
            f"validation starts={VAL_START.date()}"
        )
    if VAL_END is not None and not (VAL_START <= VAL_END <= run_end):
        raise RuntimeError("validation_end is outside the model run period")

    observations = read_observations()
    cal_valid = observations.loc[
        observations["DATE"].between(CAL_START, CAL_END), "Q_obs"
    ].notna().sum()
    validation_end = VAL_END or run_end
    val_valid = observations.loc[
        observations["DATE"].between(VAL_START, validation_end), "Q_obs"
    ].notna().sum()
    minimum = int(OBS_CFG.get("minimum_valid_days", 365))
    if cal_valid < minimum or val_valid < minimum:
        raise RuntimeError(
            f"Not enough observations: calibration={cal_valid}, validation={val_valid}, "
            f"minimum={minimum}"
        )

    for name, bounds in OPT["parameters"].items():
        current = read_parameter(text, name)
        low, high = float(bounds["low"]), float(bounds["high"])
        if not 0 < high - low:
            raise RuntimeError(f"Invalid range for {name}: {low}..{high}")
        if bool(bounds.get("log")) and low <= 0:
            raise RuntimeError(f"Logarithmic range for {name} must be positive")
        print(f"{name}: current={current:g}, range={low:g}..{high:g}")

    print("Configuration OK")
    print("Model:", ROOT)
    print("Observations:", OBS_PATH)
    print("Observation period:", observations.DATE.min().date(), "-", observations.DATE.max().date())
    print("Valid calibration/validation days:", int(cal_valid), int(val_valid))


def run_lisflood(xml_path, log_path):
    started = time.time()
    interval = max(5, int(CFG.get("progress_interval_seconds", 30)))
    print(f"Starting LISFLOOD: {xml_path.name}", flush=True)
    print(f"Detailed log: {log_path}", flush=True)
    with log_path.open("w", encoding="utf-8") as log:
        process = subprocess.Popen(
            ["lisflood", str(xml_path)],
            cwd=ROOT,
            stdout=log,
            stderr=subprocess.STDOUT,
            text=True,
        )
        next_report = started + interval
        try:
            while process.poll() is None:
                time.sleep(1)
                now = time.time()
                if now >= next_report:
                    elapsed = int(now - started)
                    print(
                        f"LISFLOOD is running: {elapsed // 60} min {elapsed % 60:02d} sec elapsed",
                        flush=True,
                    )
                    next_report = now + interval
        except KeyboardInterrupt:
            print("Stopping LISFLOOD...", flush=True)
            process.terminate()
            try:
                process.wait(timeout=30)
            except subprocess.TimeoutExpired:
                process.kill()
                process.wait()
            raise
    runtime = time.time() - started
    if process.returncode != 0:
        raise RuntimeError(
            f"LISFLOOD failed with code {process.returncode}; see {log_path}"
        )
    print(
        f"LISFLOOD finished successfully in {runtime / 60:.1f} min",
        flush=True,
    )
    return runtime


def simulation_from_tss(path, xml_path):
    if not path.exists():
        raise RuntimeError(f"LISFLOOD did not create {path}")
    table = np.loadtxt(path, skiprows=4)
    if table.ndim == 1:
        table = table.reshape(1, -1)
    if table.ndim != 2 or table.shape[1] < 2:
        raise RuntimeError(f"Invalid TSS shape: {table.shape}")
    text = xml_path.read_text(encoding="utf-8")
    start, end = xml_date(text, "StepStart"), xml_date(text, "StepEnd")
    dates = pd.date_range(start, end, freq="D")
    if len(table) != len(dates):
        raise RuntimeError(f"TSS has {len(table)} rows; expected {len(dates)}")
    values = table[:, -1].astype(float)
    if not np.isfinite(values).all() or (values < 0).any():
        raise RuntimeError("Simulated discharge contains NaN, Inf or negative values")
    return pd.DataFrame({"DATE": dates, "Q_model": values})


def kge(obs, sim):
    if len(obs) < 2 or np.std(obs, ddof=1) <= 0 or np.mean(obs) <= 0:
        raise RuntimeError("Observed discharge is degenerate for KGE")
    r = float(np.corrcoef(obs, sim)[0, 1])
    alpha = float(np.std(sim, ddof=1) / np.std(obs, ddof=1))
    beta = float(np.mean(sim) / np.mean(obs))
    return float(1 - np.sqrt((r - 1) ** 2 + (alpha - 1) ** 2 + (beta - 1) ** 2)), r, alpha, beta


def nse(obs, sim):
    denominator = float(np.sum((obs - np.mean(obs)) ** 2))
    if denominator <= 0:
        raise RuntimeError("Observed discharge is degenerate for NSE")
    return float(1 - np.sum((sim - obs) ** 2) / denominator)


def calculate_metrics(frame):
    frame = frame.dropna(subset=["Q_obs", "Q_model"])
    minimum = int(OBS_CFG.get("minimum_valid_days", 365))
    if len(frame) < minimum:
        raise RuntimeError(f"Only {len(frame)} paired days; minimum is {minimum}")
    obs = frame["Q_obs"].to_numpy(float)
    sim = frame["Q_model"].to_numpy(float)
    k, r, alpha, beta = kge(obs, sim)
    log_k, _, _, _ = kge(np.log1p(obs), np.log1p(sim))
    result = {
        "n": int(len(frame)),
        "KGE": k,
        "logKGE": log_k,
        "NSE": nse(obs, sim),
        "logNSE": nse(np.log1p(obs), np.log1p(sim)),
        "PBIAS": float(100 * np.sum(sim - obs) / np.sum(obs)),
        "r": r,
        "alpha": alpha,
        "beta": beta,
        "obs_mean": float(np.mean(obs)),
        "sim_mean": float(np.mean(sim)),
        "obs_max": float(np.max(obs)),
        "sim_max": float(np.max(sim)),
    }
    weights = OPT.get("score", {})
    result["score"] = float(
        float(weights.get("KGE", 0.4)) * result["KGE"]
        + float(weights.get("logKGE", 0.25)) * result["logKGE"]
        + float(weights.get("NSE", 0.15)) * result["NSE"]
        + float(weights.get("logNSE", 0.10)) * result["logNSE"]
        - float(weights.get("PBIAS_penalty", 0.10)) * abs(result["PBIAS"]) / 100
        - float(weights.get("alpha_penalty", 0.10)) * abs(result["alpha"] - 1)
    )
    if not all(np.isfinite(value) for value in result.values()):
        raise RuntimeError("Calculated metrics contain NaN or Inf")
    return result


def paired_period(simulation, start, end):
    observations = read_observations()
    frame = simulation.merge(observations, on="DATE", how="inner")
    return frame[frame["DATE"].between(start, end)]


def print_metrics(title, metrics):
    print(f"\n{title}: n={metrics['n']}")
    print(
        f"KGE={metrics['KGE']:.4f} logKGE={metrics['logKGE']:.4f} "
        f"NSE={metrics['NSE']:.4f} logNSE={metrics['logNSE']:.4f}"
    )
    print(
        f"PBIAS={metrics['PBIAS']:+.2f}% r={metrics['r']:.4f} "
        f"alpha={metrics['alpha']:.4f} beta={metrics['beta']:.4f} "
        f"score={metrics['score']:.4f}"
    )


def baseline():
    prepare_calibration()
    CAL_TSS.unlink(missing_ok=True)
    runtime = run_lisflood(CAL_XML, LOGS / "baseline.log")
    simulation = simulation_from_tss(CAL_TSS, CAL_XML)
    frame = paired_period(simulation, CAL_START, CAL_END)
    metrics = calculate_metrics(frame)
    metrics["runtime_sec"] = runtime
    (CAL / "baseline_metrics.json").write_text(
        json.dumps(metrics, indent=2, ensure_ascii=False), encoding="utf-8"
    )
    frame.to_csv(CAL / "baseline_paired.csv", index=False)
    print_metrics("Baseline calibration", metrics)


def storage_url():
    DB.parent.mkdir(parents=True, exist_ok=True)
    return f"sqlite:///{DB.resolve().as_posix()}"


def export_study(study):
    study.trials_dataframe(
        attrs=("number", "value", "params", "user_attrs", "state")
    ).to_csv(CAL / "trials.csv", index=False)
    complete = [
        trial for trial in study.trials
        if trial.state == optuna.trial.TrialState.COMPLETE and trial.value is not None
    ]
    if not complete:
        return
    best = study.best_trial
    result = {
        "trial": best.number,
        "score": best.value,
        "parameters": best.params,
        "metrics": best.user_attrs,
    }
    (CAL / "best_trial.json").write_text(
        json.dumps(result, indent=2, ensure_ascii=False), encoding="utf-8"
    )
    run_text = RUN_XML.read_text(encoding="utf-8")
    CALIBRATED_XML.write_text(
        apply_parameters(run_text, best.params), encoding="utf-8"
    )


def optimize(total_trials=None):
    if not CAL_XML.exists():
        prepare_calibration()
    template = CAL_XML.read_text(encoding="utf-8")
    observations = read_observations()

    def objective(trial):
        parameters = {}
        for name, bounds in OPT["parameters"].items():
            parameters[name] = trial.suggest_float(
                name, float(bounds["low"]), float(bounds["high"]),
                log=bool(bounds.get("log", False)),
            )
        TRIAL_XML.write_text(
            apply_parameters(template, parameters), encoding="utf-8"
        )
        CAL_TSS.unlink(missing_ok=True)
        log_path = LOGS / f"trial_{trial.number:04d}.log"
        try:
            runtime = run_lisflood(TRIAL_XML, log_path)
            simulation = simulation_from_tss(CAL_TSS, TRIAL_XML)
            frame = simulation.merge(observations, on="DATE", how="inner")
            frame = frame[frame["DATE"].between(CAL_START, CAL_END)]
            metrics = calculate_metrics(frame)
            metrics["runtime_sec"] = runtime
            for name, value in metrics.items():
                trial.set_user_attr(name, value)
            print_metrics(f"Trial {trial.number}", metrics)
            return metrics["score"]
        except Exception as error:
            trial.set_user_attr("failure", str(error))
            raise optuna.TrialPruned(str(error))

    sampler = optuna.samplers.TPESampler(
        seed=int(OPT.get("seed", 20260622)), multivariate=True
    )
    study = optuna.create_study(
        study_name=OPT.get("study_name", "lisflood_basin_calibration"),
        storage=storage_url(), direction="maximize", sampler=sampler,
        load_if_exists=True,
    )
    if not study.trials:
        source = RUN_XML.read_text(encoding="utf-8")
        current = {name: read_parameter(source, name) for name in OPT["parameters"]}
        if all(
            float(OPT["parameters"][name]["low"]) <= value <= float(OPT["parameters"][name]["high"])
            for name, value in current.items()
        ):
            study.enqueue_trial(current)

    target = int(total_trials or OPT.get("total_trials", 30))
    completed = sum(
        trial.state == optuna.trial.TrialState.COMPLETE for trial in study.trials
    )
    remaining = max(0, target - completed)
    print("Study:", study.study_name)
    print("Database:", DB)
    print("Completed/target:", completed, "/", target)
    if remaining:
        study.optimize(
            objective, n_trials=remaining, n_jobs=1,
            callbacks=[lambda current_study, _: export_study(current_study)],
            gc_after_trial=True,
        )
    export_study(study)
    complete_after = sum(
        trial.state == optuna.trial.TrialState.COMPLETE for trial in study.trials
    )
    print("Completed:", complete_after)
    if complete_after:
        print("Best trial/score:", study.best_trial.number, study.best_value)


def evaluate():
    study = optuna.load_study(
        study_name=OPT.get("study_name", "lisflood_basin_calibration"),
        storage=storage_url(),
    )
    best = study.best_trial
    run_text = RUN_XML.read_text(encoding="utf-8")
    calibrated = apply_parameters(run_text, best.params)
    CALIBRATED_XML.write_text(calibrated, encoding="utf-8")
    evaluation = output_only_xml(calibrated, FULL_TSS.name)
    EVALUATION_XML.write_text(evaluation, encoding="utf-8")
    FULL_TSS.unlink(missing_ok=True)
    runtime = run_lisflood(EVALUATION_XML, LOGS / "evaluate_best.log")
    simulation = simulation_from_tss(FULL_TSS, EVALUATION_XML)
    observations = read_observations()
    paired = simulation.merge(observations, on="DATE", how="inner")
    run_end = xml_date(evaluation, "StepEnd")
    validation_end = VAL_END or run_end
    periods = {
        "calibration": (CAL_START, CAL_END),
        "validation": (VAL_START, validation_end),
        "full_evaluated": (CAL_START, validation_end),
    }
    report = {
        "best_trial": best.number,
        "optimization_score": best.value,
        "parameters": best.params,
        "runtime_sec": runtime,
        "periods": {},
    }
    for title, (start, end) in periods.items():
        frame = paired[paired["DATE"].between(start, end)]
        metrics = calculate_metrics(frame)
        report["periods"][title] = {
            "start": str(start.date()), "end": str(end.date()), **metrics,
        }
        print_metrics(title, metrics)
    paired.to_csv(CAL / "calibrated_paired_daily.csv", index=False)
    simulation.to_csv(CAL / "Q_calibrated.csv", index=False)
    (CAL / "evaluation_report.json").write_text(
        json.dumps(report, indent=2, ensure_ascii=False), encoding="utf-8"
    )

    try:
        import matplotlib.pyplot as plt
        figure, axes = plt.subplots(2, 1, figsize=(14, 8), sharex=True)
        axes[0].plot(paired.DATE, paired.Q_obs, label="Observed", lw=0.8)
        axes[0].plot(paired.DATE, paired.Q_model, label="LISFLOOD", lw=0.8)
        axes[0].set_ylabel("Q, m3/s")
        axes[0].legend()
        rolling = paired.set_index("DATE")[["Q_obs", "Q_model"]].rolling(30, center=True).mean()
        axes[1].plot(rolling.index, rolling.Q_obs, label="Observed 30d")
        axes[1].plot(rolling.index, rolling.Q_model, label="LISFLOOD 30d")
        axes[1].axvline(VAL_START, color="black", ls="--", lw=1)
        axes[1].set_ylabel("Q 30-day, m3/s")
        axes[1].legend()
        figure.tight_layout()
        figure.savefig(CAL / "calibration_validation.png", dpi=160)
        plt.close(figure)
    except Exception as error:
        print("Plot skipped:", error)

    print("\nCreated:", CALIBRATED_XML)
    print("Report:", CAL / "evaluation_report.json")


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument(
        "command", choices=("check", "prepare", "baseline", "optimize", "evaluate", "all")
    )
    parser.add_argument("--total-trials", type=int)
    args = parser.parse_args()

    if args.command == "check":
        check_configuration()
    elif args.command == "prepare":
        check_configuration(); prepare_calibration()
    elif args.command == "baseline":
        check_configuration(); baseline()
    elif args.command == "optimize":
        check_configuration(); optimize(args.total_trials)
    elif args.command == "evaluate":
        check_configuration(); evaluate()
    elif args.command == "all":
        check_configuration(); prepare_calibration(); baseline()
        optimize(args.total_trials); evaluate()


if __name__ == "__main__":
    main()
