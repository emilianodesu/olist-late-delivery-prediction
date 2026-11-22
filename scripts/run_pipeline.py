#!/usr/bin/env python3
"""End-to-end Medallion Data Warehouse pipeline orchestrator for Olist."""

from __future__ import annotations

import argparse
import csv
import sys
import time
from dataclasses import dataclass
from pathlib import Path
from typing import Any

import psycopg
from dotenv import load_dotenv
from psycopg import pq

REPO_ROOT = Path(__file__).resolve().parent.parent
SQL_DIR = REPO_ROOT / "sql"
SCRIPTS_DIR = Path(__file__).resolve().parent

if str(SCRIPTS_DIR) not in sys.path:
    sys.path.insert(0, str(SCRIPTS_DIR))

try:
    from scripts.load_bronze import (  # type: ignore[no-redef]
        get_connection_params,
        load_bronze_tables,
        resolve_raw_dir,
        validate_raw_files,
    )
except ImportError:
    from load_bronze import (
        get_connection_params,
        load_bronze_tables,
        resolve_raw_dir,
        validate_raw_files,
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


@dataclass(frozen=True)
class SQLStep:
    """Named SQL execution stage."""

    label: str
    path: Path


INIT_AND_BRONZE_DDL_STEPS: tuple[SQLStep, ...] = (
    SQLStep("init_schemas", SQL_DIR / "00_init" / "01_create_schemas.sql"),
    SQLStep("bronze_ddl", SQL_DIR / "01_bronze" / "01_ddl_bronze.sql"),
)

SILVER_AND_GOLD_STEPS: tuple[SQLStep, ...] = (
    SQLStep("silver_ddl", SQL_DIR / "02_silver" / "01_ddl_silver.sql"),
    SQLStep("silver_load", SQL_DIR / "02_silver" / "02_load_silver.sql"),
    SQLStep("gold_ddl", SQL_DIR / "03_gold" / "01_ddl_gold.sql"),
    SQLStep("gold_load", SQL_DIR / "03_gold" / "02_load_gold.sql"),
    SQLStep("gold_views", SQL_DIR / "03_gold" / "03_views_handoff.sql"),
)

DQ_STEP = SQLStep("dq_checks", SQL_DIR / "04_quality" / "01_dq_checks.sql")


def validate_sql_files(include_dq: bool = True) -> list[Path]:
    """Verify all required pipeline SQL scripts exist and are non-empty."""
    steps = list(INIT_AND_BRONZE_DDL_STEPS) + list(SILVER_AND_GOLD_STEPS)
    if include_dq:
        steps.append(DQ_STEP)

    paths: list[Path] = []
    for step in steps:
        if not step.path.is_file():
            raise FileNotFoundError(f"Required pipeline SQL file missing ({step.label}): {step.path}")
        if step.path.stat().st_size <= 0:
            raise ValueError(f"Required pipeline SQL file is empty ({step.label}): {step.path}")
        paths.append(step.path)
    return paths


def _ensure_idle_and_set_autocommit(conn: psycopg.Connection[Any], value: bool) -> None:
    """Ensure connection transaction state is IDLE before toggling autocommit."""
    status = conn.info.transaction_status
    if status != pq.TransactionStatus.IDLE:
        if status == pq.TransactionStatus.INERROR:
            conn.rollback()
        else:
            conn.commit()
    if conn.autocommit != value:
        conn.autocommit = value


def _execute_sql_file(conn: psycopg.Connection[Any], step: SQLStep) -> float:
    """Execute one SQL file with autocommit=True and clean rollback on error."""
    _ensure_idle_and_set_autocommit(conn, True)
    sql_text = step.path.read_text(encoding="utf-8")
    t0 = time.monotonic()
    try:
        conn.execute(sql_text)
    except Exception:
        if conn.info.transaction_status in (
            pq.TransactionStatus.INTRANS,
            pq.TransactionStatus.INERROR,
        ):
            conn.rollback()
        raise
    return time.monotonic() - t0


def run_pipeline(raw_dir: Path, conn_params: dict[str, Any], skip_dq: bool = False) -> None:
    """Execute the full Olist DW pipeline from schema initialization through DQ checks."""
    print(
        f"Connecting to PostgreSQL at {conn_params['host']}:{conn_params['port']} "
        f"database={conn_params['dbname']} user={conn_params['user']} ..."
    )
    with psycopg.connect(**conn_params, autocommit=True) as conn:
        for step in INIT_AND_BRONZE_DDL_STEPS:
            elapsed = _execute_sql_file(conn, step)
            print(f"  [OK] {step.label:<14} <- {step.path.relative_to(REPO_ROOT)} ({elapsed:.2f}s)")

        _ensure_idle_and_set_autocommit(conn, False)
        t_bronze = time.monotonic()
        bronze_results = load_bronze_tables(conn, raw_dir)
        print(
            f"  [OK] {'bronze_load':<14} <- {len(bronze_results)} tables "
            f"({time.monotonic() - t_bronze:.2f}s)"
        )

        for step in SILVER_AND_GOLD_STEPS:
            elapsed = _execute_sql_file(conn, step)
            print(f"  [OK] {step.label:<14} <- {step.path.relative_to(REPO_ROOT)} ({elapsed:.2f}s)")

        if skip_dq:
            print("  [SKIP] dq_checks    (--skip-dq flag set)")
        else:
            elapsed = _execute_sql_file(conn, DQ_STEP)
            print(f"  [OK] {DQ_STEP.label:<14} <- {DQ_STEP.path.relative_to(REPO_ROOT)} ({elapsed:.2f}s)")


def parse_args(argv: list[str] | None = None) -> argparse.Namespace:
    """Parse CLI arguments for the pipeline orchestrator."""
    parser = argparse.ArgumentParser(
        description="Run the end-to-end Olist PostgreSQL Data Warehouse pipeline."
    )
    parser.add_argument(
        "--raw-dir",
        type=str,
        default=None,
        help="Override source raw CSV directory (defaults to DATA_RAW_DIR or <repo_root>/data/raw).",
    )
    parser.add_argument(
        "--skip-dq",
        action="store_true",
        help="Skip executing sql/04_quality/01_dq_checks.sql after Gold views.",
    )
    return parser.parse_args(argv)


def main(argv: list[str] | None = None) -> int:
    """CLI entrypoint for running the Olist Medallion pipeline."""
    load_environment()
    args = parse_args(argv)
    raw_dir = resolve_raw_dir(args.raw_dir)

    try:
        validate_sql_files(include_dq=not args.skip_dq)
        validate_raw_files(raw_dir)
        conn_params = get_connection_params()
    except (OSError, ValueError, UnicodeDecodeError, csv.Error) as exc:
        print(f"Error: Pre-flight validation failed: {exc}", file=sys.stderr)
        return 1

    t_start = time.monotonic()
    try:
        run_pipeline(raw_dir=raw_dir, conn_params=conn_params, skip_dq=args.skip_dq)
    except (OSError, ValueError, RuntimeError, UnicodeDecodeError, csv.Error, psycopg.Error) as exc:
        print(
            f"Error: Pipeline execution failed ({type(exc).__name__}: {exc})",
            file=sys.stderr,
        )
        return 1

    print(f"Pipeline completed successfully in {time.monotonic() - t_start:.2f}s.")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
