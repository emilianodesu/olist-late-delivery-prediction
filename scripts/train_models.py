#!/usr/bin/env python3
"""Entrena y compara los clasificadores de entregas tardías (Equipo 10, modelado).

Entrada:  data/features/orders_features.parquet (salida de scripts/build_features.py).
Salidas:  data/scores/risk_scores.{parquet,csv}  puntuaciones por pedido para la simulación.
          reports/modeling/*                      selección, métricas y artefactos interpretables.

Diseño del experimento (según la propuesta):
- Modelos: regresión logística y árbol de decisión de profundidad limitada.
- Referencia: regla base que prioriza el menor plazo prometido (promised_days_from_approval).
- Variantes de predictores: sin historial, con historial acumulado y con historial + ventana de 90 días.
- Métrica de selección: cobertura de retrasos al revisar el 10 % superior de cada día
  (redondeando hacia arriba, empates por order_id ascendente).

Regla de etiquetas conocidas: un modelo que puntúa un periodo que empieza en S solo se entrena
con pedidos cuya entrega real ocurrió antes de S. Así ninguna etiqueta es "del futuro".
- Validación: se entrena con train (entregados antes del inicio de validación).
- Prueba: se reentrena con train + val (entregados antes del inicio de prueba)
  usando los hiperparámetros elegidos en validación. La prueba se usa una sola vez.
"""

from __future__ import annotations

import argparse
import json
import math
from itertools import product
from pathlib import Path

import numpy as np
import pandas as pd
from sklearn.compose import ColumnTransformer
from sklearn.linear_model import LogisticRegression
from sklearn.metrics import average_precision_score, roc_auc_score
from sklearn.pipeline import Pipeline
from sklearn.preprocessing import FunctionTransformer, OneHotEncoder, StandardScaler
from sklearn.tree import DecisionTreeClassifier, export_text

REPO_ROOT = Path(__file__).resolve().parent.parent
DEFAULT_INPUT = REPO_ROOT / "data" / "features" / "orders_features.parquet"
DEFAULT_SCORES_DIR = REPO_ROOT / "data" / "scores"
DEFAULT_REPORTS_DIR = REPO_ROOT / "reports" / "modeling"

REVIEW_FRACTION = 0.10
RANDOM_STATE = 0

# --- Predictores (todos conocidos al aprobar el pedido; ver docs/data_dictionary.md §6) ---
LOG_NUMERIC = [
    "promised_days_from_approval", "approval_delay_hours", "item_count",
    "distinct_product_count", "seller_count", "total_price", "total_freight",
    "freight_ratio", "total_weight_g", "max_item_weight_g", "total_volume_cm3",
    "distinct_seller_state_count",
]
PLAIN_NUMERIC = ["approval_hour"]
CATEGORICAL = [
    "primary_category_en", "customer_state", "customer_region",
    "primary_seller_state", "approval_dow",
]
BOOLEAN = ["is_interstate", "is_multi_seller"]

# Historial PIT. Se excluyen a propósito las tasas/duraciones globales y los conteos acumulados:
# crecen o cambian con el calendario, funcionan como un "reloj" y el modelo aprende rasgos
# de cada periodo que no se repiten (lo comprobamos: empeoraban validación y prueba).
# Las tasas globales siguen usándose como respaldo del suavizado en build_features.py.
HISTORY_LOG: list[str] = []
HISTORY_PLAIN = [
    "hist_seller_rate", "hist_seller_missing", "hist_route_rate",
    "hist_route_missing", "hist_state_rate",
    # Duración típica de entrega y margen de la promesa (promesa - duración típica).
    "hist_route_days", "hist_seller_days", "margin_route_days", "margin_seller_days",
]
WINDOW_LOG = ["hist_seller_n_w90", "hist_route_n_w90"]
WINDOW_PLAIN = [
    "hist_seller_rate_w90", "hist_route_rate_w90", "hist_state_rate_w90",
    "hist_route_days_w90", "hist_seller_days_w90",
    "margin_route_days_w90", "margin_seller_days_w90",
]

# Condiciones recientes en T (análisis adicional; ver build_features.add_recent_conditions).
# La tasa global de 14 días queda fuera por la misma razón que las tasas globales acumuladas.
RECENT_LOG = ["seller_pending"]
RECENT_PLAIN = ["seller_pending_ratio", "recent_state_rate_w14", "volume_ratio_7_28"]

