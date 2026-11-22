"""Shared helpers for opaque-box E2E tests of the Olist Data Warehouse.

IMPORTANT: Top-level imports MUST remain Python standard library only so that
static/contract tests execute even before `.venv` is created or Docker is started.
Third-party libraries (`psycopg`, `pandas`, `pyarrow`) are lazy-imported inside
DB/Parquet helpers.
"""

from __future__ import annotations

import hashlib
import os
import socket
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path
from typing import Any

REPO_ROOT = Path(__file__).resolve().parent.parent
SQL_DIR = REPO_ROOT / "sql"
SCRIPTS_DIR = REPO_ROOT / "scripts"
DOCS_DIR = REPO_ROOT / "docs"
DATA_DIR = REPO_ROOT / "data"
PROD_RAW_DIR = DATA_DIR / "raw"
PROD_EXPORTS_DIR = DATA_DIR / "exports"

TEST_DB_NAME = "olist_dw_test"
REAL_TEST_DB_NAME = "olist_dw_real_test"
PROD_DB_NAME = "olist_dw"
ALLOWED_TEST_DBS = frozenset({TEST_DB_NAME, REAL_TEST_DB_NAME})

REQUIRED_RAW_CSVS: tuple[str, ...] = (
    "olist_orders_dataset.csv",
    "olist_order_items_dataset.csv",
    "olist_products_dataset.csv",
    "olist_sellers_dataset.csv",
    "olist_customers_dataset.csv",
    "product_category_name_translation.csv",
)

EXPORT_BASENAMES: tuple[str, ...] = (
    "vw_orders_modeling_base",
    "vw_monthly_delay_audit",
    "vw_layer_reconciliation",
    "bronze_ingestion_log",
)

EXCLUSION_REASONS_HIERARCHY: tuple[str, ...] = (
    "not_approved",
    "no_items",
    "not_delivered_status",
    "missing_delivery_date",
    "missing_estimated_date",
    "impossible_seq_approved_before_purchase",
    "impossible_seq_delivered_before_approved",
    "impossible_seq_estimated_before_approved",
    "evaluable",
)

IBGE_UF_TO_REGION: dict[str, str] = {
    # Norte (7)
    "AC": "N",
    "AP": "N",
    "AM": "N",
    "PA": "N",
    "RO": "N",
    "RR": "N",
    "TO": "N",
    # Nordeste (9)
    "AL": "NE",
    "BA": "NE",
    "CE": "NE",
    "MA": "NE",
    "PB": "NE",
    "PE": "NE",
    "PI": "NE",
    "RN": "NE",
    "SE": "NE",
    # Centro-Oeste (4)
    "DF": "CO",
    "GO": "CO",
    "MT": "CO",
    "MS": "CO",
    # Sudeste (4)
    "ES": "SE",
    "MG": "SE",
    "RJ": "SE",
    "SP": "SE",
    # Sul (3)
    "PR": "S",
    "RS": "S",
    "SC": "S",
}

LEAKY_OR_AUDIT_EXCLUDED_MODELING_COLS: tuple[str, ...] = (
    "order_delivered_carrier_date",
    "has_carrier_date_anomaly",
    "order_status",
    "is_evaluable",
    "exclusion_reason",
)


def resolve_python_executable() -> str:
    """Prefer `<repo_root>/.venv/bin/python` when available; fallback to `sys.executable`."""
    venv_py = REPO_ROOT / ".venv" / "bin" / "python"
    if venv_py.is_file() and os.access(venv_py, os.X_OK):
        return str(venv_py)
    return sys.executable


def parse_env_file(env_path: Path) -> dict[str, str]:
    """Lightweight stdlib `.env` key=value parser."""
    parsed: dict[str, str] = {}
    if not env_path.is_file():
        return parsed
    for raw_line in env_path.read_text(encoding="utf-8").splitlines():
        line = raw_line.strip()
        if not line or line.startswith("#") or "=" not in line:
            continue
        if line.startswith("export "):
            line = line[len("export ") :].strip()
        key, value = line.split("=", 1)
        key = key.strip()
        value = value.strip()
        if len(value) >= 2 and value[0] == value[-1] and value[0] in ("'", '"'):
            value = value[1:-1]
        if key:
            parsed[key] = value
    return parsed


