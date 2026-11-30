#!/usr/bin/env python3
"""Construye enriquecimiento geoespacial (Haversine) y de pagos sin fuga de datos.

Entradas:
  - data/exports/vw_orders_modeling_base.parquet (96,394 pedidos evaluables)
  - data/raw/olist_geolocation_dataset.csv
  - data/raw/olist_customers_dataset.csv
  - data/raw/olist_sellers_dataset.csv
  - data/raw/olist_order_payments_dataset.csv

Salida:
  - data/exports/order_geo_payments.parquet (1 fila por order_id, 100 % paridad)

Todas las variables calculadas son estrictamente conocidas al instante de aprobación
(order_approved_at) y no modifican las tablas ni contratos del Data Warehouse Gold.
"""

from __future__ import annotations

import argparse
from pathlib import Path
import unicodedata

import numpy as np
import pandas as pd

REPO_ROOT = Path(__file__).resolve().parent.parent
DEFAULT_BASE = REPO_ROOT / "data" / "exports" / "vw_orders_modeling_base.parquet"
DEFAULT_RAW_DIR = REPO_ROOT / "data" / "raw"
DEFAULT_OUTPUT = REPO_ROOT / "data" / "exports" / "order_geo_payments.parquet"

# Bounding box geográfico oficial de Brasil (con margen ligero de seguridad)
BR_LAT_MIN, BR_LAT_MAX = -34.0, 6.0
BR_LNG_MIN, BR_LNG_MAX = -74.0, -34.0
EARTH_RADIUS_KM = 6371.0088


def normalize_city(series: pd.Series) -> pd.Series:
    """Normaliza nombres de ciudad a ASCII minúsculas sin espacios extra."""
    def _clean(val: object) -> str:
        if pd.isna(val):
            return "unknown"
        txt = str(val).strip().lower()
        txt = unicodedata.normalize("NFKD", txt).encode("ascii", "ignore").decode("ascii")
        return " ".join(txt.split()) or "unknown"

    return series.map(_clean)


def pad_zip5(series: pd.Series) -> pd.Series:
    """Convierte prefijos postales CEP a cadenas exactas de 5 dígitos."""
    return (
        series.astype(str)
        .str.replace(r"\.0$", "", regex=True)
        .str.strip()
        .str.zfill(5)
    )


def haversine_km(
    lat1: np.ndarray,
    lng1: np.ndarray,
    lat2: np.ndarray,
    lng2: np.ndarray,
) -> np.ndarray:
    """Calcula distancia geodésica Haversine vectorizada en kilómetros."""
    lat1_r, lng1_r = np.radians(lat1), np.radians(lng1)
    lat2_r, lng2_r = np.radians(lat2), np.radians(lng2)
    dlat = lat2_r - lat1_r
    dlng = lng2_r - lng1_r
    a = np.sin(dlat / 2.0) ** 2 + np.cos(lat1_r) * np.cos(lat2_r) * np.sin(dlng / 2.0) ** 2
    a = np.clip(a, 0.0, 1.0)
    return 2.0 * EARTH_RADIUS_KM * np.arcsin(np.sqrt(a))


def build_geo_lookups(raw_dir: Path) -> tuple[pd.DataFrame, pd.DataFrame, pd.DataFrame, dict[str, int]]:
    """Limpia geolocation al bounding box de Brasil y agrega medianas por zip5, zip3 y UF."""
    geo = pd.read_csv(
        raw_dir / "olist_geolocation_dataset.csv",
        dtype={"geolocation_zip_code_prefix": str, "geolocation_state": str},
    )
    n_raw = len(geo)
    geo["zip5"] = pad_zip5(geo["geolocation_zip_code_prefix"])
    geo["zip3"] = geo["zip5"].str[:3]
    geo["state"] = geo["geolocation_state"].astype(str).str.strip().str.upper()

    in_brazil = (
        geo["geolocation_lat"].between(BR_LAT_MIN, BR_LAT_MAX)
        & geo["geolocation_lng"].between(BR_LNG_MIN, BR_LNG_MAX)
    )
    geo_clean = geo.loc[in_brazil].copy()
    n_outliers = int(n_raw - len(geo_clean))

    zip5_lookup = (
        geo_clean.groupby("zip5", as_index=False)[["geolocation_lat", "geolocation_lng"]]
        .median()
        .rename(columns={"geolocation_lat": "lat_z5", "geolocation_lng": "lng_z5"})
    )
    zip3_lookup = (
        geo_clean.groupby("zip3", as_index=False)[["geolocation_lat", "geolocation_lng"]]
        .median()
        .rename(columns={"geolocation_lat": "lat_z3", "geolocation_lng": "lng_z3"})
    )
    state_lookup = (
        geo_clean.groupby("state", as_index=False)[["geolocation_lat", "geolocation_lng"]]
        .median()
        .rename(columns={"geolocation_lat": "lat_uf", "geolocation_lng": "lng_uf"})
    )
    stats = {
        "geo_rows_raw": n_raw,
        "geo_rows_clean": len(geo_clean),
        "geo_outliers_removed": n_outliers,
        "unique_zip5": len(zip5_lookup),
        "unique_zip3": len(zip3_lookup),
        "unique_states": len(state_lookup),
    }
    return zip5_lookup, zip3_lookup, state_lookup, stats


