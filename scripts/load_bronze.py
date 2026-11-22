#!/usr/bin/env python3
"""Load raw Olist CSV files idempotently into PostgreSQL Bronze tables."""

from __future__ import annotations

import argparse
import csv
import hashlib
import os
import sys
from dataclasses import dataclass
from pathlib import Path
from typing import Any

from dotenv import load_dotenv
import psycopg
from psycopg import sql

REPO_ROOT = Path(__file__).resolve().parent.parent
DEFAULT_COPY_CHUNK_SIZE = 65536
SHA256_CHUNK_SIZE = 1024 * 1024


@dataclass(frozen=True)
class BronzeTableSpec:
    """Specification mapping a raw CSV file to its target Bronze table."""

    schema: str
    table: str
    csv_filename: str
    columns: tuple[str, ...]

    @property
    def qualified_name(self) -> str:
        """Return schema-qualified table name."""
        return f"{self.schema}.{self.table}"


BRONZE_TABLES: tuple[BronzeTableSpec, ...] = (
    BronzeTableSpec(
        schema="bronze",
        table="orders",
        csv_filename="olist_orders_dataset.csv",
        columns=(
            "order_id",
            "customer_id",
            "order_status",
            "order_purchase_timestamp",
            "order_approved_at",
            "order_delivered_carrier_date",
            "order_delivered_customer_date",
            "order_estimated_delivery_date",
        ),
    ),
    BronzeTableSpec(
        schema="bronze",
        table="order_items",
        csv_filename="olist_order_items_dataset.csv",
        columns=(
            "order_id",
            "order_item_id",
            "product_id",
            "seller_id",
            "shipping_limit_date",
            "price",
            "freight_value",
        ),
    ),
    BronzeTableSpec(
        schema="bronze",
        table="products",
        csv_filename="olist_products_dataset.csv",
        columns=(
            "product_id",
            "product_category_name",
            "product_name_lenght",
            "product_description_lenght",
            "product_photos_qty",
            "product_weight_g",
            "product_length_cm",
            "product_height_cm",
            "product_width_cm",
        ),
    ),
    BronzeTableSpec(
        schema="bronze",
        table="sellers",
        csv_filename="olist_sellers_dataset.csv",
        columns=(
            "seller_id",
            "seller_zip_code_prefix",
            "seller_city",
            "seller_state",
        ),
    ),
    BronzeTableSpec(
        schema="bronze",
        table="customers",
        csv_filename="olist_customers_dataset.csv",
        columns=(
            "customer_id",
            "customer_unique_id",
            "customer_zip_code_prefix",
            "customer_city",
            "customer_state",
        ),
    ),
    BronzeTableSpec(
        schema="bronze",
        table="category_translation",
        csv_filename="product_category_name_translation.csv",
        columns=(
            "product_category_name",
            "product_category_name_english",
        ),
    ),
)


def load_environment() -> None:
    """Load .env files with process environment taking precedence."""
    cwd_env = Path.cwd() / ".env"
    if cwd_env.is_file():
        load_dotenv(dotenv_path=cwd_env, override=False)
    repo_env = REPO_ROOT / ".env"
    if repo_env.is_file() and repo_env.resolve() != cwd_env.resolve():
        load_dotenv(dotenv_path=repo_env, override=False)
    load_dotenv(override=False)


def resolve_raw_dir(cli_raw_dir: str | None = None) -> Path:
    """Resolve target raw data directory from CLI flag, env var, or repo default."""
    if cli_raw_dir and cli_raw_dir.strip():
        return Path(cli_raw_dir.strip()).expanduser().resolve()
    env_raw_dir = (os.getenv("DATA_RAW_DIR") or "").strip()
    if env_raw_dir:
        return Path(env_raw_dir).expanduser().resolve()
    return (REPO_ROOT / "data" / "raw").resolve()


def _nonempty_env(name: str) -> str | None:
    """Return stripped environment variable value if non-empty, else None."""
    raw = os.getenv(name)
    if raw is None:
        return None
    stripped = raw.strip()
    return stripped if stripped else None