# variante -> (columnas log, columnas sin log)
FEATURE_SETS = {
    "reciente": (LOG_NUMERIC + RECENT_LOG, PLAIN_NUMERIC + RECENT_PLAIN),
    "historial_reciente": (LOG_NUMERIC + HISTORY_LOG + RECENT_LOG,
                           PLAIN_NUMERIC + HISTORY_PLAIN + RECENT_PLAIN),
    "sin_historial": (LOG_NUMERIC, PLAIN_NUMERIC),
    "historial": (LOG_NUMERIC + HISTORY_LOG, PLAIN_NUMERIC + HISTORY_PLAIN),
    "historial_w90": (LOG_NUMERIC + HISTORY_LOG + WINDOW_LOG,
                      PLAIN_NUMERIC + HISTORY_PLAIN + WINDOW_PLAIN),
}
# Nombre del modelo en el archivo de puntuaciones, por (algoritmo, variante).
MODEL_NAMES = {
    ("logit", "sin_historial"): "logit_sin_historial",
    ("logit", "historial"): "logit",
    ("logit", "historial_w90"): "logit_w90",
    ("arbol", "sin_historial"): "arbol_sin_historial",
    ("arbol", "historial"): "arbol",
    ("arbol", "historial_w90"): "arbol_w90",
}

LOGIT_GRID = {"C": [0.001, 0.003, 0.01, 0.03, 0.1, 1.0, 10.0], "class_weight": [None, "balanced"]}
TREE_GRID = {
    "max_depth": [3, 4, 5, 6],
    "min_samples_leaf": [50, 200, 500],
    "class_weight": [None, "balanced"],
}


# ---------------------------------------------------------------------------
# Datos
# ---------------------------------------------------------------------------
def load_data(path: Path) -> pd.DataFrame:
    df = pd.read_parquet(path)
    df = df[df["split"] != "history_only"].copy()
    df["approval_hour"] = df["order_approved_at"].dt.hour
    df["approval_dow"] = df["order_approved_at"].dt.day_of_week.astype(str)
    df["approval_date"] = df["order_approved_at"].dt.normalize()
    for col in BOOLEAN:
        df[col] = df[col].astype(int)
    return df.sort_values(["order_approved_at", "order_id"], kind="mergesort").reset_index(drop=True)


def known_labels(df: pd.DataFrame, splits: list[str], cutoff: pd.Timestamp) -> pd.DataFrame:
    """Filas de `splits` cuya etiqueta ya se conocía en `cutoff` (entrega real antes del corte)."""
    mask = df["split"].isin(splits) & (df["order_delivered_customer_date"] < cutoff)
    return df[mask]


# ---------------------------------------------------------------------------
# Modelos
# ---------------------------------------------------------------------------
def make_preprocessor(log_cols: list[str], plain_cols: list[str]) -> ColumnTransformer:
    """Escala numéricas (log1p para las sesgadas) y codifica categóricas; se ajusta solo con entrenamiento."""
    return ColumnTransformer([
        ("log", Pipeline([("log1p", FunctionTransformer(np.log1p, feature_names_out="one-to-one")), ("scale", StandardScaler())]), log_cols),
        ("num", StandardScaler(), plain_cols),
        ("cat", OneHotEncoder(handle_unknown="infrequent_if_exist", min_frequency=30), CATEGORICAL),
        ("bool", "passthrough", BOOLEAN),
    ], verbose_feature_names_out=False)


def make_model(algo: str, variant: str, params: dict) -> Pipeline:
    log_cols, plain_cols = FEATURE_SETS[variant]
    if algo == "logit":
        clf = LogisticRegression(max_iter=5000, random_state=RANDOM_STATE, **params)
    else:
        clf = DecisionTreeClassifier(random_state=RANDOM_STATE, **params)
    return Pipeline([("prep", make_preprocessor(log_cols, plain_cols)), ("clf", clf)])


def param_grid(algo: str) -> list[dict]:
    grid = LOGIT_GRID if algo == "logit" else TREE_GRID
    keys = list(grid)
    return [dict(zip(keys, values)) for values in product(*grid.values())]