def resolve_coords(
    df: pd.DataFrame,
    zip5_col: str,
    state_col: str,
    zip5_lookup: pd.DataFrame,
    zip3_lookup: pd.DataFrame,
    state_lookup: pd.DataFrame,
    prefix: str,
) -> pd.DataFrame:
    """Resuelve coordenadas (lat, lng) con respaldo jerárquico zip5 -> zip3 -> estado."""
    tmp = pd.DataFrame({
        "zip5": df[zip5_col],
        "zip3": df[zip5_col].str[:3],
        "state": df[state_col],
    })
    tmp = tmp.merge(zip5_lookup, on="zip5", how="left")
    tmp = tmp.merge(zip3_lookup, on="zip3", how="left")
    tmp = tmp.merge(state_lookup, on="state", how="left")

    lat = tmp["lat_z5"].combine_first(tmp["lat_z3"]).combine_first(tmp["lat_uf"])
    lng = tmp["lng_z5"].combine_first(tmp["lng_z3"]).combine_first(tmp["lng_uf"])
    level = np.where(
        tmp["lat_z5"].notna(),
        "zip5",
        np.where(tmp["lat_z3"].notna(), "zip3", "state"),
    )
    return pd.DataFrame(
        {
            f"{prefix}_lat": lat.to_numpy(dtype=np.float64),
            f"{prefix}_lng": lng.to_numpy(dtype=np.float64),
            f"{prefix}_geo_level": level,
        },
        index=df.index,
    )


def build_payment_features(raw_dir: Path, order_ids: pd.Series) -> pd.DataFrame:
    """Agrega olist_order_payments_dataset a nivel de pedido (100 % conocido al aprobar)."""
    pay = pd.read_csv(raw_dir / "olist_order_payments_dataset.csv")
    pay["payment_type"] = pay["payment_type"].fillna("unknown").astype(str).str.strip().str.lower()
    pay["payment_installments"] = pd.to_numeric(pay["payment_installments"], errors="coerce").fillna(1)
    pay["payment_value"] = pd.to_numeric(pay["payment_value"], errors="coerce").fillna(0.0)

    # Tipo de pago principal: mayor suma de payment_value (desempate alfabético determinista)
    type_sums = (
        pay.groupby(["order_id", "payment_type"], as_index=False)["payment_value"]
        .sum()
        .sort_values(["order_id", "payment_value", "payment_type"], ascending=[True, False, True])
        .drop_duplicates("order_id")
        .rename(columns={"payment_type": "primary_payment_type"})[["order_id", "primary_payment_type"]]
    )

    agg = pay.groupby("order_id", as_index=False).agg(
        payment_count=("payment_sequential", "count"),
        payment_installments_max=("payment_installments", "max"),
        payment_value_total=("payment_value", "sum"),
        has_voucher=("payment_type", lambda s: int((s == "voucher").any())),
    )
    out = pd.DataFrame({"order_id": order_ids}).merge(agg, on="order_id", how="left").merge(
        type_sums, on="order_id", how="left"
    )
    out["primary_payment_type"] = out["primary_payment_type"].fillna("unknown")
    out["payment_count"] = out["payment_count"].fillna(0).astype(int)
    out["payment_installments_max"] = out["payment_installments_max"].fillna(1).clip(lower=1).astype(int)
    out["payment_value_total"] = out["payment_value_total"].fillna(0.0).astype(float)
    out["has_voucher"] = out["has_voucher"].fillna(0).astype(int)
    out["is_boleto"] = (out["primary_payment_type"] == "boleto").astype(int)
    return out


