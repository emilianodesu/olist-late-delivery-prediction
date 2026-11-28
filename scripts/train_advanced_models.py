#!/usr/bin/env python3
"""Análisis adicional II: boosting potente, reentrenamiento mensual y combinación con la regla base.

Complementa a scripts/train_models.py (experimento principal) y scripts/train_extra_models.py.
Mismo protocolo: predictores PIT, regla de etiquetas conocidas, métrica de revisión diaria del 10 %,
hiperparámetros elegidos solo con validación y prueba evaluada una sola vez.

Estrategias:
1. Entrenamiento fijo (como el principal): un modelo para validación (datos hasta feb-2018)
   y otro para prueba (datos hasta may-2018).
2. Reentrenamiento mensual: al inicio de cada mes M se reentrena con todos los pedidos
   entregados antes del día 1 de M y se puntúa solo M. Así el modelo ve cambios recientes,
   como el recorte de plazos de mediados de 2018.
3. Combinación: promedio ponderado del percentil de la regresión logística y de la regla base.
   El peso se elige en validación.

Modelos: regresión logística (referencia), CatBoost (categóricas de alta cardinalidad como
vendedor y ruta, con codificación ordenada) y LightGBM.
Los hiperparámetros de cada modelo se eligen con entrenamiento fijo en validación y se reutilizan
en el reentrenamiento mensual.

Salidas:
- data/scores/risk_scores_<tag>.parquet (por defecto, risk_scores_avanzado.parquet)
- reports/modeling/avanzado_seleccion_validacion.csv
- reports/modeling/avanzado_metricas_resumen.csv
- reports/modeling/avanzado_metricas_por_mes.csv
- reports/modeling/avanzado_hiperparametros_elegidos.json
"""

from __future__ import annotations

import argparse
import json
import sys
import time
import warnings
from itertools import product
from pathlib import Path

import numpy as np
import pandas as pd

sys.path.insert(0, str(Path(__file__).resolve().parent))
import train_models as tm  # noqa: E402

warnings.filterwarnings("ignore", category=UserWarning)
RANDOM_STATE = tm.RANDOM_STATE
VARIANTS = ["sin_historial", "historial"]

# Categóricas extra para boosting: identidades de alta cardinalidad.
HIGH_CARD = ["primary_seller_id", "route_state_pair"]

GRIDS = {
    "logit": tm.LOGIT_GRID,
    "catboost": {"depth": [4, 6], "learning_rate": [0.05, 0.1], "l2_leaf_reg": [3, 10]},
    "lightgbm": {"num_leaves": [15, 31], "learning_rate": [0.03, 0.1], "min_child_samples": [50, 200]},
}
N_TREES = 400


# ---------------------------------------------------------------------------
# Modelos
# ---------------------------------------------------------------------------
def numeric_cols(variant: str) -> list[str]:
    log_cols, plain_cols = tm.FEATURE_SETS[variant]
    return log_cols + plain_cols + tm.BOOLEAN


class CatBoostModel:
    """CatBoost con categóricas nativas (incluye vendedor y ruta)."""

    def __init__(self, variant: str, params: dict):
        from catboost import CatBoostClassifier
        self.num = numeric_cols(variant)
        self.cat = tm.CATEGORICAL + HIGH_CARD
        self.clf = CatBoostClassifier(iterations=N_TREES, random_seed=RANDOM_STATE, verbose=False,
                                      thread_count=-1, allow_writing_files=False, **params)

    def _x(self, df: pd.DataFrame) -> pd.DataFrame:
        x = df[self.num + self.cat].copy()
        x[self.cat] = x[self.cat].astype(str)
        return x

    def fit(self, df: pd.DataFrame, y):
        self.clf.fit(self._x(df), y, cat_features=self.cat)
        return self

    def predict_proba(self, df: pd.DataFrame) -> np.ndarray:
        return self.clf.predict_proba(self._x(df))


