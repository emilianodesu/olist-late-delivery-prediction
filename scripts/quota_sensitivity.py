#!/usr/bin/env python3
"""Sensibilidad a la capacidad de revisión: cobertura y precisión con distintas cuotas diarias.

Reutiliza las puntuaciones ya calculadas (no reentrena). Los hiperparámetros se eligieron con la
cuota del 10 %; aquí solo cambiamos cuántos pedidos se revisan cada día.

Entradas: data/scores/risk_scores.parquet y, si existe, data/scores/risk_scores_extra.parquet.
Salida:   reports/modeling/sensibilidad_cuota.csv
"""

from __future__ import annotations

import argparse
import math
import sys
from pathlib import Path

import pandas as pd

sys.path.insert(0, str(Path(__file__).resolve().parent))
import train_models as tm  # noqa: E402

DEFAULT_FRACTIONS = [0.05, 0.10, 0.20, 0.40, 1.00]


def ceiling_coverage(part: pd.DataFrame, fraction: float) -> float:
    """Cobertura de un modelo perfecto: cada día atrapa min(tardíos, cuota)."""
    g = part.groupby(part["order_approved_at"].dt.normalize())["is_late"].agg(["size", "sum"])
    caught = sum(min(s, math.ceil(fraction * n)) for n, s in zip(g["size"], g["sum"]))
    return caught / part["is_late"].sum()


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    parser.add_argument("--fractions", type=float, nargs="+", default=DEFAULT_FRACTIONS)
    parser.add_argument("--scores-dir", type=Path, default=tm.DEFAULT_SCORES_DIR)
    parser.add_argument("--reports-dir", type=Path, default=tm.DEFAULT_REPORTS_DIR)
    args = parser.parse_args(argv)

    frames = [pd.read_parquet(args.scores_dir / "risk_scores.parquet")]
    extra = args.scores_dir / "risk_scores_extra.parquet"
    if extra.exists():
        frames.append(pd.read_parquet(extra))
    scores = pd.concat(frames, ignore_index=True)
    scores["approval_date"] = scores["order_approved_at"].dt.normalize()

    rows = []
    for (modelo, split), part in scores.groupby(["modelo", "split"], sort=False):
        part = part.sort_values(["order_approved_at", "order_id"], kind="mergesort").reset_index(drop=True)
        y = part["is_late"].to_numpy()
        for frac in args.fractions:
            flags = tm.daily_top_flags(part, part["score"].to_numpy(), frac)
            hits = int((flags & (y == 1)).sum())
            rows.append({"modelo": modelo, "split": split, "cuota": frac,
                         "revisados": int(flags.sum()), "aciertos": hits,
                         "cobertura": hits / y.sum(), "precision": hits / flags.sum()})

    # Referencias: azar (cobertura esperada = fracción revisada efectiva) y modelo perfecto.
    for split, part in scores[scores["modelo"] == "regla_base"].groupby("split"):
        for frac in args.fractions:
            rows.append({"modelo": "azar_esperado", "split": split, "cuota": frac,
                         "cobertura": frac, "precision": part["is_late"].mean()})
            rows.append({"modelo": "techo_perfecto", "split": split, "cuota": frac,
                         "cobertura": ceiling_coverage(part, frac)})

    out = pd.DataFrame(rows)
    args.reports_dir.mkdir(parents=True, exist_ok=True)
    out.to_csv(args.reports_dir / "sensibilidad_cuota.csv", index=False)
    print(out.pivot_table(index=["split", "modelo"], columns="cuota", values="cobertura").round(3).to_string())
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