def _nonempty_secret_env(name: str) -> str | None:
    """Return environment secret if its stripped value is non-empty, else None."""
    raw = os.getenv(name)
    if raw is None or not raw.strip():
        return None
    return raw


def get_connection_params() -> dict[str, Any]:
    """Resolve PostgreSQL connection parameters honoring PG* and POSTGRES_* env vars."""
    host = _nonempty_env("PGHOST") or "localhost"
    port_str = _nonempty_env("PGPORT") or "5432"
    try:
        port = int(port_str)
    except ValueError as exc:
        raise ValueError(f"Invalid PGPORT value: {port_str!r}") from exc
    if port <= 0 or port > 65535:
        raise ValueError(f"PGPORT out of valid TCP port range (1-65535): {port}")

    dbname = _nonempty_env("PGDATABASE") or _nonempty_env("POSTGRES_DB") or "olist_dw"
    user = _nonempty_env("PGUSER") or _nonempty_env("POSTGRES_USER") or "olist"
    password = (
        _nonempty_secret_env("PGPASSWORD")
        or _nonempty_secret_env("POSTGRES_PASSWORD")
        or "olist_password"
    )

    return {
        "host": host,
        "port": port,
        "dbname": dbname,
        "user": user,
        "password": password,
    }


def compute_sha256(file_path: Path, chunk_size: int = SHA256_CHUNK_SIZE) -> str:
    """Compute SHA-256 hex digest of raw file bytes on disk."""
    digest = hashlib.sha256()
    with file_path.open("rb") as fh:
        while True:
            chunk = fh.read(chunk_size)
            if not chunk:
                break
            digest.update(chunk)
    return digest.hexdigest()


def validate_raw_files(
    raw_dir: Path,
    tables: tuple[BronzeTableSpec, ...] = BRONZE_TABLES,
) -> dict[str, Path]:
    """Preflight check that raw_dir and all 6 CSVs exist, are non-empty, and match expected headers."""
    if not raw_dir.is_dir():
        raise FileNotFoundError(f"Raw data directory does not exist: {raw_dir}")

    validated: dict[str, Path] = {}
    for spec in tables:
        csv_path = raw_dir / spec.csv_filename
        if not csv_path.is_file():
            raise FileNotFoundError(f"Required raw CSV file missing: {csv_path}")

        size_bytes = csv_path.stat().st_size
        if size_bytes <= 0:
            raise ValueError(f"Required raw CSV file is empty (0 bytes): {csv_path}")

        with csv_path.open("r", encoding="utf-8-sig", newline="") as fh:
            reader = csv.reader(fh)
            header = next(reader, None)

        expected_cols = list(spec.columns)
        if header is None or list(header) != expected_cols:
            raise ValueError(
                f"CSV header mismatch in {csv_path.name} for {spec.qualified_name}: "
                f"expected {expected_cols}, got {header}"
            )

        validated[spec.qualified_name] = csv_path

    return validated


