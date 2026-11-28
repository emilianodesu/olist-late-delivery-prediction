#!/usr/bin/env python3
"""Construye predictores point-in-time (PIT) y la partición temporal para el modelado.

Entrada:  data/exports/vw_orders_modeling_base.parquet (1 fila por pedido evaluable).
Salida:   data/features/orders_features.parquet (mismas filas + historial PIT + columna split).

Regla PIT: para un pedido aprobado en T, el historial solo cuenta pedidos
cuya entrega real ocurrió estrictamente antes de T
(hist.order_delivered_customer_date < curr.order_approved_at).

Historiales calculados:
- global:   tasa de retraso de todos los pedidos entregados antes de T.
- vendedor: tasa por primary_seller_id, suavizada hacia la tasa global.
- estado:   tasa por customer_state (destino), suavizada hacia la tasa global.
- ruta:     tasa por route_state_pair, suavizada hacia la tasa del estado destino.
Para vendedor y ruta se guarda además el conteo previo y un indicador de historial ausente.
También calcula la duración típica de entrega (ruta, vendedor) y el margen
promised_days_from_approval - duración típica: qué tan apretada es la promesa.
Agrega condiciones recientes: carga pendiente del vendedor, retrasos de los últimos 14 días
(global y por estado destino) y volumen relativo del sistema (7 contra 28 días).
Con --window-days N se agregan las mismas tasas usando solo entregas en [T - N días, T)
(columnas con sufijo _wN), para captar cambios recientes.
"""

from __future__ import annotations

import argparse
import sys
from pathlib import Path

import numpy as np
import pandas as pd

REPO_ROOT = Path(__file__).resolve().parent.parent
DEFAULT_INPUT = REPO_ROOT / "data" / "exports" / "vw_orders_modeling_base.parquet"
DEFAULT_OUTPUT = REPO_ROOT / "data" / "features" / "orders_features.parquet"

# Partición temporal por meses completos de approval_year_month (~60/20/20).
DEFAULT_TRAIN_END = "2018-02"
DEFAULT_VAL_END = "2018-05"
# Los meses anteriores solo aportan historial; no se evalúan (2016: 267 pedidos).
DEFAULT_MIN_MONTH = "2017-01"
# Pseudo-conteo del suavizado (m-estimate): peso de la tasa "padre".
DEFAULT_SMOOTHING_M = 20.0
# Ventana del historial móvil (además del acumulado desde el inicio).
DEFAULT_WINDOW_DAYS = 90


def pit_counts(df: pd.DataFrame, key: str | None, query_times: pd.Series | None = None) -> pd.DataFrame:
    """Para cada pedido, cuenta pedidos previos entregados (n) y tardíos (late) antes de un instante.

    Por defecto el instante es order_approved_at del propio pedido.
    Mezcla dos tipos de eventos en una sola línea de tiempo:
    - consulta (tipo 0): el pedido actual en su instante de consulta.
    - entrega  (tipo 1): cada pedido en su order_delivered_customer_date.
    Con empate de tiempo, la consulta va primero, así la comparación es estrictamente "<".
    Una suma acumulada por llave da, en cada consulta, lo observado hasta ese instante.
    """
    group = df[key] if key is not None else pd.Series("ALL", index=df.index)
    if query_times is None:
        query_times = df["order_approved_at"]

    queries = pd.DataFrame({
        "row": df.index, "t": query_times, "kind": 0,
        "g": group, "n": 0, "late": 0, "days": 0.0,
    })
    deliveries = pd.DataFrame({
        "row": -1, "t": df["order_delivered_customer_date"], "kind": 1,
        "g": group, "n": 1, "late": df["is_late"].astype(int),
        # Días reales de aprobación a entrega del pedido histórico (se conocen al entregarse).
        "days": (df["order_delivered_customer_date"] - df["order_approved_at"]).dt.total_seconds() / 86400,
    })
    events = pd.concat([queries, deliveries], ignore_index=True)
    events = events.sort_values(["t", "kind"], kind="mergesort")

    grouped = events.groupby("g", sort=False)
    events["cum_n"] = grouped["n"].cumsum()
    events["cum_late"] = grouped["late"].cumsum()
    events["cum_days"] = grouped["days"].cumsum()

    q = events[events["kind"] == 0].set_index("row").sort_index()
    return pd.DataFrame({
        "n": q["cum_n"].to_numpy(), "late": q["cum_late"].to_numpy(), "days": q["cum_days"].to_numpy(),
    }, index=q.index)


