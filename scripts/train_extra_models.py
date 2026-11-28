#!/usr/bin/env python3
"""Análisis adicional: compara más familias de modelos con el mismo protocolo del experimento principal.

No reemplaza a scripts/train_models.py (regresión logística y árbol, comprometidos en la propuesta).
Reutiliza sus datos, predictores, regla de etiquetas conocidas y métrica de revisión diaria del 10 %.

Modelos:
- cart:          árbol de decisión con criterio Gini (lo que implementa scikit-learn).
- id3:           aproximación a ID3 con criterio de entropía (ganancia de información).
                 Diferencia: scikit-learn hace cortes binarios, ID3 ramifica por cada categoría.
- bagging:       bagging de árboles CART (muestras bootstrap, voto promedio).
- random_forest: bagging + subconjunto aleatorio de variables en cada corte.
- extra_trees:   como random forest, con umbrales de corte aleatorios.
- adaboost:      boosting adaptativo con árboles poco profundos.
- hist_gb:       gradient boosting por histogramas (HistGradientBoostingClassifier).

Salidas:
- data/scores/risk_scores_extra.parquet       puntuaciones (mismo formato que risk_scores).
- reports/modeling/extra_seleccion_validacion.csv
- reports/modeling/extra_metricas_resumen.csv
- reports/modeling/extra_metricas_por_mes.csv
- reports/modeling/extra_hiperparametros_elegidos.json
- reports/modeling/comparacion_todos.csv      todos los modelos (principal + adicional) juntos.
"""

from __future__ import annotations

import argparse
import json
import sys
import time
from itertools import product
from pathlib import Path

import numpy as np
import pandas as pd
from sklearn.compose import ColumnTransformer
from sklearn.ensemble import (
    AdaBoostClassifier,
    BaggingClassifier,
    ExtraTreesClassifier,
    HistGradientBoostingClassifier,
    RandomForestClassifier,
)
from sklearn.pipeline import Pipeline
from sklearn.preprocessing import FunctionTransformer, OneHotEncoder, StandardScaler
from sklearn.tree import DecisionTreeClassifier

sys.path.insert(0, str(Path(__file__).resolve().parent))
import train_models as tm  # noqa: E402

RANDOM_STATE = tm.RANDOM_STATE
VARIANTS = ["sin_historial", "historial"]

GRIDS: dict[str, dict[str, list]] = {
    "cart": {"max_depth": [3, 4, 5, 6], "min_samples_leaf": [50, 200, 500],
             "class_weight": [None, "balanced"]},
    "id3": {"max_depth": [3, 4, 5, 6], "min_samples_leaf": [50, 200, 500],
            "class_weight": [None, "balanced"]},
    "bagging": {"max_depth": [6, 10], "min_samples_leaf": [50]},
    "random_forest": {"max_depth": [8, 14], "min_samples_leaf": [20, 100],
                      "class_weight": [None, "balanced_subsample"]},
    "extra_trees": {"max_depth": [8, 14], "min_samples_leaf": [20, 100]},
    "adaboost": {"max_depth": [1, 2], "n_estimators": [100, 300], "learning_rate": [0.1, 0.5]},
    "hist_gb": {"learning_rate": [0.05, 0.1], "max_depth": [3, 6], "min_samples_leaf": [20, 100]},
}


def make_dense_preprocessor(variant: str) -> ColumnTransformer:
    """Mismo preprocesamiento que el experimento principal, con salida densa (la piden los ensambles)."""
    log_cols, plain_cols = tm.FEATURE_SETS[variant]
    return ColumnTransformer([
        ("log", Pipeline([("log1p", FunctionTransformer(np.log1p, feature_names_out="one-to-one")),
                          ("scale", StandardScaler())]), log_cols),
        ("num", StandardScaler(), plain_cols),
        ("cat", OneHotEncoder(handle_unknown="infrequent_if_exist", min_frequency=30,
                              sparse_output=False), tm.CATEGORICAL),
        ("bool", "passthrough", tm.BOOLEAN),
    ], verbose_feature_names_out=False, sparse_threshold=0.0)


def make_classifier(algo: str, p: dict):
    if algo in ("cart", "id3"):
        return DecisionTreeClassifier(criterion="gini" if algo == "cart" else "entropy",
                                      random_state=RANDOM_STATE, **p)
    if algo == "bagging":
        base = DecisionTreeClassifier(max_depth=p["max_depth"], min_samples_leaf=p["min_samples_leaf"],
                                      random_state=RANDOM_STATE)
        return BaggingClassifier(base, n_estimators=100, max_samples=0.5,
                                 random_state=RANDOM_STATE, n_jobs=-1)
    if algo == "random_forest":
        return RandomForestClassifier(n_estimators=300, max_features="sqrt",
                                      random_state=RANDOM_STATE, n_jobs=-1, **p)
    if algo == "extra_trees":
        return ExtraTreesClassifier(n_estimators=300, max_features="sqrt",
                                    random_state=RANDOM_STATE, n_jobs=-1, **p)
    if algo == "adaboost":
        base = DecisionTreeClassifier(max_depth=p["max_depth"], random_state=RANDOM_STATE)
        return AdaBoostClassifier(base, n_estimators=p["n_estimators"], learning_rate=p["learning_rate"],
                                  random_state=RANDOM_STATE)
    if algo == "hist_gb":
        # Sin early stopping: su partición interna es aleatoria, no temporal.
        return HistGradientBoostingClassifier(max_iter=300, early_stopping=False,
                                              random_state=RANDOM_STATE, **p)
    raise ValueError(algo)