def load_single_table(
    conn: psycopg.Connection[Any],
    spec: BronzeTableSpec,
    csv_path: Path,
    chunk_size: int = DEFAULT_COPY_CHUNK_SIZE,
) -> dict[str, Any]:
    """Load one CSV atomically into its Bronze table and record an ingestion_log entry."""
    file_sha256 = compute_sha256(csv_path)

    table_ident = sql.Identifier(spec.schema, spec.table)
    col_idents = sql.SQL(", ").join(sql.Identifier(col) for col in spec.columns)

    truncate_stmt = sql.SQL("TRUNCATE TABLE {table};").format(table=table_ident)
    copy_stmt = sql.SQL(
        "COPY {table} ({cols}) FROM STDIN WITH (FORMAT csv, HEADER true);"
    ).format(table=table_ident, cols=col_idents)
    count_stmt = sql.SQL("SELECT COUNT(*) FROM {table};").format(table=table_ident)
    log_stmt = (
        "INSERT INTO bronze.ingestion_log "
        "(table_name, source_file, row_count, file_sha256) "
        "VALUES (%s, %s, %s, %s);"
    )

    with conn.transaction():
        with conn.cursor() as cur:
            cur.execute(truncate_stmt)

            with csv_path.open("r", encoding="utf-8-sig", newline="") as fh:
                with cur.copy(copy_stmt) as copy:
                    while True:
                        chunk = fh.read(chunk_size)
                        if not chunk:
                            break
                        copy.write(chunk)

            # Cursor.rowcount is populated only after exiting the cur.copy() context manager.
            copy_rowcount = cur.rowcount

            cur.execute(count_stmt)
            count_row = cur.fetchone()
            if count_row is None:
                raise RuntimeError(
                    f"Failed to verify row count after COPY for {spec.qualified_name}"
                )
            actual_row_count = int(count_row[0])

            if copy_rowcount is not None and copy_rowcount >= 0 and copy_rowcount != actual_row_count:
                raise RuntimeError(
                    f"Row count mismatch for {spec.qualified_name}: "
                    f"COPY reported {copy_rowcount}, SELECT COUNT(*) returned {actual_row_count}"
                )

            cur.execute(
                log_stmt,
                (spec.qualified_name, csv_path.name, actual_row_count, file_sha256),
            )

    return {
        "table_name": spec.qualified_name,
        "source_file": csv_path.name,
        "row_count": actual_row_count,
        "file_sha256": file_sha256,
    }


def load_bronze_tables(
    conn: psycopg.Connection[Any],
    raw_dir: Path,
    tables: tuple[BronzeTableSpec, ...] = BRONZE_TABLES,
) -> list[dict[str, Any]]:
    """Validate and load all Bronze tables sequentially using per-table transactions."""
    file_map = validate_raw_files(raw_dir, tables=tables)
    results: list[dict[str, Any]] = []

    print(f"Loading Bronze tables from {raw_dir} ...")
    for spec in tables:
        csv_path = file_map[spec.qualified_name]
        result = load_single_table(conn, spec, csv_path)
        results.append(result)
        print(
            f"  [OK] {result['table_name']:<28} "
            f"<- {result['source_file']:<40} "
            f"rows={result['row_count']:>7} "
            f"sha256={result['file_sha256'][:12]}..."
        )

    return results


def parse_args(argv: list[str] | None = None) -> argparse.Namespace:
    """Parse CLI arguments for the Bronze ingestion script."""
    parser = argparse.ArgumentParser(
        description="Idempotently load the 6 raw Olist CSV files into PostgreSQL bronze tables."
    )
    parser.add_argument(
        "--raw-dir",
        type=str,
        default=None,
        help="Override source raw CSV directory (defaults to DATA_RAW_DIR or <repo_root>/data/raw).",
    )
    return parser.parse_args(argv)


def main(argv: list[str] | None = None) -> int:
    """CLI entrypoint for loading Bronze tables and recording ingestion audits."""
    load_environment()
    args = parse_args(argv)
    raw_dir = resolve_raw_dir(args.raw_dir)

    try:
        validate_raw_files(raw_dir)
        conn_params = get_connection_params()
    except (OSError, ValueError, UnicodeDecodeError, csv.Error) as exc:
        print(f"Error: Pre-flight validation failed: {exc}", file=sys.stderr)
        return 1

    print(
        f"Connecting to PostgreSQL at {conn_params['host']}:{conn_params['port']} "
        f"database={conn_params['dbname']} user={conn_params['user']} ..."
    )

    try:
        with psycopg.connect(**conn_params) as conn:
            results = load_bronze_tables(conn, raw_dir)
    except (OSError, ValueError, RuntimeError, UnicodeDecodeError, csv.Error, psycopg.Error) as exc:
        print(
            f"Error: Bronze ingestion failed ({type(exc).__name__}: {exc})",
            file=sys.stderr,
        )
        return 1

    total_rows = sum(int(item["row_count"]) for item in results)
    print(
        f"Bronze ingestion completed successfully: {len(results)} tables loaded, "
        f"{total_rows:,} total rows."
    )
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