def smooth(late: pd.Series, n: pd.Series, prior: pd.Series, m: float) -> pd.Series:
    """Tasa suavizada (late + m * prior) / (n + m). Sin historial (n = 0) devuelve el prior."""
    return (late + m * prior) / (n + m)


def build_features(df: pd.DataFrame, m: float, window_days: int = 0) -> pd.DataFrame:
    """Agrega las columnas de historial PIT al DataFrame de pedidos."""
    df = df.reset_index(drop=True).copy()

    glob = pit_counts(df, None)
    seller = pit_counts(df, "primary_seller_id")
    state = pit_counts(df, "customer_state")
    route = pit_counts(df, "route_state_pair")

    # Tasa global conocida en T; si aún no hay entregas observadas queda NaN.
    df["hist_global_n"] = glob["n"]
    df["hist_global_rate"] = (glob["late"] / glob["n"].replace(0, np.nan))

    df["hist_seller_n"] = seller["n"]
    df["hist_seller_rate"] = smooth(seller["late"], seller["n"], df["hist_global_rate"], m)
    df["hist_seller_missing"] = (seller["n"] == 0).astype(int)

    state_rate = smooth(state["late"], state["n"], df["hist_global_rate"], m)
    df["hist_state_n"] = state["n"]
    df["hist_state_rate"] = state_rate

    df["hist_route_n"] = route["n"]
    df["hist_route_rate"] = smooth(route["late"], route["n"], state_rate, m)
    df["hist_route_missing"] = (route["n"] == 0).astype(int)

    add_duration_features(df, glob, seller, state, route, m, sfx="")

    if window_days:
        add_window_features(df, window_days, m)
    add_recent_conditions(df, m)
    return df


def approvals_before(df: pd.DataFrame, key: str | None, query_times: pd.Series) -> pd.Series:
    """Cuántos pedidos (por llave) se aprobaron estrictamente antes de cada instante de consulta.

    El propio pedido no cuenta: su aprobación ocurre en el instante de consulta y,
    con empate de tiempo, la consulta va primero.
    """
    group = df[key] if key is not None else pd.Series("ALL", index=df.index)
    queries = pd.DataFrame({"row": df.index, "t": query_times, "kind": 0, "g": group, "a": 0})
    approvals = pd.DataFrame({"row": -1, "t": df["order_approved_at"], "kind": 1, "g": group, "a": 1})
    events = pd.concat([queries, approvals], ignore_index=True).sort_values(["t", "kind"], kind="mergesort")
    events["cum_a"] = events.groupby("g", sort=False)["a"].cumsum()
    q = events[events["kind"] == 0].set_index("row").sort_index()
    return pd.Series(q["cum_a"].to_numpy(), index=q.index)


def add_recent_conditions(df: pd.DataFrame, m: float, short_days: int = 14) -> None:
    """Condiciones recientes del sistema en el instante de aprobación T (todo PIT).

    - Carga pendiente del vendedor: pedidos suyos aprobados antes de T y aún no entregados en T.
      Se mide sobre la base evaluable (los cancelados no están), lo que la subestima un poco.
    - Retrasos recientes: tasa de retraso de las entregas de los últimos `short_days` días,
      global y hacia el estado destino (suavizada hacia la global reciente).
    - Volumen relativo: aprobaciones de los últimos 7 días contra el promedio semanal de los
      últimos 28. Es una razón para no crecer con el calendario (no funciona como reloj).
    """
    t = df["order_approved_at"]
    seller_approved = approvals_before(df, "primary_seller_id", t)
    seller_delivered = pit_counts(df, "primary_seller_id")["n"]
    pending = seller_approved - seller_delivered
    seller_30d = seller_approved - approvals_before(df, "primary_seller_id", t - pd.Timedelta(days=30))
    df["seller_pending"] = pending
    df["seller_pending_ratio"] = pending / (seller_30d + 1)

    sfx = f"_w{short_days}"
    glob = window_counts(df, None, short_days)
    state = window_counts(df, "customer_state", short_days)
    g = (glob["late"] / glob["n"].replace(0, np.nan)).fillna(df["hist_global_rate"])
    df["recent_global_rate" + sfx] = g
    df["recent_state_rate" + sfx] = smooth(state["late"], state["n"], g, m)

    all_before = approvals_before(df, None, t)
    vol7 = all_before - approvals_before(df, None, t - pd.Timedelta(days=7))
    vol28 = all_before - approvals_before(df, None, t - pd.Timedelta(days=28))
    df["volume_ratio_7_28"] = vol7 / (vol28 / 4).replace(0, np.nan)
    df["volume_ratio_7_28"] = df["volume_ratio_7_28"].fillna(1.0)


