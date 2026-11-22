"""Tier 1: Isolated happy-path feature coverage across Features 1–14 (>= 70 checks)."""

from __future__ import annotations

import json
import py_compile
import re
import shutil
import subprocess
import tempfile
import unittest
from decimal import Decimal
from pathlib import Path

from tests.fixtures import CSV_HEADERS, build_happy_path_fixture
from tests.helpers import (
    DOCS_DIR,
    EXCLUSION_REASONS_HIERARCHY,
    EXPORT_BASENAMES,
    LEAKY_OR_AUDIT_EXCLUDED_MODELING_COLS,
    LiveDBTestCase,
    REPO_ROOT,
    REQUIRED_RAW_CSVS,
    SCRIPTS_DIR,
    SQL_DIR,
    connect_test_db,
    execute_sql_file,
    parse_env_file,
    query_all,
    query_one,
    query_scalar,
    read_parquet_and_csv,
    run_download_with_mock_kaggle,
    run_export,
    run_pipeline,
)


class TestTier1StaticFeatures(unittest.TestCase):
    """Tier 1 happy-path checks for Static/Mock Features (F1, F2, F3, F14 — 20 cases)."""

    # --- Feature 1: Docker Compose PostgreSQL 16 (5 cases) ---
    def test_t1_f01_01_docker_compose_exists_and_defines_postgres_service(self) -> None:
        compose = REPO_ROOT / "docker-compose.yml"
        self.assertTrue(compose.is_file(), "docker-compose.yml must exist")
        text = compose.read_text(encoding="utf-8")
        self.assertIn("postgres:", text)

    def test_t1_f01_02_docker_compose_uses_postgres_16_alpine(self) -> None:
        text = (REPO_ROOT / "docker-compose.yml").read_text(encoding="utf-8")
        self.assertIn("postgres:16-alpine", text)

    def test_t1_f01_03_docker_compose_port_mapping_and_volume(self) -> None:
        text = (REPO_ROOT / "docker-compose.yml").read_text(encoding="utf-8")
        self.assertIn("${PGPORT:-5432}:5432", text)
        self.assertIn("olist_pgdata:/var/lib/postgresql/data", text)

    def test_t1_f01_04_docker_compose_healthcheck_uses_pg_isready(self) -> None:
        text = (REPO_ROOT / "docker-compose.yml").read_text(encoding="utf-8")
        self.assertIn("pg_isready", text)
        self.assertIn("healthcheck:", text)

    def test_t1_f01_05_docker_compose_db_env_aligned_with_env_example(self) -> None:
        text = (REPO_ROOT / "docker-compose.yml").read_text(encoding="utf-8")
        env_ex = parse_env_file(REPO_ROOT / ".env.example")
        self.assertIn(env_ex.get("POSTGRES_DB", "olist_dw"), text)
        docker_bin = shutil.which("docker")
        if docker_bin:
            proc = subprocess.run(
                [docker_bin, "compose", "-f", str(REPO_ROOT / "docker-compose.yml"), "config", "--format", "json"],
                cwd=str(REPO_ROOT),
                capture_output=True,
                text=True,
            )
            self.assertEqual(proc.returncode, 0, proc.stderr)
            cfg = json.loads(proc.stdout)
            env_map = cfg["services"]["postgres"]["environment"]
            self.assertEqual(env_map.get("POSTGRES_DB"), "olist_dw")

    # --- Feature 2: Environment, Git & Python Setup (5 cases) ---
    def test_t1_f02_01_env_example_contains_8_required_keys(self) -> None:
        parsed = parse_env_file(REPO_ROOT / ".env.example")
        for key in (
            "POSTGRES_DB",
            "POSTGRES_USER",
            "POSTGRES_PASSWORD",
            "PGHOST",
            "PGPORT",
            "PGDATABASE",
            "PGUSER",
            "PGPASSWORD",
        ):
            self.assertIn(key, parsed)

    def test_t1_f02_02_gitignore_protects_sensitive_and_raw_paths(self) -> None:
        for ignored_path in (
            ".env",
            ".venv/bin/python",
            "data/raw/olist_orders_dataset.csv",
            "__pycache__/mod.pyc",
            "sample.pyc",
            ".DS_Store",
        ):
            chk = subprocess.run(
                ["git", "check-ignore", "-q", ignored_path],
                cwd=str(REPO_ROOT),
                capture_output=True,
                text=True,
            )
            self.assertEqual(chk.returncode, 0, f"Expected {ignored_path!r} to be gitignored")

    def test_t1_f02_03_requirements_txt_has_core_libs(self) -> None:
        txt = (REPO_ROOT / "requirements.txt").read_text(encoding="utf-8").lower()
        for pkg in ("kaggle", "psycopg", "pandas", "pyarrow", "python-dotenv"):
            self.assertIn(pkg, txt)

    def test_t1_f02_04_git_initialized_with_no_commit(self) -> None:
        self.assertTrue((REPO_ROOT / ".git").exists())
        st = subprocess.run(["git", "status"], cwd=str(REPO_ROOT), capture_output=True, text=True)
        self.assertEqual(st.returncode, 0)
        head = subprocess.run(["git", "rev-parse", "--verify", "HEAD"], cwd=str(REPO_ROOT), capture_output=True, text=True)
        self.assertNotEqual(head.returncode, 0)

    def test_t1_f02_05_gitkeep_and_python_scripts_compile(self) -> None:
        self.assertTrue((REPO_ROOT / "data" / "raw" / ".gitkeep").is_file())
        self.assertTrue((REPO_ROOT / "data" / "exports" / ".gitkeep").is_file())
        for py_file in sorted(SCRIPTS_DIR.glob("*.py")):
            py_compile.compile(str(py_file), doraise=True)

    # --- Feature 3: Kaggle Download Script (5 cases, isolated mock) ---
    def test_t1_f03_01_download_accepts_kaggle_json(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            home = Path(tmp) / "home"
            raw = Path(tmp) / "raw"
            cwd = Path(tmp) / "cwd"
            (home / ".kaggle").mkdir(parents=True)
            cwd.mkdir()
            (home / ".kaggle" / "kaggle.json").write_text('{"username":"u","key":"k"}', encoding="utf-8")
            proc = run_download_with_mock_kaggle(raw, home, mock_kaggle_pkg=True, cwd=cwd)
            self.assertEqual(proc.returncode, 0, proc.stderr + proc.stdout)

    def test_t1_f03_02_download_accepts_access_token(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            home = Path(tmp) / "home"
            raw = Path(tmp) / "raw"
            cwd = Path(tmp) / "cwd"
            (home / ".kaggle").mkdir(parents=True)
            cwd.mkdir()
            (home / ".kaggle" / "access_token").write_text("tok_abc", encoding="utf-8")
            proc = run_download_with_mock_kaggle(raw, home, mock_kaggle_pkg=True, cwd=cwd)
            self.assertEqual(proc.returncode, 0, proc.stderr + proc.stdout)

    def test_t1_f03_03_download_accepts_kaggle_api_token_env(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            home = Path(tmp) / "home"
            raw = Path(tmp) / "raw"
            cwd = Path(tmp) / "cwd"
            home.mkdir()
            cwd.mkdir()
            proc = run_download_with_mock_kaggle(
                raw, home, kaggle_env={"KAGGLE_API_TOKEN": "tok_env"}, mock_kaggle_pkg=True, cwd=cwd
            )
            self.assertEqual(proc.returncode, 0, proc.stderr + proc.stdout)

    def test_t1_f03_04_download_accepts_kaggle_username_and_key_env(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            home = Path(tmp) / "home"
            raw = Path(tmp) / "raw"
            cwd = Path(tmp) / "cwd"
            home.mkdir()
            cwd.mkdir()
            proc = run_download_with_mock_kaggle(
                raw,
                home,
                kaggle_env={"KAGGLE_USERNAME": "u", "KAGGLE_KEY": "k"},
                mock_kaggle_pkg=True,
                cwd=cwd,
            )
            self.assertEqual(proc.returncode, 0, proc.stderr + proc.stdout)
            for fname in REQUIRED_RAW_CSVS:
                self.assertTrue((raw / fname).is_file())

    def test_t1_f03_05_download_respects_data_raw_dir_and_logs_sizes(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            home = Path(tmp) / "home"
            raw = Path(tmp) / "custom_raw_dir"
            cwd = Path(tmp) / "cwd"
            home.mkdir()
            cwd.mkdir()
            proc = run_download_with_mock_kaggle(
                raw, home, kaggle_env={"KAGGLE_API_TOKEN": "tok_env"}, mock_kaggle_pkg=True, cwd=cwd
            )
            self.assertEqual(proc.returncode, 0, proc.stderr + proc.stdout)
            for fname in REQUIRED_RAW_CSVS:
                self.assertGreater((raw / fname).stat().st_size, 0)
            self.assertIn("olist_orders_dataset.csv", proc.stdout + proc.stderr)

    # --- Feature 14: Documentation (5 cases) ---
    def _read_doc(self, path: Path) -> str:
        self.assertTrue(path.is_file(), f"Required documentation file missing: {path}")
        return path.read_text(encoding="utf-8")

    def test_t1_f14_01_data_dictionary_documents_all_tables_and_views(self) -> None:
        doc = self._read_doc(DOCS_DIR / "data_dictionary.md").lower()
        for rel in (
            "bronze.orders",
            "bronze.order_items",
            "bronze.products",
            "bronze.sellers",
            "bronze.customers",
            "bronze.category_translation",
            "bronze.ingestion_log",
            "silver.customers",
            "silver.sellers",
            "silver.products",
            "silver.orders",
            "silver.order_items",
            "silver.order_audit",
            "gold.dim_date",
            "gold.dim_product",
            "gold.dim_seller",
            "gold.dim_location",
            "gold.fact_order_items",
            "gold.fact_order_delivery",
            "gold.vw_orders_modeling_base",
            "gold.vw_monthly_delay_audit",
            "gold.vw_layer_reconciliation",
        ):
            self.assertIn(rel, doc)

    def test_t1_f14_02_data_dictionary_documents_exclusion_reasons_and_carrier_anomaly(self) -> None:
        doc = self._read_doc(DOCS_DIR / "data_dictionary.md").lower()
        for reason in EXCLUSION_REASONS_HIERARCHY:
            self.assertIn(reason, doc)
        self.assertIn("has_carrier_date_anomaly", doc)

    def test_t1_f14_03_data_dictionary_documents_multiseller_and_ratio_rules(self) -> None:
        doc = self._read_doc(DOCS_DIR / "data_dictionary.md").lower()
        for term in ("primary_seller_id", "is_interstate", "route_state_pair", "freight_ratio"):
            self.assertIn(term, doc)

    def test_t1_f14_04_data_dictionary_defines_no_leakage_contract(self) -> None:
        doc = self._read_doc(DOCS_DIR / "data_dictionary.md").lower()
        self.assertIn("leakage", doc)
        self.assertIn("order_delivered_customer_date", doc)

    def test_t1_f14_05_readme_documents_repro_steps_and_manual_fallback(self) -> None:
        readme = self._read_doc(REPO_ROOT / "README.md").lower()
        for token in ("docker compose", "download_olist.py", "run_pipeline.py", "export_gold_handoff.py", "manual"):
            self.assertIn(token, readme)


class TestTier1LiveDBFeatures(LiveDBTestCase):
    """Tier 1 happy-path checks for Live PostgreSQL Features (F4–F13 — 50 cases)."""

    manifest: dict
    pipeline_proc: subprocess.CompletedProcess[str]
    export_proc: subprocess.CompletedProcess[str]

    @classmethod
    def setUpClass(cls) -> None:
        super().setUpClass()
        cls.fixture = build_happy_path_fixture()
        cls.manifest = cls.fixture.write_to_dir(cls.raw_dir)
        cls.pipeline_proc = run_pipeline(cls.db_cfg, cls.raw_dir, cls.exports_dir)
        if cls.pipeline_proc.returncode != 0:
            raise AssertionError(
                f"Happy-path run_pipeline.py failed (rc={cls.pipeline_proc.returncode}):\n"
                f"STDOUT:\n{cls.pipeline_proc.stdout}\nSTDERR:\n{cls.pipeline_proc.stderr}"
            )
        cls.export_proc = run_export(cls.db_cfg, cls.exports_dir)
        if cls.export_proc.returncode != 0:
            raise AssertionError(
                f"Happy-path export_gold_handoff.py failed (rc={cls.export_proc.returncode}):\n"
                f"STDOUT:\n{cls.export_proc.stdout}\nSTDERR:\n{cls.export_proc.stderr}"
            )
        cls.conn = connect_test_db(cls.db_cfg)

    @classmethod
    def tearDownClass(cls) -> None:
        if hasattr(cls, "conn"):
            cls.conn.close()
        super().tearDownClass()

    # --- Feature 4: Schema Initialization (5 cases) ---
    def test_t1_f04_01_bronze_schema_exists(self) -> None:
        cnt = query_scalar(
            self.conn,
            "SELECT COUNT(*) FROM information_schema.schemata WHERE schema_name = 'bronze';",
        )
        self.assertEqual(cnt, 1)

    def test_t1_f04_02_silver_schema_exists(self) -> None:
        cnt = query_scalar(
            self.conn,
            "SELECT COUNT(*) FROM information_schema.schemata WHERE schema_name = 'silver';",
        )
        self.assertEqual(cnt, 1)

    def test_t1_f04_03_gold_schema_exists(self) -> None:
        cnt = query_scalar(
            self.conn,
            "SELECT COUNT(*) FROM information_schema.schemata WHERE schema_name = 'gold';",
        )
        self.assertEqual(cnt, 1)

    def test_t1_f04_04_create_schemas_sql_is_idempotent(self) -> None:
        execute_sql_file(self.conn, SQL_DIR / "00_init" / "01_create_schemas.sql")
        cnt = query_scalar(
            self.conn,
            "SELECT COUNT(*) FROM information_schema.schemata WHERE schema_name IN ('bronze','silver','gold');",
        )
        self.assertEqual(cnt, 3)

    def test_t1_f04_05_active_user_can_create_objects_in_all_3_schemas(self) -> None:
        for schema in ("bronze", "silver", "gold"):
            self.conn.execute(f"CREATE TABLE {schema}._t1_probe (id INT);")
            self.conn.execute(f"DROP TABLE {schema}._t1_probe;")
        self.conn.commit()

    # --- Feature 5: Bronze Raw DDL & Ingestion Log (5 cases) ---
    def test_t1_f05_01_all_6_bronze_raw_tables_exist(self) -> None:
        rows = query_all(
            self.conn,
            "SELECT table_name FROM information_schema.tables "
            "WHERE table_schema = 'bronze' AND table_type = 'BASE TABLE';",
        )
        names = {r["table_name"] for r in rows}
        self.assertTrue(
            {"orders", "order_items", "products", "sellers", "customers", "category_translation"}.issubset(names)
        )

    def test_t1_f05_02_all_bronze_raw_columns_are_text(self) -> None:
        rows = query_all(
            self.conn,
            "SELECT table_name, column_name, data_type FROM information_schema.columns "
            "WHERE table_schema = 'bronze' AND table_name <> 'ingestion_log';",
        )
        self.assertGreater(len(rows), 0)
        non_text = [r for r in rows if r["data_type"] != "text"]
        self.assertEqual(non_text, [], f"Non-TEXT bronze columns found: {non_text}")

    def test_t1_f05_03_bronze_products_preserves_kaggle_typos_and_column_order(self) -> None:
        rows = query_all(
            self.conn,
            "SELECT column_name FROM information_schema.columns "
            "WHERE table_schema = 'bronze' AND table_name = 'products' ORDER BY ordinal_position;",
        )
        cols = [r["column_name"] for r in rows]
        self.assertEqual(cols, CSV_HEADERS["olist_products_dataset.csv"])

    def test_t1_f05_04_bronze_ingestion_log_schema_and_types(self) -> None:
        rows = query_all(
            self.conn,
            "SELECT column_name, data_type, character_maximum_length FROM information_schema.columns "
            "WHERE table_schema = 'bronze' AND table_name = 'ingestion_log';",
        )
        by_col = {r["column_name"]: r for r in rows}
        self.assertEqual(by_col["log_id"]["data_type"], "bigint")
        self.assertEqual(by_col["table_name"]["data_type"], "text")
        self.assertEqual(by_col["source_file"]["data_type"], "text")
        self.assertEqual(by_col["loaded_at"]["data_type"], "timestamp with time zone")
        self.assertEqual(by_col["row_count"]["data_type"], "bigint")
        self.assertEqual(by_col["file_sha256"]["data_type"], "character")
        self.assertEqual(by_col["file_sha256"]["character_maximum_length"], 64)

    def test_t1_f05_05_bronze_ddl_is_rerunnable(self) -> None:
        execute_sql_file(self.conn, SQL_DIR / "01_bronze" / "01_ddl_bronze.sql")

    # --- Feature 6: Idempotent Bronze Loader (5 cases) ---
    def test_t1_f06_01_bronze_row_counts_match_csv_manifest(self) -> None:
        table_to_csv = {
            "orders": "olist_orders_dataset.csv",
            "order_items": "olist_order_items_dataset.csv",
            "products": "olist_products_dataset.csv",
            "sellers": "olist_sellers_dataset.csv",
            "customers": "olist_customers_dataset.csv",
            "category_translation": "product_category_name_translation.csv",
        }
        for tbl, csv_name in table_to_csv.items():
            cnt = query_scalar(self.conn, f"SELECT COUNT(*) FROM bronze.{tbl};")
            self.assertEqual(cnt, self.manifest[csv_name]["row_count"], f"Count mismatch for bronze.{tbl}")

    def test_t1_f06_02_bronze_ingestion_log_records_all_6_tables(self) -> None:
        rows = query_all(
            self.conn,
            "SELECT table_name, source_file, row_count, loaded_at FROM bronze.ingestion_log;",
        )
        self.assertEqual(len(rows), 6)
        logged_tables = {r["table_name"].removeprefix("bronze.") for r in rows}
        self.assertEqual(
            logged_tables,
            {
                "orders",
                "order_items",
                "products",
                "sellers",
                "customers",
                "category_translation",
            },
        )

    def test_t1_f06_03_bronze_ingestion_log_sha256_matches_raw_bytes(self) -> None:
        rows = query_all(
            self.conn,
            "SELECT source_file, row_count, file_sha256 FROM bronze.ingestion_log;",
        )
        for row in rows:
            csv_name = Path(row["source_file"]).name
            self.assertIn(csv_name, self.manifest)
            self.assertEqual(row["row_count"], self.manifest[csv_name]["row_count"])
            self.assertEqual(row["file_sha256"], self.manifest[csv_name]["sha256"])

    def test_t1_f06_04_isolated_test_db_used_instead_of_production(self) -> None:
        db_name = query_scalar(self.conn, "SELECT current_database();")
        self.assertEqual(db_name, "olist_dw_test")

    def test_t1_f06_05_bronze_preserves_leading_zero_zips_as_text(self) -> None:
        zp = query_scalar(
            self.conn,
            "SELECT customer_zip_code_prefix FROM bronze.customers WHERE customer_id = 'cust_hp_1';",
        )
        self.assertEqual(zp, "01001")

    # --- Feature 7: Silver Typed DDL & Constraints (5 cases) ---
    def test_t1_f07_01_all_6_silver_tables_exist(self) -> None:
        rows = query_all(
            self.conn,
            "SELECT table_name FROM information_schema.tables "
            "WHERE table_schema = 'silver' AND table_type = 'BASE TABLE';",
        )
        self.assertEqual(
            {r["table_name"] for r in rows},
            {"customers", "sellers", "products", "orders", "order_items", "order_audit"},
        )

    def test_t1_f07_02_silver_primary_keys_created(self) -> None:
        rows = query_all(
            self.conn,
            "SELECT tc.table_name, kcu.column_name "
            "FROM information_schema.table_constraints tc "
            "JOIN information_schema.key_column_usage kcu "
            "  ON tc.constraint_name = kcu.constraint_name AND tc.table_schema = kcu.table_schema "
            "WHERE tc.table_schema = 'silver' AND tc.constraint_type = 'PRIMARY KEY' "
            "ORDER BY tc.table_name, kcu.ordinal_position;",
        )
        pk_map: dict[str, list[str]] = {}
        for r in rows:
            pk_map.setdefault(r["table_name"], []).append(r["column_name"])
        self.assertEqual(pk_map["customers"], ["customer_id"])
        self.assertEqual(pk_map["sellers"], ["seller_id"])
        self.assertEqual(pk_map["products"], ["product_id"])
        self.assertEqual(pk_map["orders"], ["order_id"])
        self.assertEqual(pk_map["order_items"], ["order_id", "order_item_id"])
        self.assertEqual(pk_map["order_audit"], ["order_id"])

    def test_t1_f07_03_silver_foreign_keys_enforced(self) -> None:
        rows = query_all(
            self.conn,
            "SELECT tc.table_name, kcu.column_name, ccu.table_name AS ref_table "
            "FROM information_schema.table_constraints tc "
            "JOIN information_schema.key_column_usage kcu "
            "  ON tc.constraint_name = kcu.constraint_name AND tc.table_schema = kcu.table_schema "
            "JOIN information_schema.constraint_column_usage ccu "
            "  ON tc.constraint_name = ccu.constraint_name AND tc.table_schema = ccu.table_schema "
            "WHERE tc.table_schema = 'silver' AND tc.constraint_type = 'FOREIGN KEY';",
        )
        fk_pairs = {(r["table_name"], r["column_name"], r["ref_table"]) for r in rows}
        self.assertIn(("orders", "customer_id", "customers"), fk_pairs)
        self.assertIn(("order_items", "order_id", "orders"), fk_pairs)
        self.assertIn(("order_items", "product_id", "products"), fk_pairs)
        self.assertIn(("order_items", "seller_id", "sellers"), fk_pairs)
        self.assertIn(("order_audit", "order_id", "orders"), fk_pairs)

    def test_t1_f07_04_silver_products_fixes_typos_and_types(self) -> None:
        rows = query_all(
            self.conn,
            "SELECT column_name, data_type FROM information_schema.columns "
            "WHERE table_schema = 'silver' AND table_name = 'products';",
        )
        types = {r["column_name"]: r["data_type"] for r in rows}
        self.assertEqual(types["product_name_length"], "integer")
        self.assertEqual(types["product_description_length"], "integer")
        self.assertEqual(types["product_photos_qty"], "integer")
        self.assertEqual(types["product_weight_g"], "numeric")
        self.assertEqual(types["category_name_en"], "text")

    def test_t1_f07_05_silver_order_audit_columns_present(self) -> None:
        rows = query_all(
            self.conn,
            "SELECT column_name, data_type FROM information_schema.columns "
            "WHERE table_schema = 'silver' AND table_name = 'order_audit';",
        )
        types = {r["column_name"]: r["data_type"] for r in rows}
        for bcol in (
            "has_approved_at",
            "has_items",
            "is_delivered_status",
            "has_delivery_date",
            "has_estimated_date",
            "seq_approved_before_purchase",
            "seq_delivered_before_approved",
            "seq_estimated_before_approved",
            "has_carrier_date_anomaly",
            "is_evaluable",
        ):
            self.assertEqual(types.get(bcol), "boolean", f"Missing/wrong type for {bcol}")
        self.assertIn("exclusion_reason", types)

    # --- Feature 8: Silver Cleaning, Casting & Audit (5 cases) ---
    def test_t1_f08_01_silver_casts_timestamps_and_numeric_amounts(self) -> None:
        row = query_one(
            self.conn,
            "SELECT price, freight_value, shipping_limit_date FROM silver.order_items "
            "WHERE order_id = 'ord_hp_1' AND order_item_id = 1;",
        )
        self.assertEqual(row["price"], Decimal("100.00"))
        self.assertEqual(row["freight_value"], Decimal("15.00"))
        self.assertEqual(str(row["shipping_limit_date"]), "2018-01-08 12:00:00")

    def test_t1_f08_02_silver_normalizes_zip_uf_and_city(self) -> None:
        row = query_one(
            self.conn,
            "SELECT customer_zip_code_prefix, customer_city, customer_state "
            "FROM silver.customers WHERE customer_id = 'cust_hp_1';",
        )
        self.assertEqual(row["customer_zip_code_prefix"], "01001")
        self.assertEqual(row["customer_city"], "sao paulo")
        self.assertEqual(row["customer_state"], "SP")

    def test_t1_f08_03_silver_translates_product_category(self) -> None:
        row = query_one(
            self.conn,
            "SELECT category_name_en, product_name_length FROM silver.products WHERE product_id = 'prod_hp_1';",
        )
        self.assertEqual(row["category_name_en"], "bed_bath_table")
        self.assertEqual(row["product_name_length"], 30)

    def test_t1_f08_04_silver_order_audit_retains_100_percent_orders(self) -> None:
        b_cnt = query_scalar(self.conn, "SELECT COUNT(*) FROM bronze.orders;")
        s_cnt = query_scalar(self.conn, "SELECT COUNT(*) FROM silver.orders;")
        a_cnt = query_scalar(self.conn, "SELECT COUNT(*) FROM silver.order_audit;")
        self.assertEqual(b_cnt, s_cnt)
        self.assertEqual(s_cnt, a_cnt)

    def test_t1_f08_05_evaluable_happy_path_orders_flagged_evaluable(self) -> None:
        rows = query_all(self.conn, "SELECT is_evaluable, exclusion_reason FROM silver.order_audit;")
        self.assertEqual(len(rows), 5)
        self.assertTrue(all(r["is_evaluable"] is True and r["exclusion_reason"] == "evaluable" for r in rows))

    # --- Feature 9: Gold Dimensions & IBGE Regions (5 cases) ---
    def test_t1_f09_01_dim_date_covers_dynamic_order_range_with_attributes(self) -> None:
        row = query_one(
            self.conn,
            "SELECT date_key, year, quarter, month, day, year_month "
            "FROM gold.dim_date WHERE full_date = DATE '2018-01-05';",
        )
        self.assertEqual(row["date_key"], 20180105)
        self.assertEqual(row["year"], 2018)
        self.assertEqual(row["quarter"], 1)
        self.assertEqual(row["month"], 1)
        self.assertEqual(row["day"], 5)
        self.assertEqual(row["year_month"], "2018-01")

    def test_t1_f09_02_dim_product_loads_1_to_1_and_computes_volume(self) -> None:
        row = query_one(
            self.conn,
            "SELECT category_name_en, volume_cm3 FROM gold.dim_product WHERE product_id = 'prod_hp_1';",
        )
        self.assertEqual(row["category_name_en"], "bed_bath_table")
        self.assertEqual(Decimal(row["volume_cm3"]), Decimal("3000"))

    def test_t1_f09_03_dim_seller_loads_1_to_1_with_silver(self) -> None:
        s_cnt = query_scalar(self.conn, "SELECT COUNT(*) FROM silver.sellers;")
        d_cnt = query_scalar(self.conn, "SELECT COUNT(*) FROM gold.dim_seller;")
        self.assertEqual(s_cnt, d_cnt)

    def test_t1_f09_04_dim_location_deduplicates_shared_customer_seller_location(self) -> None:
        cnt = query_scalar(
            self.conn,
            "SELECT COUNT(*) FROM gold.dim_location "
            "WHERE zip_code_prefix = '01001' AND city = 'sao paulo' AND state = 'SP';",
        )
        self.assertEqual(cnt, 1)

    def test_t1_f09_05_dim_location_maps_all_5_ibge_regions(self) -> None:
        rows = query_all(self.conn, "SELECT DISTINCT state, region FROM gold.dim_location;")
        by_state = {r["state"]: r["region"] for r in rows}
        self.assertEqual(by_state["AM"], "N")
        self.assertEqual(by_state["BA"], "NE")
        self.assertEqual(by_state["DF"], "CO")
        self.assertEqual(by_state["SP"], "SE")
        self.assertEqual(by_state["RS"], "S")

    # --- Feature 10: Gold Fact Tables & Multi-Seller (5 cases) ---
    def test_t1_f10_01_fact_order_items_parity_and_item_total(self) -> None:
        s_cnt = query_scalar(self.conn, "SELECT COUNT(*) FROM silver.order_items;")
        g_cnt = query_scalar(self.conn, "SELECT COUNT(*) FROM gold.fact_order_items;")
        self.assertEqual(s_cnt, g_cnt)
        row = query_one(
            self.conn,
            "SELECT price, freight_value, item_total_value FROM gold.fact_order_items "
            "WHERE order_id = 'ord_hp_1' AND order_item_id = 1;",
        )
        self.assertEqual(row["item_total_value"], row["price"] + row["freight_value"])

    def test_t1_f10_02_fact_order_delivery_aggregates_multi_item_without_fanout(self) -> None:
        row = query_one(
            self.conn,
            "SELECT item_count, distinct_product_count, seller_count, total_price, total_freight "
            "FROM gold.fact_order_delivery WHERE order_id = 'ord_hp_2';",
        )
        self.assertEqual(row["item_count"], 3)
        self.assertEqual(row["distinct_product_count"], 3)
        self.assertEqual(row["seller_count"], 1)
        self.assertEqual(row["total_price"], Decimal("200.00"))
        self.assertEqual(row["total_freight"], Decimal("40.00"))

    def test_t1_f10_03_single_seller_interstate_route_and_predictors(self) -> None:
        row = query_one(
            self.conn,
            "SELECT primary_seller_state, customer_state, is_interstate, route_state_pair, "
            "promised_days_from_approval, approval_delay_hours, freight_ratio "
            "FROM gold.fact_order_delivery WHERE order_id = 'ord_hp_2';",
        )
        self.assertEqual(row["primary_seller_state"], "MG")
        self.assertEqual(row["customer_state"], "RJ")
        self.assertTrue(row["is_interstate"])
        self.assertEqual(row["route_state_pair"], "MG->RJ")
        self.assertEqual(row["promised_days_from_approval"], 10)
        self.assertEqual(row["approval_delay_hours"], Decimal("1.50"))
        self.assertEqual(row["freight_ratio"], Decimal("0.200000"))

    def test_t1_f10_04_multi_seller_primary_chosen_by_max_sum_price(self) -> None:
        row = query_one(
            self.conn,
            "SELECT primary_seller_id, is_multi_seller, seller_count, route_state_pair "
            "FROM gold.fact_order_delivery WHERE order_id = 'ord_hp_3';",
        )
        self.assertEqual(row["primary_seller_id"], "sel_hp_2")
        self.assertTrue(row["is_multi_seller"])
        self.assertEqual(row["seller_count"], 2)
        self.assertEqual(row["route_state_pair"], "MULTI->BA")

    def test_t1_f10_05_late_and_punctual_target_values(self) -> None:
        late_row = query_one(
            self.conn,
            "SELECT is_late, delay_days FROM gold.fact_order_delivery WHERE order_id = 'ord_hp_2';",
        )
        ontime_row = query_one(
            self.conn,
            "SELECT is_late, delay_days FROM gold.fact_order_delivery WHERE order_id = 'ord_hp_1';",
        )
        self.assertEqual((late_row["is_late"], late_row["delay_days"]), (1, 2))
        self.assertEqual((ontime_row["is_late"], ontime_row["delay_days"]), (0, -2))

    # --- Feature 11: Gold Handoff Views (5 cases) ---
    def test_t1_f11_01_modeling_base_contains_only_evaluable_orders(self) -> None:
        view_cnt = query_scalar(self.conn, "SELECT COUNT(*) FROM gold.vw_orders_modeling_base;")
        fact_eval_cnt = query_scalar(
            self.conn, "SELECT COUNT(*) FROM gold.fact_order_delivery WHERE is_evaluable;"
        )
        self.assertEqual(view_cnt, fact_eval_cnt)

    def test_t1_f11_02_modeling_base_chronological_and_zero_leakage(self) -> None:
        cols = [
            r["column_name"]
            for r in query_all(
                self.conn,
                "SELECT column_name FROM information_schema.columns "
                "WHERE table_schema = 'gold' AND table_name = 'vw_orders_modeling_base';",
            )
        ]
        for forbidden in LEAKY_OR_AUDIT_EXCLUDED_MODELING_COLS:
            self.assertNotIn(forbidden, cols)
        self.assertIn("order_delivered_customer_date", cols)

        rows = query_all(
            self.conn, "SELECT order_approved_at, order_id FROM gold.vw_orders_modeling_base;"
        )
        keys = [(r["order_approved_at"], r["order_id"]) for r in rows]
        self.assertEqual(keys, sorted(keys))

    def test_t1_f11_03_monthly_delay_audit_totals_and_delay_rate(self) -> None:
        rows = query_all(self.conn, "SELECT * FROM gold.vw_monthly_delay_audit;")
        self.assertEqual(len(rows), 2)
        self.assertEqual(sum(r["total_orders"] for r in rows), 5)
        for r in rows:
            self.assertEqual(r["total_orders"], r["evaluable_orders"] + r["excluded_orders"])

    def test_t1_f11_04_layer_reconciliation_all_ok_zero_diff(self) -> None:
        rows = query_all(self.conn, "SELECT * FROM gold.vw_layer_reconciliation;")
        metrics = {r["metric_name"]: r for r in rows}
        for required_metric in (
            "order_count",
            "order_item_count",
            "total_item_price",
            "total_freight_value",
        ):
            self.assertIn(required_metric, metrics)
            row = metrics[required_metric]
            self.assertEqual(row["status"], "OK")
            self.assertEqual(Decimal(row["diff_bronze_silver"]), Decimal("0"))
            self.assertEqual(Decimal(row["diff_silver_gold"]), Decimal("0"))
            self.assertEqual(Decimal(row["diff_bronze_gold"]), Decimal("0"))

    def test_t1_f11_05_views_handoff_sql_is_rerunnable(self) -> None:
        execute_sql_file(self.conn, SQL_DIR / "03_gold" / "03_views_handoff.sql")

    # --- Feature 12: Data Quality Suite (5 cases) ---
    def test_t1_f12_01_dq_checks_sql_passes_on_valid_fixture(self) -> None:
        execute_sql_file(self.conn, SQL_DIR / "04_quality" / "01_dq_checks.sql")

    def test_t1_f12_02_dq_sql_contains_plpgsql_raise_exception(self) -> None:
        txt = (SQL_DIR / "04_quality" / "01_dq_checks.sql").read_text(encoding="utf-8")
        txt_clean = re.sub(r"/\*.*?\*/", " ", txt, flags=re.DOTALL)
        txt_clean = re.sub(r"--[^\n]*", " ", txt_clean).lower()
        self.assertIsNotNone(
            re.search(r"\bdo\s+\$[a-z0-9_]*\$", txt_clean, flags=re.IGNORECASE),
            "Expected PL/pgSQL DO $$ (or tagged DO $tag$) block in 01_dq_checks.sql",
        )
        self.assertIn("raise exception", txt_clean)

    def test_t1_f12_03_dq_covers_pk_and_fk_assertions(self) -> None:
        txt = (SQL_DIR / "04_quality" / "01_dq_checks.sql").read_text(encoding="utf-8").lower()
        self.assertTrue(
            "group by" in txt or "count(distinct" in txt or bool(re.search(r"\bcount\s*\(\s*distinct\b", txt)),
            "Expected GROUP BY or COUNT(DISTINCT ...) PK uniqueness check in 01_dq_checks.sql",
        )
        self.assertIn("fact_order_delivery", txt)
        self.assertIn("fact_order_items", txt)

    def test_t1_f12_04_dq_covers_reconciliation_and_is_late_consistency(self) -> None:
        txt = (SQL_DIR / "04_quality" / "01_dq_checks.sql").read_text(encoding="utf-8").lower()
        self.assertIn("vw_layer_reconciliation", txt)
        self.assertIn("is_late", txt)
        self.assertIn("delay_days", txt)

    def test_t1_f12_05_dq_covers_ingestion_log_and_evaluable_nulls(self) -> None:
        txt = (SQL_DIR / "04_quality" / "01_dq_checks.sql").read_text(encoding="utf-8").lower()
        self.assertIn("ingestion_log", txt)
        self.assertIn("is_evaluable", txt)

    # --- Feature 13: Pipeline Orchestrator & Exporter (5 cases) ---
    def test_t1_f13_01_run_pipeline_exits_zero(self) -> None:
        self.assertEqual(self.pipeline_proc.returncode, 0)

    def test_t1_f13_02_export_creates_all_4_parquet_files(self) -> None:
        for base in EXPORT_BASENAMES:
            p = self.exports_dir / f"{base}.parquet"
            self.assertTrue(p.is_file() and p.stat().st_size > 0, f"Missing {p}")

    def test_t1_f13_03_export_creates_all_4_csv_files(self) -> None:
        for base in EXPORT_BASENAMES:
            p = self.exports_dir / f"{base}.csv"
            self.assertTrue(p.is_file() and p.stat().st_size > 0, f"Missing {p}")

    def test_t1_f13_04_exported_parquet_and_csv_readable_with_matching_counts(self) -> None:
        for base in EXPORT_BASENAMES:
            df_pq, df_csv = read_parquet_and_csv(self.exports_dir, base)
            self.assertEqual(len(df_pq), len(df_csv), f"Row count mismatch for {base}")
            self.assertEqual(list(df_pq.columns), list(df_csv.columns), f"Column mismatch for {base}")

    def test_t1_f13_05_exported_parquet_numeric_columns_have_numeric_dtypes(self) -> None:
        import pandas as pd  # noqa: PLC0415

        df_mod, _ = read_parquet_and_csv(self.exports_dir, "vw_orders_modeling_base")
        self.assertTrue(pd.api.types.is_numeric_dtype(df_mod["total_price"]))
        self.assertTrue(pd.api.types.is_numeric_dtype(df_mod["is_late"]))

        df_rec, _ = read_parquet_and_csv(self.exports_dir, "vw_layer_reconciliation")
        self.assertTrue(pd.api.types.is_numeric_dtype(df_rec["diff_bronze_gold"]))