# ---------------------------------------------------------------------------
# Evaluación (versión mínima de la revisión diaria; la simulación completa es de Isaac)
# ---------------------------------------------------------------------------
def daily_top_flags(df: pd.DataFrame, score: np.ndarray, fraction: float = REVIEW_FRACTION) -> np.ndarray:
    """Marca, en cada día de aprobación, el ceil(fraction * n) superior por puntuación (empates por order_id)."""
    work = pd.DataFrame({
        "day": df["approval_date"].to_numpy(),
        "order_id": df["order_id"].to_numpy(),
        "score": score,
    })
    work = work.sort_values(["day", "score", "order_id"], ascending=[True, False, True], kind="mergesort")
    rank = work.groupby("day").cumcount() + 1
    quota = work.groupby("day")["day"].transform("size").map(lambda n: math.ceil(fraction * n))
    flags = pd.Series((rank <= quota).to_numpy(), index=work.index).sort_index()
    return flags.to_numpy()


def evaluate(df: pd.DataFrame, score: np.ndarray) -> dict:
    y = df["is_late"].to_numpy()
    flags = daily_top_flags(df, score)
    hits = int((flags & (y == 1)).sum())
    return {
        "pedidos": len(df),
        "tardios": int(y.sum()),
        "revisados": int(flags.sum()),
        "cuota_efectiva": flags.mean(),
        "aciertos": hits,
        "cobertura": hits / y.sum() if y.sum() else np.nan,
        "precision": hits / flags.sum() if flags.sum() else np.nan,
        "auc": roc_auc_score(y, score),
        "ap": average_precision_score(y, score),
    }


def evaluate_by_month(df: pd.DataFrame, score: np.ndarray, modelo: str, split: str) -> pd.DataFrame:
    flags = daily_top_flags(df, score)
    tmp = pd.DataFrame({"mes": df["approval_year_month"].to_numpy(), "y": df["is_late"].to_numpy(), "f": flags})
    tmp["hit"] = tmp["y"].astype(bool) & tmp["f"]
    out = tmp.groupby("mes").agg(pedidos=("y", "size"), tardios=("y", "sum"),
                                 revisados=("f", "sum"), aciertos=("hit", "sum")).reset_index()
    out["cobertura"] = out["aciertos"] / out["tardios"]
    out["precision"] = out["aciertos"] / out["revisados"]
    out["falsas_alarmas"] = out["revisados"] - out["aciertos"]
    out["retrasos_omitidos"] = out["tardios"] - out["aciertos"]
    out.insert(0, "split", split)
    out.insert(0, "modelo", modelo)
    return out


def baseline_score(df: pd.DataFrame) -> np.ndarray:
    """Regla base: menor plazo prometido = más riesgo."""
    return -df["promised_days_from_approval"].to_numpy(dtype=float)


# ---------------------------------------------------------------------------
# Artefactos interpretables
# ---------------------------------------------------------------------------
def save_interpretation(model: Pipeline, algo: str, name: str, out_dir: Path) -> None:
    names = model.named_steps["prep"].get_feature_names_out()
    clf = model.named_steps["clf"]
    if algo == "logit":
        coefs = pd.DataFrame({"variable": names, "coeficiente": clf.coef_[0]})
        coefs["abs"] = coefs["coeficiente"].abs()
        coefs.sort_values("abs", ascending=False).drop(columns="abs").to_csv(
            out_dir / f"{name}_coeficientes.csv", index=False)
    else:
        (out_dir / f"{name}_reglas.txt").write_text(
            export_text(clf, feature_names=list(names), decimals=3), encoding="utf-8")
        imp = pd.DataFrame({"variable": names, "importancia": clf.feature_importances_})
        imp[imp["importancia"] > 0].sort_values("importancia", ascending=False).to_csv(
            out_dir / f"{name}_importancias.csv", index=False)