def resolve_db_config(db_name: str = TEST_DB_NAME) -> dict[str, Any]:
    """Resolve PostgreSQL connection parameters with process env overriding `.env`."""
    if db_name == PROD_DB_NAME or db_name not in ALLOWED_TEST_DBS:
        raise ValueError(
            f"Refusing non-isolated database target {db_name!r}; allowed: {sorted(ALLOWED_TEST_DBS)}"
        )
    dotenv_vals = parse_env_file(REPO_ROOT / ".env")

    def _get(key: str, default: str | None = None) -> str | None:
        val = os.environ.get(key)
        if val is not None and val.strip():
            return val.strip()
        val = dotenv_vals.get(key)
        if val is not None and val.strip():
            return val.strip()
        return default

    host = _get("PGHOST", "localhost") or "localhost"
    port_str = _get("PGPORT", "5432") or "5432"
    user = _get("PGUSER") or _get("POSTGRES_USER") or "olist"
    password = _get("PGPASSWORD") or _get("POSTGRES_PASSWORD") or "olist_password"

    return {
        "host": host,
        "port": int(port_str),
        "dbname": db_name,
        "user": user,
        "password": password,
    }


def _run_live_db_mode() -> str:
    return os.environ.get("RUN_LIVE_DB_TESTS", "auto").strip().lower()


def probe_postgres(timeout: float = 2.0) -> tuple[bool, str]:
    """Fast probe checking `RUN_LIVE_DB_TESTS`, `psycopg`, TCP reachability, and auth."""
    mode = _run_live_db_mode()
    if mode in {"0", "false", "no", "skip"}:
        return False, f"RUN_LIVE_DB_TESTS={mode!r} disabled live PostgreSQL tests"

    try:
        import psycopg  # noqa: PLC0415
    except ImportError:
        return (
            False,
            "psycopg is not installed in active Python interpreter "
            f"({sys.executable}); create/use .venv/bin/python",
        )

    cfg = resolve_db_config(TEST_DB_NAME)
    try:
        with socket.create_connection((cfg["host"], cfg["port"]), timeout=timeout):
            pass
    except OSError as exc:
        return (
            False,
            f"PostgreSQL TCP endpoint {cfg['host']}:{cfg['port']} unreachable ({exc})",
        )

    last_exc: Exception | None = None
    for maintenance_db in ("postgres", cfg["user"]):
        try:
            with psycopg.connect(
                host=cfg["host"],
                port=cfg["port"],
                dbname=maintenance_db,
                user=cfg["user"],
                password=cfg["password"],
                connect_timeout=max(1, int(timeout)),
            ) as conn:
                conn.execute("SELECT 1;").fetchone()
            return True, "ok"
        except Exception as exc:  # noqa: BLE001
            last_exc = exc

    return False, f"PostgreSQL authentication/query probe failed: {last_exc}"


def require_live_db(db_name: str = TEST_DB_NAME) -> dict[str, Any]:
    """Ensure isolated PostgreSQL test DB is reachable, else skip cleanly (or fail if required)."""
    ok, reason = probe_postgres()
    mode = _run_live_db_mode()
    if not ok:
        if mode in {"1", "true", "yes", "require"}:
            raise AssertionError(
                f"Live PostgreSQL tests required by RUN_LIVE_DB_TESTS={mode!r}, but: {reason}"
            )
        raise unittest.SkipTest(
            f"Skipping live PostgreSQL test: {reason}. "
            "Prerequisite: start Docker Desktop + run `docker compose up -d` and use `.venv/bin/python`."
        )
    return resolve_db_config(db_name)


def probe_real_olist_raw() -> tuple[bool, str]:
    """Verify all 6 real Olist CSV files exist and are non-empty in `<repo>/data/raw`."""
    if not PROD_RAW_DIR.is_dir():
        return False, f"Directory does not exist: {PROD_RAW_DIR}"
    missing: list[str] = []
    empty: list[str] = []
    for filename in REQUIRED_RAW_CSVS:
        fpath = PROD_RAW_DIR / filename
        if not fpath.is_file():
            missing.append(filename)
        elif fpath.stat().st_size <= 0:
            empty.append(filename)
    if missing or empty:
        parts = []
        if missing:
            parts.append(f"missing={missing}")
        if empty:
            parts.append(f"empty={empty}")
        return False, f"Real Olist raw CSVs unavailable in {PROD_RAW_DIR} ({', '.join(parts)})"
    return True, "ok"