class LightGBMModel:
    """LightGBM con categóricas nativas (sin vendedor: demasiados niveles para sus cortes)."""

    def __init__(self, variant: str, params: dict, categories: dict[str, list]):
        from lightgbm import LGBMClassifier
        self.num = numeric_cols(variant)
        self.cat = tm.CATEGORICAL + ["route_state_pair"]
        self.categories = categories
        self.clf = LGBMClassifier(n_estimators=N_TREES, random_state=RANDOM_STATE, verbose=-1,
                                  subsample=0.8, subsample_freq=1, colsample_bytree=0.8, **params)

    def _x(self, df: pd.DataFrame) -> pd.DataFrame:
        x = df[self.num + self.cat].copy()
        for c in self.cat:
            x[c] = pd.Categorical(x[c].astype(str), categories=self.categories[c])
        return x

    def fit(self, df: pd.DataFrame, y):
        self.clf.fit(self._x(df), y)
        return self

    def predict_proba(self, df: pd.DataFrame) -> np.ndarray:
        return self.clf.predict_proba(self._x(df))


def make(algo: str, variant: str, params: dict, categories: dict[str, list]):
    if algo == "logit":
        return tm.make_model("logit", variant, params)
    if algo == "catboost":
        return CatBoostModel(variant, params)
    return LightGBMModel(variant, params, categories)


def variant_suffix(variant: str) -> str:
    """Sufijo del nombre del modelo: '' para historial, '_sin_historial', '_reciente', etc."""
    return "" if variant == "historial" else f"_{variant}"


def grid(algo: str) -> list[dict]:
    g = GRIDS[algo]
    return [dict(zip(g, v)) for v in product(*g.values())]


# ---------------------------------------------------------------------------
# Estrategias de entrenamiento
# ---------------------------------------------------------------------------
def month_start(ym: str) -> pd.Timestamp:
    return pd.Timestamp(f"{ym}-01")


def score_fixed(df, part, cutoff_splits, cutoff, algo, variant, params, categories) -> np.ndarray:
    fit = tm.known_labels(df, cutoff_splits, cutoff)
    return make(algo, variant, params, categories).fit(fit, fit["is_late"]).predict_proba(part)[:, 1]


def score_rolling(df, part, algo, variant, params, categories) -> np.ndarray:
    """Un modelo por mes: entrenado con todo lo entregado antes del día 1 de ese mes."""
    out = pd.Series(np.nan, index=part.index)
    for ym in sorted(part["approval_year_month"].unique()):
        cutoff = month_start(ym)
        fit = df[df["order_delivered_customer_date"] < cutoff]
        month = part[part["approval_year_month"] == ym]
        model = make(algo, variant, params, categories).fit(fit, fit["is_late"])
        out.loc[month.index] = model.predict_proba(month)[:, 1]
    return out.to_numpy()


def pct_rank(x: np.ndarray) -> np.ndarray:
    return pd.Series(x).rank(pct=True, method="average").to_numpy()


