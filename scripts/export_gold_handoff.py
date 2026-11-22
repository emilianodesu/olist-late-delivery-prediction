#!/usr/bin/env python3
"""Export Gold handoff views and Bronze ingestion log to Parquet and CSV with verification."""

from __future__ import annotations

import argparse
import os
import sys
from dataclasses import dataclass
from decimal import Decimal
from pathlib import Path
from typing import Any

import pandas as pd
import pyarrow as pa
import pyarrow.parquet as pq
import psycopg
from dotenv import load_dotenv

REPO_ROOT = Path(__file__).resolve().parent.parent
SCRIPTS_DIR = Path(__file__).resolve().parent

if str(SCRIPTS_DIR) not in sys.path:
    sys.path.insert(0, str(SCRIPTS_DIR))

try:
    from scripts.load_bronze import get_connection_params  # type: ignore[no-redef]
except ImportError:
    from load_bronze import get_connection_params


def load_environment() -> None:
    """Load .env files with process environment taking precedence."""
    cwd_env = Path.cwd() / ".env"
    if cwd_env.is_file():
        load_dotenv(dotenv_path=cwd_env, override=False)
    repo_env = REPO_ROOT / ".env"
    if repo_env.is_file() and repo_env.resolve() != cwd_env.resolve():
        load_dotenv(dotenv_path=repo_env, override=False)
    load_dotenv(override=False)

# PostgreSQL type OIDs
PG_INT_OIDS: frozenset[int] = frozenset({20, 21, 23})       # int8, int2, int4
PG_FLOAT_OIDS: frozenset[int] = frozenset({700, 701, 1700})  # float4, float8, numeric
PG_DATE_OIDS: frozenset[int] = frozenset({1082})             # date


@dataclass(frozen=True)
class ExportSpec:
    """Definition of one handoff dataset to export from PostgreSQL."""

    basename: str
    query: str


EXPORT_SPECS: tuple[ExportSpec, ...] = (
    ExportSpec("vw_orders_modeling_base", "SELECT * FROM gold.vw_orders_modeling_base;"),
    ExportSpec("vw_monthly_delay_audit", "SELECT * FROM gold.vw_monthly_delay_audit;"),
    ExportSpec("vw_layer_reconciliation", "SELECT * FROM gold.vw_layer_reconciliation;"),
    ExportSpec("bronze_ingestion_log", "SELECT * FROM bronze.ingestion_log ORDER BY log_id ASC;"),
)


def resolve_exports_dir(cli_exports_dir: str | None = None) -> Path:
    """Resolve export directory from CLI flag, DATA_EXPORTS_DIR env var, or repo default."""
    if cli_exports_dir and cli_exports_dir.strip():
        return Path(cli_exports_dir.strip()).expanduser().resolve()
    env_exports_dir = (os.getenv("DATA_EXPORTS_DIR") or "").strip()
    if env_exports_dir:
        return Path(env_exports_dir).expanduser().resolve()
    return (REPO_ROOT / "data" / "exports").resolve()


def _build_dataframe(
    rows: list[Any],
    description: Any,
) -> tuple[pd.DataFrame, list[str], list[str]]:
    """Build a cleanly typed DataFrame using PostgreSQL type OIDs and Decimal fallback."""
    if description is None:
        raise RuntimeError("Query returned no column metadata (cursor.description is None).")

    columns = [col.name for col in description]
    type_codes = {col.name: getattr(col, "type_code", None) for col in description}

    df = pd.DataFrame.from_records(rows, columns=columns)
    numeric_cols: list[str] = []

    for idx, col in enumerate(columns):
        oid = type_codes.get(col)
        if oid in PG_FLOAT_OIDS:
            df[col] = pd.to_numeric(df[col], errors="raise").astype("float64")
            numeric_cols.append(col)
        elif oid in PG_INT_OIDS:
            raw_vals = [row[col] if isinstance(row, dict) else row[idx] for row in rows]
            if any(val is None or pd.isna(val) for val in raw_vals):
                df[col] = pd.Series(raw_vals, dtype="Int64")
            else:
                df[col] = pd.Series(raw_vals, dtype="int64")
            numeric_cols.append(col)
        elif oid in PG_DATE_OIDS:
            df[col] = pd.to_datetime(df[col], errors="raise")
        elif df[col].dtype == object:
            non_null = [val for val in df[col].tolist() if val is not None]
            if non_null and all(isinstance(val, Decimal) for val in non_null):
                df[col] = pd.to_numeric(df[col], errors="raise").astype("float64")
                numeric_cols.append(col)

    return df, columns, numeric_cols