def require_real_olist() -> Path:
    """Require both live PostgreSQL and real Olist CSVs in `<repo>/data/raw`."""
    require_live_db(REAL_TEST_DB_NAME)
    ok, reason = probe_real_olist_raw()
    if not ok:
        raise unittest.SkipTest(
            f"Skipping real-Olist acceptance test: {reason}. "
            "Prerequisite: run `scripts/download_olist.py` or place the 6 CSVs in `data/raw/`."
        )
    return PROD_RAW_DIR


def _assert_isolated_db(cfg: dict[str, Any]) -> str:
    db_name = cfg.get("dbname", "")
    if db_name == PROD_DB_NAME or db_name not in ALLOWED_TEST_DBS:
        raise AssertionError(
            f"SAFETY GUARD VIOLATION: attempted operation against non-test DB {db_name!r}"
        )
    return db_name


def create_or_reset_test_database(cfg: dict[str, Any]) -> None:
    """Drop and recreate the isolated test database (`olist_dw_test` or `olist_dw_real_test`)."""
    import psycopg  # noqa: PLC0415
    from psycopg import sql  # noqa: PLC0415

    db_name = _assert_isolated_db(cfg)
    with psycopg.connect(
        host=cfg["host"],
        port=cfg["port"],
        dbname="postgres",
        user=cfg["user"],
        password=cfg["password"],
        autocommit=True,
    ) as admin_conn:
        admin_conn.execute(
            "SELECT pg_terminate_backend(pid) FROM pg_stat_activity "
            "WHERE datname = %s AND pid <> pg_backend_pid();",
            (db_name,),
        )
        admin_conn.execute(
            sql.SQL("DROP DATABASE IF EXISTS {};").format(sql.Identifier(db_name))
        )
        admin_conn.execute(
            sql.SQL("CREATE DATABASE {};").format(sql.Identifier(db_name))
        )


def drop_test_database(cfg: dict[str, Any]) -> None:
    """Drop the isolated test database on teardown."""
    import psycopg  # noqa: PLC0415
    from psycopg import sql  # noqa: PLC0415

    db_name = _assert_isolated_db(cfg)
    with psycopg.connect(
        host=cfg["host"],
        port=cfg["port"],
        dbname="postgres",
        user=cfg["user"],
        password=cfg["password"],
        autocommit=True,
    ) as admin_conn:
        admin_conn.execute(
            "SELECT pg_terminate_backend(pid) FROM pg_stat_activity "
            "WHERE datname = %s AND pid <> pg_backend_pid();",
            (db_name,),
        )
        admin_conn.execute(
            sql.SQL("DROP DATABASE IF EXISTS {};").format(sql.Identifier(db_name))
        )


def connect_test_db(cfg: dict[str, Any], autocommit: bool = False):
    """Open a psycopg connection to the isolated test database."""
    import psycopg  # noqa: PLC0415

    db_name = _assert_isolated_db(cfg)
    return psycopg.connect(
        host=cfg["host"],
        port=cfg["port"],
        dbname=db_name,
        user=cfg["user"],
        password=cfg["password"],
        autocommit=autocommit,
    )


def reset_test_schemas(conn) -> None:
    """Drop `gold`, `silver`, and `bronze` schemas in the isolated test DB."""
    conn.execute("DROP SCHEMA IF EXISTS gold, silver, bronze CASCADE;")
    if not conn.autocommit:
        conn.commit()


def execute_sql_file(conn, sql_path: Path) -> None:
    """Execute a multi-statement `.sql` file against the isolated test DB."""
    sql_text = sql_path.read_text(encoding="utf-8")
    conn.execute(sql_text)
    if not conn.autocommit:
        conn.commit()


def query_all(conn, sql_text: str, params: tuple[Any, ...] | None = None) -> list[dict[str, Any]]:
    """Execute query and return rows as list of dicts."""
    with conn.cursor() as cur:
        cur.execute(sql_text, params or ())
        if cur.description is None:
            return []
        cols = [desc.name for desc in cur.description]
        return [dict(zip(cols, row)) for row in cur.fetchall()]


def query_one(conn, sql_text: str, params: tuple[Any, ...] | None = None) -> dict[str, Any]:
    """Execute query expecting exactly 1 row and return as dict."""
    rows = query_all(conn, sql_text, params)
    if len(rows) != 1:
        raise AssertionError(f"Expected 1 row, got {len(rows)} for SQL: {sql_text}")
    return rows[0]