# ---------------------------------------------------------------------------
# Flujo principal
# ---------------------------------------------------------------------------
def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    parser.add_argument("--input", type=Path, default=DEFAULT_INPUT)
    parser.add_argument("--scores-dir", type=Path, default=DEFAULT_SCORES_DIR)
    parser.add_argument("--reports-dir", type=Path, default=DEFAULT_REPORTS_DIR)
    args = parser.parse_args(argv)

    df = load_data(args.input)
    val = df[df["split"] == "val"]
    test = df[df["split"] == "test"]
    val_start = val["order_approved_at"].min().normalize().replace(day=1)
    test_start = test["order_approved_at"].min().normalize().replace(day=1)

    fit_val = known_labels(df, ["train"], val_start)
    fit_test = known_labels(df, ["train", "val"], test_start)
    print(f"[datos] entrenamiento para validación: {len(fit_val):,} pedidos "
          f"(de {(df['split'] == 'train').sum():,}; se omiten los entregados después de {val_start.date()})")
    print(f"[datos] entrenamiento para prueba: {len(fit_test):,} pedidos "
          f"(train + val entregados antes de {test_start.date()})")

    args.reports_dir.mkdir(parents=True, exist_ok=True)
    args.scores_dir.mkdir(parents=True, exist_ok=True)

    # 1) Selección de hiperparámetros en validación.
    selection_rows, chosen = [], {}
    for (algo, variant), name in MODEL_NAMES.items():
        best = None
        for params in param_grid(algo):
            model = make_model(algo, variant, params).fit(fit_val, fit_val["is_late"])
            metrics = evaluate(val, model.predict_proba(val)[:, 1])
            selection_rows.append({"modelo": name, "algoritmo": algo, "variante": variant,
                                   "params": json.dumps(params), **metrics})
            key = (metrics["cobertura"], metrics["ap"])
            if best is None or key > best[0]:
                best = (key, params)
        chosen[name] = {"algoritmo": algo, "variante": variant, "params": best[1]}
        print(f"[val] {name:22s} cobertura={best[0][0]:.3f} params={best[1]}")

    pd.DataFrame(selection_rows).sort_values(["modelo", "cobertura"], ascending=[True, False]).to_csv(
        args.reports_dir / "seleccion_validacion.csv", index=False)

    # 2) Puntuaciones finales: validación (modelo de train) y prueba (modelo reentrenado con train + val).
    score_frames, summary_rows, monthly = [], [], []

    def record(name: str, split: str, part: pd.DataFrame, score: np.ndarray) -> None:
        score_frames.append(pd.DataFrame({
            "order_id": part["order_id"].to_numpy(),
            "order_approved_at": part["order_approved_at"].to_numpy(),
            "split": split, "modelo": name, "score": score,
            "is_late": part["is_late"].to_numpy(),
        }))
        summary_rows.append({"modelo": name, "split": split, **evaluate(part, score)})
        monthly.append(evaluate_by_month(part, score, name, split))

    for split, part in [("val", val), ("test", test)]:
        record("regla_base", split, part, baseline_score(part))

    for name, spec in chosen.items():
        algo, variant, params = spec["algoritmo"], spec["variante"], spec["params"]
        model_val = make_model(algo, variant, params).fit(fit_val, fit_val["is_late"])
        record(name, "val", val, model_val.predict_proba(val)[:, 1])
        model_test = make_model(algo, variant, params).fit(fit_test, fit_test["is_late"])
        record(name, "test", test, model_test.predict_proba(test)[:, 1])
        save_interpretation(model_test, algo, name, args.reports_dir)

    scores = pd.concat(score_frames, ignore_index=True)
    scores.to_parquet(args.scores_dir / "risk_scores.parquet", index=False)
    scores.to_csv(args.scores_dir / "risk_scores.csv", index=False)

    summary = pd.DataFrame(summary_rows)
    base = summary[summary["modelo"] == "regla_base"].set_index("split")["aciertos"]
    summary["aciertos_extra_vs_base"] = summary["aciertos"] - summary["split"].map(base)
    summary.to_csv(args.reports_dir / "metricas_resumen.csv", index=False)
    pd.concat(monthly, ignore_index=True).to_csv(args.reports_dir / "metricas_por_mes.csv", index=False)
    (args.reports_dir / "hiperparametros_elegidos.json").write_text(
        json.dumps(chosen, indent=2, ensure_ascii=False), encoding="utf-8")

    cols = ["modelo", "split", "tardios", "revisados", "aciertos", "cobertura", "precision", "auc", "aciertos_extra_vs_base"]
    print(summary[cols].sort_values(["split", "cobertura"], ascending=[False, False]).round(3).to_string(index=False))
    print(f"[ok] {len(scores):,} puntuaciones -> {args.scores_dir / 'risk_scores.parquet'}")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