def export_single_dataset(
    conn: psycopg.Connection[Any],
    spec: ExportSpec,
    exports_dir: Path,
) -> dict[str, Any]:
    """Query one dataset, export to Parquet & CSV, and verify read-back parity."""
    with conn.cursor() as cur:
        cur.execute(spec.query)
        rows = cur.fetchall()
        description = cur.description

    df, columns, numeric_cols = _build_dataframe(rows, description)
    expected_count = len(df)
    if expected_count <= 0:
        raise RuntimeError(f"Exported dataset {spec.basename} is empty (0 rows).")

    exports_dir.mkdir(parents=True, exist_ok=True)
    pq_path = exports_dir / f"{spec.basename}.parquet"
    csv_path = exports_dir / f"{spec.basename}.csv"

    df.to_parquet(pq_path, index=False, engine="pyarrow")
    df.to_csv(csv_path, index=False)

    # Read-back verification
    for path in (pq_path, csv_path):
        if not path.is_file() or path.stat().st_size <= 0:
            raise RuntimeError(f"Exported file missing or empty: {path}")

    df_pq = pq.read_table(pq_path).to_pandas()
    df_csv = pd.read_csv(csv_path, keep_default_na=True)

    if len(df_pq) != expected_count:
        raise RuntimeError(
            f"Parquet row count mismatch for {spec.basename}: "
            f"expected {expected_count}, got {len(df_pq)}"
        )
    if len(df_csv) != expected_count:
        raise RuntimeError(
            f"CSV row count mismatch for {spec.basename}: "
            f"expected {expected_count}, got {len(df_csv)}"
        )
    if list(df_pq.columns) != columns:
        raise RuntimeError(
            f"Parquet column mismatch for {spec.basename}: "
            f"expected {columns}, got {list(df_pq.columns)}"
        )
    if list(df_csv.columns) != columns:
        raise RuntimeError(
            f"CSV column mismatch for {spec.basename}: "
            f"expected {columns}, got {list(df_csv.columns)}"
        )

    for col in numeric_cols:
        if not pd.api.types.is_numeric_dtype(df_pq[col]):
            raise RuntimeError(
                f"Parquet numeric dtype check failed for {spec.basename}.{col}: {df_pq[col].dtype}"
            )
        if not pd.api.types.is_numeric_dtype(df_csv[col]):
            raise RuntimeError(
                f"CSV numeric dtype check failed for {spec.basename}.{col}: {df_csv[col].dtype}"
            )

    return {
        "basename": spec.basename,
        "rows": expected_count,
        "columns": len(columns),
        "parquet_bytes": pq_path.stat().st_size,
        "csv_bytes": csv_path.stat().st_size,
    }


def export_all_handoffs(conn_params: dict[str, Any], exports_dir: Path) -> list[dict[str, Any]]:
    """Export and verify all 4 Gold/Bronze handoff datasets."""
    print(
        f"Connecting to PostgreSQL at {conn_params['host']}:{conn_params['port']} "
        f"database={conn_params['dbname']} user={conn_params['user']} ..."
    )
    results: list[dict[str, Any]] = []
    with psycopg.connect(**conn_params) as conn:
        for spec in EXPORT_SPECS:
            summary = export_single_dataset(conn, spec, exports_dir)
            results.append(summary)
            print(
                f"  [OK] {summary['basename']:<28} "
                f"rows={summary['rows']:>7} cols={summary['columns']:>2} "
                f"parquet={summary['parquet_bytes']}B csv={summary['csv_bytes']}B"
            )
    return results


def parse_args(argv: list[str] | None = None) -> argparse.Namespace:
    """Parse CLI arguments for the Gold handoff exporter."""
    parser = argparse.ArgumentParser(
        description="Export Olist Gold handoff views and Bronze ingestion log to Parquet and CSV."
    )
    parser.add_argument(
        "--exports-dir",
        type=str,
        default=None,
        help="Override target exports directory (defaults to DATA_EXPORTS_DIR or <repo_root>/data/exports).",
    )
    return parser.parse_args(argv)


def main(argv: list[str] | None = None) -> int:
    """CLI entrypoint for exporting and verifying handoff snapshots."""
    load_environment()
    args = parse_args(argv)
    exports_dir = resolve_exports_dir(args.exports_dir)

    try:
        conn_params = get_connection_params()
        results = export_all_handoffs(conn_params=conn_params, exports_dir=exports_dir)
    except (OSError, ValueError, RuntimeError, KeyError, TypeError, pa.lib.ArrowException, psycopg.Error) as exc:
        print(
            f"Error: Gold handoff export failed ({type(exc).__name__}: {exc})",
            file=sys.stderr,
        )
        return 1

    print(
        f"Exported and verified {len(results)} datasets (Parquet + CSV) in {exports_dir}."
    )
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