def query_scalar(conn, sql_text: str, params: tuple[Any, ...] | None = None) -> Any:
    """Execute query expecting 1 scalar value."""
    with conn.cursor() as cur:
        cur.execute(sql_text, params or ())
        row = cur.fetchone()
        if row is None:
            raise AssertionError(f"Expected scalar row, got None for SQL: {sql_text}")
        return row[0]


def build_isolated_env(
    db_cfg: dict[str, Any] | None = None,
    raw_dir: Path | None = None,
    exports_dir: Path | None = None,
    home_dir: Path | None = None,
    strip_kaggle: bool = False,
    extra_env: dict[str, str] | None = None,
) -> dict[str, str]:
    """Build a subprocess environment isolated from production `olist_dw`, `data/`, and `~/.kaggle`."""
    env = os.environ.copy()
    if db_cfg is not None:
        db_name = _assert_isolated_db(db_cfg)
        env["PGHOST"] = str(db_cfg["host"])
        env["PGPORT"] = str(db_cfg["port"])
        env["PGUSER"] = str(db_cfg["user"])
        env["PGPASSWORD"] = str(db_cfg["password"])
        env["POSTGRES_USER"] = str(db_cfg["user"])
        env["POSTGRES_PASSWORD"] = str(db_cfg["password"])
        env["PGDATABASE"] = db_name
        env["POSTGRES_DB"] = db_name
    else:
        env.pop("PGDATABASE", None)
        env.pop("POSTGRES_DB", None)
    if raw_dir is not None:
        env["DATA_RAW_DIR"] = str(raw_dir)
    if exports_dir is not None:
        env["DATA_EXPORTS_DIR"] = str(exports_dir)
    if home_dir is not None:
        env["HOME"] = str(home_dir)
        env["USERPROFILE"] = str(home_dir)
        env.pop("KAGGLE_CONFIG_DIR", None)
    if strip_kaggle:
        for key in (
            "KAGGLE_USERNAME",
            "KAGGLE_KEY",
            "KAGGLE_API_TOKEN",
            "KAGGLE_CONFIG_DIR",
        ):
            env.pop(key, None)
    if extra_env:
        env.update(extra_env)
    for db_key in ("PGDATABASE", "POSTGRES_DB"):
        if db_key in env:
            _assert_isolated_db({"dbname": env[db_key]})
    return env


def run_script(
    script_rel_path: str,
    args: list[str] | None = None,
    env: dict[str, str] | None = None,
    cwd: Path | None = None,
    timeout: int = 120,
) -> subprocess.CompletedProcess[str]:
    """Run a repository Python script via resolved interpreter."""
    script_path = REPO_ROOT / script_rel_path
    cmd = [resolve_python_executable(), str(script_path), *(args or [])]
    return subprocess.run(
        cmd,
        cwd=str(cwd or REPO_ROOT),
        env=env,
        capture_output=True,
        text=True,
        timeout=timeout,
    )


def run_load_bronze(
    db_cfg: dict[str, Any],
    raw_dir: Path,
    extra_env: dict[str, str] | None = None,
    timeout: int = 60,
) -> subprocess.CompletedProcess[str]:
    """Run `scripts/load_bronze.py` against `olist_dw_test` and isolated `DATA_RAW_DIR`."""
    env = build_isolated_env(db_cfg=db_cfg, raw_dir=raw_dir, extra_env=extra_env)
    return run_script("scripts/load_bronze.py", env=env, timeout=timeout)


def run_pipeline(
    db_cfg: dict[str, Any],
    raw_dir: Path,
    exports_dir: Path | None = None,
    extra_env: dict[str, str] | None = None,
    timeout: int = 120,
) -> subprocess.CompletedProcess[str]:
    """Run `scripts/run_pipeline.py` against `olist_dw_test` and isolated directories."""
    env = build_isolated_env(
        db_cfg=db_cfg,
        raw_dir=raw_dir,
        exports_dir=exports_dir,
        extra_env=extra_env,
    )
    return run_script("scripts/run_pipeline.py", env=env, timeout=timeout)