def window_counts(df: pd.DataFrame, key: str | None, days: int) -> pd.DataFrame:
    """Conteos PIT dentro de la ventana [T - days, T): acumulado en T menos acumulado en T - days."""
    upto_t = pit_counts(df, key)
    upto_start = pit_counts(df, key, df["order_approved_at"] - pd.Timedelta(days=days))
    return upto_t - upto_start


def add_window_features(df: pd.DataFrame, days: int, m: float) -> None:
    """Agrega tasas PIT con ventana móvil (solo entregas de los últimos `days` días)."""
    sfx = f"_w{days}"
    glob = window_counts(df, None, days)
    seller = window_counts(df, "primary_seller_id", days)
    state = window_counts(df, "customer_state", days)
    route = window_counts(df, "route_state_pair", days)

    # Si la ventana global está vacía, usamos la tasa global acumulada como respaldo.
    g = (glob["late"] / glob["n"].replace(0, np.nan)).fillna(df["hist_global_rate"])
    df["hist_global_rate" + sfx] = g
    df["hist_seller_n" + sfx] = seller["n"]
    df["hist_seller_rate" + sfx] = smooth(seller["late"], seller["n"], g, m)
    state_rate = smooth(state["late"], state["n"], g, m)
    df["hist_state_rate" + sfx] = state_rate
    df["hist_route_n" + sfx] = route["n"]
    df["hist_route_rate" + sfx] = smooth(route["late"], route["n"], state_rate, m)
    add_duration_features(df, glob, seller, state, route, m, sfx=sfx)


def add_duration_features(df: pd.DataFrame, glob: pd.DataFrame, seller: pd.DataFrame,
                          state: pd.DataFrame, route: pd.DataFrame, m: float, sfx: str) -> None:
    """Duración típica de entrega (días de aprobación a entrega) y margen del plazo prometido.

    El margen compara la promesa del pedido actual contra lo que de verdad tardaron
    las entregas previas de su ruta y de su vendedor: margen bajo = promesa apretada.
    Las medias se suavizan igual que las tasas (ruta -> estado -> global; vendedor -> global).
    """
    g_days = glob["days"] / glob["n"].replace(0, np.nan)
    if sfx:
        g_days = g_days.fillna(df["hist_global_days"])
    state_days = smooth(state["days"], state["n"], g_days, m)
    route_days = smooth(route["days"], route["n"], state_days, m)
    seller_days = smooth(seller["days"], seller["n"], g_days, m)
    df["hist_global_days" + sfx] = g_days
    df["hist_route_days" + sfx] = route_days
    df["hist_seller_days" + sfx] = seller_days
    df["margin_route_days" + sfx] = df["promised_days_from_approval"] - route_days
    df["margin_seller_days" + sfx] = df["promised_days_from_approval"] - seller_days


def assign_split(df: pd.DataFrame, min_month: str, train_end: str, val_end: str) -> pd.Series:
    """Etiqueta cada pedido como history_only, train, val o test según su mes de aprobación."""
    ym = df["approval_year_month"]
    return pd.Series(
        np.select(
            [ym < min_month, ym <= train_end, ym <= val_end],
            ["history_only", "train", "val"],
            default="test",
        ),
        index=df.index,
    )