def make_model(algo: str, variant: str, params: dict) -> Pipeline:
    return Pipeline([("prep", make_dense_preprocessor(variant)), ("clf", make_classifier(algo, params))])


def grid(algo: str) -> list[dict]:
    g = GRIDS[algo]
    return [dict(zip(g, values)) for values in product(*g.values())]


def model_name(algo: str, variant: str) -> str:
    return algo if variant == "historial" else f"{algo}_sin_historial"


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    parser.add_argument("--input", type=Path, default=tm.DEFAULT_INPUT)
    parser.add_argument("--scores-dir", type=Path, default=tm.DEFAULT_SCORES_DIR)
    parser.add_argument("--reports-dir", type=Path, default=tm.DEFAULT_REPORTS_DIR)
    parser.add_argument("--models", nargs="+", default=list(GRIDS), choices=list(GRIDS))
    args = parser.parse_args(argv)

    df = tm.load_data(args.input)
    val = df[df["split"] == "val"]
    test = df[df["split"] == "test"]
    val_start = val["order_approved_at"].min().normalize().replace(day=1)
    test_start = test["order_approved_at"].min().normalize().replace(day=1)
    fit_val = tm.known_labels(df, ["train"], val_start)
    fit_test = tm.known_labels(df, ["train", "val"], test_start)

    args.reports_dir.mkdir(parents=True, exist_ok=True)
    args.scores_dir.mkdir(parents=True, exist_ok=True)

    selection_rows, chosen = [], {}
    score_frames, summary_rows, monthly = [], [], []

    for algo in args.models:
        for variant in VARIANTS:
            name = model_name(algo, variant)
            t0 = time.time()
            best = None
            for params in grid(algo):
                model = make_model(algo, variant, params).fit(fit_val, fit_val["is_late"])
                metrics = tm.evaluate(val, model.predict_proba(val)[:, 1])
                selection_rows.append({"modelo": name, "algoritmo": algo, "variante": variant,
                                       "params": json.dumps(params), **metrics})
                key = (metrics["cobertura"], metrics["ap"])
                if best is None or key > best[0]:
                    best = (key, params, model)
            params = best[1]
            chosen[name] = {"algoritmo": algo, "variante": variant, "params": params}

            # Validación: modelo de train. Prueba: reentrenado con train + val (una sola vez).
            parts = [("val", val, best[2]),
                     ("test", test, make_model(algo, variant, params).fit(fit_test, fit_test["is_late"]))]
            for split, part, model in parts:
                score = model.predict_proba(part)[:, 1]
                score_frames.append(pd.DataFrame({
                    "order_id": part["order_id"].to_numpy(),
                    "order_approved_at": part["order_approved_at"].to_numpy(),
                    "split": split, "modelo": name, "score": score,
                    "is_late": part["is_late"].to_numpy(),
                }))
                summary_rows.append({"modelo": name, "split": split, **tm.evaluate(part, score)})
                monthly.append(tm.evaluate_by_month(part, score, name, split))
            val_cov = summary_rows[-2]["cobertura"]
            print(f"[{name:28s}] val={val_cov:.3f} test={summary_rows[-1]['cobertura']:.3f} "
                  f"params={params} ({time.time() - t0:.0f} s)", flush=True)

    pd.concat(score_frames, ignore_index=True).to_parquet(
        args.scores_dir / "risk_scores_extra.parquet", index=False)
    pd.DataFrame(selection_rows).to_csv(args.reports_dir / "extra_seleccion_validacion.csv", index=False)
    summary = pd.DataFrame(summary_rows)
    summary.to_csv(args.reports_dir / "extra_metricas_resumen.csv", index=False)
    pd.concat(monthly, ignore_index=True).to_csv(args.reports_dir / "extra_metricas_por_mes.csv", index=False)
    (args.reports_dir / "extra_hiperparametros_elegidos.json").write_text(
        json.dumps(chosen, indent=2, ensure_ascii=False), encoding="utf-8")

    # Tabla conjunta con el experimento principal (si ya se corrió train_models.py).
    main_path = args.reports_dir / "metricas_resumen.csv"
    frames = [summary.assign(experimento="adicional")]
    if main_path.exists():
        frames.insert(0, pd.read_csv(main_path).assign(experimento="principal"))
    allm = pd.concat(frames, ignore_index=True)
    wide = allm.pivot_table(index=["modelo", "experimento"], columns="split",
                            values=["cobertura", "precision", "auc"]).round(4)
    wide.columns = [f"{m}_{s}" for m, s in wide.columns]
    wide = wide.reset_index().sort_values("cobertura_val", ascending=False)
    wide.to_csv(args.reports_dir / "comparacion_todos.csv", index=False)
    cols = ["modelo", "experimento", "cobertura_val", "cobertura_test", "precision_val", "precision_test",
            "auc_val", "auc_test"]
    print(wide[cols].to_string(index=False))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