def run_export(
    db_cfg: dict[str, Any],
    exports_dir: Path,
    extra_env: dict[str, str] | None = None,
    timeout: int = 60,
) -> subprocess.CompletedProcess[str]:
    """Run `scripts/export_gold_handoff.py` against `olist_dw_test` and isolated `DATA_EXPORTS_DIR`."""
    env = build_isolated_env(db_cfg=db_cfg, exports_dir=exports_dir, extra_env=extra_env)
    return run_script("scripts/export_gold_handoff.py", env=env, timeout=timeout)


_MOCK_KAGGLE_INIT = '''"""Offline mock `kaggle` package for isolated credential & validation tests."""
from __future__ import annotations

import os
import zipfile
from pathlib import Path

_HEADERS = {
    "olist_orders_dataset.csv": "order_id,customer_id,order_status,order_purchase_timestamp,order_approved_at,order_delivered_carrier_date,order_delivered_customer_date,order_estimated_delivery_date\\n",
    "olist_order_items_dataset.csv": "order_id,order_item_id,product_id,seller_id,shipping_limit_date,price,freight_value\\n",
    "olist_products_dataset.csv": "product_id,product_category_name,product_name_lenght,product_description_lenght,product_photos_qty,product_weight_g,product_length_cm,product_height_cm,product_width_cm\\n",
    "olist_sellers_dataset.csv": "seller_id,seller_zip_code_prefix,seller_city,seller_state\\n",
    "olist_customers_dataset.csv": "customer_id,customer_unique_id,customer_zip_code_prefix,customer_city,customer_state\\n",
    "product_category_name_translation.csv": "product_category_name,product_category_name_english\\n",
}

_ROWS = {
    "olist_orders_dataset.csv": "o1,c1,delivered,2018-01-01 10:00:00,2018-01-01 10:15:00,2018-01-02 10:00:00,2018-01-05 10:00:00,2018-01-10 00:00:00\\n",
    "olist_order_items_dataset.csv": "o1,1,p1,s1,2018-01-03 10:00:00,50.00,10.00\\n",
    "olist_products_dataset.csv": "p1,cama_mesa_banho,10.0,50.0,1.0,200.0,10.0,10.0,10.0\\n",
    "olist_sellers_dataset.csv": "s1,01001,sao paulo,SP\\n",
    "olist_customers_dataset.csv": "c1,cu1,01001,sao paulo,SP\\n",
    "product_category_name_translation.csv": "cama_mesa_banho,bed_bath_table\\n",
}


def _has_credentials() -> bool:
    home = Path.home() / ".kaggle"
    kaggle_json = home / "kaggle.json"
    access_token = home / "access_token"
    if kaggle_json.is_file() and kaggle_json.read_text(encoding="utf-8").strip():
        return True
    if access_token.is_file() and access_token.read_text(encoding="utf-8").strip():
        return True
    if os.environ.get("KAGGLE_API_TOKEN", "").strip():
        return True
    if os.environ.get("KAGGLE_USERNAME", "").strip() and os.environ.get("KAGGLE_KEY", "").strip():
        return True
    return False


class KaggleApi:
    def authenticate(self) -> None:
        if not _has_credentials():
            raise RuntimeError("Mock KaggleApi: missing credentials")

    def dataset_download_files(
        self,
        dataset: str,
        path: str | Path | None = None,
        force: bool = False,
        quiet: bool = True,
        unzip: bool = False,
    ) -> None:
        target = Path(path or ".")
        target.mkdir(parents=True, exist_ok=True)
        mode = os.environ.get("MOCK_KAGGLE_MODE", "all_6")
        if mode == "fail_download":
            raise RuntimeError("Mock KaggleApi: simulated network error")
        files_to_write = list(_HEADERS.keys())
        if mode == "missing_one":
            files_to_write = files_to_write[:-1]
        if unzip:
            for fname in files_to_write:
                content = _HEADERS[fname] + _ROWS[fname]
                if mode == "empty_one" and fname == "olist_orders_dataset.csv":
                    content = ""
                (target / fname).write_text(content, encoding="utf-8")
        else:
            zip_path = target / "brazilian-ecommerce.zip"
            with zipfile.ZipFile(zip_path, "w") as zf:
                for fname in files_to_write:
                    content = _HEADERS[fname] + _ROWS[fname]
                    if mode == "empty_one" and fname == "olist_orders_dataset.csv":
                        content = ""
                    zf.writestr(fname, content)


api = KaggleApi()
'''