# ---------------------------------------------------------------------------
# Flujo principal
# ---------------------------------------------------------------------------
def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    parser.add_argument("--input", type=Path, default=tm.DEFAULT_INPUT)
    parser.add_argument("--scores-dir", type=Path, default=tm.DEFAULT_SCORES_DIR)
    parser.add_argument("--reports-dir", type=Path, default=tm.DEFAULT_REPORTS_DIR)
    parser.add_argument("--algos", nargs="+", default=["logit", "catboost", "lightgbm"])
    parser.add_argument("--variants", nargs="+", default=VARIANTS)
    parser.add_argument("--tag", default="avanzado", help="prefijo de los archivos de salida")
    args = parser.parse_args(argv)

    df = tm.load_data(args.input)
    categories = {c: sorted(df[c].astype(str).unique()) for c in tm.CATEGORICAL + HIGH_CARD}
    val = df[df["split"] == "val"]
    test = df[df["split"] == "test"]
    val_start, test_start = month_start(val["approval_year_month"].min()), month_start(test["approval_year_month"].min())
    fit_val = tm.known_labels(df, ["train"], val_start)

    args.reports_dir.mkdir(parents=True, exist_ok=True)
    args.scores_dir.mkdir(parents=True, exist_ok=True)

    selection_rows, chosen, results = [], {}, {}

    # 1) Hiperparámetros por (algoritmo, variante), con entrenamiento fijo en validación.
    for algo, variant in product(args.algos, args.variants):
        t0, best = time.time(), None
        for params in grid(algo):
            s = make(algo, variant, params, categories).fit(fit_val, fit_val["is_late"]).predict_proba(val)[:, 1]
            m = tm.evaluate(val, s)
            selection_rows.append({"algoritmo": algo, "variante": variant, "params": json.dumps(params), **m})
            if best is None or (m["cobertura"], m["ap"]) > best[0]:
                best = ((m["cobertura"], m["ap"]), params, s)
        chosen[(algo, variant)] = best[1]
        suffix = variant_suffix(variant)
        results[(f"{algo}{suffix}", "val")] = best[2]
        print(f"[seleccion] {algo:8s} {variant:14s} val={best[0][0]:.3f} params={best[1]} "
              f"({time.time() - t0:.0f} s)", flush=True)

    # 2) Prueba con entrenamiento fijo y 3) reentrenamiento mensual en validación y prueba.
    for (algo, variant), params in chosen.items():
        suffix = variant_suffix(variant)
        name = f"{algo}{suffix}"
        t0 = time.time()
        results[(name, "test")] = score_fixed(df, test, ["train", "val"], test_start, algo, variant, params, categories)
        for split, part in [("val", val), ("test", test)]:
            results[(f"{algo}_mensual{suffix}", split)] = score_rolling(df, part, algo, variant, params, categories)
        print(f"[final] {name:24s} fijo + mensual ({time.time() - t0:.0f} s)", flush=True)

    # 4) Combinación logística + regla base, peso elegido en validación.
    combos = {}
    combo_bases = [n for n in ["logit_sin_historial", "logit_mensual_sin_historial"] if (n, "val") in results]
    for base_name in combo_bases:
        best = None
        for w in [0.0, 0.25, 0.5, 0.75, 1.0]:
            s = w * pct_rank(results[(base_name, "val")]) + (1 - w) * pct_rank(tm.baseline_score(val))
            m = tm.evaluate(val, s)
            selection_rows.append({"algoritmo": f"combinacion({base_name})", "variante": "peso_modelo",
                                   "params": json.dumps({"w": w}), **m})
            if best is None or (m["cobertura"], m["ap"]) > best[0]:
                best = ((m["cobertura"], m["ap"]), w)
        w = best[1]
        name = f"combinacion_{base_name}"
        combos[name] = w
        for split, part in [("val", val), ("test", test)]:
            results[(name, split)] = w * pct_rank(results[(base_name, split)]) + (1 - w) * pct_rank(tm.baseline_score(part))
        print(f"[combinacion] {base_name}: peso del modelo elegido en val = {w}", flush=True)

    # Salidas.
    score_frames, summary_rows, monthly = [], [], []
    for (name, split), score in results.items():
        part = val if split == "val" else test
        score_frames.append(pd.DataFrame({
            "order_id": part["order_id"].to_numpy(), "order_approved_at": part["order_approved_at"].to_numpy(),
            "split": split, "modelo": name, "score": score, "is_late": part["is_late"].to_numpy()}))
        summary_rows.append({"modelo": name, "split": split, **tm.evaluate(part, score)})
        monthly.append(tm.evaluate_by_month(part, score, name, split))

    pd.concat(score_frames, ignore_index=True).to_parquet(args.scores_dir / f"risk_scores_{args.tag}.parquet", index=False)
    pd.DataFrame(selection_rows).to_csv(args.reports_dir / f"{args.tag}_seleccion_validacion.csv", index=False)
    summary = pd.DataFrame(summary_rows)
    summary.to_csv(args.reports_dir / f"{args.tag}_metricas_resumen.csv", index=False)
    pd.concat(monthly, ignore_index=True).to_csv(args.reports_dir / f"{args.tag}_metricas_por_mes.csv", index=False)
    chosen_json = {f"{a}|{v}": p for (a, v), p in chosen.items()}
    chosen_json.update({f"{k}|peso_modelo": v for k, v in combos.items()})
    (args.reports_dir / f"{args.tag}_hiperparametros_elegidos.json").write_text(
        json.dumps(chosen_json, indent=2, ensure_ascii=False), encoding="utf-8")

    wide = summary.pivot_table(index="modelo", columns="split", values=["cobertura", "precision", "auc"]).round(3)
    wide.columns = [f"{m}_{s}" for m, s in wide.columns]
    print(wide.sort_values("cobertura_val", ascending=False).to_string())
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