def check_pit(df: pd.DataFrame, m: float, sample: int = 300, seed: int = 0) -> None:
    """Verifica por fuerza bruta el historial de una muestra aleatoria de pedidos."""
    rng = np.random.default_rng(seed)
    idx = rng.choice(df.index, size=min(sample, len(df)), replace=False)
    for i in idx:
        row = df.loc[i]
        prev = df[df["order_delivered_customer_date"] < row["order_approved_at"]]
        n_g, l_g = len(prev), prev["is_late"].sum()
        g = l_g / n_g if n_g else np.nan
        s = prev[prev["primary_seller_id"] == row["primary_seller_id"]]
        expected_seller = (s["is_late"].sum() + m * g) / (len(s) + m)
        assert row["hist_global_n"] == n_g, f"global n en fila {i}"
        assert row["hist_seller_n"] == len(s), f"seller n en fila {i}"
        if not np.isnan(g):
            assert np.isclose(row["hist_seller_rate"], expected_seller), f"seller rate en fila {i}"
            dur = (s["order_delivered_customer_date"] - s["order_approved_at"]).dt.total_seconds() / 86400
            gdur = ((prev["order_delivered_customer_date"] - prev["order_approved_at"]).dt.total_seconds() / 86400).mean()
            expected_days = (dur.sum() + m * gdur) / (len(s) + m)
            assert np.isclose(row["hist_seller_days"], expected_days), f"seller days en fila {i}"
        for col in [c for c in df.columns if c.startswith("hist_seller_n_w")]:
            days = int(col.rsplit("_w", 1)[1])
            start = row["order_approved_at"] - pd.Timedelta(days=days)
            in_window = s[s["order_delivered_customer_date"] >= start]
            assert row[col] == len(in_window), f"{col} en fila {i}"
        approved_before = df[df["order_approved_at"] < row["order_approved_at"]]
        mine = approved_before[approved_before["primary_seller_id"] == row["primary_seller_id"]]
        pending = (mine["order_delivered_customer_date"] >= row["order_approved_at"]).sum()
        assert row["seller_pending"] == pending, f"seller_pending en fila {i}"
        recent = prev[prev["order_delivered_customer_date"] >= row["order_approved_at"] - pd.Timedelta(days=14)]
        if len(recent):
            assert np.isclose(row["recent_global_rate_w14"], recent["is_late"].mean()), f"recent rate en fila {i}"
    print(f"[check] historial PIT verificado por fuerza bruta en {len(idx)} pedidos: OK")


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    parser.add_argument("--input", type=Path, default=DEFAULT_INPUT)
    parser.add_argument("--output", type=Path, default=DEFAULT_OUTPUT)
    parser.add_argument("--min-month", default=DEFAULT_MIN_MONTH)
    parser.add_argument("--train-end", default=DEFAULT_TRAIN_END)
    parser.add_argument("--val-end", default=DEFAULT_VAL_END)
    parser.add_argument("--smoothing-m", type=float, default=DEFAULT_SMOOTHING_M)
    parser.add_argument("--window-days", type=int, default=DEFAULT_WINDOW_DAYS,
                        help="ventana del historial móvil en días (0 = no calcular)")
    parser.add_argument("--check", action="store_true", help="verifica el PIT por fuerza bruta")
    args = parser.parse_args(argv)

    df = pd.read_parquet(args.input)
    df = df.sort_values(["order_approved_at", "order_id"], kind="mergesort")
    feats = build_features(df, args.smoothing_m, args.window_days)
    feats["split"] = assign_split(feats, args.min_month, args.train_end, args.val_end)

    if args.check:
        check_pit(feats, args.smoothing_m)

    modeled = feats[feats["split"] != "history_only"]
    if modeled["hist_global_rate"].isna().any():
        print("[error] hay pedidos modelables sin historial global; ajusta --min-month", file=sys.stderr)
        return 1

    args.output.parent.mkdir(parents=True, exist_ok=True)
    feats.to_parquet(args.output, index=False)

    summary = (
        feats.groupby("split", sort=False)
        .agg(pedidos=("order_id", "size"), tardios=("is_late", "sum"),
             tasa=("is_late", "mean"), desde=("approval_year_month", "min"),
             hasta=("approval_year_month", "max"))
    )
    summary["share"] = summary["pedidos"] / summary["pedidos"].sum()
    print(summary.round(4).to_string())
    print(f"[ok] {len(feats):,} filas -> {args.output}")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