_MOCK_KAGGLE_EXTENDED = '''"""Submodule shim for `kaggle.api.kaggle_api_extended`."""
from kaggle import KaggleApi

__all__ = ["KaggleApi"]
'''


def run_download_with_mock_kaggle(
    raw_dir: Path,
    home_dir: Path,
    kaggle_env: dict[str, str] | None = None,
    mock_kaggle_pkg: bool = True,
    mock_mode: str = "all_6",
    cwd: Path | None = None,
    timeout: int = 30,
    cli_args: list[str] | None = None,
) -> subprocess.CompletedProcess[str]:
    """Execute `scripts/download_olist.py` in an isolated `HOME` & optional mock `kaggle` pkg."""
    env = build_isolated_env(
        raw_dir=raw_dir,
        home_dir=home_dir,
        strip_kaggle=True,
        extra_env=kaggle_env,
    )
    if mock_kaggle_pkg:
        with tempfile.TemporaryDirectory(prefix="mock_kaggle_") as mock_root:
            pkg_dir = Path(mock_root) / "kaggle"
            api_dir = pkg_dir / "api"
            api_dir.mkdir(parents=True, exist_ok=True)
            (pkg_dir / "__init__.py").write_text(_MOCK_KAGGLE_INIT, encoding="utf-8")
            (api_dir / "__init__.py").write_text(
                "from kaggle import KaggleApi, api\n", encoding="utf-8"
            )
            (api_dir / "kaggle_api_extended.py").write_text(
                _MOCK_KAGGLE_EXTENDED, encoding="utf-8"
            )
            existing_pp = env.get("PYTHONPATH", "")
            env["PYTHONPATH"] = (
                f"{mock_root}{os.pathsep}{existing_pp}" if existing_pp else mock_root
            )
            env["MOCK_KAGGLE_MODE"] = mock_mode
            return run_script(
                "scripts/download_olist.py",
                args=cli_args,
                env=env,
                cwd=cwd,
                timeout=timeout,
            )

    return run_script(
        "scripts/download_olist.py",
        args=cli_args,
        env=env,
        cwd=cwd,
        timeout=timeout,
    )


def compute_sha256_bytes(file_path: Path) -> str:
    """Compute hex SHA-256 of exact raw file bytes."""
    return hashlib.sha256(file_path.read_bytes()).hexdigest()


def read_parquet_and_csv(exports_dir: Path, basename: str) -> tuple[Any, Any]:
    """Lazy-import `pandas` & `pyarrow.parquet` and read both `<basename>.parquet` and `<basename>.csv`."""
    import pandas as pd  # noqa: PLC0415
    import pyarrow.parquet as pq  # noqa: PLC0415

    pq_path = exports_dir / f"{basename}.parquet"
    csv_path = exports_dir / f"{basename}.csv"
    if not pq_path.is_file():
        raise FileNotFoundError(f"Missing exported Parquet file: {pq_path}")
    if not csv_path.is_file():
        raise FileNotFoundError(f"Missing exported CSV file: {csv_path}")
    table = pq.read_table(pq_path)
    df_parquet = table.to_pandas()
    df_csv = pd.read_csv(csv_path, keep_default_na=True)
    return df_parquet, df_csv


class LiveDBTestCase(unittest.TestCase):
    """Base TestCase providing isolated `olist_dw_test` DB and temp raw/exports dirs."""

    db_cfg: dict[str, Any]
    _tmpdir: tempfile.TemporaryDirectory[str]
    raw_dir: Path
    exports_dir: Path

    @classmethod
    def setUpClass(cls) -> None:
        super().setUpClass()
        cls.db_cfg = require_live_db(TEST_DB_NAME)
        create_or_reset_test_database(cls.db_cfg)
        cls._tmpdir = tempfile.TemporaryDirectory(prefix="olist_e2e_")
        root = Path(cls._tmpdir.name)
        cls.raw_dir = root / "raw"
        cls.exports_dir = root / "exports"
        cls.raw_dir.mkdir(parents=True, exist_ok=True)
        cls.exports_dir.mkdir(parents=True, exist_ok=True)

    @classmethod
    def tearDownClass(cls) -> None:
        try:
            if hasattr(cls, "_tmpdir"):
                cls._tmpdir.cleanup()
        finally:
            if hasattr(cls, "db_cfg"):
                try:
                    drop_test_database(cls.db_cfg)
                except Exception:
                    pass
        super().tearDownClass()