def build_geo_and_payments(base_path: Path, raw_dir: Path, output_path: Path) -> pd.DataFrame:
    """Ejecuta el pipeline completo de enriquecimiento geoespacial y pagos."""
    base = pd.read_parquet(
        base_path,
        columns=[
            "order_id",
            "customer_id",
            "primary_seller_id",
            "customer_state",
            "primary_seller_state",
            "promised_days_from_approval",
            "route_state_pair",
        ],
    )
    n_base = len(base)

    zip5_lk, zip3_lk, state_lk, geo_stats = build_geo_lookups(raw_dir)

    customers = pd.read_csv(
        raw_dir / "olist_customers_dataset.csv",
        dtype={"customer_id": str, "customer_zip_code_prefix": str, "customer_city": str},
    )[["customer_id", "customer_zip_code_prefix", "customer_city"]]
    customers["customer_zip5"] = pad_zip5(customers["customer_zip_code_prefix"])
    customers["customer_city_norm"] = normalize_city(customers["customer_city"])

    sellers = pd.read_csv(
        raw_dir / "olist_sellers_dataset.csv",
        dtype={"seller_id": str, "seller_zip_code_prefix": str, "seller_city": str},
    )[["seller_id", "seller_zip_code_prefix", "seller_city"]].rename(columns={"seller_id": "primary_seller_id"})
    sellers["seller_zip5"] = pad_zip5(sellers["seller_zip_code_prefix"])
    sellers["seller_city_norm"] = normalize_city(sellers["seller_city"])

    df = base.merge(
        customers[["customer_id", "customer_zip5", "customer_city_norm"]],
        on="customer_id",
        how="left",
        validate="one_to_one",
    ).merge(
        sellers[["primary_seller_id", "seller_zip5", "seller_city_norm"]],
        on="primary_seller_id",
        how="left",
        validate="many_to_one",
    )

    cust_coords = resolve_coords(df, "customer_zip5", "customer_state", zip5_lk, zip3_lk, state_lk, "customer")
    sell_coords = resolve_coords(df, "seller_zip5", "primary_seller_state", zip5_lk, zip3_lk, state_lk, "seller")
    df = pd.concat([df, cust_coords, sell_coords], axis=1)

    dist = haversine_km(
        df["seller_lat"].to_numpy(),
        df["seller_lng"].to_numpy(),
        df["customer_lat"].to_numpy(),
        df["customer_lng"].to_numpy(),
    )
    df["distance_km"] = np.round(dist, 3)
    df["required_speed_km_per_day"] = np.round(
        df["distance_km"] / df["promised_days_from_approval"].clip(lower=1), 4
    )
    df["is_same_city"] = (df["seller_city_norm"] == df["customer_city_norm"]).astype(int)
    df["is_same_zip3"] = (df["seller_zip5"].str[:3] == df["customer_zip5"].str[:3]).astype(int)
    df["zip_prefix_abs_diff"] = (
        df["seller_zip5"].astype(int) - df["customer_zip5"].astype(int)
    ).abs()

    payments = build_payment_features(raw_dir, df["order_id"])
    out = pd.concat(
        [
            df[
                [
                    "order_id",
                    "customer_zip5",
                    "seller_zip5",
                    "customer_lat",
                    "customer_lng",
                    "seller_lat",
                    "seller_lng",
                    "customer_geo_level",
                    "seller_geo_level",
                    "distance_km",
                    "required_speed_km_per_day",
                    "is_same_city",
                    "is_same_zip3",
                    "zip_prefix_abs_diff",
                ]
            ],
            payments.drop(columns=["order_id"]),
        ],
        axis=1,
    )

    # Validaciones estrictas
    assert len(out) == n_base, f"Row mismatch: {len(out)} != {n_base}"
    assert out["order_id"].is_unique, "Duplicate order_id found"
    assert out["distance_km"].isna().sum() == 0, "NaN found in distance_km"
    assert out["required_speed_km_per_day"].isna().sum() == 0, "NaN found in required_speed_km_per_day"
    assert (out["distance_km"] >= 0).all() and (out["distance_km"] <= 4500).all(), (
        f"Implausible distance_km range: [{out['distance_km'].min()}, {out['distance_km'].max()}]"
    )

    output_path.parent.mkdir(parents=True, exist_ok=True)
    out.to_parquet(output_path, index=False)

    print("=== GEO & PAYMENTS ENRICHMENT AUDIT ===")
    for k, v in geo_stats.items():
        print(f"{k}: {v:,}")
    print(f"output_shape: {out.shape}")
    print("customer_geo_level:", out["customer_geo_level"].value_counts().to_dict())
    print("seller_geo_level:", out["seller_geo_level"].value_counts().to_dict())
    print(
        f"distance_km: min={out['distance_km'].min():.2f}, median={out['distance_km'].median():.2f}, "
        f"mean={out['distance_km'].mean():.2f}, p99={out['distance_km'].quantile(0.99):.2f}, max={out['distance_km'].max():.2f}"
    )
    print(
        f"required_speed_km_per_day: median={out['required_speed_km_per_day'].median():.2f}, "
        f"mean={out['required_speed_km_per_day'].mean():.2f}, p99={out['required_speed_km_per_day'].quantile(0.99):.2f}"
    )
    print("primary_payment_type:", out["primary_payment_type"].value_counts().to_dict())
    print(f"saved_to: {output_path}")
    return out


def main() -> None:
    parser = argparse.ArgumentParser(description="Build Olist geospatial and payments enrichment features.")
    parser.add_argument("--base", type=Path, default=DEFAULT_BASE)
    parser.add_argument("--raw-dir", type=Path, default=DEFAULT_RAW_DIR)
    parser.add_argument("--output", type=Path, default=DEFAULT_OUTPUT)
    args = parser.parse_args()
    build_geo_and_payments(args.base, args.raw_dir, args.output)


if __name__ == "__main__":
    main()
